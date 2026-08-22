# stock/backtest.py
# 백테스트 + 학습 — T+1 검증 + AI 학습 보고서
#
# 핵심: "내가 보기에 수익 날 것 같다"는 개발자의 감일 뿐.
# 추천 기록을 쌓고, 다음날 실제 결과를 자동 기록해서 전략을 객관적으로 검증.
# 검증 결과를 AI가 분석해서 학습 보고서를 남기고, 다음 추천에 반영.
#
# 사용 흐름:
#   1. 오후 3시 추천 시 → record_recommendation() 호출 (스크리너 컨텍스트 전체 저장)
#   2. 다음날 16:00 → evaluate_yesterday() → generate_learning_report()
#   3. 학습 보고서 → learning_reports 테이블에 누적
#   4. 다음날 15:00 추천 시 → get_recent_learnings() → AI 프롬프트에 주입

import json
import logging
import html
import os
import re
from datetime import datetime, date, timedelta, timezone

import pytz
from sqlalchemy import Column, Integer, Text, Float, and_, or_, text, func
from sqlalchemy.orm import sessionmaker

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base
from pathlib import Path

from stock.data import _norm_stk_cd
from utils.market_calendar import is_market_day

Base = declarative_base()


def _get_engine():
    """backtest 전용 SQLite 엔진"""
    db_path = Path(__file__).parent.parent / "data" / "backtest.db"
    db_path.parent.mkdir(exist_ok=True)
    return create_engine(f"sqlite:///{db_path}")

logger = logging.getLogger("sori.stock.backtest")

_KST = pytz.timezone("Asia/Seoul")
_DAILY_RECOMM_PATH = Path(__file__).parent.parent / "data" / "daily_recommendations.json"
_FILTER_AUDIT_PATH = Path(__file__).parent.parent / "data" / "filter_audit.json"
_DOMESTIC_SELL_TAX_2026_EFFECTIVE_DATE = date(2025, 12, 29)

SessionLocal = sessionmaker(bind=_get_engine())


def _html(value) -> str:
    """Telegram HTML parse failures 방지용 동적 텍스트 escape."""
    return html.escape(str(value or ""), quote=False)


