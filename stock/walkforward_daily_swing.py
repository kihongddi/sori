# stock/walkforward_daily_swing.py
# 매 거래일 '15시 추천 한 번'을 가정한 워크포워드: JSON(있으면) → 없으면 일봉 모멘텀 후보 + screen_stocks(as_of).

from __future__ import annotations

import json
import logging
import math
import os
import time
from copy import deepcopy
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from stock.backtest import _eval_t1_prices_for_rec, _next_weekday, _result_outcome
from stock.data import _norm_stk_cd, get_ohlcv_as_of
from stock.screener import screen_stocks
from news.scheduler_state import load_daily_recommendations
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.stock.walkforward_daily_swing")


def json_sanitize(x: Any) -> Any:
    """JSON 직렬화 가능한 형태로 정리(보고서용)."""
    if x is None:
        return None
    if isinstance(x, (bool, str)):
        return x
    if isinstance(x, int) and not isinstance(x, bool):
        return x
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            return None
        return float(x)
    if isinstance(x, (date, datetime)):
        return x.isoformat() if hasattr(x, "isoformat") else str(x)
    if isinstance(x, dict):
        return {str(k): json_sanitize(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [json_sanitize(v) for v in x]
    try:
        import numpy as np

        if isinstance(x, (np.integer,)):
            return int(x)
        if isinstance(x, (np.floating,)):
            v = float(x)
            return None if math.isnan(v) or math.isinf(v) else v
        if isinstance(x, np.ndarray):
            return json_sanitize(x.tolist())
    except Exception:
        pass
    return str(x)


def ohlcv_tail_as_dicts(code: str, as_of: date, *, lookback: int = 90, tail: int = 8) -> list[dict]:
    """as_of 이전까지 잘린 일봉 꼬리 tail개를 표·JSON용 dict 목록으로."""
    df = get_ohlcv_as_of(_norm_stk_cd(code), as_of, lookback=lookback)
    if df is None or df.empty:
        return []
    tail_df = df.tail(max(1, tail))
    out: list[dict] = []
    for idx, row in tail_df.iterrows():
        d = pd.Timestamp(idx).date().isoformat()
        out.append(
            {
                "date": d,
                "Open": float(row["Open"]),
                "High": float(row["High"]),
                "Low": float(row["Low"]),
                "Close": float(row["Close"]),
                "Volume": float(row["Volume"]),
            }
        )
    return out


def iter_krx_market_days(since: date, until: date):
    d = since
    while d <= until:
        if is_market_day(datetime.combine(d, datetime.min.time())):
            yield d
        d += timedelta(days=1)


@lru_cache(maxsize=1)
def krx_marcap_universe(n: int = 200) -> tuple[str, ...]:
    """시총 상위 종목 코드(6자리). FDR 실패 시 소수 대형주로 폴백."""
    try:
        import FinanceDataReader as fdr

        df = fdr.StockListing("KRX-MARCAP")
        codes = df.nlargest(n * 2, "Marcap")["Code"].astype(str).str.zfill(6).tolist()[:n]
        return tuple(codes)
    except Exception as e:
        logger.warning("KRX-MARCAP 로드 실패: %s — 기본 유니버스", e)
        return ("005930", "000660", "373220", "207940", "005380", "035420", "000270", "035720")


def build_momentum_candidates_for_date(
    as_of: date,
    universe: tuple[str, ...],
    *,
    min_change_pct: float = 2.0,
    max_candidates: int = 45,
    max_scan: int = 140,
    diagnostics: bool = False,
) -> tuple[list[dict], dict | None]:
    """전일 종가 대비 as_of 종가 상승률이 min_change_pct 이상인 종목(스캔 상한 있음). diagnostics 시 스캔 전수 로그."""
    out: list[dict] = []
    diag: dict | None = (
        {
            "rule": "prev_close_to_asof_close_pct",
            "min_change_pct": min_change_pct,
            "max_scan": max_scan,
            "max_candidates": max_candidates,
            "as_of": as_of.isoformat(),
            "scanned": [],
        }
        if diagnostics
        else None
    )
    for code in universe[:max_scan]:
        df = get_ohlcv_as_of(code, as_of, lookback=80)
        if df is None or len(df) < 2:
            if diag is not None:
                diag["scanned"].append(
                    {"code": code, "result": "insufficient_bars", "bars": 0 if df is None else len(df)}
                )
            continue
        ts = df.index[-1]
        last_d = pd.Timestamp(ts).date()
        if last_d != as_of:
            if diag is not None:
                diag["scanned"].append(
                    {
                        "code": code,
                        "result": "last_bar_not_as_of",
                        "last_bar_date": last_d.isoformat(),
                        "expected": as_of.isoformat(),
                    }
                )
            continue
        prev_close = float(df.iloc[-2]["Close"])
        last = df.iloc[-1]
        close_d = float(last["Close"])
        if prev_close <= 0:
            if diag is not None:
                diag["scanned"].append({"code": code, "result": "bad_prev_close", "prev_close": prev_close})
            continue
        pch = (close_d - prev_close) / prev_close * 100.0
        if pch < min_change_pct:
            if diag is not None:
                diag["scanned"].append(
                    {
                        "code": code,
                        "result": "below_threshold",
                        "prev_close": prev_close,
                        "as_of_close": close_d,
                        "pct_vs_prev_close": round(pch, 4),
                    }
                )
            continue
        rec = {
            "stock_code": code,
            "name": str(code),
            "theme": "모멘텀",
            "theme_diff": 3.0,
            "theme_score": 0.0,
            "theme_rank": 0,
            "stock_diff": round(pch, 2),
            "_momentum": {
                "prev_close": prev_close,
                "as_of_close": close_d,
                "pct_vs_prev_close": round(pch, 4),
            },
        }
        out.append(rec)
        if diag is not None:
            diag["scanned"].append(
                {
                    "code": code,
                    "result": "candidate",
                    "prev_close": prev_close,
                    "as_of_close": close_d,
                    "pct_vs_prev_close": round(pch, 4),
                }
            )
        if len(out) >= max_candidates:
            break
    out.sort(key=lambda x: x.get("stock_diff", 0), reverse=True)
    return out, diag


def picks_from_daily_json(store: dict, d: date) -> list[dict] | None:
    block = store.get(d.isoformat())
    if not block:
        return None
    items = block.get("items") or []
    if not items:
        return None
    return list(items)


def _entry_for_pick(item: dict, d: date, source: str) -> float:
    v = float(
        item.get("entry_price_locked")
        or item.get("current_price")
        or item.get("close_price")
        or 0
    )
    if v > 0:
        return v
    if source != "json":
        code = _norm_stk_cd(str(item.get("stock_code") or ""))
        if code:
            df = get_ohlcv_as_of(code, d, lookback=20)
            if df is not None and not df.empty:
                return float(df.iloc[-1]["Close"])
    return 0.0


def simulate_trading_day(
    d: date,
    *,
    json_store: dict,
    universe: tuple[str, ...],
    mode: str = "merged",
) -> tuple[list[dict], str, dict]:
    """
    한 거래일 d에 대해 '그날 추천' 후보를 만들고 T+1 채점까지 수행.
    반환: (행 목록, 소스 태그, 일별 메타)
    """
    picks: list[dict] = []
    src = "empty"
    day_meta: dict[str, Any] = {"rec_date": d.isoformat(), "json_block": None, "screen_meta": None}

    json_block = json_store.get(d.isoformat()) if isinstance(json_store, dict) else None
    if json_block:
        day_meta["json_block"] = {
            "created_at": json_block.get("created_at"),
            "item_count": len(json_block.get("items") or []),
        }

    buckets: dict | None = None
    mom_diag: dict | None = None

    if mode in ("merged", "json_only"):
        jp = picks_from_daily_json(json_store, d)
        if jp:
            picks = jp
            src = "json"

    if not picks and mode in ("merged", "screen_only"):
        cand, mom_diag = build_momentum_candidates_for_date(
            d, universe, diagnostics=True
        )
        day_meta["momentum_diagnostics"] = mom_diag
        if cand:
            buckets = screen_stocks(
                cand,
                main_top_n=5,
                high_risk_top_n=3,
                as_of=d,
                use_adaptive_weights=False,
            )
            picks = (buckets.get("main") or [])[:5] + (buckets.get("high_risk") or [])[:3]
            src = "screen"
            day_meta["screen_meta"] = {
                "momentum_diagnostics": mom_diag,
                "bucket_counts": {
                    "main": len(buckets.get("main") or []),
                    "high_risk": len(buckets.get("high_risk") or []),
                    "ultra_high_risk": len(buckets.get("ultra_high_risk") or []),
                    "filtered_out": len(buckets.get("filtered_out") or []),
                },
                "picked_cap": {"main_top": 5, "high_risk_top": 3},
                "picked_n": len(picks),
                "screen_stocks_kwargs": {
                    "as_of": d.isoformat(),
                    "use_adaptive_weights": False,
                    "main_top_n": 5,
                    "high_risk_top_n": 3,
                },
                "filtered_out_sample": json_sanitize((buckets.get("filtered_out") or [])[:20]),
            }

    if not picks:
        return [], "empty", day_meta

    eval_d = _next_weekday(d)
    rows: list[dict] = []
    for item in picks:
        code = _norm_stk_cd(str(item.get("stock_code") or ""))
        raw_pick = json_sanitize(deepcopy(item))
        if not code:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": "",
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "no_stock_code",
                    "detail": {"pick_snapshot": raw_pick, "day_meta": day_meta},
                }
            )
            continue
        entry = _entry_for_pick(item, d, src)
        entry_trace = {
            "final_entry_price": entry,
            "from_entry_price_locked": item.get("entry_price_locked"),
            "from_current_price": item.get("current_price"),
            "from_close_price": item.get("close_price"),
            "source_tag": src,
        }
        if entry <= 0:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "no_entry",
                    "detail": {
                        "pick_snapshot": raw_pick,
                        "entry_trace": entry_trace,
                        "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=8),
                        "eval_date": eval_d.isoformat(),
                        "day_meta": day_meta,
                    },
                }
            )
            continue
        rec = SimpleNamespace(
            stock_code=code,
            stock_name=str(item.get("name") or code),
            entry_price=entry,
            rec_date=d.isoformat(),
        )
        ev = _eval_t1_prices_for_rec(rec, eval_d, d.isoformat(), ohlcv_as_of=eval_d)
        if not ev:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "t1_eval_none",
                    "detail": {
                        "pick_snapshot": raw_pick,
                        "entry_trace": entry_trace,
                        "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=8),
                        "ohlcv_eval_tail": ohlcv_tail_as_dicts(code, eval_d, tail=5),
                        "eval_date": eval_d.isoformat(),
                        "day_meta": day_meta,
                    },
                }
            )
            continue
        oc = ev.get("outcome") or _result_outcome(ev.get("t1_return"), ev.get("hit_stop"))
        detail = {
            "eval_date": eval_d.isoformat(),
            "pick_snapshot": raw_pick,
            "entry_trace": entry_trace,
            "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=10),
            "ohlcv_eval_tail": ohlcv_tail_as_dicts(code, eval_d, tail=10),
            "t1_eval": json_sanitize(dict(ev)),
            "t1_rule_note": (
                "T+1 09:00~10:00 분봉 우선, 실패 시 일봉 fallback; "
                "진입가=추천일 entry; +5% 한 번 터치 시 승, -5% 저가 시 청산 등 stock.backtest._eval_t1_prices_for_rec"
            ),
            "day_meta": day_meta,
        }
        rows.append(
            {
                "rec_date": d.isoformat(),
                "stock_code": code,
                "stock_name": str(item.get("name") or code),
                "bucket": str(item.get("bucket") or ""),
                "source": src,
                "outcome": oc,
                "return_pct": float(ev.get("t1_return") or 0),
                "hit_stop": int(ev.get("hit_stop") or 0),
                "detail": detail,
            }
        )
    return rows, src, day_meta


