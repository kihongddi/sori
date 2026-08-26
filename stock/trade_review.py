from __future__ import annotations

import logging
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Float, Integer, Text, create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

from stock.data import _norm_stk_cd
from stock.sori_discipline import review_trade_discipline

logger = logging.getLogger("sori.stock.trade_review")

Base = declarative_base()

_DB_PATH = Path(__file__).parent.parent / "data" / "trade_review.db"
_ENGINE = create_engine(f"sqlite:///{_DB_PATH}")
_TABLE_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_TABLES_READY = False
_KRX_COMMISSION_RATE = 0.00015
_NXT_COMMISSION_RATE = 0.00014
_SELL_TAX_2026_RATE = 0.002
_SELL_TAX_2025_RATE = 0.0015
_SELL_TAX_2026_START = date(2026, 1, 1)


def _get_engine():
    _DB_PATH.parent.mkdir(exist_ok=True)
    return _ENGINE


SessionLocal = sessionmaker(bind=_get_engine())


class TradeExecution(Base):
    """실제 체결 기록 저장용. 자동 주문 실행이 아니라 복기/피드백 입력값이다."""

    __tablename__ = "trade_executions"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True)
    rec_date = Column(Text, default="")
    order_id = Column(Text, default="")
    trace_status = Column(Text, default="")
    source = Column(Text, default="manual")
    account = Column(Text, default="")
    trade_date = Column(Text, nullable=False)
    executed_at = Column(Text, nullable=False)
    stock_code = Column(Text, nullable=False)
    stock_name = Column(Text, default="")
    side = Column(Text, nullable=False)
    qty = Column(Integer, default=0)
    price = Column(Float, nullable=False)
    fee = Column(Float, default=0.0)
    tax = Column(Float, default=0.0)
    memo = Column(Text, default="")
    raw_json = Column(Text, default="{}")
    created_at = Column(Text, nullable=False)


def _execution_dict(row: TradeExecution) -> dict:
    return {
        "id": row.id,
        "rec_date": row.rec_date,
        "order_id": row.order_id or "",
        "trace_status": row.trace_status or "",
        "source": row.source or "",
        "account": row.account or "",
        "trade_date": row.trade_date,
        "executed_at": row.executed_at,
        "stock_code": row.stock_code,
        "stock_name": row.stock_name or "",
        "side": row.side,
        "qty": int(row.qty or 0),
        "price": float(row.price or 0),
        "fee": float(row.fee or 0),
        "tax": float(row.tax or 0),
        "memo": row.memo or "",
        "raw_json": row.raw_json or "{}",
    }


def _ensure_tables() -> None:
    global _TABLES_READY
    if _TABLES_READY:
        return
    with _TABLE_LOCK:
        if _TABLES_READY:
            return
        engine = _get_engine()
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            cols = conn.execute(text("PRAGMA table_info(trade_executions)")).fetchall()
            names = {str(c[1]) for c in cols}
            for col in ("rec_date", "order_id", "trace_status"):
                if col not in names:
                    conn.execute(text(f"ALTER TABLE trade_executions ADD COLUMN {col} TEXT DEFAULT ''"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_trade_execution_order "
                    "ON trade_executions(order_id, stock_code, side) WHERE order_id <> ''"
                )
            )
        _TABLES_READY = True


def domestic_commission_rate(market_tag: object = "[KRX]") -> float:
    return _NXT_COMMISSION_RATE if "NXT" in str(market_tag or "").upper() else _KRX_COMMISSION_RATE


def domestic_sell_tax_rate(trade_date: date | datetime | str | None = None) -> float:
    if isinstance(trade_date, datetime):
        day = trade_date.date()
    elif isinstance(trade_date, date):
        day = trade_date
    else:
        try:
            day = date.fromisoformat(str(trade_date or "")[:10])
        except ValueError:
            day = datetime.now().date()
    return _SELL_TAX_2026_RATE if day >= _SELL_TAX_2026_START else _SELL_TAX_2025_RATE


def estimated_domestic_costs(
    *,
    gross_amount: float,
    side: str,
    market_tag: object = "[KRX]",
    trade_date: date | datetime | str | None = None,
    commission_rate: float | None = None,
) -> tuple[float, float]:
    """토스 실비가 0/누락일 때 공식 국내 수수료·매도세금을 원 단위로 계산한다."""
    gross = max(0.0, float(gross_amount or 0.0))
    rate = domestic_commission_rate(market_tag) if commission_rate is None else max(0.0, float(commission_rate))
    fee = float(int(gross * rate))
    tax = float(int(gross * domestic_sell_tax_rate(trade_date))) if str(side).upper() == "SELL" else 0.0
    return fee, tax