def _optional_float(value):
    """원본 지표가 없을 때 0으로 둔갑하지 않도록 None으로 보존한다."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _kst_today() -> date:
    """스케줄·장 운영일 기준 캘린더(한국). date.today()와 혼용 시 전날/당일 꼬임 방지."""
    return datetime.now(tz=_KST).date()


def _next_weekday(d: date) -> date:
    """호환용 이름. 실제 다음 거래일(주말+공휴일 제외)을 반환한다."""
    return next_market_day(d)


def _market_day_dt(d: date) -> datetime:
    return _KST.localize(datetime.combine(d, datetime.min.time()).replace(hour=12))


def next_market_day(d: date) -> date:
    """다음 실제 거래일을 반환한다."""
    cur = d + timedelta(days=1)
    for _ in range(20):
        if is_market_day(_market_day_dt(cur)):
            return cur
        cur += timedelta(days=1)
    raise RuntimeError(f"next market day not found after {d.isoformat()}")


def previous_market_day(d: date) -> date:
    """직전 실제 거래일을 반환한다."""
    cur = d - timedelta(days=1)
    for _ in range(20):
        if is_market_day(_market_day_dt(cur)):
            return cur
        cur -= timedelta(days=1)
    raise RuntimeError(f"previous market day not found before {d.isoformat()}")


def previous_recommendation_market_day(base_date: date | None = None) -> date:
    """정오 피드백에서 평가할 직전 추천 거래일."""
    return previous_market_day(base_date or _kst_today())


def _is_held_candidate_row(rec: "Recommendation") -> bool:
    return str(getattr(rec, "ai_verdict", "") or "").strip().lower() == "held"


def _is_approved_row(rec: "Recommendation") -> bool:
    return not _is_held_candidate_row(rec)


def _approved_sql_filter():
    return or_(Recommendation.ai_verdict.is_(None), Recommendation.ai_verdict != "held")


def _ensure_tables():
    """SQLAlchemy 메타데이터로 테이블을 생성/동기화한다."""
    engine = _get_engine()
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        cols = conn.execute(text("PRAGMA table_info(recommendations)")).fetchall()
        col_names = {str(c[1]) for c in cols}
        if "evaluated_at" not in col_names:
            conn.execute(text("ALTER TABLE recommendations ADD COLUMN evaluated_at TEXT"))
        for _col, _ddl in (
            ("trading_hours_json", "TEXT"),
            ("discipline_json", "TEXT"),
            ("discipline_summary", "TEXT"),
            ("t1_marks_price", "REAL"),
            ("t1_marks_hhmm", "TEXT"),
            ("t1_marks_method", "TEXT"),
            ("t1_eval_window", "TEXT"),
            ("t1_window_volume", "REAL"),
            ("t1_sell_window_volume", "REAL"),
            ("t1_low_hhmm", "TEXT"),
            ("ai_verdict", "TEXT"),
            ("ai_hold_reason", "TEXT"),
        ):
            if _col not in col_names:
                conn.execute(text(f"ALTER TABLE recommendations ADD COLUMN {_col} {_ddl}"))


# ─────────────────────────────────────────
# 모델
# ─────────────────────────────────────────

class Recommendation(Base):
    __tablename__ = "recommendations"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True)
    rec_date = Column(Text, nullable=False)
    stock_code = Column(Text, nullable=False)
    stock_name = Column(Text, nullable=False)
    theme = Column(Text)
    bucket = Column(Text)
    entry_price = Column(Float, nullable=False)
    target_pct_1 = Column(Float, default=3.0)
    target_pct_2 = Column(Float, default=5.0)
    stop_loss_pct = Column(Float, default=-5.0)
    screen_score = Column(Float)
    catchup_gap = Column(Float)
    trading_value = Column(Integer)
    rsi = Column(Float)
    volume_ratio = Column(Float)
    inv_foreign = Column(Integer)
    inv_inst = Column(Integer)
    inv_indiv = Column(Integer)
    news_issues = Column(Text, default="[]")
    risk_warnings = Column(Text, default="[]")
    stock_diff = Column(Float)
    trading_hours_json = Column(Text)
    discipline_json = Column(Text)
    discipline_summary = Column(Text)
    t1_open = Column(Float)
    t1_high = Column(Float)
    t1_low = Column(Float)
    t1_close = Column(Float)
    t1_marks_price = Column(Float)
    t1_marks_hhmm = Column(Text)
    t1_marks_method = Column(Text)
    t1_eval_window = Column(Text)
    t1_window_volume = Column(Float)
    t1_sell_window_volume = Column(Float)
    t1_low_hhmm = Column(Text)
    t1_return_pct = Column(Float)
    t1_max_pct = Column(Float)
    t1_hit_target1 = Column(Integer)
    t1_hit_target2 = Column(Integer)
    t1_hit_stop = Column(Integer)
    evaluated = Column(Integer, default=0)
    evaluated_at = Column(Text)
    ai_verdict = Column(Text)
    ai_hold_reason = Column(Text)
    created_at = Column(Text)


class LearningReport(Base):
    __tablename__ = "learning_reports"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True)
    report_date = Column(Text, nullable=False, unique=True)
    total = Column(Integer)
    wins = Column(Integer)
    losses = Column(Integer)
    avg_return = Column(Float)
    win_rate = Column(Float)
    report_text = Column(Text, nullable=False)
    key_lessons = Column(Text)
    created_at = Column(Text)


# ─────────────────────────────────────────
# 공개 함수
# ─────────────────────────────────────────

def _market_tag_from_trading_hours_json(trading_hours_json: str | None, code: str = "") -> str:
    """추천 시점 trading_hours 기반 시장 태그 반환 (없으면 코드 기준 보정)."""
    try:
        payload = json.loads(trading_hours_json) if trading_hours_json else {}
    except Exception:
        payload = {}
    if "nxt" in payload:
        if bool(payload.get("nxt")):
            return "[NXT]"
        if code:
            try:
                from stock.data import is_nxt_eligible
                if is_nxt_eligible(code):
                    return "[NXT]"
            except Exception:
                pass
        return "[KRX]"
    if code:
        try:
            from stock.data import is_nxt_eligible
            return "[NXT]" if is_nxt_eligible(code) else "[KRX]"
        except Exception:
            pass
    return "[KRX]"


def record_recommendation(stock: dict, rec_date: str = None) -> bool:
    """
    추천 종목 기록. scheduler.py에서 추천 시 호출.
    stock: screener enriched dict — 15:00 경로는 전송 직전 실시간으로 갱신된 current_price 사용.
    종목코드는 항상 KRX 6자리로 저장(키움 _AL 접미사 제거).
    성공 시 True. 진입가 없음/DB 오류 시 False (호출측에서 승인·JSON 저장과 일치시킬 것).
    """
    _ensure_tables()
    session = SessionLocal()
    try:
        if not rec_date:
            rec_date = _kst_today().isoformat()
        code = _norm_stk_cd(str(stock.get("stock_code", "") or ""))
        if not code:
            logger.warning("추천 기록 스킵 (코드 없음): %s", stock.get("stock_code"))
            return False

        existing_rows = (
            session.query(Recommendation)
            .filter(Recommendation.rec_date == rec_date)
            .all()
        )
        existing = next((r for r in existing_rows if _norm_stk_cd(r.stock_code) == code), None)
        if existing is not None:
            if _is_held_candidate_row(existing):
                existing.ai_verdict = "approved"
                existing.ai_hold_reason = ""
                existing.bucket = stock.get("bucket", existing.bucket or "main")
                session.commit()
            return True

        entry_price = (
            stock.get("entry_price_locked")
            or stock.get("current_price")
            or stock.get("close_price", 0)
        )
        if not entry_price or float(entry_price) <= 0:
            logger.warning("추천 기록 스킵 (진입가 없음): %s", code)
            return False

        discipline_payload = stock.get("discipline_json") or {
            "summary": stock.get("entry_guidance", ""),
            "notes": stock.get("discipline_notes", []),
        }
        discipline_summary = (
            stock.get("entry_guidance")
            or (discipline_payload.get("summary", "") if isinstance(discipline_payload, dict) else "")
        )

        rec = Recommendation(
            rec_date=rec_date,
            stock_code=code,
            stock_name=stock.get("name", ""),
            theme=stock.get("theme", ""),
            bucket=stock.get("bucket", "main"),
            entry_price=float(entry_price),
            screen_score=_optional_float(stock.get("screen_score")),
            catchup_gap=_optional_float(stock.get("catchup_gap")),
            trading_value=stock.get("trading_value", 0),
            rsi=_optional_float(stock.get("rsi")),
            volume_ratio=_optional_float(stock.get("volume_ratio20")),
            inv_foreign=stock.get("inv_foreign", 0),
            inv_inst=stock.get("inv_inst", 0),
            inv_indiv=stock.get("inv_indiv", 0),
            news_issues=json.dumps(stock.get("news_issues", []), ensure_ascii=False),
            risk_warnings=json.dumps(stock.get("risk_warnings", []), ensure_ascii=False),
            stock_diff=stock.get("stock_diff", 0),
            trading_hours_json=json.dumps(
                stock.get("trading_hours") or {}, ensure_ascii=False
            ),
            discipline_json=json.dumps(discipline_payload or {}, ensure_ascii=False, default=str),
            discipline_summary=str(discipline_summary or ""),
            ai_verdict="approved",
            ai_hold_reason="",
            created_at=datetime.now().isoformat(),
        )
        session.add(rec)
        session.commit()
        return True
    except Exception as e:
        logger.error("추천 기록 실패 (%s): %s", code, e)
        session.rollback()
        return False
    finally:
        session.close()


def record_held_candidate(stock: dict, reason: str = "", rec_date: str = None) -> bool:
    """AI 보류로 전송된 후보도 실제 매매 복기용 watchlist에 남긴다."""
    _ensure_tables()
    session = SessionLocal()
    try:
        if not rec_date:
            rec_date = _kst_today().isoformat()
        code = _norm_stk_cd(str(stock.get("stock_code", "") or ""))
        if not code:
            logger.warning("AI 보류 후보 기록 스킵 (코드 없음): %s", stock.get("stock_code"))
            return False

        rows = (
            session.query(Recommendation)
            .filter(Recommendation.rec_date == rec_date)
            .all()
        )
        existing = next((r for r in rows if _norm_stk_cd(r.stock_code) == code), None)
        if existing:
            if not _is_held_candidate_row(existing):
                return True
            existing.ai_hold_reason = str(reason or existing.ai_hold_reason or "")[:1000]
            if stock.get("name"):
                existing.stock_name = str(stock.get("name", ""))[:200]
            session.commit()
            return True

        entry_price = (
            stock.get("entry_price_locked")
            or stock.get("current_price")
            or stock.get("close_price", 0)
        )
        if not entry_price or float(entry_price) <= 0:
            logger.warning("AI 보류 후보 기록 스킵 (진입가 없음): %s", code)
            return False

        discipline_payload = stock.get("discipline_json") or {
            "summary": stock.get("entry_guidance", ""),
            "notes": stock.get("discipline_notes", []),
        }
        discipline_summary = (
            stock.get("entry_guidance")
            or (discipline_payload.get("summary", "") if isinstance(discipline_payload, dict) else "")
        )
        rec = Recommendation(
            rec_date=rec_date,
            stock_code=code,
            stock_name=stock.get("name", ""),
            theme=stock.get("theme", ""),
            bucket=stock.get("bucket", "main"),
            entry_price=float(entry_price),
            screen_score=_optional_float(stock.get("screen_score")),
            catchup_gap=_optional_float(stock.get("catchup_gap")),
            trading_value=stock.get("trading_value", 0),
            rsi=_optional_float(stock.get("rsi")),
            volume_ratio=_optional_float(stock.get("volume_ratio20")),
            inv_foreign=stock.get("inv_foreign", 0),
            inv_inst=stock.get("inv_inst", 0),
            inv_indiv=stock.get("inv_indiv", 0),
            news_issues=json.dumps(stock.get("news_issues", []), ensure_ascii=False),
            risk_warnings=json.dumps(stock.get("risk_warnings", []), ensure_ascii=False),
            stock_diff=stock.get("stock_diff", 0),
            trading_hours_json=json.dumps(stock.get("trading_hours") or {}, ensure_ascii=False),
            discipline_json=json.dumps(discipline_payload or {}, ensure_ascii=False, default=str),
            discipline_summary=str(discipline_summary or ""),
            ai_verdict="held",
            ai_hold_reason=str(reason or "")[:1000],
            evaluated=0,
            created_at=datetime.now().isoformat(),
        )
        session.add(rec)
        session.commit()
        return True
    except Exception as e:
        logger.error("AI 보류 후보 기록 실패 (%s): %s", stock.get("stock_code"), e)
        session.rollback()
        return False
    finally:
        session.close()


def sync_recommendations_from_json_for_date(iso: str) -> int:
    """
    data/daily_recommendations.json 에만 있고 DB에 없는 해당일 승인 추천을 백필.
    12:00 피드백은 DB 기준이라, 15:00에 JSON만 쌓이고 DB가 비면 빈 기록으로 나오던 문제를 막는다.
    """
    n = 0
    if not _DAILY_RECOMM_PATH.exists():
        return 0
    try:
        store = json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("daily_recommendations.json 읽기 실패: %s", e)
        return 0
    block = store.get(iso) or {}
    for stock in block.get("items") or []:
        if not isinstance(stock, dict):
            continue
        if record_recommendation(stock, rec_date=iso):
            n += 1
    if n:
        logger.info("daily_recommendations.json → DB 백필: %s %d건", iso, n)
    return n


def _json_code_set_for_rec_date(iso: str) -> set[str]:
    """daily_recommendations.json 해당일의 종목코드(6자리) 집합."""
    if not _DAILY_RECOMM_PATH.exists():
        return set()
    try:
        store = json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
    except Exception:
        return set()
    out: set[str] = set()
    for stock in (store.get(iso) or {}).get("items") or []:
        if not isinstance(stock, dict):
            continue
        code6 = _norm_stk_cd(str(stock.get("stock_code") or ""))
        if code6:
            out.add(code6)
    return out


def merge_json_into_db_recommendations(iso: str) -> dict:
    """
    daily_recommendations.json 해당일의 current_price·종목명 등을 DB에 맞춘다.
    기존 행의 stock_code 를 6자리로 통일하고, JSON 진입가로 entry_price 를 갱신한다.
    JSON에만 있는 종목은 record_recommendation 으로 삽입한다.
    """
    n_ins = n_upd = n_code = 0
    out: dict = {"rec_date": iso, "inserted": 0, "updated": 0, "code_normalized": 0}
    if not _DAILY_RECOMM_PATH.exists():
        return out
    try:
        store = json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("daily_recommendations.json 읽기 실패: %s", e)
        out["error"] = str(e)
        return out

    items = [x for x in (store.get(iso) or {}).get("items") or [] if isinstance(x, dict)]
    if not items:
        return out

    _ensure_tables()
    session = SessionLocal()
    try:
        rows = list(
            session.query(Recommendation)
            .filter(Recommendation.rec_date == iso)
            .all()
        )
        by_n: dict[str, Recommendation] = {}
        for r in rows:
            k = _norm_stk_cd(r.stock_code)
            if k and k not in by_n:
                by_n[k] = r

        for stock in items:
            code6 = _norm_stk_cd(str(stock.get("stock_code") or ""))
            if not code6:
                continue
            try:
                ep = float(stock.get("current_price") or stock.get("close_price") or 0)
            except (TypeError, ValueError):
                continue
            if ep <= 0:
                continue
            rec = by_n.get(code6)
            if rec is None:
                continue
            if (rec.stock_code or "") != code6:
                rec.stock_code = code6
                n_code += 1
            if abs((rec.entry_price or 0) - ep) > 0.01:
                rec.entry_price = ep
                n_upd += 1
            if stock.get("name"):
                rec.stock_name = str(stock.get("name", ""))[:200]
            if stock.get("stock_diff") is not None:
                try:
                    rec.stock_diff = float(stock.get("stock_diff") or 0)
                except (TypeError, ValueError):
                    pass
            optional_metrics = (
                ("screen_score", "screen_score"),
                ("catchup_gap", "catchup_gap"),
                ("rsi", "rsi"),
                ("volume_ratio", "volume_ratio20"),
            )
            for rec_attr, stock_key in optional_metrics:
                val = _optional_float(stock.get(stock_key))
                if val is None:
                    continue
                old = getattr(rec, rec_attr, None)
                if old is None or abs(float(old) - val) > 0.0001:
                    setattr(rec, rec_attr, val)
                    n_upd += 1
            discipline_payload = stock.get("discipline_json") or {
                "summary": stock.get("entry_guidance", ""),
                "notes": stock.get("discipline_notes", []),
            }
            if discipline_payload:
                rec.discipline_json = json.dumps(discipline_payload, ensure_ascii=False, default=str)
                if isinstance(discipline_payload, dict):
                    rec.discipline_summary = str(
                        stock.get("entry_guidance") or discipline_payload.get("summary", "") or ""
                    )

        session.commit()
    except Exception as e:
        logger.error("merge_json_into_db_recommendations 실패: %s", e)
        session.rollback()
        out["error"] = str(e)
        return out
    finally:
        session.close()

    for stock in items:
        code6 = _norm_stk_cd(str(stock.get("stock_code") or ""))
        if not code6:
            continue
        try:
            ep = float(stock.get("current_price") or stock.get("close_price") or 0)
        except (TypeError, ValueError):
            continue
        if ep <= 0:
            continue
        s2 = SessionLocal()
        try:
            exists = any(
                _norm_stk_cd(r.stock_code) == code6
                for r in s2.query(Recommendation)
                .filter(Recommendation.rec_date == iso)
                .all()
            )
        finally:
            s2.close()
        if exists:
            continue
        st2 = {**stock, "stock_code": code6}
        if record_recommendation(st2, rec_date=iso):
            n_ins += 1

    out["inserted"] = n_ins
    out["updated"] = n_upd
    out["code_normalized"] = n_code
    if n_ins or n_upd or n_code:
        logger.info(
            "merge_json_into_db: %s inserted=%d updated=%d code_norm=%d",
            iso,
            n_ins,
            n_upd,
            n_code,
        )
    return out


def _recommendation_to_feedback_result_dict(rec: Recommendation) -> dict:
    """evaluate_yesterday() 결과 list[dict] 와 동일 키 — DB에 저장된 T+1 값 사용."""
    e = float(rec.entry_price or 0)
    min_pct = (
        round((float(rec.t1_low) - e) / e * 100, 2)
        if e > 0 and rec.t1_low is not None
        else None
    )
    t1m = f"참고: {rec.t1_marks_method}" if rec.t1_marks_method else "T+1 (DB)"
    code_disp = _norm_stk_cd(str(rec.stock_code or "")) or str(rec.stock_code or "")
    eval_date_s = ""
    try:
        eval_date_s = _next_weekday(date.fromisoformat(str(rec.rec_date)[:10])).isoformat()
    except Exception:
        eval_date_s = ""
    result = {
        "code": code_disp,
        "name": rec.stock_name,
        "bucket": rec.bucket,
        "theme": rec.theme,
        "entry": e,
        "t1_open": rec.t1_open,
        "t1_marks": rec.t1_marks_price,
        "t1_marks_hhmm": (rec.t1_marks_hhmm or "").strip(),
        "t1_marks_note": t1m,
        "outcome": _result_outcome(rec.t1_return_pct, rec.t1_hit_stop),
        "t1_high": rec.t1_high,
        "t1_low": rec.t1_low,
        "t1_close": rec.t1_close,
        "return_pct": rec.t1_return_pct,
        "max_pct": rec.t1_max_pct,
        "min_pct": min_pct,
        "hit_target1": rec.t1_hit_target1,
        "hit_target2": rec.t1_hit_target2,
        "hit_stop": rec.t1_hit_stop,
        "screen_score": rec.screen_score,
        "catchup_gap": rec.catchup_gap,
        "rsi": rec.rsi,
        "volume_ratio": rec.volume_ratio,
        "inv_foreign": rec.inv_foreign,
        "inv_inst": rec.inv_inst,
        "inv_indiv": rec.inv_indiv,
        "news_issues": json.loads(rec.news_issues) if rec.news_issues else [],
        "risk_warnings": json.loads(rec.risk_warnings) if rec.risk_warnings else [],
        "discipline_summary": rec.discipline_summary or "",
        "discipline_json": json.loads(rec.discipline_json) if rec.discipline_json else {},
        "stock_diff": rec.stock_diff,
        "rec_date": rec.rec_date,
        "eval_date": eval_date_s,
        "market_tag": _market_tag_from_trading_hours_json(
            rec.trading_hours_json, rec.stock_code
        ),
        "eval_window": rec.t1_eval_window,
        "window_volume": rec.t1_window_volume,
        "sell_window_volume": rec.t1_sell_window_volume,
        "t1_low_hhmm": (rec.t1_low_hhmm or "").strip(),
        "ai_verdict": rec.ai_verdict or "approved",
        "ai_hold_reason": rec.ai_hold_reason or "",
    }
    return _attach_sell_execution_to_feedback(result)


def _parse_kst_datetime(value: object) -> datetime | None:
    text_value = str(value or "").strip()
    if not text_value:
        return None
    try:
        dt = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        try:
            return _KST.localize(dt)
        except Exception:
            return dt.replace(tzinfo=_KST)
    return dt.astimezone(_KST)


def _eval_hhmm_to_kst(eval_date_value: object, hhmm_value: object) -> datetime | None:
    eval_date_s = str(eval_date_value or "").strip()[:10]
    hhmm_s = str(hhmm_value or "").strip()
    if not eval_date_s or not hhmm_s:
        return None
    m = re.match(r"^(\d{1,2}):?(\d{2})$", hhmm_s)
    if not m:
        return None
    try:
        d = date.fromisoformat(eval_date_s)
        hh = int(m.group(1))
        mm = int(m.group(2))
        return _KST.localize(datetime.combine(d, datetime.min.time()).replace(hour=hh, minute=mm))
    except Exception:
        return None


def _stop_touch_hhmm(result: dict) -> str:
    low_hhmm = str(result.get("t1_low_hhmm") or "").strip()
    if low_hhmm:
        return low_hhmm
    low_hh = result.get("low_hh")
    low_mm = result.get("low_mm")
    if low_hh is not None and low_mm is not None:
        try:
            return f"{int(low_hh):02d}:{int(low_mm):02d}"
        except Exception:
            return ""
    return ""


def _stop_touched_before_actual_sell(result: dict, sell_execution: dict | None) -> bool:
    if not result.get("hit_stop"):
        return False
    low_hhmm = _stop_touch_hhmm(result)
    stop_dt = _eval_hhmm_to_kst(result.get("eval_date"), low_hhmm)
    if not stop_dt:
        return False
    if not sell_execution:
        return True
    sell_dt = _parse_kst_datetime(sell_execution.get("executed_at"))
    if not sell_dt:
        return False
    # With minute candles, a same-minute stop touch is treated as before/same as the sell.
    return stop_dt <= sell_dt


def _set_stop_before_sell_loss(out: dict, sell_seen: bool) -> None:
    low_hhmm = _stop_touch_hhmm(out)
    out["stop_touched_before_sell"] = True
    out["outcome"] = "패"
    if sell_seen:
        out["stop_touch_vs_sell_note"] = f"-5% 터치 {low_hhmm or '시각 미상'}가 실제 매도보다 먼저 발생"
    else:
        out["stop_touch_vs_sell_note"] = f"-5% 터치 {low_hhmm or '시각 미상'} 전 실제 매도 기록 없음"


def _execution_qty(execution: dict | None) -> int:
    try:
        return int((execution or {}).get("qty") or 0)
    except (TypeError, ValueError):
        return 0


def _execution_cost_piece(execution: dict | None, key: str, qty: int, matched_qty: int) -> float:
    value = _optional_float((execution or {}).get(key)) or 0.0
    if value <= 0 or qty <= 0 or matched_qty <= 0 or matched_qty >= qty:
        return value
    return value * (matched_qty / qty)


def _execution_part(execution: dict, qty: int) -> dict:
    total_qty = _execution_qty(execution)
    ratio = (qty / total_qty) if total_qty > 0 and qty < total_qty else 1.0
    price = _optional_float(execution.get("price")) or 0.0
    return {
        **execution,
        "qty": qty,
        "price": price,
        "fee": round((_optional_float(execution.get("fee")) or 0.0) * ratio, 2),
        "tax": round((_optional_float(execution.get("tax")) or 0.0) * ratio, 2),
    }


def _aggregate_execution_parts(parts: list[dict], side: str) -> dict | None:
    clean = [p for p in parts if _execution_qty(p) > 0 and (_optional_float(p.get("price")) or 0) > 0]
    if not clean:
        return None
    total_qty = sum(_execution_qty(p) for p in clean)
    total_amount = sum((_optional_float(p.get("price")) or 0.0) * _execution_qty(p) for p in clean)
    avg_price = total_amount / total_qty if total_qty > 0 else 0.0
    latest = max(clean, key=lambda p: str(p.get("executed_at") or ""))
    return {
        "id": latest.get("id"),
        "rec_date": latest.get("rec_date") or "",
        "order_id": ",".join(str(p.get("order_id") or "") for p in clean if p.get("order_id")),
        "trace_status": "MATCHED_OVERNIGHT" if len(clean) == 1 else "MATCHED_OVERNIGHT_AGGREGATED",
        "source": latest.get("source") or "",
        "account": latest.get("account") or "",
        "trade_date": latest.get("trade_date"),
        "executed_at": latest.get("executed_at") or "",
        "stock_code": latest.get("stock_code") or "",
        "stock_name": latest.get("stock_name") or "",
        "side": side,
        "qty": total_qty,
        "price": float(avg_price or 0),
        "fee": sum(_optional_float(p.get("fee")) or 0.0 for p in clean),
        "tax": sum(_optional_float(p.get("tax")) or 0.0 for p in clean),
        "memo": "Matched overnight execution",
        "raw_json": "{}",
        "fills": clean,
        "price_is_average": len({(_optional_float(p.get("price")) or 0.0) for p in clean}) > 1,
    }


def _rec_entry_cutoff(rec_date_value: object) -> datetime | None:
    try:
        d = date.fromisoformat(str(rec_date_value or "")[:10])
        return _KST.localize(datetime.combine(d, datetime.min.time()).replace(hour=15))
    except Exception:
        return None


def _eval_day_start(eval_date_value: object) -> datetime | None:
    try:
        d = date.fromisoformat(str(eval_date_value or "")[:10])
        return _KST.localize(datetime.combine(d, datetime.min.time()))
    except Exception:
        return None


def _match_overnight_execution_pair(rows: list[dict], rec_date_value: object, eval_date_value: object) -> tuple[dict | None, dict | None]:
    cutoff = _rec_entry_cutoff(rec_date_value)
    eval_start = _eval_day_start(eval_date_value)
    if not cutoff or not eval_start:
        return None, None

    lots: list[dict] = []
    buy_parts: list[dict] = []
    sell_parts: list[dict] = []
    for row in sorted(rows, key=lambda x: (str(x.get("executed_at") or ""), int(x.get("id") or 0))):
        dt = _parse_kst_datetime(row.get("executed_at"))
        if not dt or dt < cutoff:
            continue
        side = str(row.get("side") or "").upper()
        qty = _execution_qty(row)
        if qty <= 0:
            continue
        if side == "BUY":
            lots.append({"row": row, "remaining": qty, "buy_dt": dt})
            continue
        if side != "SELL":
            continue

        remaining_sell = qty
        while remaining_sell > 0 and lots:
            lot = lots[0]
            matched_qty = min(int(lot["remaining"]), remaining_sell)
            buy_dt = lot["buy_dt"]
            if dt >= eval_start and buy_dt < eval_start:
                buy_parts.append(_execution_part(lot["row"], matched_qty))
                sell_parts.append(_execution_part(row, matched_qty))
            lot["remaining"] = int(lot["remaining"]) - matched_qty
            remaining_sell -= matched_qty
            if int(lot["remaining"]) <= 0:
                lots.pop(0)
        if sell_parts:
            break

    return _aggregate_execution_parts(buy_parts, "BUY"), _aggregate_execution_parts(sell_parts, "SELL")


def _domestic_sell_tax_rate(executed_at: object) -> float:
    dt = _parse_kst_datetime(executed_at)
    sell_date = dt.date() if dt else _kst_today()
    if sell_date >= _DOMESTIC_SELL_TAX_2026_EFFECTIVE_DATE:
        return 0.002
    return 0.0015


def _estimated_missing_sell_tax(sell_execution: dict | None, sell_gross: float, current_tax: float) -> tuple[float, bool]:
    if current_tax > 0 or sell_gross <= 0:
        return current_tax, False
    execution = sell_execution or {}
    if str(execution.get("source") or "") != "toss_order_detail":
        return current_tax, False
    if str(execution.get("side") or "SELL").upper() != "SELL":
        return current_tax, False
    estimated = int(sell_gross * _domestic_sell_tax_rate(execution.get("executed_at")))
    return float(estimated), estimated > 0


def _actual_execution_net_result(buy_execution: dict | None, sell_execution: dict | None) -> dict:
    buy_price = _optional_float((buy_execution or {}).get("price")) or 0.0
    sell_price = _optional_float((sell_execution or {}).get("price")) or 0.0
    buy_qty = _execution_qty(buy_execution)
    sell_qty = _execution_qty(sell_execution)
    matched_qty = min(buy_qty, sell_qty) if buy_qty > 0 and sell_qty > 0 else 0

    empty = {
        "actual_matched_qty": matched_qty or None,
        "actual_gross_return_pct": None,
        "actual_net_return_pct": None,
        "actual_net_profit_amount": None,
        "actual_buy_gross_amount": None,
        "actual_buy_fee": None,
        "actual_buy_tax": None,
        "actual_buy_cost_amount": None,
        "actual_sell_gross_amount": None,
        "actual_sell_fee": None,
        "actual_sell_tax": None,
        "actual_sell_proceeds_amount": None,
        "actual_sell_tax_estimated": False,
        "actual_trade_cost_estimated": False,
    }
    if buy_price <= 0 or sell_price <= 0 or matched_qty <= 0:
        return empty

    gross_return = round((sell_price - buy_price) / buy_price * 100, 2)
    buy_gross = buy_price * matched_qty
    sell_gross = sell_price * matched_qty
    buy_fee = _execution_cost_piece(buy_execution, "fee", buy_qty, matched_qty)
    buy_tax = _execution_cost_piece(buy_execution, "tax", buy_qty, matched_qty)
    sell_fee = _execution_cost_piece(sell_execution, "fee", sell_qty, matched_qty)
    sell_tax = _execution_cost_piece(sell_execution, "tax", sell_qty, matched_qty)
    sell_tax, sell_tax_estimated = _estimated_missing_sell_tax(sell_execution, sell_gross, sell_tax)
    buy_cost = buy_gross + buy_fee + buy_tax
    sell_proceeds = sell_gross - sell_fee - sell_tax
    net_profit = sell_proceeds - buy_cost
    net_return = round(net_profit / buy_cost * 100, 2) if buy_cost > 0 else None

    return {
        "actual_matched_qty": matched_qty,
        "actual_gross_return_pct": gross_return,
        "actual_net_return_pct": net_return,
        "actual_net_profit_amount": round(net_profit, 2),
        "actual_buy_gross_amount": round(buy_gross, 2),
        "actual_buy_fee": round(buy_fee, 2),
        "actual_buy_tax": round(buy_tax, 2),
        "actual_buy_cost_amount": round(buy_cost, 2),
        "actual_sell_gross_amount": round(sell_gross, 2),
        "actual_sell_fee": round(sell_fee, 2),
        "actual_sell_tax": round(sell_tax, 2),
        "actual_sell_proceeds_amount": round(sell_proceeds, 2),
        "actual_sell_tax_estimated": sell_tax_estimated,
        "actual_trade_cost_estimated": sell_tax_estimated,
    }


def _attach_sell_execution_to_feedback(result: dict) -> dict:
    """공식/수동 매수·매도 체결을 피드백 결과에 붙인다."""
    out = dict(result)
    recommended_entry = _optional_float(out.get("entry")) or 0.0
    mark_price = _optional_float(out.get("t1_marks"))
    potential = _optional_float(out.get("return_pct"))
    out["potential_return_pct"] = potential
    out["buy_execution"] = None
    out["buy_source_label"] = ""
    out["actual_buy_price"] = None
    out["actual_buy_qty"] = None
    out["actual_buy_at"] = ""
    out["buy_vs_recommend_pct"] = None
    out["buy_vs_recommend_amount"] = None
    out["sell_execution"] = None
    out["sell_source_label"] = ""
    out["actual_sell_price"] = None
    out["actual_sell_qty"] = None
    out["actual_sell_at"] = ""
    out["actual_return_pct"] = None
    out["actual_gross_return_pct"] = None
    out["actual_net_return_pct"] = None
    out["actual_net_profit_amount"] = None
    out["actual_buy_gross_amount"] = None
    out["actual_buy_fee"] = None
    out["actual_buy_tax"] = None
    out["actual_buy_cost_amount"] = None
    out["actual_sell_gross_amount"] = None
    out["actual_sell_fee"] = None
    out["actual_sell_tax"] = None
    out["actual_sell_proceeds_amount"] = None
    out["actual_matched_qty"] = None
    out["actual_sell_tax_estimated"] = False
    out["actual_trade_cost_estimated"] = False
    out["actual_buy_fills"] = []
    out["actual_sell_fills"] = []
    out["actual_buy_price_is_average"] = False
    out["actual_sell_price_is_average"] = False
    out["high_miss_pct"] = None
    out["high_miss_amount"] = None
    out["stop_touched_before_sell"] = False
    out["stop_touch_vs_sell_note"] = ""

    try:
        from stock.trade_review import (
            get_execution_rows_for_recommendation,
            get_buy_execution_for_recommendation,
            get_sell_execution_for_recommendation,
        )

        rec_date_s = str(out.get("rec_date") or "")[:10]
        code_s = str(out.get("code") or "")
        matched_buy, matched_sell = _match_overnight_execution_pair(
            get_execution_rows_for_recommendation(rec_date_s, code_s),
            rec_date_s,
            out.get("eval_date"),
        )
        buy_execution = matched_buy or get_buy_execution_for_recommendation(rec_date_s, code_s)
        execution = matched_sell or get_sell_execution_for_recommendation(rec_date_s, code_s)
    except Exception as e:
        logger.warning("매수/매도 체결 연결 실패 (%s): %s", out.get("code"), e)
        buy_execution = None
        execution = None

    if buy_execution and execution:
        buy_dt = _parse_kst_datetime(buy_execution.get("executed_at"))
        sell_dt = _parse_kst_datetime(execution.get("executed_at"))
        if buy_dt and sell_dt and sell_dt < buy_dt:
            execution = None

    if buy_execution:
        buy_price = _optional_float(buy_execution.get("price")) or 0.0
        buy_source = str(buy_execution.get("source") or "")
        out["buy_execution"] = buy_execution
        out["buy_source_label"] = "토스 공식 체결" if buy_source == "toss_order_detail" else "사용자 직접 입력"
        out["actual_buy_price"] = buy_price
        out["actual_buy_qty"] = int(buy_execution.get("qty") or 0)
        out["actual_buy_at"] = str(buy_execution.get("executed_at") or "")
        out["actual_buy_fills"] = list(buy_execution.get("fills") or [])
        out["actual_buy_price_is_average"] = bool(buy_execution.get("price_is_average"))
        if recommended_entry > 0 and buy_price > 0:
            out["buy_vs_recommend_amount"] = round(buy_price - recommended_entry, 2)
            out["buy_vs_recommend_pct"] = round((buy_price - recommended_entry) / recommended_entry * 100, 2)

    if not execution:
        out["return_pct"] = None
        if buy_execution and _stop_touched_before_actual_sell(out, None):
            _set_stop_before_sell_loss(out, sell_seen=False)
            out["sell_status"] = "매도 전 -5% 터치 / 실제 매도 미확인"
        else:
            out["outcome"] = "보류"
            out["sell_status"] = "매도 미확인 / 채점 보류"
        return out

    sell_price = _optional_float(execution.get("price")) or 0.0
    net_result = _actual_execution_net_result(buy_execution, execution)
    actual_return = net_result.get("actual_gross_return_pct")
    if mark_price and sell_price > 0:
        out["high_miss_pct"] = round((float(mark_price) - sell_price) / float(mark_price) * 100, 2)
        out["high_miss_amount"] = round(float(mark_price) - sell_price, 2)

    source = str(execution.get("source") or "")
    source_label = "토스 공식 체결" if source == "toss_order_detail" else "사용자 직접 입력"
    out["sell_execution"] = execution
    out["sell_source_label"] = source_label
    out["actual_sell_price"] = sell_price
    out["actual_sell_qty"] = int(execution.get("qty") or 0)
    out["actual_sell_at"] = str(execution.get("executed_at") or "")
    out["actual_sell_fills"] = list(execution.get("fills") or [])
    out["actual_sell_price_is_average"] = bool(execution.get("price_is_average"))
    out.update(net_result)
    out["actual_return_pct"] = actual_return
    out["return_pct"] = actual_return
    stop_before_sell = _stop_touched_before_actual_sell(out, execution)
    if stop_before_sell:
        _set_stop_before_sell_loss(out, sell_seen=True)
    else:
        out["stop_touched_before_sell"] = False
        out["outcome"] = _result_outcome(actual_return, 0)
    out["sell_status"] = source_label
    if not buy_execution:
        out["return_pct"] = None
        out["outcome"] = "보류"
        out["sell_status"] = "매수 미확인 / 채점 보류"
    return out


def _row_has_sell_execution(rec: Recommendation) -> bool:
    try:
        from stock.trade_review import get_sell_execution_for_recommendation

        return bool(get_sell_execution_for_recommendation(rec.rec_date, rec.stock_code))
    except Exception:
        return False


def _feedback_row_allowed(rec: Recommendation, approved_json_codes: set[str]) -> bool:
    code = _norm_stk_cd(str(rec.stock_code or ""))
    if _is_held_candidate_row(rec):
        return _row_has_sell_execution(rec)
    if approved_json_codes:
        return code in approved_json_codes
    return True


def get_evaluated_feedback_results_for_rec_date(rec_date_iso: str) -> list[dict]:
    """12:00 정오와 동일한 dict 목록(이미 evaluate 된 행만)."""
    _ensure_tables()
    session = SessionLocal()
    try:
        rows = (
            session.query(Recommendation)
            .filter(
                Recommendation.rec_date == rec_date_iso,
                Recommendation.evaluated == 1,
            )
            .all()
        )
        json_codes = _json_code_set_for_rec_date(rec_date_iso)
        rows = [r for r in rows if _feedback_row_allowed(r, json_codes)]
        return [_recommendation_to_feedback_result_dict(r) for r in rows]
    except Exception as e:
        logger.error("get_evaluated_feedback_results_for_rec_date 실패: %s", e)
        return []
    finally:
        session.close()


def diagnose_noon_feedback_empty(days_back: int | None = 1, rec_date_iso: str | None = None) -> str:
    """
    evaluate_yesterday() 결과가 비었을 때 사용자용 안내 문구 (원인 구분).
    """
    if rec_date_iso:
        target = str(rec_date_iso)[:10]
    else:
        kst = _kst_today()
        if days_back is None:
            target = previous_recommendation_market_day(kst).isoformat()
        else:
            target_date = kst - timedelta(days=days_back)
            target = target_date.isoformat()
    sync_recommendations_from_json_for_date(target)
    _ensure_tables()
    session = SessionLocal()
    try:
        n_all = (
            session.query(Recommendation)
            .filter(Recommendation.rec_date == target, _approved_sql_filter())
            .count()
        )
        n_pending = (
            session.query(Recommendation)
            .filter(
                Recommendation.rec_date == target,
                Recommendation.evaluated == 0,
                _approved_sql_filter(),
            )
            .count()
        )
    finally:
        session.close()
    if n_all == 0:
        jline = ""
        explain_dates = ""
        audit_line = ""
        if _FILTER_AUDIT_PATH.exists():
            try:
                audit_store = json.loads(_FILTER_AUDIT_PATH.read_text(encoding="utf-8"))
                audit = ((audit_store.get(target) or {}).get("audit") or {})
                delivery = audit.get("delivery") or {}
                approved_total = int(delivery.get("approved_total") or 0)
                held_count = int(delivery.get("held_count") or 0)
                ai_count = int(delivery.get("ai_candidate_count") or 0)
                if ai_count and approved_total == 0 and held_count:
                    samples = audit.get("samples") or {}
                    names = (samples.get("selected_main") or []) + (samples.get("selected_risk") or [])
                    name_text = ", ".join(str(x) for x in names if str(x).strip())
                    audit_line = (
                        f"\n\n🧾 <b>필터 감사 확인</b>\n"
                        f"- 스크리너 후보: {ai_count}건"
                        f"{f' ({html.escape(name_text, quote=False)})' if name_text else ''}\n"
                        f"- AI 승인: {approved_total}건 / AI 보류: {held_count}건\n"
                        "- 즉, 후보는 있었지만 최종 승인 추천으로 저장되지 않아 12:00 복기 대상에서 빠졌습니다."
                    )
            except Exception:
                pass
        if _DAILY_RECOMM_PATH.exists():
            try:
                store = json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
                blk = store.get(target) or {}
                jc = len(blk.get("items") or [])
                if jc:
                    jline = (
                        f"\n※ daily_recommendations.json 의 <b>{target}</b> 키에 {jc}건이 있는데 "
                        "DB에 백필되지 못했습니다. sori.log 의 추천 기록 오류·디스크를 확인하세요."
                    )
                else:
                    # 다른 날짜 키만 있는 경우(테스트 시 새벽에 돌리면 '오늘' 날짜로만 쌓이는 식) 안내
                    rows = []
                    for k, v in (store or {}).items():
                        if not isinstance(v, dict):
                            continue
                        n = len(v.get("items") or [])
                        if n and isinstance(k, str) and len(k) == 10 and k[4] == "-":
                            rows.append((k, n))
                    rows.sort(reverse=True)
                    if rows:
                        parts = [f"• {d} — {c}건 (→ <b>다음날 12:00</b> 피드백)" for d, c in rows[:5]]
                        tail = f"\n(그 외 {len(rows) - 5}일)" if len(rows) > 5 else ""
                        explain_dates = (
                            f"\n\n💡 <b>날짜 의미</b> 정오 피드백의 «{target}»는 <b>그날 15:00</b>에 "
                            f"DB에 박힌 추천(추천일)입니다. 새벽 테스트 등으로 <b>다른 날짜 키</b>에만 쌓였다면 "
                            f"여기와 맞지 않습니다.\n\n"
                            f"📁 JSON에 지금 쌓인 날짜:\n" + "\n".join(parts) + tail
                        )
            except Exception:
                pass
        return (
            f"📋 <b>[피드백]</b> 직전 추천 거래일 <b>{target}</b> 추천 없음/DB 없음.\n"
            "그날에 AI 승인으로 추천이 나갔는지, DB 기록이 실패하지 않았는지 sori.log 를 봐 주세요."
            f"{audit_line}{jline}{explain_dates}"
        )
    if n_pending > 0:
        return (
            f"📋 <b>[피드백]</b> {target} 추천 {n_pending}건이 있으나 T+1 시세(OHLCV)를 가져오지 못해 평가를 건너뛰었습니다.\n"
            "장 개장 이후/키움·데이터 경로를 확인하세요."
        )
    return (
        f"📋 <b>[피드백]</b> {target} 추천은 이미 모두 평가된 상태입니다."
    )


def _eval_t1_prices_for_rec(
    rec: Recommendation,
    eval_date: date,
    target: str,
    *,
    ohlcv_as_of: date | None = None,
) -> dict | None:
    """
    T+1 장초반 구간 기준으로 수익·장중 max/min 계산.
    - NXT: 08:00~08:10 고가
    - KRX: 09:00~09:10 고가
    - 분봉이 없으면 일봉 fallback으로 점수를 만들지 않고 보류한다.
    - 시작가는 평가일 첫 분봉의 실제 시가를 저장한다.
    """
    entry = rec.entry_price
    if entry <= 0:
        return None

    market_tag = _market_tag_from_trading_hours_json(
        getattr(rec, "trading_hours_json", None),
        rec.stock_code,
    )
    intraday = _get_t1_intraday_window(rec.stock_code, eval_date, market_tag=market_tag)
    day_open = None

    if not intraday:
        start_s, end_s = ("08:00", "08:10") if market_tag == "[NXT]" else ("09:00", "09:10")
        if ohlcv_as_of is not None:
            try:
                from stock.data import get_ohlcv_as_of

                df = get_ohlcv_as_of(rec.stock_code, ohlcv_as_of, lookback=120)
                eval_row = None
                for idx, row in df.iterrows():
                    try:
                        row_date = idx.date()
                    except Exception:
                        continue
                    if row_date == eval_date:
                        eval_row = row
                        break
                if eval_row is not None:
                    day_open = float(eval_row["Open"])
                    t1_high = float(eval_row["High"])
                    t1_low = float(eval_row["Low"])
                    t1_close = float(eval_row["Close"])
                    t1_return = round((t1_high - entry) / entry * 100, 2)
                    t1_max = round((t1_high - entry) / entry * 100, 2)
                    t1_min = round((t1_low - entry) / entry * 100, 2)
                    hit_t1 = 1 if t1_max >= 3.0 else 0
                    hit_t2 = 1 if t1_max >= 5.0 else 0
                    hit_stop = 1 if t1_min <= -5.0 else 0
                    return {
                        "day_open": day_open,
                        "t1_open_return": round((day_open - entry) / entry * 100, 2),
                        "t1_high": t1_high,
                        "t1_low": t1_low,
                        "t1_close": t1_close,
                        "mark_price": t1_high,
                        "mark_method": "daily_high_fallback_walkforward",
                        "mh": 9,
                        "mmc": 0,
                        "mnote": "T+1 일봉 fallback (walkforward only)",
                        "t1_return": t1_return,
                        "t1_max": t1_max,
                        "t1_min": t1_min,
                        "hit_t1": hit_t1,
                        "hit_t2": hit_t2,
                        "hit_stop": hit_stop,
                        "outcome": _result_outcome(t1_return, hit_stop),
                        "entry": entry,
                        "rec_date": target,
                        "market_tag": market_tag,
                        "window_missing": False,
                        "eval_date": eval_date.isoformat(),
                        "eval_window": "일봉",
                    }
            except Exception as e:
                logger.info("walkforward 일봉 fallback 실패 (%s): %s", rec.stock_code, e)
        return {
            "day_open": day_open,
            "t1_open_return": None,
            "t1_high": None,
            "t1_low": None,
            "t1_close": None,
            "mark_price": None,
            "mark_method": "no_intraday_window",
            "mh": int(start_s[:2]),
            "mmc": int(start_s[-2:]),
            "mnote": f"T+1 {start_s}~{end_s} 구간 데이터 없음",
            "t1_return": None,
            "t1_max": None,
            "t1_min": None,
            "hit_t1": 0,
            "hit_t2": 0,
            "hit_stop": 0,
            "outcome": "보류",
            "entry": entry,
            "rec_date": target,
            "market_tag": market_tag,
            "window_missing": True,
            "eval_date": eval_date.isoformat(),
            "eval_window": f"{start_s}~{end_s}",
        }

    t1_high = intraday["window_high"]
    t1_low = intraday["window_low"]
    t1_close = intraday["window_close"]
    day_open = float(intraday["start_price"])
    mnote = f"T+1 {intraday['eval_window']} {intraday['source_note']}"

    t1_max = round((t1_high - entry) / entry * 100, 2) if t1_high else None
    t1_min = round((t1_low - entry) / entry * 100, 2) if t1_low else None
    hit_t1 = 1 if t1_max is not None and t1_max >= 3.0 else 0
    hit_t2 = 1 if t1_max is not None and t1_max >= 5.0 else 0
    hit_stop = 1 if t1_min is not None and t1_min <= -5.0 else 0

    mark_price = float(intraday.get("sell_window_high") or 0)
    mh, mmc = intraday.get("sell_high_hh", 9), intraday.get("sell_high_mm", 0)
    mark_method = "nxt_early_window_high_08_10" if market_tag == "[NXT]" else "krx_early_window_high_09_10"
    t1_return = round((mark_price - entry) / entry * 100, 2) if mark_price > 0 else None
    outcome = _result_outcome(t1_return, hit_stop)

    return {
        "day_open": day_open,
        "t1_open_return": round((day_open - entry) / entry * 100, 2),
        "t1_high": t1_high,
        "t1_low": t1_low,
        "t1_close": t1_close,
        "mark_price": mark_price,
        "mark_method": mark_method,
        "mh": mh,
        "mmc": mmc,
        "mnote": mnote,
        "t1_return": t1_return,
        "t1_max": t1_max,
        "t1_min": t1_min,
        "hit_t1": hit_t1,
        "hit_t2": hit_t2,
        "hit_stop": hit_stop,
        "outcome": outcome,
        "entry": entry,
        "rec_date": target,
        "market_tag": market_tag,
        "window_missing": False,
        "eval_date": eval_date.isoformat(),
        "eval_window": intraday.get("eval_window"),
        "window_volume": intraday.get("window_volume"),
        "sell_window_volume": intraday.get("sell_window_volume"),
        "high_hh": intraday.get("high_hh"),
        "high_mm": intraday.get("high_mm"),
        "low_hh": intraday.get("low_hh"),
        "low_mm": intraday.get("low_mm"),
    }


def _get_t1_intraday_window(stock_code: str, eval_date: date, *, market_tag: str = "[KRX]") -> dict | None:
    """T+1 장초반 구간 가격(시작가/고점/저점/종가) 조회."""
    if os.environ.get("SORI_SKIP_T1_INTRADAY") == "1":
        return None

    base_dt = eval_date.strftime("%Y%m%d")
    if market_tag == "[NXT]":
        window_start, window_end = 800, 1000
        sell_start, sell_end = 800, 810
        eval_window = "08:00~08:10"
    else:
        window_start, window_end = 900, 1000
        sell_start, sell_end = 900, 910
        eval_window = "09:00~09:10"

    try:
        from stock import toss_api as toss
        if toss.is_configured():
            import time

            row_count = 0
            for attempt in range(2):
                rows = toss.get_minute_chart_for_date(stock_code, eval_date)
                row_count = len(rows or [])
                parsed = _parse_intraday_window_rows(
                    rows,
                    base_dt=base_dt,
                    window_start=window_start,
                    window_end=window_end,
                    sell_start=sell_start,
                    sell_end=sell_end,
                )
                if parsed:
                    parsed["source_note"] = "토스 1분봉 기준"
                    parsed["eval_window"] = eval_window
                    return parsed
                if attempt == 0:
                    time.sleep(0.4)
            logger.info(
                "토스 분봉 평가구간 없음 (%s %s %s rows=%s)",
                stock_code,
                eval_date.isoformat(),
                eval_window,
                row_count,
            )
    except Exception as e:
        logger.info("토스 분봉 조회 실패 (%s): %s", stock_code, e)

    try:
        from stock import kiwoom_api as kw
    except Exception:
        return None

    for unit in ("1", "60"):
        try:
            rows = kw.get_minute_chart(stock_code, min_unit=unit, base_dt=base_dt)
        except Exception as e:
            logger.info("분봉 조회 실패 (%s, unit=%s): %s", stock_code, unit, e)
            continue
        parsed = _parse_intraday_window_rows(
            rows,
            base_dt=base_dt,
            window_start=window_start,
            window_end=window_end,
            sell_start=sell_start,
            sell_end=sell_end,
        )
        if not parsed:
            continue
        parsed["source_note"] = "키움 1분봉 fallback" if unit == "1" else "키움 60분봉 fallback"
        parsed["eval_window"] = eval_window
        return parsed
    return None


def _parse_intraday_window_rows(
    rows: list[dict],
    base_dt: str,
    *,
    window_start: int = 900,
    window_end: int = 1000,
    sell_start: int = 900,
    sell_end: int = 910,
) -> dict | None:
    """평가 구간으로 필터링해 시작가/고저종 값을 만든다."""
    candles = []
    for item in rows or []:
        d_yyyymmdd, hhmm = _extract_date_hhmm(item.get("time"))
        if hhmm is None:
            continue
        # 분봉 응답에 여러 날짜가 섞일 수 있어 평가일(base_dt)만 사용한다.
        if d_yyyymmdd and d_yyyymmdd != base_dt:
            continue
        if hhmm < window_start or hhmm > window_end:
            continue
        o = float(item.get("open") or 0)
        h = float(item.get("high") or 0)
        l = float(item.get("low") or 0)
        c = float(item.get("close") or 0)
        v = float(item.get("volume") or 0)
        if o <= 0 or h <= 0 or l <= 0 or c <= 0:
            continue
        candles.append((hhmm, o, h, l, c, v))

    if not candles:
        return None

    candles.sort(key=lambda x: x[0])
    start_candle = next((x for x in candles if x[0] >= window_start), candles[0])
    high_candle = max(candles, key=lambda x: x[2])
    low_candle = min(candles, key=lambda x: x[3])
    close_candle = candles[-1]
    sell_window_candles = [x for x in candles if sell_start <= x[0] <= sell_end]
    if not sell_window_candles:
        return None
    sell_high_candle = max(sell_window_candles, key=lambda x: x[2])

    high_hh, high_mm = divmod(high_candle[0], 100)
    low_hh, low_mm = divmod(low_candle[0], 100)
    sell_high_hh, sell_high_mm = divmod(sell_high_candle[0], 100)
    return {
        "start_price": start_candle[1],
        "window_high": high_candle[2],
        "window_low": low_candle[3],
        "window_close": close_candle[4],
        "sell_window_high": sell_high_candle[2],
        "window_volume": sum(x[5] for x in candles),
        "sell_window_volume": sum(x[5] for x in sell_window_candles),
        "sell_high_hh": sell_high_hh,
        "sell_high_mm": sell_high_mm,
        "high_hh": high_hh,
        "high_mm": high_mm,
        "low_hh": low_hh,
        "low_mm": low_mm,
    }


def _extract_date_hhmm(time_str: str | None) -> tuple[str | None, int | None]:
    s = str(time_str or "").strip()
    if "T" in s:
        try:
            import pandas as pd

            ts = pd.Timestamp(s)
            return ts.strftime("%Y%m%d"), ts.hour * 100 + ts.minute
        except Exception:
            pass
    if len(s) >= 12 and s.isdigit():
        try:
            return s[:8], int(s[8:10]) * 100 + int(s[10:12])
        except Exception:
            return None, None
    if len(s) >= 4 and s.isdigit():
        try:
            return None, int(s[:2]) * 100 + int(s[2:4])
        except Exception:
            return None, None
    return None, None


def _result_outcome(return_pct: float | None, hit_stop: int | None) -> str:
    if return_pct is None:
        return "보류"
    if (return_pct or 0) > 0:
        return "승"
    return "패"


def _row_backtest_return_pct(row) -> float | None:
    """추천 백테스트용 수익률. 저장값이 비었으면 표시 고가로 보정 계산한다."""
    ret = _optional_float(getattr(row, "t1_return_pct", None))
    if ret is not None:
        return ret
    entry = _optional_float(getattr(row, "entry_price", None))
    mark = _optional_float(getattr(row, "t1_marks_price", None))
    if entry is None or mark is None or entry <= 0 or mark <= 0:
        return None
    return round((mark - entry) / entry * 100, 2)


def _row_backtest_outcome(row) -> str:
    return _result_outcome(_row_backtest_return_pct(row), getattr(row, "t1_hit_stop", None))


def _row_backtest_returns(rows) -> list[float]:
    return [r for r in (_row_backtest_return_pct(row) for row in rows) if r is not None]


def reprice_evaluated_recommendations(
    since_rec_date_iso: str | None = None,
    rec_date_eq: str | None = None,
    until_rec_date_iso: str | None = None,
) -> int:
    """
    이미 evaluated=1인 행의 T+1 수익률을 (진입가·일봉·분봉 기준) 다시 계산.
    rec_date_eq 가 있으면 해당 추천일만; 없으면 since_rec_date_iso 이상 (None이면 최근 60일).
    until_rec_date_iso 가 있으면 rec_date <= until 까지로 상한을 건다(rec_date_eq 사용 시 무시).
    """
    _ensure_tables()
    kst = _kst_today()
    if since_rec_date_iso is None:
        since = (kst - timedelta(days=60)).isoformat()
    else:
        since = since_rec_date_iso
    session = SessionLocal()
    n = 0
    try:
        q = session.query(Recommendation).filter(Recommendation.evaluated == 1)
        if rec_date_eq:
            q = q.filter(Recommendation.rec_date == rec_date_eq)
        else:
            q = q.filter(Recommendation.rec_date >= since)
            if until_rec_date_iso:
                q = q.filter(Recommendation.rec_date <= until_rec_date_iso)
        rows = q.all()
        json_codes = _json_code_set_for_rec_date(rec_date_eq) if rec_date_eq else set()
        if rec_date_eq:
            rows = [r for r in rows if _feedback_row_allowed(r, json_codes)]
        else:
            rows = [r for r in rows if _is_approved_row(r) or _row_has_sell_execution(r)]
        for rec in rows:
            try:
                td = date.fromisoformat(str(rec.rec_date)[:10])
            except Exception:
                continue
            ed = _next_weekday(td)
            out = _eval_t1_prices_for_rec(rec, ed, rec.rec_date)
            if not out:
                continue
            if out.get("window_missing") and rec.t1_marks_price is not None:
                logger.info(
                    "reprice_evaluated_recommendations: 빈 분봉 응답으로 기존 평가값 유지 (%s %s %s)",
                    rec.rec_date,
                    rec.stock_code,
                    rec.t1_marks_price,
                )
                continue
            rec.t1_open = out["day_open"]
            rec.t1_high = out["t1_high"]
            rec.t1_low = out["t1_low"]
            rec.t1_close = out["t1_close"]
            rec.t1_marks_price = out["mark_price"]
            rec.t1_marks_hhmm = f"{out['mh']:02d}:{out['mmc']:02d}"
            rec.t1_marks_method = out.get("mark_method")
            rec.t1_eval_window = out.get("eval_window")
            rec.t1_window_volume = out.get("window_volume")
            rec.t1_sell_window_volume = out.get("sell_window_volume")
            if out.get("low_hh") is not None and out.get("low_mm") is not None:
                rec.t1_low_hhmm = f"{int(out['low_hh']):02d}:{int(out['low_mm']):02d}"
            rec.t1_return_pct = out["t1_return"]
            rec.t1_max_pct = out["t1_max"]
            rec.t1_hit_target1 = out["hit_t1"]
            rec.t1_hit_target2 = out["hit_t2"]
            rec.t1_hit_stop = out["hit_stop"]
            n += 1
        session.commit()
        if rec_date_eq:
            log_scope = f"rec_date={rec_date_eq}"
        elif until_rec_date_iso:
            log_scope = f"since {since} until {until_rec_date_iso}"
        else:
            log_scope = f"since {since}"
        logger.info("reprice_evaluated_recommendations: %d건 갱신 (%s)", n, log_scope)
    except Exception as e:
        logger.error("reprice_evaluated_recommendations 실패: %s", e)
        session.rollback()
    finally:
        session.close()
    return n


def evaluate_pending_for_rec_date(rec_date_iso: str) -> list[dict]:
    """
    특정 추천일(rec_date)에 대해 아직 evaluated=0 인 행만 T+1 평가한다.
    evaluate_yesterday 와 동일: JSON 동기화, 다음 평일 eval_date, JSON 승인 코드 필터.
    """
    _ensure_tables()
    sync_recommendations_from_json_for_date(rec_date_iso)
    try:
        target_date = date.fromisoformat(str(rec_date_iso)[:10])
    except Exception:
        logger.warning("evaluate_pending_for_rec_date: 잘못된 rec_date %s", rec_date_iso)
        return []

    session = SessionLocal()
    try:
        eval_date = _next_weekday(target_date)
        rows = (
            session.query(Recommendation)
            .filter(Recommendation.rec_date == rec_date_iso, Recommendation.evaluated == 0)
            .all()
        )
        json_codes = _json_code_set_for_rec_date(rec_date_iso)
        rows = [r for r in rows if _feedback_row_allowed(r, json_codes)]

        if not rows:
            return []

        results: list[dict] = []

        for rec in rows:
            try:
                out = _eval_t1_prices_for_rec(rec, eval_date, rec_date_iso)
                if not out:
                    continue

                rec.t1_open = out["day_open"]
                rec.t1_high = out["t1_high"]
                rec.t1_low = out["t1_low"]
                rec.t1_close = out["t1_close"]
                rec.t1_marks_price = out["mark_price"]
                rec.t1_marks_hhmm = f"{out['mh']:02d}:{out['mmc']:02d}"
                rec.t1_marks_method = out.get("mark_method")
                rec.t1_eval_window = out.get("eval_window")
                rec.t1_window_volume = out.get("window_volume")
                rec.t1_sell_window_volume = out.get("sell_window_volume")
                if out.get("low_hh") is not None and out.get("low_mm") is not None:
                    rec.t1_low_hhmm = f"{int(out['low_hh']):02d}:{int(out['low_mm']):02d}"
                rec.t1_return_pct = out["t1_return"]
                rec.t1_max_pct = out["t1_max"]
                rec.t1_hit_target1 = out["hit_t1"]
                rec.t1_hit_target2 = out["hit_t2"]
                rec.t1_hit_stop = out["hit_stop"]
                rec.evaluated = 1
                rec.evaluated_at = datetime.now(timezone.utc).isoformat()

                result = {
                    "code": rec.stock_code,
                    "name": rec.stock_name,
                    "bucket": rec.bucket,
                    "theme": rec.theme,
                    "entry": out["entry"],
                    "t1_open": out["day_open"],
                    "t1_marks": out["mark_price"],
                    "t1_marks_hhmm": f"{out['mh']:02d}:{out['mmc']:02d}",
                    "t1_marks_note": out["mnote"],
                    "outcome": out.get("outcome", _result_outcome(out.get("t1_return"), out.get("hit_stop"))),
                    "t1_high": out["t1_high"],
                    "t1_low": out["t1_low"],
                    "t1_close": out["t1_close"],
                    "return_pct": out["t1_return"],
                    "max_pct": out["t1_max"],
                    "min_pct": out["t1_min"],
                    "hit_target1": out["hit_t1"],
                    "hit_target2": out["hit_t2"],
                    "hit_stop": out["hit_stop"],
                    "screen_score": rec.screen_score,
                    "catchup_gap": rec.catchup_gap,
                    "rsi": rec.rsi,
                    "volume_ratio": rec.volume_ratio,
                    "inv_foreign": rec.inv_foreign,
                    "inv_inst": rec.inv_inst,
                    "inv_indiv": rec.inv_indiv,
                    "news_issues": json.loads(rec.news_issues)
                    if rec.news_issues
                    else [],
                    "risk_warnings": json.loads(rec.risk_warnings)
                    if rec.risk_warnings
                    else [],
                    "discipline_summary": rec.discipline_summary or "",
                    "discipline_json": json.loads(rec.discipline_json)
                    if rec.discipline_json
                    else {},
                    "stock_diff": rec.stock_diff,
                    "rec_date": out["rec_date"],
                    "market_tag": out.get("market_tag") or _market_tag_from_trading_hours_json(rec.trading_hours_json, rec.stock_code),
                    "ai_verdict": rec.ai_verdict or "approved",
                    "ai_hold_reason": rec.ai_hold_reason or "",
                    "window_missing": out.get("window_missing", False),
                    "eval_date": out.get("eval_date"),
                    "eval_window": out.get("eval_window"),
                    "window_volume": out.get("window_volume"),
                    "sell_window_volume": out.get("sell_window_volume"),
                    "high_hh": out.get("high_hh"),
                    "high_mm": out.get("high_mm"),
                    "low_hh": out.get("low_hh"),
                    "low_mm": out.get("low_mm"),
                    "t1_low_hhmm": (
                        f"{int(out['low_hh']):02d}:{int(out['low_mm']):02d}"
                        if out.get("low_hh") is not None and out.get("low_mm") is not None
                        else ""
                    ),
                }
                attached = _attach_sell_execution_to_feedback(result)
                results.append(attached)

            except Exception as e:
                logger.warning("T+1 평가 실패 (%s): %s", rec.stock_code, e)

        session.commit()
        return results

    except Exception as e:
        logger.error("백테스트 평가 실패: %s", e)
        return []
    finally:
        session.close()


def evaluate_yesterday(days_back: int = 1) -> list[dict]:
    """
    어제(또는 지정일) 추천 종목의 T+1 결과를 평가.
    일봉(OHLC) 기준으로 다음날 시가 수익률을 기록.
    +3%/+5%/-5% 판정은 당일 고가/저가 기준(장중).
    """
    target_date = _kst_today() - timedelta(days=days_back)
    target = target_date.isoformat()
    return evaluate_pending_for_rec_date(target)


def evaluate_previous_market_day(base_date: date | None = None) -> list[dict]:
    """정오 피드백용: 직전 실제 추천 거래일을 평가한다."""
    target = previous_recommendation_market_day(base_date).isoformat()
    return evaluate_pending_for_rec_date(target)


def _learning_metric(value, *, suffix: str = "") -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "미기록"
    if v == 0:
        return "미기록"
    if abs(v) >= 1000:
        body = f"{v:,.0f}"
    else:
        body = f"{v:g}"
    return f"{body}{suffix}"


def _feedback_metric(value, *, suffix: str = "", zero_is_missing: bool = False) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "미기록"
    if zero_is_missing and v == 0:
        return "미기록"
    if abs(v) >= 1000:
        body = f"{v:,.0f}"
    else:
        body = f"{v:g}"
    return f"{body}{suffix}"


def _feedback_screener_metric_line(r: dict) -> str:
    raw = [
        r.get("screen_score"),
        r.get("rsi"),
        r.get("volume_ratio"),
        r.get("catchup_gap"),
    ]
    parsed = [_optional_float(v) for v in raw]
    all_missingish = all(v is None or v == 0 for v in parsed)
    if all_missingish:
        return "- 스크리너 입력값: 원본 지표 미기록 (복구 후보라 점수·RSI·거래량배율 없음)"
    score = _feedback_metric(r.get("screen_score"), zero_is_missing=True)
    rsi = _feedback_metric(r.get("rsi"), zero_is_missing=True)
    volume_ratio = _feedback_metric(
        r.get("volume_ratio"),
        suffix="x",
        zero_is_missing=True,
    )
    catchup_gap = _feedback_metric(
        r.get("catchup_gap"),
        zero_is_missing=all_missingish,
    )
    return (
        f"- 스크리너 입력값: score={score}, RSI={rsi}, "
        f"거래량배율={volume_ratio}, catch-up gap={catchup_gap}"
    )


def generate_learning_report(results: list[dict]) -> str | None:
    """
    백테스트 결과를 AI가 분석해서 학습 보고서 생성.
    - 왜 맞았고 왜 틀렸는지
    - 어떤 필터/지표가 유효했는지
    - 다음에 고칠 점
    """
    if not results:
        return None

    from news.summarizer import call_ai

    # 결과 데이터를 텍스트로 정리
    stock_details = []
    for r in results:
        outcome = _feedback_outcome(r)
        icon = {"승": "O", "패": "X"}.get(outcome, "X")
        warnings = r.get("risk_warnings", [])
        warnings_str = ", ".join(warnings) if warnings else "없음"
        issues = r.get("news_issues", [])
        issues_str = ", ".join(issues) if issues else "없음"
        discipline_summary = str(r.get("discipline_summary") or "").strip() or "없음"
        screen_score = _learning_metric(r.get("screen_score"), suffix="점")
        rsi = _learning_metric(r.get("rsi"))
        volume_ratio = _learning_metric(r.get("volume_ratio"), suffix="x")
        catchup_gap = _learning_metric(r.get("catchup_gap"))
        mk = r.get("t1_marks", r.get("t1_open")) or 0
        hh = (r.get("t1_marks_hhmm") or "").strip()
        hh_s = f" [{hh} 봉]" if hh else ""
        actual_return = _optional_float(r.get("actual_return_pct"))
        actual_return_s = f"{actual_return:+.2f}%" if actual_return is not None else "보류"
        actual_buy = _optional_float(r.get("actual_buy_price"))
        actual_sell = _optional_float(r.get("actual_sell_price"))
        actual_trade_s = (
            f"실제매수 {actual_buy:,.0f} → 실제매도 {actual_sell:,.0f}"
            if actual_buy is not None and actual_sell is not None
            else "실제 매도 미확인"
            if actual_buy is not None
            else "실제 매수/매도 미확인"
        )
        stock_details.append(
            f"[{icon}] {r.get('market_tag','[KRX]')} {r['name']} ({r['theme']}) [{r['bucket']}]\n"
            f"  추천 기준가 {r['entry']:,.0f} | {actual_trade_s} | 실제수익률 {actual_return_s} [{outcome}]\n"
            f"  참고 고가{hh_s} {mk:,.0f} ({(r.get('potential_return_pct') or r.get('return_pct') or 0):+.2f}%)\n"
            f"  T+1 09:00~10:00 고가 {r['t1_high']:,.0f}({r['max_pct']:+.1f}%) / 저가 {r['t1_low']:,.0f}({r['min_pct']:+.1f}%)\n"
            f"  스크리너: score={screen_score}, RSI={rsi}, "
            f"거래량배율={volume_ratio}, catch-up gap={catchup_gap}\n"
            f"  수급: 외국인={r['inv_foreign']:+,} 기관={r['inv_inst']:+,} 개인={r['inv_indiv']:+,}\n"
            f"  뉴스 이슈: {issues_str}\n"
            f"  당일등락: {r.get('stock_diff', 0):+.1f}% / 경고: {warnings_str}\n"
            f"  한 줄 판단: {discipline_summary}\n"
            f"  목표1(+3%) {'도달' if r['hit_target1'] else '미달'} / 손절(-5%) {'터치' if r['hit_stop'] else '안전'}"
        )

    total = len(results)
    wins = sum(1 for r in results if _feedback_outcome(r) == "승")
    losses = sum(1 for r in results if _feedback_outcome(r) == "패")
    holds = sum(1 for r in results if _feedback_outcome(r) == "보류")
    scored = wins + losses
    stop_touches = sum(1 for r in results if r.get("hit_stop"))
    actual_returns = _feedback_actual_returns(results)
    avg_ret = sum(actual_returns) / len(actual_returns) if actual_returns else 0.0

    # 최근 학습 보고서 가져와서 AI에게 같이 줌 (연속 학습)
    prev_lessons = get_recent_learnings(days=7)
    prev_context = ""
    if prev_lessons:
        prev_context = f"\n\n## 최근 7일간 학습 교훈 (누적)\n{prev_lessons}\n"

    win_rate_s = f"{wins/scored*100:.0f}%" if scored else "0%"
    prompt = f"""아래는 어제 SORI 오버나이트 스윙 추천의 실제 매매 복기 결과이다.