def run_daily_swing_walkforward(
    since: date,
    until: date,
    *,
    mode: str = "merged",
    universe_size: int = 200,
    prefer_kiwoom_ohlcv: bool = False,
    kiwoom_min_interval_sec: float = 1.0,
) -> dict[str, Any]:
    """
    워크포워드는 종목·일자마다 일봉을 자주 읽어 키움 ka10081에 연속으로 걸리기 쉽다.
    기본은 환경변수 SORI_WALKFORWARD_OHLCV=pykrx 로 일봉만 키움을 건너뛴다(종료 시 원복).
    키움 일봉을 꼭 쓰려면 prefer_kiwoom_ohlcv=True + kiwoom_min_interval_sec 를 크게.
    """
    prev_ohlcv_env = os.environ.get("SORI_WALKFORWARD_OHLCV")
    saved_ki_interval: float | None = None
    kapi = None
    try:
        try:
            from stock import kiwoom_api as kapi
        except Exception:
            kapi = None
        if kapi is not None and kapi.is_configured():
            saved_ki_interval = kapi.get_rest_call_min_interval()
            kapi.set_rest_call_min_interval(float(kiwoom_min_interval_sec))

        if not prefer_kiwoom_ohlcv:
            os.environ["SORI_WALKFORWARD_OHLCV"] = "pykrx"
            logger.info(
                "워크포워드: 일봉은 공개 시세(pykrx) 우선 — 키움 일봉(ka10081) 폭주를 피합니다. "
                "키움만 쓰려면 prefer_kiwoom_ohlcv=True."
            )
        else:
            os.environ.pop("SORI_WALKFORWARD_OHLCV", None)
            logger.warning(
                "워크포워드: 키움 일봉 사용 — 요청 제한(429)에 걸리기 쉽습니다. "
                "kiwoom_min_interval_sec를 1.2~2.0초 등으로 올려 보세요."
            )

        json_store = load_daily_recommendations()
        universe = krx_marcap_universe(universe_size)
        all_rows: list[dict] = []
        per_day: list[dict] = []
        for d in iter_krx_market_days(since, until):
            day_rows, tag, day_meta = simulate_trading_day(
                d, json_store=json_store, universe=universe, mode=mode
            )
            per_day.append(
                {
                    "date": d.isoformat(),
                    "source": tag,
                    "n_picks": len(day_rows),
                    "meta": json_sanitize(day_meta),
                }
            )
            all_rows.extend(day_rows)

        judged = [r for r in all_rows if r.get("outcome") in ("승", "패", "청산")]
        total_j = len(judged)
        wins = sum(1 for r in judged if r["outcome"] == "승")
        liq = sum(1 for r in judged if r["outcome"] == "청산")
        losses = total_j - wins - liq
        skips = len(all_rows) - total_j

        ohlcv_mode = "kiwoom_preferred" if prefer_kiwoom_ohlcv else "pykrx_preferred"
        return {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "mode": mode,
            "universe_size": universe_size,
            "prefer_kiwoom_ohlcv": prefer_kiwoom_ohlcv,
            "kiwoom_min_interval_sec": float(kiwoom_min_interval_sec),
            "report": {
                "format_version": "walkforward_daily_swing_detail_v1",
                "daily_recommendations_json": "data/daily_recommendations.json",
                "merged_rule": "거래일마다 JSON 해당 키가 있으면 그 items로 채점; 없으면 모멘텀 후보+screen_stocks(as_of, adaptive_off)",
                "t1_eval_reference": "stock.backtest._eval_t1_prices_for_rec (09:00~10:00 분봉 우선)",
                "next_trading_day": "stock.backtest._next_weekday (토일만 스킵, 공휴일 미반영)",
                "walkforward_ohlcv": ohlcv_mode,
                "SORI_WALKFORWARD_OHLCV": os.environ.get("SORI_WALKFORWARD_OHLCV"),
            },
            "trading_days": len(per_day),
            "picks_total": len(all_rows),
            "judged_total": total_j,
            "wins": wins,
            "losses": losses,
            "liquidations": liq,
            "skips": skips,
            "win_rate_pct": round(wins / total_j * 100, 1) if total_j else 0.0,
            "per_day": per_day,
            "rows": all_rows,
        }
    finally:
        if prev_ohlcv_env is None:
            os.environ.pop("SORI_WALKFORWARD_OHLCV", None)
        else:
            os.environ["SORI_WALKFORWARD_OHLCV"] = prev_ohlcv_env
        if kapi is not None and kapi.is_configured() and saved_ki_interval is not None:
            kapi.set_rest_call_min_interval(saved_ki_interval)