def estimated_domestic_net_return_pct(
    gross_return_pct: float,
    *,
    market_tag: object = "[KRX]",
    trade_date: date | datetime | str | None = None,
) -> float:
    """가격 수익률을 공식 국내 왕복 수수료·매도세금 차감 수익률로 바꾼다."""
    entry = 100.0
    exit_amount = entry * (1.0 + float(gross_return_pct or 0.0) / 100.0)
    rate = domestic_commission_rate(market_tag)
    buy_cost = entry * (1.0 + rate)
    sell_proceeds = exit_amount * (1.0 - rate - domestic_sell_tax_rate(trade_date))
    return round((sell_proceeds - buy_cost) / buy_cost * 100.0, 4)


def normalize_side(side: str) -> str:
    raw = str(side or "").strip().lower()
    if raw in ("buy", "b", "매수", "매입"):
        return "BUY"
    if raw in ("sell", "s", "매도", "매각"):
        return "SELL"
    raise ValueError(f"알 수 없는 매매 구분: {side}")


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return datetime.now()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y%m%d%H%M%S", "%Y%m%d %H%M%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    raise ValueError(f"체결 시각 파싱 실패: {value}")


def normalize_execution(payload: dict) -> dict:
    executed_at = _parse_dt(
        payload.get("executed_at")
        or payload.get("time")
        or payload.get("cntr_tm")
        or payload.get("trade_time")
    )
    code = _norm_stk_cd(str(payload.get("stock_code") or payload.get("code") or ""))
    side = normalize_side(str(payload.get("side") or payload.get("trade_side") or ""))
    price = float(payload.get("price") or payload.get("execution_price") or 0)
    qty = int(float(payload.get("qty") or payload.get("quantity") or 0))

    if not code:
        raise ValueError("종목코드가 없습니다.")
    if price <= 0:
        raise ValueError("체결가가 없습니다.")
    if qty <= 0:
        raise ValueError("체결수량이 없습니다.")

    return {
        "rec_date": str(payload.get("rec_date") or "")[:10],
        "order_id": str(payload.get("order_id") or payload.get("orderId") or ""),
        "trace_status": str(payload.get("trace_status") or ""),
        "source": str(payload.get("source") or "manual"),
        "account": str(payload.get("account") or ""),
        "trade_date": str(payload.get("trade_date") or executed_at.date().isoformat()),
        "executed_at": executed_at.isoformat(timespec="seconds"),
        "stock_code": code,
        "stock_name": str(payload.get("stock_name") or payload.get("name") or ""),
        "side": side,
        "qty": qty,
        "price": price,
        "fee": float(payload.get("fee") or 0),
        "tax": float(payload.get("tax") or 0),
        "memo": str(payload.get("memo") or ""),
        "raw_json": "{}",
    }


def upsert_execution(payload: dict) -> tuple[int, bool]:
    """실제 체결 한 건을 저장하고 (행 번호, 실제 변경 여부)를 반환한다."""
    _ensure_tables()
    row = normalize_execution(payload)
    with _WRITE_LOCK:
        session = SessionLocal()
        try:
            if row.get("order_id"):
                existing = (
                    session.query(TradeExecution)
                    .filter(
                        TradeExecution.order_id == row["order_id"],
                        TradeExecution.stock_code == row["stock_code"],
                        TradeExecution.side == row["side"],
                    )
                    .first()
                )
                if existing:
                    changed = any(getattr(existing, key) != value for key, value in row.items())
                    if not changed:
                        return int(existing.id), False
                    for key, value in row.items():
                        setattr(existing, key, value)
                    session.commit()
                    return int(existing.id), True
            rec = TradeExecution(
                **row,
                created_at=datetime.now().isoformat(timespec="seconds"),
            )
            session.add(rec)
            session.commit()
            return int(rec.id), True
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def record_execution(payload: dict) -> int:
    """호환용 공개 함수. 실제 체결 기록 행 번호를 반환한다."""
    return upsert_execution(payload)[0]