승패와 수익률은 실제 매수·매도 체결가 기준이다. 실제 매도 전 -5% 터치가 있으면 패로 본다. +3%/-5% 터치는 09:00~10:00 구간 참고 지표다.

## 성적 요약
전체 {total}건 | 승 {wins} | 패 {losses} | 보류 {holds} | 승률 {win_rate_s} | 평균 실제수익률 {avg_ret:+.2f}% | -5% 터치 {stop_touches}건

## 종목별 상세 (스크리너 데이터 포함)
{chr(10).join(stock_details)}
{prev_context}
## 분석 지침

아래 항목을 반드시 포함해서 학습 보고서를 작성해라.

1. **승패 원인 분석** — 각 종목이 왜 올랐거나 왜 빠졌는지. RSI/수급/뉴스/당일등락률 등 어떤 요인이 결정적이었는지.

2. **필터 유효성 검증** — 현재 스크리너 필터들(수급, RSI, MA5, 거래량, 뉴스)이 이 결과에서 유효했는지. 필터를 통과한 종목 중 손실이 났으면 필터가 뭘 놓쳤는지.

3. **패턴 발견** — 성공/실패 종목에서 공통되는 패턴이 있는지. 예: "당일 +10% 이상이면 다음날 90% 확률로 하락" 같은.