def write_report(payload: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(json_sanitize(payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def render_walkforward_markdown(payload: dict) -> str:
    """사람이 읽는 용도의 상세 마크다운 보고서."""
    lines: list[str] = []
    lines.append("# SORI 일자별 워크포워드 상세 보고서")
    lines.append("")
    lines.append(f"- 기간: **{payload.get('since')}** ~ **{payload.get('until')}**")
    lines.append(f"- 모드: `{payload.get('mode')}`")
    lines.append(f"- 유니버스 크기: {payload.get('universe_size')}")
    lines.append(
        f"- 요약: 거래일 {payload.get('trading_days')}일 / "
        f"픽 {payload.get('picks_total')}건 / 채점 {payload.get('judged_total')}건 / "
        f"승 {payload.get('wins')} 패 {payload.get('losses')} 청산 {payload.get('liquidations')} / "
        f"스킵 {payload.get('skips')} / 승률(채점분모) {payload.get('win_rate_pct')}%"
    )
    rep = payload.get("report") or {}
    lines.append("")
    lines.append("## 판정·데이터 규칙 (고정)")
    for k, v in rep.items():
        lines.append(f"- **{k}**: {v}")
    lines.append("")
    lines.append("## 거래일별 요약 (소스·JSON 메타)")
    lines.append("")
    lines.append("| 날짜 | 소스 | 픽 수 | JSON 생성시각 | 비고 |")
    lines.append("|---|---|---:|---|---|")
    for pd in payload.get("per_day") or []:
        meta = pd.get("meta") or {}
        jb = meta.get("json_block") or {}
        ca = jb.get("created_at") or "-"
        note = ""
        sm = meta.get("screen_meta") or {}
        if sm:
            note = f"스크린 버킷 main={sm.get('bucket_counts',{}).get('main')} …"
        lines.append(f"| {pd.get('date')} | {pd.get('source')} | {pd.get('n_picks')} | {ca} | {note} |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 종목별 전부 (선정 스냅샷 + 일봉 꼬리 + T+1 전수)")
    for row in payload.get("rows") or []:
        lines.append("")
        lines.append(
            f"### {row.get('rec_date')} — {row.get('stock_name', row.get('stock_code', '?'))} "
            f"(`{row.get('stock_code', '')}`) [{row.get('source','')}]"
        )
        lines.append(f"- **버킷**: {row.get('bucket', '-')}")
        lines.append(f"- **결과**: {row.get('outcome')} | **수익률(채점)**: {row.get('return_pct')} | **hit_stop**: {row.get('hit_stop')}")
        if row.get("note"):
            lines.append(f"- **비고**: {row.get('note')}")
        det = row.get("detail") or {}
        if not det:
            lines.append("- *(상세 없음)*")
            continue
        lines.append(f"- **평가일(T+1)**: `{det.get('eval_date')}`")
        et = det.get("entry_trace") or {}
        lines.append("- **진입가 산출**:")
        lines.append(f"  - 최종: `{et.get('final_entry_price')}`")
        for k in ("from_entry_price_locked", "from_current_price", "from_close_price"):
            if et.get(k) is not None:
                lines.append(f"  - {k}: `{et.get(k)}`")
        ps = det.get("pick_snapshot")
        if ps is not None:
            lines.append("- **선정 시점 종목 스냅샷 (스크리너/JSON 원본)**:")
            lines.append("```json")
            lines.append(json.dumps(ps, ensure_ascii=False, indent=2))
            lines.append("```")
        o1 = det.get("ohlcv_rec_tail") or []
        if o1:
            lines.append("- **추천일 기준 일봉 꼬리 (과거→당일, 숫자 그대로)**:")
            lines.append("| date | Open | High | Low | Close | Volume |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for b in o1:
                lines.append(
                    f"| {b.get('date')} | {b.get('Open')} | {b.get('High')} | {b.get('Low')} | "
                    f"{b.get('Close')} | {b.get('Volume')} |"
                )
        o2 = det.get("ohlcv_eval_tail") or []
        if o2:
            lines.append("- **평가일 기준 일봉 꼬리 (맥락용)**:")
            lines.append("| date | Open | High | Low | Close | Volume |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for b in o2:
                lines.append(
                    f"| {b.get('date')} | {b.get('Open')} | {b.get('High')} | {b.get('Low')} | "
                    f"{b.get('Close')} | {b.get('Volume')} |"
                )
        t1 = det.get("t1_eval")
        if t1:
            lines.append("- **T+1 채점 전 필드 (`_eval_t1_prices_for_rec` 반환 전부)**:")
            lines.append("```json")
            lines.append(json.dumps(t1, ensure_ascii=False, indent=2))
            lines.append("```")
        if det.get("t1_rule_note"):
            lines.append(f"- **채점 규칙 메모**: {det.get('t1_rule_note')}")
        dm = det.get("day_meta") or {}
        if dm:
            lines.append("- **그날 공통 메타 (모멘텀 스캔·스크리너 요약 등)**:")
            lines.append("```json")
            lines.append(json.dumps(json_sanitize(dm), ensure_ascii=False, indent=2))
            lines.append("```")
    lines.append("")
    return "\n".join(lines)


def write_markdown_report(payload: dict, path: Path) -> Path:
    """
    utf-8-sig: Windows Word/메모장이 UTF-8로 자동 인식(한글 깨짐 방지).

    Windows에서 대상 .md가 워드 등으로 열려 있으면 덮어쓰기가 PermissionError로 실패한다.
    임시 파일에 쓴 뒤 os.replace로 옮기고, 몇 번 재시도한 뒤에도 안 되면 타임스탬프 붙인 새 파일에 저장한다.
    실제 저장된 경로를 반환한다.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render_walkforward_markdown(payload)
    enc = "utf-8-sig"
    tmp = path.with_name(f".{path.stem}.writing.{os.getpid()}.tmp.md")
    tmp.write_text(text, encoding=enc)
    try:
        for delay in (0, 0.35, 0.7, 1.1, 1.6, 2.2):
            if delay:
                time.sleep(delay)
            try:
                os.replace(tmp, path)
                return path
            except PermissionError:
                continue
        alt = path.with_name(f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}")
        try:
            os.replace(tmp, alt)
        except PermissionError:
            alt.write_text(text, encoding=enc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        logger.warning(
            "워크포워드 MD를 기본 경로에 쓸 수 없어(파일이 다른 프로그램에서 열려 있음 등) 대체 경로에 저장했습니다: %s",
            alt,
        )
        return alt
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