def _get_execution_for_recommendation(rec_date: str, stock_code: str, side: str) -> dict | None:
    """추천일+종목+매매구분의 체결을 공식 Toss 기록 우선으로 반환한다."""
    _ensure_tables()
    code = _norm_stk_cd(str(stock_code or ""))
    rdate = str(rec_date or "")[:10]
    side_s = normalize_side(side)
    if not code or not rdate:
        return None
    session = SessionLocal()
    try:
        rows = (
            session.query(TradeExecution)
            .filter(
                TradeExecution.rec_date == rdate,
                TradeExecution.stock_code == code,
                TradeExecution.side == side_s,
            )
            .all()
        )
        if not rows:
            return None
        priority = {"toss_order_history": 0, "toss_order_detail": 0, "manual_user_confirmed": 1}
        rows.sort(key=lambda r: (priority.get(str(r.source or ""), 9), r.id or 0))
        best_source = str(rows[0].source or "")
        selected = [r for r in rows if str(r.source or "") == best_source]
        if best_source.startswith("toss_order_") and selected:
            total_qty = sum(int(r.qty or 0) for r in selected)
            total_amount = sum(float(r.price or 0) * int(r.qty or 0) for r in selected)
            avg_price = (total_amount / total_qty) if total_qty > 0 else float(selected[0].price or 0)
            latest = max(selected, key=lambda r: str(r.executed_at or ""))
            return {
                "id": latest.id,
                "rec_date": latest.rec_date,
                "order_id": ",".join(str(r.order_id or "") for r in selected if r.order_id),
                "trace_status": "AGGREGATED" if len(selected) > 1 else (latest.trace_status or ""),
                "source": best_source,
                "account": latest.account or "",
                "trade_date": latest.trade_date,
                "executed_at": latest.executed_at,
                "stock_code": latest.stock_code,
                "stock_name": latest.stock_name or "",
                "side": latest.side,
                "qty": total_qty,
                "price": float(avg_price or 0),
                "fee": sum(float(r.fee or 0) for r in selected),
                "tax": sum(float(r.tax or 0) for r in selected),
                "memo": f"Toss official aggregated {side_s.lower()}s ({len(selected)} orders)",
                "raw_json": "{}",
            }

        return _execution_dict(selected[0])
    finally:
        session.close()


def get_execution_rows_for_recommendation(rec_date: str, stock_code: str) -> list[dict]:
    """추천일+종목의 체결 원장 행을 시간순으로 반환한다."""
    _ensure_tables()
    code = _norm_stk_cd(str(stock_code or ""))
    rdate = str(rec_date or "")[:10]
    if not code or not rdate:
        return []
    session = SessionLocal()
    try:
        rows = (
            session.query(TradeExecution)
            .filter(
                TradeExecution.rec_date == rdate,
                TradeExecution.stock_code == code,
            )
            .all()
        )
        out = [_execution_dict(row) for row in rows]
        priority = {"toss_order_history": 0, "toss_order_detail": 0, "manual_user_confirmed": 1}
        out.sort(
            key=lambda x: (
                priority.get(str(x.get("source") or ""), 9),
                str(x.get("executed_at") or ""),
                int(x.get("id") or 0),
            )
        )
        best_source = str(out[0].get("source") or "") if out else ""
        selected = [x for x in out if str(x.get("source") or "") == best_source]
        selected.sort(key=lambda x: (str(x.get("executed_at") or ""), int(x.get("id") or 0)))
        return selected
    finally:
        session.close()


def get_execution_by_order_id(order_id: str, stock_code: str, side: str) -> dict | None:
    """이미 반영한 토스 주문인지 한 번 확인해 반복 상세 조회를 막는다."""
    oid = str(order_id or "").strip()
    code = _norm_stk_cd(str(stock_code or ""))
    side_s = normalize_side(side)
    if not oid or not code:
        return None
    _ensure_tables()
    session = SessionLocal()
    try:
        row = (
            session.query(TradeExecution)
            .filter(
                TradeExecution.order_id == oid,
                TradeExecution.stock_code == code,
                TradeExecution.side == side_s,
            )
            .first()
        )
        return _execution_dict(row) if row else None
    finally:
        session.close()


def get_buy_execution_for_recommendation(rec_date: str, stock_code: str) -> dict | None:
    """추천일+종목의 매수 체결을 공식 Toss 기록 우선으로 반환한다."""
    return _get_execution_for_recommendation(rec_date, stock_code, "BUY")


def get_sell_execution_for_recommendation(rec_date: str, stock_code: str) -> dict | None:
    """추천일+종목의 매도 체결을 공식 Toss 기록 우선으로 반환한다."""
    return _get_execution_for_recommendation(rec_date, stock_code, "SELL")


def has_official_sell_execution(rec_date: str, stock_code: str) -> bool:
    _ensure_tables()
    code = _norm_stk_cd(str(stock_code or ""))
    rdate = str(rec_date or "")[:10]
    if not code or not rdate:
        return False
    session = SessionLocal()
    try:
        return bool(
            session.query(TradeExecution)
            .filter(
                TradeExecution.rec_date == rdate,
                TradeExecution.stock_code == code,
                TradeExecution.side == "SELL",
                TradeExecution.source.like("toss_order_%"),
            )
            .first()
        )
    finally:
        session.close()