4. **다음에 고칠 점** (구체적 제안 3가지 이내) — "RSI 기준을 70으로 낮춰라", "거래량 배율 3배 이상만 통과시켜라" 같은 숫자가 포함된 구체적 제안.

5. **핵심 교훈 한 줄** — 이번 백테스트에서 가장 중요한 교훈 한 문장.

한국어로 작성. 군더더기 없이.
중요:
- 마크다운 표를 쓰지 마라. `|---|---|` 같은 표 구분선을 절대 쓰지 마라.
- `**굵게**`, `## 제목` 같은 마크다운 문법을 쓰지 마라.
- `청산`이라는 단어를 쓰지 마라. -5%는 승패가 아니라 `-5% 터치 리스크`라고만 표현해라.
- 화면에 보이는 결과가 패 또는 보류이면, 참고 고가가 플러스여도 승으로 설명하지 마라.
- `미기록` 값은 실제 0으로 해석하지 말고 분석 근거에서 제외해라.
- 수급 숫자는 금액이 아니라 수량이다. 외국인/기관/개인 수급에 `원`을 붙이지 마라."""

    report = call_ai(
        "너는 주식 오버나이트 스윙 전략을 백테스트하는 퀀트 애널리스트야. 데이터 기반으로만 판단해.",
        prompt,
        max_tokens=2000,
    )

    if not report:
        logger.warning("학습 보고서 AI 응답 없음")
        return None
    report = _clean_learning_report_text(report)

    # 핵심 교훈 추출 — "고칠 점"과 "핵심 교훈" 섹션의 본문까지 수집
    key_lessons = ""
    capturing = False
    for line in report.split("\n"):
        if "고칠 점" in line or "핵심 교훈" in line:
            capturing = True
            key_lessons += line + "\n"
        elif capturing:
            if line.strip() and not line.startswith("###") and not line.startswith("## "):
                key_lessons += line + "\n"
            elif line.startswith("###") or line.startswith("## "):
                # 다음 섹션 시작 → "핵심 교훈"이면 계속, 아니면 중단
                if "핵심 교훈" in line:
                    key_lessons += line + "\n"
                else:
                    capturing = False

    # DB 저장
    _ensure_tables()
    session = SessionLocal()
    try:
        report_date = (
            results[0].get("rec_date")
            if results
            else (_kst_today() - timedelta(days=1)).isoformat()
        )
        existing = (
            session.query(LearningReport)
            .filter_by(report_date=report_date)
            .first()
        )
        if existing:
            existing.total = total
            existing.wins = wins
            existing.losses = losses
            existing.avg_return = round(avg_ret, 2)
            existing.win_rate = round(wins / scored * 100, 1) if scored else 0.0
            existing.report_text = report
            existing.key_lessons = key_lessons
            existing.created_at = datetime.now().isoformat()
        else:
            lr = LearningReport(
                report_date=report_date,
                total=total,
                wins=wins,
                losses=losses,
                avg_return=round(avg_ret, 2),
                win_rate=round(wins / scored * 100, 1) if scored else 0.0,
                report_text=report,
                key_lessons=key_lessons,
                created_at=datetime.now().isoformat(),
            )
            session.add(lr)
        session.commit()
    except Exception as e:
        logger.error("학습 보고서 저장 실패: %s", e)
        session.rollback()
    finally:
        session.close()

    yesterday = report_date
    logger.info(
        "학습 보고서 생성 완료 (%s): %d건, 승률 %.0f%%",
        yesterday,
        total,
        (wins / scored * 100) if scored else 0.0,
    )
    return report


def _clean_learning_report_text(report: str) -> str:
    """Telegram에 그대로 보낼 수 있게 AI가 섞은 Markdown 표/문법을 정리한다."""
    lines = str(report or "").splitlines()
    out: list[str] = []
    table_headers: list[str] | None = None
    in_table = False

    for raw in lines:
        line = raw.strip()
        if _is_markdown_table_separator(line):
            in_table = True
            continue
        if line.startswith("|") and line.endswith("|") and "|" in line[1:-1]:
            cells = [
                c.strip().replace("**", "").replace("청산", "-5% 터치")
                for c in line.strip("|").split("|")
            ]
            if not cells:
                continue
            if any(c in ("종목", "결과", "결정적 요인", "상세 설명") for c in cells):
                table_headers = cells
                in_table = True
                continue
            if table_headers and len(cells) == len(table_headers):
                title = cells[0]
                rest = [
                    f"{h}: {c}"
                    for h, c in zip(table_headers[1:], cells[1:])
                    if c
                ]
                out.append(f"- {title}: " + " / ".join(rest))
            else:
                out.append("- " + " / ".join(c for c in cells if c))
            in_table = True
            continue
        if in_table and not line:
            table_headers = None
            in_table = False
            out.append("")
            continue

        line = line.replace("**", "")
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = line.replace("청산", "-5% 터치")
        line = _fix_flow_unit_wording(line)
        out.append(line)

    return "\n".join(out).strip()


def _fix_flow_unit_wording(line: str) -> str:
    """AI가 수급 수량을 금액처럼 `원`으로 쓰는 표현을 줄인다."""
    return re.sub(
        r"(외국인|기관|개인)([^.\n]{0,40}?\d[\d,]*)\s*원",
        r"\1\2주",
        line,
    )


def _is_markdown_table_separator(line: str) -> bool:
    if "|" not in line or "-" not in line:
        return False
    cells = [c.strip() for c in line.strip("|").split("|")]
    if len(cells) < 2:
        return False
    return all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells)


def _bucket_sort_key(item: dict) -> int:
    if str(item.get("ai_verdict") or "").strip().lower() == "held":
        return 8
    b = _canonical_bucket(item.get("bucket"))
    return {"main": 0, "risk": 1}.get(b, 9)


def _canonical_bucket(bucket: str | None) -> str:
    b = (bucket or "main").strip()
    if b in ("high_risk", "ultra_high_risk", "risk"):
        return "risk"
    return "main" if b == "main" else b


def _bucket_label(bucket: str | None) -> str:
    return {
        "main": "메인",
        "risk": "위험",
    }.get(_canonical_bucket(bucket), _canonical_bucket(bucket) or "기타")


def _feedback_outcome(row: dict) -> str:
    """12:00 feedback outcome must follow attached actual-trade judgment."""
    outcome = str((row or {}).get("outcome") or "").strip()
    if outcome in ("승", "패", "보류"):
        return outcome
    actual_return = _optional_float((row or {}).get("actual_return_pct"))
    if actual_return is not None:
        return _result_outcome(actual_return, 0)
    return "보류"


def _feedback_actual_returns(rows: list[dict]) -> list[float]:
    values: list[float] = []
    for row in rows or []:
        v = _optional_float(row.get("actual_return_pct"))
        if v is not None:
            values.append(float(v))
    return values


def _bucket_outcome_counts(items: list[dict]) -> list[str]:
    buckets = ["main", "risk"]
    lines: list[str] = []
    for b in buckets:
        rows = [r for r in items if _canonical_bucket(r.get("bucket")) == b]
        if not rows:
            continue
        wins = sum(1 for r in rows if _feedback_outcome(r) == "승")
        losses = sum(1 for r in rows if _feedback_outcome(r) == "패")
        holds = sum(1 for r in rows if _feedback_outcome(r) == "보류")
        stop_touches = sum(1 for r in rows if r.get("hit_stop"))
        hold_text = f"/{holds}보류" if holds else ""
        lines.append(f"- {_bucket_label(b)}: {wins}승/{losses}패{hold_text} / -5%터치 {stop_touches}건")
    return lines


def _bucket_outcome_counts_from_rows(rows) -> tuple[list[str], dict]:
    buckets = ["main", "risk"]
    lines: list[str] = []
    stats: dict = {}
    for b in buckets:
        b_rows = [r for r in rows if _canonical_bucket(r.bucket) == b]
        if not b_rows:
            continue
        wins = sum(1 for r in b_rows if _row_backtest_outcome(r) == "승")
        losses = sum(1 for r in b_rows if _row_backtest_outcome(r) == "패")
        holds = len(b_rows) - wins - losses
        stop_touches = sum(1 for r in b_rows if r.t1_hit_stop)
        hold_text = f"/{holds}보류" if holds else ""
        lines.append(f"- {_bucket_label(b)}: {wins}승/{losses}패{hold_text} / -5%터치 {stop_touches}건")
        stats[b] = {
            "total": len(b_rows),
            "wins": wins,
            "losses": losses,
            "holds": holds,
            "liquidations": 0,
            "stop_touches": stop_touches,
            "win_rate": round(wins / len(b_rows) * 100, 1) if b_rows else 0.0,
        }
    return lines, stats


def _inv_display_for_detail(code: str, r: dict) -> tuple[int, int, int]:
    """DB 저장값; 전부 0이면 6자리 본장 코드로 투자자동향만 재조회 (NXT _AL 등)."""
    a = int(r.get("inv_foreign") or 0)
    b = int(r.get("inv_inst") or 0)
    c = int(r.get("inv_indiv") or 0)
    if a or b or c:
        return a, b, c
    try:
        from stock.data import get_investor_trading_raw, _norm_stk_cd

        base = _norm_stk_cd(str(code or ""))
        if not base:
            return 0, 0, 0
        raw = get_investor_trading_raw(base, days=3)
        return (
            int(raw.get("foreign") or 0),
            int(raw.get("inst") or 0),
            int(raw.get("indiv") or 0),
        )
    except Exception:
        return a, b, c


def build_feedback_detail_report(results: list[dict]) -> str:
    """12:00 피드백용 종목별 상세 리포트(복사/재학습용)."""
    if not results:
        return ""

    results = sorted([dict(x) for x in results], key=_bucket_sort_key)

    total = len(results)
    wins = sum(1 for r in results if _feedback_outcome(r) == "승")
    losses = sum(1 for r in results if _feedback_outcome(r) == "패")
    holds = sum(1 for r in results if _feedback_outcome(r) == "보류")
    stop_touches = sum(1 for r in results if r.get("hit_stop"))
    actual_returns = _feedback_actual_returns(results)
    avg_ret = sum(actual_returns) / len(actual_returns) if actual_returns else 0.0
    lines = [
        "🧾 <b>[12:00 종목별 상세 피드백]</b>",
        f"요약: 전체 {total}건 | 승 {wins}건 | 패 {losses}건 | 보류 {holds}건 | 평균 실제 {avg_ret:+.2f}% | -5% 터치 {stop_touches}건",
    ]
    bucket_lines = _bucket_outcome_counts(results)
    if bucket_lines:
        lines.append("버킷별 성과:")
        lines.extend(bucket_lines)
    for i, r in enumerate(results, 1):
        pnl = _optional_float(r.get("actual_return_pct"))
        ref_pnl = _optional_float(r.get("potential_return_pct") or r.get("return_pct"))
        bucket = r.get("bucket", "main")
        bucket_label = _html(_bucket_label(bucket))
        theme = _html(r.get("theme", ""))
        issues = r.get("news_issues", []) or []
        warnings = r.get("risk_warnings", []) or []
        issues_str = _html(", ".join(str(x) for x in issues[:4]) if issues else "없음")
        warnings_str = _html(", ".join(str(x) for x in warnings[:4]) if warnings else "없음")
        discipline_summary = _html(str(r.get("discipline_summary") or "").strip())
        outcome = _feedback_outcome(r)
        pnl_icon = {"승": "✅", "패": "❌"}.get(outcome, "❌")

        lines.append(
            f"\n{pnl_icon} <b>{i}. {_html(r.get('market_tag','[KRX]'))} {_html(r.get('name','?'))} ({_html(r.get('code',''))})</b> [{bucket_label}]"
            + (f" | 테마: {theme}" if theme else "")
        )
        mk = r.get("t1_marks", r.get("t1_open")) or 0
        hh = (r.get("t1_marks_hhmm") or "").strip()
        lines.append(
            f"- 가격: 진입가(=시작가) {r.get('entry',0):,.0f} | 기준({hh or '—'}) {mk:,.0f} | 09~10 고가 {_optional_float(r.get('t1_high')) or 0:,.0f} / "
            f"저가 {_optional_float(r.get('t1_low')) or 0:,.0f} / 종가 {_optional_float(r.get('t1_close')) or 0:,.0f}"
        )
        lines.append(
            f"- 성과: 실제 수익률 {_fmt_pct(pnl)} | 판정 {outcome} | 참고 고가수익률 {_fmt_pct(ref_pnl)} | 장중최대 {_optional_float(r.get('max_pct')) or 0:+.2f}% | 장중최저 {_optional_float(r.get('min_pct')) or 0:+.2f}%"
        )
        lines.append(
            f"- 조건체크: +3% {'도달' if r.get('hit_target1') else '미달'} / "
            f"+5% {'도달' if r.get('hit_target2') else '미달'} / "
            f"-5% {'터치' if r.get('hit_stop') else '미터치'}"
        )
        lines.append(_feedback_screener_metric_line(r))
        inv_f, inv_i, inv_j = _inv_display_for_detail(str(r.get("code") or ""), r)
        lines.append(
            f"- 수급: 외국인 {inv_f:+,} / 기관 {inv_i:+,} / 개인 {inv_j:+,}"
        )
        lines.append(
            f"- 당일등락: {r.get('stock_diff',0):+.1f}% | 뉴스 이슈: {issues_str}"
        )
        if discipline_summary:
            lines.append(f"- 한 줄 판단: {discipline_summary}")
        lines.append(f"- 확인할 점: {warnings_str}")

    return "\n".join(lines)


def _fmt_money(value) -> str:
    v = _optional_float(value)
    if v is None:
        return "데이터 없음"
    return f"{v:,.0f}원"


def _fmt_signed_money(value) -> str:
    v = _optional_float(value)
    if v is None:
        return "보류"
    return f"{v:+,.0f}원"


def _fmt_pct(value) -> str:
    v = _optional_float(value)
    if v is None:
        return "보류"
    return f"{v:+.2f}%"


def _fmt_dt_hm(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return "-"
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return text[:16]


def _chart_review_lines(r: dict) -> list[str]:
    mark = _optional_float(r.get("t1_marks"))
    sell = _optional_float(r.get("actual_sell_price"))
    close = _optional_float(r.get("t1_close"))
    high_hm = (r.get("t1_marks_hhmm") or "").strip() or "-"
    eval_window = r.get("eval_window") or ("08:00~08:10" if r.get("market_tag") == "[NXT]" else "09:00~09:10")
    vol = _optional_float(r.get("sell_window_volume"))
    all_vol = _optional_float(r.get("window_volume"))

    lines: list[str] = []
    if mark is None:
        return [
            f"1) {eval_window} 1분봉이 비어 있어 고가 비교는 보류합니다.",
            "2) 분봉 데이터가 없으므로 일봉 고가로 대신 채점하지 않았습니다.",
            "3) 자동 매도 추적과 토스 분봉 응답 상태를 먼저 확인해야 합니다.",
            "4) 다음에는 같은 상황이면 점수보다 데이터 확보 여부를 우선 점검합니다.",
        ]

    lines.append(f"1) 초반 고가는 {high_hm}에 {_fmt_money(mark)}으로 잡혔습니다.")
    if close is not None:
        drift = "밀렸습니다" if close < mark else "버텼습니다"
        lines.append(f"2) 이후 10시 부근 종가는 {_fmt_money(close)}으로, 초반 고가 대비 {drift}.")
    else:
        lines.append("2) 이후 흐름은 종가 봉이 없어 추가 확인이 필요합니다.")
    if vol is not None or all_vol is not None:
        lines.append(
            f"3) 평가구간 거래량은 {int(vol or 0):,}주, 10시까지 합계는 {int(all_vol or 0):,}주입니다."
        )
    else:
        lines.append("3) 거래량/체결 흐름은 토스 분봉 거래량이 없어 정량 복기를 보류합니다.")
    if sell is not None:
        miss_pct = _optional_float(r.get("high_miss_pct"))
        timing = "좋았습니다" if miss_pct is not None and miss_pct <= 1.0 else "늦었습니다" if miss_pct is not None and miss_pct >= 3.0 else "무난했습니다"
        lines.append(
            f"4) 실제 매도는 {_fmt_money(sell)}으로 고가 대비 {_fmt_pct(-(miss_pct or 0))} 수준이라 타이밍은 {timing}."
        )
    else:
        lines.append("4) 실제 매도 기록이 없어 타이밍 품질은 채점 보류입니다.")
    lines.append("5) 다음 대응은 초반 고가 형성 뒤 첫 밀림이 나오면 분할 정리 기준을 더 엄격히 둡니다.")
    return lines[:6]


def _trace_failure_label(reason: str) -> str:
    text = str(reason or "")
    if "not configured" in text:
        return "토스 API 키 미설정으로 주문 조회 불가"
    if "closed-not-supported" in text or "unsupported" in text:
        return "토스 닫힌 주문 조회 미지원/실패로 확인 불가"
    if "query had errors" in text or "query failed" in text:
        return "토스 주문 조회 오류로 확인 불가"
    if "OPEN or CLOSED" in text:
        return "토스 OPEN/CLOSED 주문에서 orderId 미포착"
    if text:
        return text[:80]
    return "자동 매도 추적 실패"


def _held_trade_interpretation(outcome: str) -> str:
    if outcome == "승":
        return "AI는 보류였지만 실제 매매 결과는 승으로 채점합니다."
    if outcome == "패":
        return "AI 보류 경고가 맞았던 거래로, 실제 매매 결과는 패입니다."
    return "AI 보류였고 실제 매도 확인이 부족해 채점 보류입니다."


def build_feedback_stock_detail_reports(results: list[dict]) -> list[str]:
    """12:00 피드백: 종목 1개당 메시지 1개."""
    reports: list[str] = []
    for idx, r in enumerate(sorted([dict(x) for x in results], key=_bucket_sort_key), 1):
        code = _html(r.get("code", ""))
        name = _html(r.get("name", "?"))
        tag = _html(r.get("market_tag", "[KRX]"))
        eval_window = _html(r.get("eval_window") or ("08:00~08:10" if r.get("market_tag") == "[NXT]" else "09:00~09:10"))
        outcome = r.get("outcome") or "보류"
        is_held_trade = str(r.get("ai_verdict") or "").strip().lower() == "held"
        icon = {"승": "✅", "패": "❌", "보류": "⏸"}.get(outcome, "⏸")
        title = "12:00 AI 보류 매매 복기" if is_held_trade else "12:00 종목 복기"
        source_label = _html(r.get("sell_source_label") or "매도 미확인")
        source_note = "사용자 직접 입력" if r.get("sell_source_label") == "사용자 직접 입력" else source_label
        buy_label = _html(r.get("buy_source_label") or "매수 미확인")
        buy_price_prefix = "평균 " if r.get("actual_buy_price_is_average") else ""
        sell_price_prefix = "평균 " if r.get("actual_sell_price_is_average") else ""
        buy_line = (
            f"- 실제 매수: {buy_price_prefix}{_fmt_money(r.get('actual_buy_price'))} / {r.get('actual_buy_qty') or '-'}주 "
            f"/ {_html(_fmt_dt_hm(r.get('actual_buy_at')))} ({buy_label})"
            if r.get("actual_buy_price")
            else "- 실제 매수: 매수 미확인 / 채점 보류"
        )
        buy_diff_line = (
            f"- 매수 기준가 차이: {float(r.get('buy_vs_recommend_amount') or 0):+,.0f}원 / {float(r.get('buy_vs_recommend_pct') or 0):+.2f}%"
            if r.get("buy_vs_recommend_pct") is not None
            else ""
        )
        sell_line = (
            f"- 실제 매도: {sell_price_prefix}{_fmt_money(r.get('actual_sell_price'))} / {r.get('actual_sell_qty') or '-'}주 "
            f"/ {_html(_fmt_dt_hm(r.get('actual_sell_at')))} ({_html(source_note)})"
            if r.get("actual_sell_price")
            else "- 실제 매도: 매도 미확인 / 채점 보류"
        )
        manual_hint = ""
        trace_line = ""
        if not r.get("actual_sell_price"):
            try:
                from stock.toss_order_tracker import get_trace_state_for_symbol

                trace_state = get_trace_state_for_symbol(str(r.get("rec_date") or "")[:10], str(r.get("code") or ""))
                if trace_state.get("status") == "AUTO_TRACE_FAILED":
                    trace_line = f"- 매도 조회 상태: {_html(_trace_failure_label(trace_state.get('reason', '')))}"
                    manual_hint = f"- 보정 입력: /sell {idx} HHMM 가격 수량"
            except Exception:
                manual_hint = ""
                trace_line = ""
        diff_line = (
            f"- 고가 대비 차이: {float(r.get('high_miss_amount') or 0):+,.0f}원 / {-float(r.get('high_miss_pct') or 0):+.2f}%"
            if r.get("high_miss_pct") is not None
            else "- 고가 대비 차이: 보류"
        )
        stop_order_line = (
            f"- 손절 순서: {_html(r.get('stop_touch_vs_sell_note'))}"
            if r.get("stop_touched_before_sell")
            else ""
        )
        net_profit_line = ""
        if r.get("actual_sell_price_is_average") and r.get("actual_sell_fills"):
            fill_bits = []
            for f in list(r.get("actual_sell_fills") or [])[:4]:
                fill_bits.append(f"{_fmt_dt_hm(f.get('executed_at'))} {_fmt_money(f.get('price'))} {f.get('qty') or '-'}주")
            net_profit_line = f"- 실제 매도 상세: {_html(' / '.join(fill_bits))}"
        lines = [
            f"{icon} <b>[{title} {idx}] {tag} {name} ({code})</b>",
            f"- 추천일: {_html(r.get('rec_date',''))} | 평가구간: {eval_window}",
            f"- 추천 기준가: {_fmt_money(r.get('entry'))} | 구간 고가: {_fmt_money(r.get('t1_marks'))} ({_html(r.get('t1_marks_hhmm') or '-')})",
            buy_line,
            buy_diff_line,
            sell_line,
            trace_line,
            manual_hint,
            f"- 실제 수익률(가격 기준): {_fmt_pct(r.get('actual_return_pct'))} | 판정: {_html(outcome)}",
            net_profit_line,
            stop_order_line,
            diff_line,
            "",
            "<b>차트 복기</b>",
        ]
        lines = [line for line in lines if line]
        if is_held_trade:
            reason = str(r.get("ai_hold_reason") or "").strip()
            if len(reason) > 110:
                reason = reason[:107] + "..."
            lines.insert(2, "- AI 판정: 보류 (실제 매매 승패 집계 포함)")
            lines.insert(3, f"- 해석: {_html(_held_trade_interpretation(outcome))}")
            if reason:
                lines.insert(4, f"- 보류 근거: {_html(reason)}")
        lines.extend(_html(x) for x in _chart_review_lines(r))
        reports.append("\n".join(lines))
    return reports


def _read_filter_audit_for_date(rec_date_iso: str) -> dict:
    if not _FILTER_AUDIT_PATH.exists():
        return {}
    try:
        store = json.loads(_FILTER_AUDIT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    block = store.get(str(rec_date_iso)[:10]) or {}
    audit = block.get("audit") if isinstance(block, dict) else None
    return audit if isinstance(audit, dict) else {}


def _feedback_candidate_flow_line(rows: list[dict]) -> str:
    rec_dates = {str(r.get("rec_date") or "")[:10] for r in rows if r.get("rec_date")}
    if len(rec_dates) != 1:
        return ""
    rec_date = next(iter(rec_dates))
    audit = _read_filter_audit_for_date(rec_date)
    if not audit:
        return ""

    delivery = audit.get("delivery") or {}
    selected = audit.get("selected_counts") or {}
    candidate = int(delivery.get("ai_candidate_count") or selected.get("total") or 0)
    scored = len(rows)
    approved = int(delivery.get("approved_total") or scored)
    held = int(delivery.get("held_count") or max(candidate - approved, 0))
    if candidate <= 0 or (candidate == scored and held <= 0):
        return ""

    held_text = f"{held}개"
    if held > 0:
        samples = audit.get("samples") or {}
        main_names = [str(x).strip() for x in (samples.get("selected_main") or []) if str(x).strip()]
        risk_names = [str(x).strip() for x in (samples.get("selected_risk") or []) if str(x).strip()]
        approved_main = int(delivery.get("approved_main") or 0)
        approved_risk = int(delivery.get("approved_risk") or 0)
        held_names = main_names[approved_main:] + risk_names[approved_risk:]
        if held_names:
            held_text = f"{held}개({_html(', '.join(held_names[:3]))})"

    return f"추천 흐름: 후보 {candidate}개 → AI 보류 {held_text} → 채점 {scored}개"


def _seed_bucket_key(row: dict) -> str:
    if str(row.get("ai_verdict") or "").strip().lower() == "held":
        return "held"
    return "risk" if _canonical_bucket(row.get("bucket")) == "risk" else "main"


def _seed_allocation_lines(rows: list[dict]) -> list[str]:
    amounts = {"main": 0.0, "risk": 0.0, "held": 0.0}
    missing = 0
    for r in rows:
        buy_price = _optional_float(r.get("actual_buy_price"))
        qty = _optional_float(r.get("actual_buy_qty"))
        if buy_price is None or qty is None or buy_price <= 0 or qty <= 0:
            missing += 1
            continue
        amounts[_seed_bucket_key(r)] += float(buy_price) * float(qty)

    total = sum(amounts.values())
    if total <= 0:
        return []

    def pct(key: str) -> float:
        return round(amounts[key] / total * 100, 1)

    main_pct = pct("main")
    risk_pct = pct("risk")
    held_pct = pct("held")
    lines = [
        "시드 분배(실제매수가×매수수량):",
        f"- 메인 {amounts['main']:,.0f}원 ({main_pct:.1f}%)",
        f"- 위험 {amounts['risk']:,.0f}원 ({risk_pct:.1f}%)",
        f"- 보류 {amounts['held']:,.0f}원 ({held_pct:.1f}%)",
    ]
    if held_pct >= 30:
        lines.append(f"시드 피드백: 보류 비중 {held_pct:.1f}%는 큽니다. 다음에는 보류 종목은 소액 확인매매로 낮추는 쪽이 좋습니다.")
    elif held_pct > 0:
        lines.append(f"시드 피드백: 보류 비중 {held_pct:.1f}%는 승패와 별개로 계속 제한 관리 대상입니다.")
    elif risk_pct >= 70:
        lines.append(f"시드 피드백: 위험 비중 {risk_pct:.1f}%가 높습니다. 메인 후보가 없을 때는 총투입 시드를 줄이는 편이 좋습니다.")
    else:
        lines.append("시드 피드백: 보류 비중은 0%이며, 메인/위험 비중만 관리하면 됩니다.")
    if main_pct == 0 and (risk_pct + held_pct) > 0:
        lines.append("시드 피드백: 메인 비중이 0%라 하루 전체가 위험/보류 쪽으로 쏠렸습니다.")
    if missing:
        lines.append(f"참고: 실제 매수 수량/단가 부족 {missing}건은 시드 분배 계산에서 제외했습니다.")
    return lines


def build_feedback_summary_report(results: list[dict]) -> str:
    """12:00 피드백 마지막 짧은 요약."""
    rows = sorted([dict(x) for x in results], key=_bucket_sort_key)
    if not rows:
        return ""
    held_rows = [r for r in rows if str(r.get("ai_verdict") or "").strip().lower() == "held"]
    wins = sum(1 for r in rows if r.get("outcome") == "승")
    losses = sum(1 for r in rows if r.get("outcome") == "패")
    holds = sum(1 for r in rows if r.get("outcome") == "보류")
    lines = [
        "📌 <b>[12:00 피드백 요약]</b>",
    ]
    flow_line = _feedback_candidate_flow_line(rows)
    if flow_line:
        lines.append(flow_line)
    if held_rows:
        lines.append(f"AI 보류 매매 {len(held_rows)}건 포함 채점")
    lines.append(f"승 {wins} / 패 {losses} / 보류 {holds}")
    seed_lines = _seed_allocation_lines(rows)
    if seed_lines:
        lines.extend(seed_lines)
    lines.append("")
    for r in rows:
        outcome = r.get("outcome") or "보류"
        name = _html(r.get("name", "?"))
        prefix = "보류매매 " if str(r.get("ai_verdict") or "").strip().lower() == "held" else ""
        actual = _fmt_pct(r.get("actual_return_pct"))
        high_gap = (
            f"{float(r.get('high_miss_amount') or 0):+,.0f}원 ({-float(r.get('high_miss_pct') or 0):+.2f}%)"
            if r.get("high_miss_pct") is not None
            else "보류"
        )
        lines.append(f"- {prefix}{name}: {outcome} | 실제 {actual} | 고가 대비 {high_gap}")
    return "\n".join(lines)


def get_recent_learnings(days: int = 7) -> str:
    """
    최근 N일간 학습 보고서의 핵심 교훈 모음.
    스크리너/AI 프롬프트에 주입해서 과거 실수를 반복하지 않도록.
    """
    _ensure_tables()
    session = SessionLocal()
    try:
        since = (_kst_today() - timedelta(days=days)).isoformat()
        rows = (
            session.query(LearningReport)
            .filter(LearningReport.report_date >= since)
            .order_by(LearningReport.report_date.desc())
            .limit(7)
            .all()
        )

        if not rows:
            return ""

        lines = []
        for lr in rows:
            lines.append(
                f"[{lr.report_date}] {lr.wins}승 {lr.losses}패 (승률{lr.win_rate:.0f}%, 평균{lr.avg_return:+.1f}%)"
            )
            if lr.key_lessons:
                for line in lr.key_lessons.strip().split("\n"):
                    if line.strip():
                        lines.append(f"  {line.strip()}")
        return "\n".join(lines)

    except Exception as e:
        logger.error("학습 교훈 조회 실패: %s", e)
        return ""
    finally:
        session.close()


def get_report(days: int = 7, as_of: datetime | None = None) -> str:
    """기준시각(as_of) 기준 최근 N일 성적표 생성."""
    if as_of is None:
        as_of_utc = datetime.now(timezone.utc)
    elif as_of.tzinfo is None:
        as_of_utc = as_of.replace(tzinfo=timezone.utc)
    else:
        as_of_utc = as_of.astimezone(timezone.utc)
    since_utc = as_of_utc - timedelta(days=days)
    return get_report_for_period(
        since_date=since_utc.date(),
        until_date=as_of_utc.date(),
        as_of=as_of_utc,
        title=f"실매매 성적표 (최근 {days}일 이내 평가 완료)",
        actual_trades=True,
    )


def _fetch_evaluated_rows_in_period(
    session,
    since_date: date,
    until_date: date,
    as_of_utc: datetime,
):
    since_iso = datetime.combine(since_date, datetime.min.time(), tzinfo=timezone.utc).isoformat()
    as_of_iso = as_of_utc.isoformat()
    since_date_iso = since_date.isoformat()
    until_date_iso = until_date.isoformat()
    return (
        session.query(Recommendation)
        .filter(Recommendation.evaluated == 1)
        .filter(
            or_(
                and_(
                    Recommendation.evaluated_at.isnot(None),
                    Recommendation.evaluated_at >= since_iso,
                    Recommendation.evaluated_at <= as_of_iso,
                ),
                and_(
                    Recommendation.evaluated_at.is_(None),
                    Recommendation.rec_date >= since_date_iso,
                    Recommendation.rec_date <= until_date_iso,
                ),
            )
        )
        .order_by(Recommendation.rec_date.desc(), Recommendation.id.desc())
        .all()
    )


def _actual_report_bucket_lines(results: list[dict]) -> list[str]:
    lines: list[str] = []
    for b in ("main", "risk"):
        rows = [r for r in results if _canonical_bucket(r.get("bucket")) == b]
        if not rows:
            continue
        wins = sum(1 for r in rows if r.get("outcome") == "승")
        losses = sum(1 for r in rows if r.get("outcome") == "패")
        holds = sum(1 for r in rows if r.get("outcome") == "보류")
        lines.append(f"- {_bucket_label(b)}: {wins}승/{losses}패" + (f"/{holds}보류" if holds else ""))
    return lines


def _actual_report_missing_reason(row: dict) -> str:
    if not row.get("actual_buy_price") and not row.get("actual_sell_price"):
        return "매수/매도 미확인"
    if not row.get("actual_buy_price"):
        return "매수 미확인"
    if not row.get("actual_sell_price"):
        return "매도 미확인"
    return "채점 보류"


def _build_actual_trade_report(
    rows,
    since_date: date,
    until_date: date,
    as_of_utc: datetime,
    title: str,
) -> str:
    """실제 BUY/SELL 체결 기준 report."""
    results = [_recommendation_to_feedback_result_dict(r) for r in rows]
    total = len(results)
    wins = sum(1 for r in results if r.get("outcome") == "승")
    losses = sum(1 for r in results if r.get("outcome") == "패")
    holds = sum(1 for r in results if r.get("outcome") == "보류")
    scored = wins + losses
    win_rate = (wins / scored * 100) if scored else 0.0
    actual_returns = [
        float(r.get("actual_return_pct"))
        for r in results
        if _optional_float(r.get("actual_return_pct")) is not None
    ]
    avg_return = sum(actual_returns) / len(actual_returns) if actual_returns else 0.0
    hit_t1 = sum(1 for r in results if r.get("hit_target1"))
    hit_stop = sum(1 for r in results if r.get("hit_stop"))

    lines = [
        f"📊 <b>{_html(title)}</b>\n",
        "기준: 승패/수익률은 실제 매수·매도 체결가 기준. 실제 매도 전 -5% 터치가 있으면 패.\n",
        "참고: 고가/+3%/-5%는 추천 평가구간 기준 보조 지표입니다.\n",
        f"대상 기간: {since_date.isoformat()} ~ {until_date.isoformat()}",
        f"조회 기준시각: {as_of_utc.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"전체 {total}건 | 채점 {scored}건 | 승 {wins} | 패 {losses} | 보류 {holds} | 승률 {win_rate:.0f}%",
        f"평균 실제 수익률: {avg_return:+.2f}%",
        f"+3% 목표 도달(참고): {hit_t1}건 ({hit_t1/total*100:.0f}%)",
        f"-5% 손절 터치(참고): {hit_stop}건 ({hit_stop/total*100:.0f}%)",
    ]
    bucket_lines = _actual_report_bucket_lines(results)
    if bucket_lines:
        lines.append("버킷별 실매매 성과:")
        lines.extend(bucket_lines)
    lines.extend(["", "<b>종목별 상세:</b>"])

    for r in sorted(results, key=lambda x: (str(x.get("rec_date") or ""), str(x.get("name") or "")), reverse=True):
        outcome = r.get("outcome") or "보류"
        icon = {"승": "✅", "패": "❌", "보류": "⏸"}.get(outcome, "⏸")
        bucket_label = _bucket_label(r.get("bucket"))
        tag = f"[{bucket_label}]" if bucket_label else ""
        market_tag = _html(r.get("market_tag") or "[KRX]")
        name = _html(r.get("name") or "?")
        rec_date = _html(str(r.get("rec_date") or "")[:10])
        buy = _optional_float(r.get("actual_buy_price"))
        sell = _optional_float(r.get("actual_sell_price"))
        ret = _optional_float(r.get("actual_return_pct"))
        high = _optional_float(r.get("t1_marks"))
        if buy is not None and sell is not None and ret is not None:
            trade_line = f"매수 {buy:,.0f}→매도 {sell:,.0f} ({ret:+.1f}%)"
        else:
            parts = []
            parts.append(f"매수 {buy:,.0f}" if buy is not None else "매수 미확인")
            parts.append(f"매도 {sell:,.0f}" if sell is not None else "매도 미확인")
            trade_line = " / ".join(parts)
        high_line = f" | 평가고가 {high:,.0f}" if high is not None else ""
        stop_line = " | 매도 전 -5% 터치" if r.get("stop_touched_before_sell") else ""
        lines.append(
            f"  {icon} {rec_date} {_html(tag)} {market_tag} {name} | "
            f"{trade_line}{high_line}{stop_line} [{_html(outcome)}]"
        )
        if outcome == "보류":
            lines.append(f"     - 보류 사유: {_html(_actual_report_missing_reason(r))}")

    return "\n".join(lines)


def get_report_for_period(
    since_date: date,
    until_date: date,
    *,
    as_of: datetime | None = None,
    title: str = "백테스트 성적표",
    actual_trades: bool = False,
) -> str:
    """지정 기간(추천일 기준) 평가 완료 성적표 생성."""
    _ensure_tables()
    session = SessionLocal()
    try:
        if as_of is None:
            as_of_utc = datetime.now(timezone.utc)
        elif as_of.tzinfo is None:
            as_of_utc = as_of.replace(tzinfo=timezone.utc)
        else:
            as_of_utc = as_of.astimezone(timezone.utc)

        rows = _fetch_evaluated_rows_in_period(session, since_date, until_date, as_of_utc)

        if not rows:
            return (
                f"{since_date.isoformat()} ~ {until_date.isoformat()} 구간에 "
                "평가 완료된 추천 기록이 없습니다. (보통 추천 다음날 12:00에 평가됩니다)"
            )
        if actual_trades:
            return _build_actual_trade_report(rows, since_date, until_date, as_of_utc, title)

        total = len(rows)
        wins = sum(1 for r in rows if _row_backtest_outcome(r) == "승")
        losses = sum(1 for r in rows if _row_backtest_outcome(r) == "패")
        holds = total - wins - losses
        win_rate = (wins / total * 100) if total else 0
        valid_returns = _row_backtest_returns(rows)
        avg_return = sum(valid_returns) / len(valid_returns) if valid_returns else 0.0
        hit_t1 = sum(1 for r in rows if r.t1_hit_target1)
        hit_stop = sum(1 for r in rows if r.t1_hit_stop)

        lines = [
            f"📊 <b>{_html(title)}</b>\n",
            "기준: 수익률/승패는 T+1 평가구간 고가(NXT 08:00~08:10, KRX 09:00~09:10), -5% 터치는 10시까지 리스크 참고\n",
            f"대상 기간: {since_date.isoformat()} ~ {until_date.isoformat()}",
            f"조회 기준시각: {as_of_utc.strftime('%Y-%m-%d %H:%M:%S UTC')}",
            f"전체 {total}건 | 승 {wins} | 패 {losses}" + (f" | 보류 {holds}" if holds else "") + f" | 승률 {win_rate:.0f}%",
            f"평균 수익률: {avg_return:+.2f}%",
            f"+3% 목표 도달: {hit_t1}건 ({hit_t1/total*100:.0f}%)",
            f"-5% 손절 터치: {hit_stop}건 ({hit_stop/total*100:.0f}%)",
        ]
        bucket_lines, _ = _bucket_outcome_counts_from_rows(rows)
        if bucket_lines:
            lines.append("버킷별 성과:")
            lines.extend(bucket_lines)
        lines.extend([
            "",
            "<b>종목별 상세:</b>",
        ])

        for r in rows:
            ret = _row_backtest_return_pct(r)
            outcome = _row_backtest_outcome(r)
            icon = {"승": "✅", "패": "❌", "보류": "⏸"}.get(outcome, "⏸")
            bucket_label = _bucket_label(r.bucket)
            tag = f"[{bucket_label}]" if bucket_label else ""
            show = float(r.t1_marks_price) if r.t1_marks_price is not None else (r.t1_open or 0)
            ret_text = f"{ret:+.1f}%" if ret is not None else "보류"
            lines.append(
                f"  {icon} {r.rec_date} {_html(tag)} {_html(_market_tag_from_trading_hours_json(r.trading_hours_json, r.stock_code))} "
                f"{_html(r.stock_name)} | 진입가 {r.entry_price:,.0f}→{show:,.0f} ({ret_text}) [{outcome}]"
            )

        return "\n".join(lines)

    except Exception as e:
        logger.error("성적표 생성 실패: %s", e)
        return "성적표 생성 중 오류 발생"
    finally:
        session.close()


def get_period_outcome_stats(
    since_date: date,
    until_date: date,
    *,
    as_of: datetime | None = None,
) -> dict:
    """지정 기간의 승/패 확률 및 평균 수익률 통계."""
    _ensure_tables()
    session = SessionLocal()
    try:
        if as_of is None:
            as_of_utc = datetime.now(timezone.utc)
        elif as_of.tzinfo is None:
            as_of_utc = as_of.replace(tzinfo=timezone.utc)
        else:
            as_of_utc = as_of.astimezone(timezone.utc)
        rows = _fetch_evaluated_rows_in_period(session, since_date, until_date, as_of_utc)
        total = len(rows)
        if total == 0:
            return {
                "since_date": since_date.isoformat(),
                "until_date": until_date.isoformat(),
                "total": 0,
                "wins": 0,
                "losses": 0,
                "holds": 0,
                "liquidations": 0,
                "stop_touches": 0,
                "avg_return": 0.0,
                "win_rate": 0.0,
                "loss_rate": 0.0,
                "liquidation_rate": 0.0,
                "stop_touch_rate": 0.0,
                "by_bucket": {},
            }
        wins = sum(1 for r in rows if _row_backtest_outcome(r) == "승")
        losses = sum(1 for r in rows if _row_backtest_outcome(r) == "패")
        holds = total - wins - losses
        stop_touches = sum(1 for r in rows if r.t1_hit_stop)
        valid_returns = _row_backtest_returns(rows)
        avg_return = sum(valid_returns) / len(valid_returns) if valid_returns else 0.0
        _, by_bucket = _bucket_outcome_counts_from_rows(rows)
        return {
            "since_date": since_date.isoformat(),
            "until_date": until_date.isoformat(),
            "total": total,
            "wins": wins,
            "losses": losses,
            "holds": holds,
            "liquidations": 0,
            "stop_touches": stop_touches,
            "avg_return": round(avg_return, 2),
            "win_rate": round(wins / total * 100, 1),
            "loss_rate": round(losses / total * 100, 1),
            "liquidation_rate": 0.0,
            "stop_touch_rate": round(stop_touches / total * 100, 1),
            "by_bucket": by_bucket,
        }
    except Exception as e:
        logger.error("get_period_outcome_stats 실패: %s", e)
        return {
            "since_date": since_date.isoformat(),
            "until_date": until_date.isoformat(),
            "total": 0,
            "wins": 0,
            "losses": 0,
            "holds": 0,
            "liquidations": 0,
            "stop_touches": 0,
            "avg_return": 0.0,
            "win_rate": 0.0,
            "loss_rate": 0.0,
            "liquidation_rate": 0.0,
            "stop_touch_rate": 0.0,
            "by_bucket": {},
        }
    finally:
        session.close()


def get_outcome_stats_by_rec_date_range(since_iso: str, until_iso: str) -> dict:
    """
    추천일(rec_date)이 since_iso ~ until_iso(포함)에 들어가고 evaluated=1인 행만 집계.
    rec_date에 시각이 붙은 저장 형식이면 앞 10자(YYYY-MM-DD)만 비교한다.
    """
    _ensure_tables()
    since_s = str(since_iso)[:10]
    until_s = str(until_iso)[:10]
    session = SessionLocal()
    try:
        dkey = func.substr(Recommendation.rec_date, 1, 10)
        rows = (
            session.query(Recommendation)
            .filter(
                Recommendation.evaluated == 1,
                dkey >= since_s,
                dkey <= until_s,
            )
            .order_by(Recommendation.rec_date.asc(), Recommendation.id.asc())
            .all()
        )
        total = len(rows)
        if total == 0:
            return {
                "since_date": since_s,
                "until_date": until_s,
                "total": 0,
                "wins": 0,
                "losses": 0,
                "holds": 0,
                "liquidations": 0,
                "stop_touches": 0,
                "avg_return": 0.0,
                "win_rate": 0.0,
                "loss_rate": 0.0,
                "liquidation_rate": 0.0,
                "stop_touch_rate": 0.0,
                "by_bucket": {},
            }
        wins = sum(1 for r in rows if _row_backtest_outcome(r) == "승")
        losses = sum(1 for r in rows if _row_backtest_outcome(r) == "패")
        holds = total - wins - losses
        stop_touches = sum(1 for r in rows if r.t1_hit_stop)
        valid_returns = _row_backtest_returns(rows)
        avg_return = sum(valid_returns) / len(valid_returns) if valid_returns else 0.0
        _, by_bucket = _bucket_outcome_counts_from_rows(rows)
        return {
            "since_date": since_s,
            "until_date": until_s,
            "total": total,
            "wins": wins,
            "losses": losses,
            "holds": holds,
            "liquidations": 0,
            "stop_touches": stop_touches,
            "avg_return": round(avg_return, 2),
            "win_rate": round(wins / total * 100, 1),
            "loss_rate": round(losses / total * 100, 1),
            "liquidation_rate": 0.0,
            "stop_touch_rate": round(stop_touches / total * 100, 1),
            "by_bucket": by_bucket,
        }
    except Exception as e:
        logger.error("get_outcome_stats_by_rec_date_range 실패: %s", e)
        return {
            "since_date": since_s,
            "until_date": until_s,
            "total": 0,
            "wins": 0,
            "losses": 0,
            "holds": 0,
            "liquidations": 0,
            "stop_touches": 0,
            "avg_return": 0.0,
            "win_rate": 0.0,
            "loss_rate": 0.0,
            "liquidation_rate": 0.0,
            "stop_touch_rate": 0.0,
            "by_bucket": {},
        }
    finally:
        session.close()


def generate_monthly_ai_report(
    since_date: date,
    until_date: date,
    *,
    as_of: datetime | None = None,
) -> str | None:
    """월간 성과를 쉬운 말로 설명하는 AI 보고서 생성."""
    _ensure_tables()
    session = SessionLocal()
    try:
        if as_of is None:
            as_of_utc = datetime.now(timezone.utc)
        elif as_of.tzinfo is None:
            as_of_utc = as_of.replace(tzinfo=timezone.utc)
        else:
            as_of_utc = as_of.astimezone(timezone.utc)
        rows = _fetch_evaluated_rows_in_period(session, since_date, until_date, as_of_utc)
        if not rows:
            return None
        stats = get_period_outcome_stats(since_date, until_date, as_of=as_of_utc)
        sample_lines = []
        for r in rows[:25]:
            ret = float(r.t1_return_pct or 0)
            outcome = _result_outcome(ret, r.t1_hit_stop)
            sample_lines.append(
                f"- {r.rec_date} {r.stock_name} [{r.bucket}] {ret:+.2f}% ({outcome}) "
                f"| RSI {float(r.rsi or 0):.1f} | 거래량배율 {float(r.volume_ratio or 0):.2f}"
            )

        from news.summarizer import call_ai

        prompt = f"""아래는 SORI 월간 성과 데이터다.
