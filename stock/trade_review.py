from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Float, Integer, Text, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from stock.data import _norm_stk_cd
from stock.sori_discipline import review_trade_discipline

logger = logging.getLogger("sori.stock.trade_review")

Base = declarative_base()


def _get_engine():
    db_path = Path(__file__).parent.parent / "data" / "trade_review.db"
    db_path.parent.mkdir(exist_ok=True)
    return create_engine(f"sqlite:///{db_path}")


SessionLocal = sessionmaker(bind=_get_engine())


class TradeExecution(Base):
    """실제 체결 기록 저장용. 자동 주문 실행이 아니라 복기/피드백 입력값이다."""

    __tablename__ = "trade_executions"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True)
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


def _ensure_tables() -> None:
    Base.metadata.create_all(_get_engine())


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
        "raw_json": json.dumps(payload, ensure_ascii=False, default=str),
    }


def record_execution(payload: dict) -> int:
    """실제 체결 기록 1건을 저장하고 row id를 반환한다."""
    _ensure_tables()
    row = normalize_execution(payload)
    session = SessionLocal()
    try:
        rec = TradeExecution(
            **row,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
        session.add(rec)
        session.commit()
        return int(rec.id)
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def calculate_sell_quality(
    *,
    sell_price: float,
    window_high: float,
    window_low: float,
    entry_price: float | None = None,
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
            out["return_pct"] = round((sell - entry) / entry * 100, 2)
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