def record_manual_sell_for_recommendation(
    *,
    rec_date: str,
    stock_code: str,
    executed_at: str,
    price: float,
    qty: int,
    stock_name: str = "",
) -> int:
    """토스 공식 체결이 조회되지 않을 때 쓰는 사용자 확인 매도 기록."""
    return record_execution(
        {
            "rec_date": rec_date,
            "source": "manual_user_confirmed",
            "trace_status": "MANUAL_USER_CONFIRMED",
            "code": stock_code,
            "name": stock_name,
            "side": "SELL",
            "qty": qty,
            "price": price,
            "executed_at": executed_at,
            "memo": "토스 공식 체결 미조회: 사용자가 직접 입력함",
        }
    )


def calculate_sell_quality(
    *,
    sell_price: float,
    window_high: float,
    window_low: float,
    entry_price: float | None = None,
    market_tag: object = "[KRX]",
    trade_date: date | datetime | str | None = None,
) -> dict:
    """
    09~10시 매도 품질 계산.
    - high_miss_pct: 고점보다 몇 % 낮게 팔았는지
    - low_lift_pct: 저점보다 몇 % 높게 팔았는지
    - range_position_pct: 0=저점 매도, 100=고점 매도
    """
    sell = float(sell_price or 0)
    high = float(window_high or 0)
    low = float(window_low or 0)
    if sell <= 0 or high <= 0 or low <= 0:
        raise ValueError("매도가/고점/저점은 모두 0보다 커야 합니다.")
    if high < low:
        raise ValueError("고점은 저점보다 낮을 수 없습니다.")

    span = high - low
    range_position = 100.0 if span == 0 else (sell - low) / span * 100
    out = {
        "sell_price": round(sell, 2),
        "window_high": round(high, 2),
        "window_low": round(low, 2),
        "high_miss_pct": round((high - sell) / high * 100, 2),
        "low_lift_pct": round((sell - low) / low * 100, 2),
        "range_position_pct": round(max(0.0, min(100.0, range_position)), 2),
    }
    if entry_price:
        entry = float(entry_price)
        if entry > 0:
            gross_return = (sell - entry) / entry * 100
            out["gross_return_pct"] = round(gross_return, 2)
            out["return_pct"] = round(
                estimated_domestic_net_return_pct(
                    gross_return,
                    market_tag=market_tag,
                    trade_date=trade_date,
                ),
                2,
            )
    return out


def review_sell_execution(
    execution: dict,
    morning_window: dict,
    *,
    entry_price: float | None = None,
) -> dict:
    row = normalize_execution(execution)
    if row["side"] != "SELL":
        raise ValueError("매도 체결만 매도 품질 복기 대상입니다.")
    quality = calculate_sell_quality(
        sell_price=row["price"],
        window_high=morning_window.get("high") or morning_window.get("window_high"),
        window_low=morning_window.get("low") or morning_window.get("window_low"),
        entry_price=entry_price,
        market_tag=morning_window.get("market_tag") or "[KRX]",
        trade_date=row.get("trade_date"),
    )
    discipline = review_trade_discipline(
        row,
        {
            **quality,
            "entry_price": entry_price,
            "day_change_pct": morning_window.get("day_change_pct"),
            "upper_wick_pct": morning_window.get("upper_wick_pct"),
        },
    )
    return {
        **row,
        **quality,
        "discipline_review": discipline,
        "discipline_summary": discipline.get("summary", ""),
        "followed_plan": discipline.get("followed_plan"),
    }


def build_sell_quality_report(reviews: list[dict]) -> str:
    if not reviews:
        return "📭 09~10시 매도 품질 복기 대상이 없습니다."

    avg_high_miss = sum(float(r.get("high_miss_pct", 0)) for r in reviews) / len(reviews)
    avg_range_pos = sum(float(r.get("range_position_pct", 0)) for r in reviews) / len(reviews)
    lines = [
        "🧾 <b>[09~10시 매도 품질 복기]</b>",
        f"- 대상: {len(reviews)}건",
        f"- 평균 고점 이탈: {avg_high_miss:.2f}%",
        f"- 평균 구간 위치: {avg_range_pos:.1f}/100",
        "",
    ]
    for r in reviews[:20]:
        name = r.get("stock_name") or r.get("stock_code")
        lines.append(
            f"- {name}: 매도 {float(r['sell_price']):,.0f}원 | "
            f"고점 이탈 {float(r['high_miss_pct']):+.2f}% | "
            f"저점 대비 {float(r['low_lift_pct']):+.2f}% | "
            f"위치 {float(r['range_position_pct']):.0f}/100"
        )
        if r.get("discipline_summary"):
            lines.append(f"  한 줄 판단: {r.get('discipline_summary')}")
    return "\n".join(lines)