기간: {since_date.isoformat()} ~ {until_date.isoformat()}
총 {stats['total']}건, 승 {stats['wins']}건, 패 {stats['losses']}건, -5% 터치 {stats.get('stop_touches', 0)}건
평균 수익률 {stats['avg_return']:+.2f}%
승률 {stats['win_rate']:.1f}%, 패 비율 {stats['loss_rate']:.1f}%, -5% 터치 비율 {stats.get('stop_touch_rate', 0.0):.1f}%
버킷별 집계: {json.dumps(stats.get('by_bucket', {}), ensure_ascii=False)}

샘플 종목 성과:
{chr(10).join(sample_lines)}

요청:
1) 비전문가가 읽어도 이해되게 쉬운 단어로 설명.
2) 아래 형식을 꼭 지켜 작성.
   - 월간 한줄 요약
   - 잘된 점 3가지
   - 아쉬운 점 3가지
   - 다음 달 개선안 5가지(숫자 기준 포함)
   - 종목 추천 알고리즘 피드백(아주 자세히)
   - 리스크 체크리스트 5가지
3) 어려운 용어를 쓰면 바로 옆에 쉬운 뜻을 붙여라.
4) 과장하지 말고 데이터 기반으로만 작성."""

        report = call_ai(
            "너는 초보 투자자에게 월간 리포트를 쉽게 설명하는 분석가다. 한국어로만 답해.",
            prompt,
            max_tokens=2600,
        )
        return report or None
    except Exception as e:
        logger.error("generate_monthly_ai_report 실패: %s", e)
        return None
    finally:
        session.close()


def get_recommendations_by_date(dt: date, *, include_held: bool = False) -> list[dict]:
    """특정 날짜의 추천 종목 목록 조회. 기본은 AI 승인 추천만 반환한다."""
    _ensure_tables()
    session = SessionLocal()
    try:
        rows = (
            session.query(Recommendation)
            .filter(Recommendation.rec_date == dt.isoformat())
            .all()
        )
        if not include_held:
            rows = [r for r in rows if _is_approved_row(r)]
        return [
            {
                "code": _norm_stk_cd(str(r.stock_code or "")),
                "stock_code": _norm_stk_cd(str(r.stock_code or "")),
                "name": r.stock_name,
                "theme": r.theme or "",
                "entry": float(r.entry_price or 0),
                "bucket": r.bucket or "",
                "market_tag": _market_tag_from_trading_hours_json(r.trading_hours_json, r.stock_code),
                "ai_verdict": r.ai_verdict or "approved",
                "ai_hold_reason": r.ai_hold_reason or "",
            }
            for r in rows
        ]
    except Exception:
        return []
    finally:
        session.close()


def get_adaptive_weight_adjustments(lookback: int = 40) -> dict:
    """
    최근 성과를 바탕으로 점수표 가중치를 미세 보정한다.
    반환값 예:
      {
        "news": 1.05, "flow": 1.10, "quant": 0.95, "theme": 1.00,
        "sample": 37
      }
    """
    _ensure_tables()
    session = SessionLocal()
    try:
        rows = (
            session.query(Recommendation)
            .filter(
                Recommendation.evaluated == 1,
                Recommendation.t1_return_pct.isnot(None),
            )
            .order_by(Recommendation.id.desc())
            .limit(max(10, lookback))
            .all()
        )
        return _calc_adaptive_from_rows(rows)
    except Exception as e:
        logger.warning("adaptive weight 계산 실패: %s", e)
        return {"news": 1.0, "flow": 1.0, "quant": 1.0, "theme": 1.0, "sample": 0}
    finally:
        session.close()


def get_blended_adaptive_weight_adjustments(
    lookback: int = 40,
    learn_weight: float = 0.25,
) -> dict | None:
    """
    최근 평가 기반 적응 가중치를 score_stock에 넘기기 전에 중립(1.0)과 블렌드한다.
    learn_weight=0.25 → raw 추정 25% + 중립 75% (하루치 가중치 급변 완화).
    표본 4건 미만이면 None → score_stock은 기존과 동일(가중치 미적용).
    """
    raw = get_adaptive_weight_adjustments(lookback=lookback)
    n = int(raw.get("sample", 0) or 0)
    if n < 4:
        return None
    lw = max(0.0, min(1.0, float(learn_weight)))
    out: dict = {"sample": n}
    for k in ("news", "flow", "quant", "theme"):
        v = float(raw.get(k, 1.0) or 1.0)
        out[k] = (1.0 - lw) * 1.0 + lw * v
    return out


def _calc_adaptive_from_rows(rows: list) -> dict:
    if len(rows) < 4:
        return {"news": 1.0, "flow": 1.0, "quant": 1.0, "theme": 1.0, "sample": len(rows)}

    wins = [r for r in rows if (r.t1_return_pct or 0) > 0]
    losses = [r for r in rows if (r.t1_return_pct or 0) <= 0]
    if not wins or not losses:
        # 한쪽 결과만 있는 구간도 학습 가능하도록, 수익률 순위 상/하위 반반으로 의사 라벨링.
        ranked = sorted(rows, key=lambda x: float(x.t1_return_pct or 0), reverse=True)
        mid = max(1, len(ranked) // 2)
        wins = ranked[:mid]
        losses = ranked[mid:]
        if not wins or not losses:
            return {"news": 1.0, "flow": 1.0, "quant": 1.0, "theme": 1.0, "sample": len(rows)}

    def _avg(items, getter):
        vals = [getter(x) for x in items]
        return (sum(vals) / len(vals)) if vals else 0.0

    news_delta = _avg(wins, lambda x: len(json.loads(x.news_issues or "[]"))) - _avg(losses, lambda x: len(json.loads(x.news_issues or "[]")))
    flow_delta = _avg(wins, lambda x: (x.volume_ratio or 0) + ((x.inv_foreign or 0) > 0) + ((x.inv_inst or 0) > 0)) - _avg(losses, lambda x: (x.volume_ratio or 0) + ((x.inv_foreign or 0) > 0) + ((x.inv_inst or 0) > 0))
    quant_delta = _avg(wins, lambda x: abs((x.rsi or 50) - 55)) - _avg(losses, lambda x: abs((x.rsi or 50) - 55))
    theme_delta = _avg(wins, lambda x: x.catchup_gap or 0) - _avg(losses, lambda x: x.catchup_gap or 0)

    def _to_factor(delta, scale):
        raw = 1.0 + (delta / scale if scale else 0.0)
        # 표본이 적을수록 보정폭을 좁혀 과적합을 방지한다.
        band = min(0.15, 0.04 + len(rows) * 0.01)  # n=4 -> +-0.08, n>=11 -> +-0.15
        return max(1.0 - band, min(1.0 + band, raw))

    return {
        "news": _to_factor(news_delta, 10.0),
        "flow": _to_factor(flow_delta, 12.0),
        "quant": _to_factor(-quant_delta, 25.0),
        "theme": _to_factor(theme_delta, 10.0),
        "sample": len(rows),
    }


def get_adaptive_weight_adjustments_by_days(days: int = 7) -> dict:
    """최근 N일 평가 데이터만으로 가중치 계산."""
    _ensure_tables()
    session = SessionLocal()
    try:
        since = (_kst_today() - timedelta(days=max(1, days))).isoformat()
        rows = (
            session.query(Recommendation)
            .filter(
                Recommendation.evaluated == 1,
                Recommendation.t1_return_pct.isnot(None),
                Recommendation.rec_date >= since,
            )
            .order_by(Recommendation.id.desc())
            .all()
        )
        return _calc_adaptive_from_rows(rows)
    except Exception as e:
        logger.warning("adaptive weight(days) 계산 실패: %s", e)
        return {"news": 1.0, "flow": 1.0, "quant": 1.0, "theme": 1.0, "sample": 0}
    finally:
        session.close()
