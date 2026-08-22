# stock/screener.py
# 오버나이트 스윙 종목 스크리너
#
# 단일 버킷 구조 (2026-04-17 개편):
#   테마 2차 수혜주 — 테마는 뜨겁지만 종목은 아직 덜 오른 것 (catch-up 기대)
#
# 안전 필터 (04-17 추가):
#   1. 외국인+기관 순매수 체크
#   2. 종가 > MA5
#   3. RSI < 75
#   4. 상한가(+29%↑) 구간
#   5. 종가베팅 추격매수 구간(+12%↑ 감점, +15%↑ 강제 제외 기본값)
#
# 위험등급(2026-05-22):
#   - main: 최적화 기준상 다음날 09~10시 기대값이 높은 기본 추천
#   - risk: 과열/유동성/수급/기술 위험을 달고 가는 추천
#
# 정렬 기준:
#   수급점수(30%) + catch_up_gap(20%) + 거래대금(25%) + 거래량비율(15%) + 체결강도(10%)
#
# 시간외 거래 가능 시간:
#   일반 종목: 장전 08:00~09:00, 장후 15:40~18:00
#   ETF/ETN:   장후 18:00~20:00 연장 가능
#   관리종목:  시간외 거래 불가

import re
import logging
import os
from datetime import date, datetime, time as dt_time
from zoneinfo import ZoneInfo

from stock.data import (
    get_ohlcv,
    get_ohlcv_as_of,
    _get_naver_integration,
    get_investor_trading_raw,
    get_realtime_price,
    _norm_stk_cd,
)
from news.digest import lookup_stock as lookup_news_digest
from news.news_db import search_company_news, search_news
from stock.strategy_score import score_stock, issues_to_news_texts
from stock.backtest import get_blended_adaptive_weight_adjustments
from stock.overnight_technical import analyze_overnight_setup
from stock.sori_discipline import analyze_entry_discipline
from stock.theme_diversify import select_with_theme_diversify
from stock.filter_audit import build_filter_audit
from stock.v3_engine import (
    V3_ENGINE_NAME,
    V3_GAIN_BAND_MAX_PCT,
    V3_GAIN_BAND_MIN_PCT,
    V3_MAX_REGULAR_PICKS,
    V3_MINIMUM_DAILY_PICKS,
    V3_REGULAR_THRESHOLD,
    V3_STRICT_SHADOW_THRESHOLD,
    V3_WEIGHTS,
    select_live_v3_candidates,
)

_KSTZ = ZoneInfo("Asia/Seoul")

logger = logging.getLogger("sori.stock.screener")

MIN_TRADING_VALUE   = 5_000_000_000    # 50억 이상 (메인 유동성 필터)
HARD_MIN_TRADING_VALUE = int(os.getenv("SCREENER_HARD_MIN_TRADING_VALUE", "3000000000"))
SANGHAN_THRESHOLD   = 29.0             # 상한가 → 전면 제외
MIN_CATCHUP_GAP     = 3.0             # 테마-종목 최소 gap (메인 조건)
MIN_VOLUME_RATIO    = float(os.getenv("SCREENER_MIN_VOLUME_RATIO", "1.5"))
HARD_MIN_VOLUME_RATIO = float(os.getenv("SCREENER_HARD_MIN_VOLUME_RATIO", "0.7"))
MAX_RSI_MAIN        = 75.0             # RSI 이 이상 → 고위험 분류
HIGH_DAILY_GAIN     = 15.0             # 당일 등락률 이 이상 → 고위험 분류
CHASE_AVOID_DAILY_GAIN = float(os.getenv("SCREENER_CHASE_AVOID_DAILY_GAIN", "12.0"))
CHASE_HARD_BLOCK_DAILY_GAIN = float(os.getenv("SCREENER_CHASE_HARD_BLOCK_DAILY_GAIN", "15.0"))
CHASE_RSI_HARD_BLOCK_DAILY_GAIN = float(os.getenv("SCREENER_CHASE_RSI_HARD_BLOCK_DAILY_GAIN", "10.0"))
CHASE_SELECTION_PENALTY = float(os.getenv("SCREENER_CHASE_SELECTION_PENALTY", "35.0"))
CHASE_MAX_WHEN_NO_SAFE = int(os.getenv("SCREENER_CHASE_MAX_WHEN_NO_SAFE", "1"))
TWO_WAY_MAX_RECOMMENDATIONS = 3        # 하루 최대 3종목. 조건이 부족하면 억지로 채우지 않는다.
TWO_WAY_MIN_RECOMMENDATIONS = int(os.getenv("SCREENER_TWO_WAY_MIN_RECOMMENDATIONS", "2"))
TWO_WAY_MIN_MAIN = 0                   # 메인 강제 승격 금지: 없으면 쉬어간다.
TWO_WAY_MAIN_SCORE_THRESHOLD = 66.0    # 종가베팅 기대값 점수 기준
TWO_WAY_MIN_RECOMMEND_SCORE = float(os.getenv("SCREENER_TWO_WAY_MIN_RECOMMEND_SCORE", "18.0"))
TWO_WAY_DIVERSIFICATION_MIN_SCORE = float(os.getenv("SCREENER_DIVERSIFICATION_MIN_SCORE", "45.0"))
TWO_WAY_DIVERSIFICATION_MIN_OVERNIGHT_SCORE = float(os.getenv("SCREENER_DIVERSIFICATION_MIN_OVERNIGHT_SCORE", "50.0"))
TWO_WAY_DIVERSIFICATION_MAX_DAILY_GAIN = float(os.getenv("SCREENER_DIVERSIFICATION_MAX_DAILY_GAIN", "18.0"))
TWO_WAY_MAIN_MAX_DAILY_GAIN = 14.0
TWO_WAY_MAIN_STRONG_SCORE_THRESHOLD = 74.0
TWO_WAY_MAIN_STRONG_MAX_DAILY_GAIN = 18.0
TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE = 60.0
TWO_WAY_MAIN_MIN_VOLUME_RATIO = 1.0
MIXED_V2_ENGINE_NAME = "mixed_v2"
MIXED_V2_MAX_RECOMMENDATIONS = int(os.getenv("SCREENER_MIXED_V2_MAX_RECOMMENDATIONS", "3"))
MIXED_V2_MIN_RECOMMENDATIONS = int(os.getenv("SCREENER_MIXED_V2_MIN_RECOMMENDATIONS", "1"))
MIXED_V2_LEGACY_WEIGHT = float(os.getenv("SCREENER_MIXED_V2_LEGACY_WEIGHT", "0.35"))
MIXED_V2_EDGE_WEIGHT = float(os.getenv("SCREENER_MIXED_V2_EDGE_WEIGHT", "0.65"))
MIXED_V2_MIN_RECOMMEND_SCORE_KRX = float(os.getenv("SCREENER_MIXED_V2_MIN_RECOMMEND_SCORE_KRX", "48.0"))
MIXED_V2_MIN_RECOMMEND_SCORE_NXT = float(os.getenv("SCREENER_MIXED_V2_MIN_RECOMMEND_SCORE_NXT", "46.0"))
MIXED_V2_MAIN_SCORE_THRESHOLD_KRX = float(os.getenv("SCREENER_MIXED_V2_MAIN_SCORE_THRESHOLD_KRX", "57.0"))
MIXED_V2_MAIN_SCORE_THRESHOLD_NXT = float(os.getenv("SCREENER_MIXED_V2_MAIN_SCORE_THRESHOLD_NXT", "54.0"))
MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_KRX = float(os.getenv("SCREENER_MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_KRX", "65.0"))
MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_NXT = float(os.getenv("SCREENER_MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_NXT", "64.0"))
MIXED_V2_MAIN_MAX_DAILY_GAIN_KRX = float(os.getenv("SCREENER_MIXED_V2_MAIN_MAX_DAILY_GAIN_KRX", "14.0"))
MIXED_V2_MAIN_MAX_DAILY_GAIN_NXT = float(os.getenv("SCREENER_MIXED_V2_MAIN_MAX_DAILY_GAIN_NXT", "18.0"))
MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_KRX = float(os.getenv("SCREENER_MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_KRX", "18.0"))
MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_NXT = float(os.getenv("SCREENER_MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_NXT", "24.0"))
MIXED_V2_MIN_EDGE_FOR_MAIN_KRX = float(os.getenv("SCREENER_MIXED_V2_MIN_EDGE_FOR_MAIN_KRX", "50.0"))
MIXED_V2_MIN_EDGE_FOR_MAIN_NXT = float(os.getenv("SCREENER_MIXED_V2_MIN_EDGE_FOR_MAIN_NXT", "48.0"))
MIXED_V2_DAY_GAIN_PENALTY_AFTER_KRX = float(os.getenv("SCREENER_MIXED_V2_DAY_GAIN_PENALTY_AFTER_KRX", "10.0"))
MIXED_V2_DAY_GAIN_PENALTY_AFTER_NXT = float(os.getenv("SCREENER_MIXED_V2_DAY_GAIN_PENALTY_AFTER_NXT", "16.0"))
MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_KRX = float(os.getenv("SCREENER_MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_KRX", "1.2"))
MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_NXT = float(os.getenv("SCREENER_MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_NXT", "0.8"))
MIXED_V2_MAIN_MIN_VOLUME_RATIO_KRX = float(os.getenv("SCREENER_MIXED_V2_MAIN_MIN_VOLUME_RATIO_KRX", "0.9"))
MIXED_V2_MAIN_MIN_VOLUME_RATIO_NXT = float(os.getenv("SCREENER_MIXED_V2_MAIN_MIN_VOLUME_RATIO_NXT", "0.7"))
MIXED_V2_MIN_OVERNIGHT_SCORE_FOR_MAIN = float(os.getenv("SCREENER_MIXED_V2_MIN_OVERNIGHT_SCORE_FOR_MAIN", "45.0"))
MIXED_V2_DIVERSIFICATION_SCORE_RELAX = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_SCORE_RELAX", "22.0"))
MIXED_V2_DIVERSIFICATION_MIN_EDGE_SCORE = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_MIN_EDGE_SCORE", "25.0"))
MIXED_V2_DIVERSIFICATION_MIN_LEGACY_SCORE = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_MIN_LEGACY_SCORE", "35.0"))
MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_KRX = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_KRX", "30.0"))
MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_NXT = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_NXT", "35.0"))
MIXED_V2_DIVERSIFICATION_MIN_VOLUME_RATIO = float(os.getenv("SCREENER_MIXED_V2_DIVERSIFICATION_MIN_VOLUME_RATIO", "0.3"))

_ETF_KEYWORDS = {"ETF", "ETN", "레버리지", "인버스", "TIGER", "KODEX", "ARIRANG", "KINDEX", "KOSEF"}

_FALLBACK_ISSUE_STOPWORDS = {
    "오늘", "관련", "기자", "시장", "증시", "주가", "종목", "뉴스", "속보", "단독",
    "공시", "발표", "확인", "전망", "실적", "상승", "하락", "투자", "분석",
}


def _bounded(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(value or 0.0)))


def _overnight_edge_score(stock: dict) -> dict:
    """
    실제 종가베팅용 선발 점수.

    기존 screen_score는 테마/당일 상승률 기대를 크게 보지만, 이 점수는
    "마감 이후 매수해서 다음 거래일 첫 10분에 팔기 좋은가"를 우선한다.
    """
    overnight_score = _bounded(float(stock.get("overnight_score") or 0.0))
    overnight_verdict = str(stock.get("overnight_verdict") or "")
    day_gain = float(stock.get("stock_diff") or 0.0)
    theme_diff = float(stock.get("theme_diff") or 0.0)
    catchup_gap = float(stock.get("catchup_gap") or 0.0)
    volume_ratio = float(stock.get("volume_ratio20") or 0.0)
    execution_strength = float(stock.get("execution_strength") or 50.0)
    inv_foreign = float(stock.get("inv_foreign") or 0.0)
    inv_inst = float(stock.get("inv_inst") or 0.0)
    above_ma5 = bool(stock.get("above_ma5", True))
    warnings = [str(x) for x in (stock.get("risk_warnings") or []) if str(x).strip()]
    discipline = stock.get("discipline_json") or {}
    levels = discipline.get("levels") if isinstance(discipline, dict) else {}
    flags = discipline.get("flags") if isinstance(discipline, dict) else {}
    if not isinstance(levels, dict):
        levels = {}
    if not isinstance(flags, dict):
        flags = {}

    tech = overnight_score * 0.38

    flow = 0.0
    flow += min(10.0, max(0.0, volume_ratio) / 3.0 * 10.0)
    flow += min(5.0, max(0.0, execution_strength - 50.0) / 70.0 * 5.0)
    if inv_foreign > 0 and inv_inst > 0:
        flow += 5.0
    elif inv_foreign > 0 or inv_inst > 0:
        flow += 2.5
    flow = min(flow, 20.0)

    momentum = 0.0
    if 2.0 <= day_gain <= 12.0:
        momentum += 14.0
    elif 12.0 < day_gain <= 18.0:
        momentum += 10.0
    elif 0.0 <= day_gain < 2.0:
        momentum += 6.0
    elif 18.0 < day_gain <= 25.0:
        momentum += 4.0
    if 0.0 <= catchup_gap <= 8.0:
        momentum += 4.0
    elif catchup_gap > 8.0:
        momentum += 2.0
    elif catchup_gap < -12.0:
        momentum -= 3.0
    momentum = max(0.0, min(momentum, 18.0))

    position = 0.0
    close_position = float(levels.get("close_position_pct") or 50.0)
    upper_wick = float(levels.get("upper_wick_pct") or 0.0)
    breakout = float(levels.get("breakout_pct") or 0.0)
    if close_position >= 70.0:
        position += 5.0
    elif close_position >= 55.0:
        position += 3.0
    if upper_wick <= 1.5:
        position += 4.0
    elif upper_wick <= 3.5:
        position += 2.0
    if breakout >= 0.5:
        position += 4.0
    elif bool(flags.get("needs_breakout")):
        position -= 2.0
    if bool(flags.get("chasing_risk")):
        position -= 3.0
    position = max(0.0, min(position, 12.0))

    theme = min(7.0, max(0.0, theme_diff) / 6.0 * 7.0)

    penalty = 0.0
    if overnight_verdict in ("위험", "보류", "데이터 부족"):
        penalty += 18.0 if overnight_verdict == "위험" else 12.0
    if not above_ma5:
        penalty += 10.0
    if volume_ratio < 0.8:
        penalty += 7.0
    elif volume_ratio < 1.2:
        penalty += 3.0
    if day_gain >= 25.0:
        penalty += 12.0
    elif day_gain >= 20.0:
        penalty += 7.0
    if any("악재" in w or "유상증자" in w or "소송" in w for w in warnings):
        penalty += 12.0
    if upper_wick >= 4.0:
        penalty += 5.0

    total = round(_bounded(tech + flow + momentum + position + theme - penalty), 1)
    notes: list[str] = []
    if overnight_score >= 70:
        notes.append(f"기술엔진 {overnight_score:.0f}점")
    if flow >= 14:
        notes.append(f"거래량/수급 {flow:.0f}점")
    if day_gain >= 20:
        notes.append(f"당일 +{day_gain:.1f}% 과열")
    if penalty:
        notes.append(f"위험 감점 {penalty:.0f}점")

    return {
        "total": total,
        "components": {
            "technical": round(tech, 1),
            "flow": round(flow, 1),
            "momentum": round(momentum, 1),
            "position": round(position, 1),
            "theme": round(theme, 1),
            "penalty": round(penalty, 1),
        },
        "notes": notes,
    }


def _two_way_main_decision(stock: dict, *, min_trading_value: int) -> tuple[bool, str, list[str]]:
    """
    Decide whether a 2-way candidate can be shown as main.

    메인은 실제 종가베팅 점수와 오버나이트 기술엔진이 동시에 좋아야 한다.
    메인이 없으면 억지 승격하지 않고, 조건이 되는 위험 후보만 따로 보낸다.
    """
    score_total = float(stock.get("overnight_edge_score") or stock.get("screen_score") or 0.0)
    stock_gain = float(stock.get("stock_diff") or 0.0)
    above_ma5 = bool(stock.get("above_ma5", True))
    overnight_verdict = str(stock.get("overnight_verdict") or "")
    overnight_score = float(stock.get("overnight_score") or 0.0)
    warnings = [str(x) for x in (stock.get("risk_warnings") or []) if str(x).strip()]
    trading_value = int(stock.get("trading_value") or 0)
    volume_ratio = float(stock.get("volume_ratio20") or 0.0)
    inv_foreign = int(stock.get("inv_foreign") or 0)
    inv_inst = int(stock.get("inv_inst") or 0)

    base_ok = (
        score_total >= TWO_WAY_MAIN_SCORE_THRESHOLD
        and stock_gain <= TWO_WAY_MAIN_MAX_DAILY_GAIN
        and above_ma5
        and trading_value >= int(min_trading_value or 0)
        and volume_ratio >= TWO_WAY_MAIN_MIN_VOLUME_RATIO
        and overnight_verdict in ("종가 진입 적합", "조건부 진입", "양호")
        and overnight_score >= TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE
    )
    if base_ok:
        return True, "basic", ["기본 메인 기준 통과"]

    blockers: list[str] = []
    if bool(stock.get("is_sanghan")) or any("상한가 구간" in w for w in warnings):
        blockers.append("상한가 구간")
    if stock_gain >= 20.0:
        blockers.append(f"당일 +{stock_gain:.1f}% 과열")
    if not above_ma5:
        blockers.append("5일선 이탈")
    if trading_value < int(min_trading_value or 0):
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if volume_ratio < TWO_WAY_MAIN_MIN_VOLUME_RATIO:
        blockers.append(f"거래량 부족 ({volume_ratio:.2g}배)")
    if inv_foreign < 0 and inv_inst < 0:
        blockers.append("외인+기관 동시매도")
    if any("악재 뉴스" in w for w in warnings):
        blockers.append("악재 뉴스")
    if overnight_verdict in ("위험", "보류", "데이터 부족"):
        blockers.append(f"오버나이트 기술엔진 {overnight_verdict}")

    strong_ok = (
        not blockers
        and score_total >= TWO_WAY_MAIN_STRONG_SCORE_THRESHOLD
        and stock_gain <= TWO_WAY_MAIN_STRONG_MAX_DAILY_GAIN
        and overnight_score >= TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE
    )
    if strong_ok:
        return True, "strong_score", [
            f"새 점수표 강함 ({score_total:.1f}점)",
            f"당일등락 허용 범위 ({stock_gain:+.1f}%)",
            f"기술엔진 점수 {overnight_score:.0f}점",
        ]

    notes: list[str] = []
    if score_total < TWO_WAY_MAIN_SCORE_THRESHOLD:
        notes.append(f"종가베팅 메인 점수 미달 ({score_total:.1f}점)")
    elif score_total < TWO_WAY_MAIN_STRONG_SCORE_THRESHOLD:
        notes.append(f"보완 메인 점수 미달 ({score_total:.1f}점)")
    if stock_gain > TWO_WAY_MAIN_STRONG_MAX_DAILY_GAIN:
        notes.append(f"당일 +{stock_gain:.1f}% 급등")
    if overnight_verdict in ("위험", "보류"):
        notes.append(f"기술엔진 판정 제외 ({overnight_verdict})")
    if overnight_verdict in ("위험", "보류") and overnight_score < TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE:
        notes.append(f"기술엔진 점수 부족 ({overnight_score:.0f}점)")
    notes.extend(blockers)
    return False, "risk", list(dict.fromkeys(notes))


def _two_way_diversification_fill_ok(stock: dict) -> tuple[bool, list[str]]:
    """
    Decide whether a below-standard score can still fill the daily diversification floor.

    This path is deliberately narrower than the regular risk bucket: hard-blocked rows never
    reach it, and weak technical verdicts do not get rescued just to hit a count.
    """
    score_total = float(stock.get("screen_score") or stock.get("overnight_edge_score") or 0.0)
    stock_gain = float(stock.get("stock_diff") or 0.0)
    overnight_verdict = str(stock.get("overnight_verdict") or "")
    overnight_score = float(stock.get("overnight_score") or 0.0)

    blockers: list[str] = []
    if score_total < TWO_WAY_DIVERSIFICATION_MIN_SCORE:
        blockers.append(f"분산 보강 점수 미달 ({score_total:.1f}점)")
    if stock_gain > TWO_WAY_DIVERSIFICATION_MAX_DAILY_GAIN:
        blockers.append(f"분산 보강 당일 급등 ({stock_gain:+.1f}%)")
    if overnight_score < TWO_WAY_DIVERSIFICATION_MIN_OVERNIGHT_SCORE:
        blockers.append(f"분산 보강 기술점수 부족 ({overnight_score:.0f}점)")
    if overnight_verdict in ("위험", "보류", "데이터 부족"):
        blockers.append(f"분산 보강 기술판정 제외 ({overnight_verdict})")
    return not blockers, blockers


def _mixed_v2_market_key(stock: dict) -> str:
    hours = stock.get("trading_hours") if isinstance(stock.get("trading_hours"), dict) else {}
    return "nxt" if bool(hours.get("nxt")) else "krx"


def _mixed_v2_market_label(stock: dict) -> str:
    return "[NXT]" if _mixed_v2_market_key(stock) == "nxt" else "[KRX]"


def _mixed_v2_param(stock: dict, krx: float, nxt: float) -> float:
    return float(nxt if _mixed_v2_market_key(stock) == "nxt" else krx)


def _mixed_v2_min_recommend_score(stock: dict) -> float:
    return _mixed_v2_param(stock, MIXED_V2_MIN_RECOMMEND_SCORE_KRX, MIXED_V2_MIN_RECOMMEND_SCORE_NXT)


def _mixed_v2_raw_score(stock: dict) -> float:
    legacy = float(stock.get("legacy_screen_score") or 0.0)
    edge = float(stock.get("overnight_edge_score") or 0.0)
    total_w = MIXED_V2_LEGACY_WEIGHT + MIXED_V2_EDGE_WEIGHT
    if total_w <= 0:
        return edge
    return (legacy * MIXED_V2_LEGACY_WEIGHT + edge * MIXED_V2_EDGE_WEIGHT) / total_w


def _mixed_v2_day_gain_penalty(stock: dict) -> float:
    day_gain = float(stock.get("stock_diff") or 0.0)
    after = _mixed_v2_param(stock, MIXED_V2_DAY_GAIN_PENALTY_AFTER_KRX, MIXED_V2_DAY_GAIN_PENALTY_AFTER_NXT)
    per_pct = _mixed_v2_param(stock, MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_KRX, MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_NXT)
    return max(0.0, day_gain - after) * per_pct


def _prepare_mixed_v2_candidate(stock: dict) -> dict:
    item = dict(stock)
    raw = _mixed_v2_raw_score(item)
    penalty = _mixed_v2_day_gain_penalty(item)
    score = round(raw - penalty, 4)
    item["selection_engine"] = MIXED_V2_ENGINE_NAME
    item["mixed_v2_market"] = _mixed_v2_market_label(item)
    item["mixed_v2_raw_score"] = round(raw, 4)
    item["mixed_v2_day_gain_penalty"] = round(penalty, 4)
    item["mixed_v2_score"] = score
    item["mixed_v2_min_recommend_score"] = _mixed_v2_min_recommend_score(item)
    # select_with_theme_diversify reads screen_score, so use the operational score
    # only on this copied candidate. The original legacy/edge scores remain stored.
    item["screen_score"] = score
    score_breakdown = dict(item.get("score_breakdown") or {})
    score_breakdown["mixed_v2"] = {
        "total": score,
        "raw": round(raw, 4),
        "day_gain_penalty": round(penalty, 4),
        "legacy_weight": MIXED_V2_LEGACY_WEIGHT,
        "edge_weight": MIXED_V2_EDGE_WEIGHT,
        "market": item["mixed_v2_market"],
    }
    item["score_breakdown"] = score_breakdown
    return item


def _mixed_v2_main_decision(stock: dict, *, min_trading_value: int) -> tuple[bool, str, list[str]]:
    score_total = float(stock.get("mixed_v2_score") or 0.0)
    edge_score = float(stock.get("overnight_edge_score") or 0.0)
    stock_gain = float(stock.get("stock_diff") or 0.0)
    above_ma5 = bool(stock.get("above_ma5", True))
    overnight_verdict = str(stock.get("overnight_verdict") or "")
    overnight_score = float(stock.get("overnight_score") or 0.0)
    warnings = [str(x) for x in (stock.get("risk_warnings") or []) if str(x).strip()]
    trading_value = int(stock.get("trading_value") or 0)
    volume_ratio = float(stock.get("volume_ratio20") or 0.0)
    inv_foreign = int(stock.get("inv_foreign") or 0)
    inv_inst = int(stock.get("inv_inst") or 0)

    main_threshold = _mixed_v2_param(stock, MIXED_V2_MAIN_SCORE_THRESHOLD_KRX, MIXED_V2_MAIN_SCORE_THRESHOLD_NXT)
    strong_threshold = _mixed_v2_param(stock, MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_KRX, MIXED_V2_MAIN_STRONG_SCORE_THRESHOLD_NXT)
    main_max_gain = _mixed_v2_param(stock, MIXED_V2_MAIN_MAX_DAILY_GAIN_KRX, MIXED_V2_MAIN_MAX_DAILY_GAIN_NXT)
    strong_max_gain = _mixed_v2_param(stock, MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_KRX, MIXED_V2_MAIN_STRONG_MAX_DAILY_GAIN_NXT)
    min_edge = _mixed_v2_param(stock, MIXED_V2_MIN_EDGE_FOR_MAIN_KRX, MIXED_V2_MIN_EDGE_FOR_MAIN_NXT)
    min_volume = _mixed_v2_param(stock, MIXED_V2_MAIN_MIN_VOLUME_RATIO_KRX, MIXED_V2_MAIN_MIN_VOLUME_RATIO_NXT)

    base_ok = (
        score_total >= main_threshold
        and edge_score >= min_edge
        and stock_gain <= main_max_gain
        and volume_ratio >= min_volume
        and above_ma5
        and trading_value >= int(min_trading_value or 0)
        and overnight_verdict not in ("위험", "보류", "데이터 부족")
        and overnight_score >= MIXED_V2_MIN_OVERNIGHT_SCORE_FOR_MAIN
    )
    if base_ok:
        return True, "mixed_v2_basic", [
            f"혼합형 v2 메인 기준 통과 ({score_total:.1f}점)",
            f"종가베팅 방어 점수 {edge_score:.1f}점",
            f"{_mixed_v2_market_label(stock)} 기준",
        ]

    blockers: list[str] = []
    if bool(stock.get("is_sanghan")) or any("상한가 구간" in w for w in warnings):
        blockers.append("상한가 구간")
    if not above_ma5:
        blockers.append("5일선 이탈")
    if trading_value < int(min_trading_value or 0):
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if volume_ratio < min_volume:
        blockers.append(f"거래량 부족 ({volume_ratio:.2g}배)")
    if inv_foreign < 0 and inv_inst < 0:
        blockers.append("외인+기관 동시매도")
    if any("악재" in w for w in warnings):
        blockers.append("악재 뉴스")
    if overnight_verdict == "데이터 부족":
        blockers.append("기술 데이터 부족")

    strong_ok = (
        not blockers
        and score_total >= strong_threshold
        and edge_score >= min_edge
        and stock_gain <= strong_max_gain
        and overnight_score >= MIXED_V2_MIN_OVERNIGHT_SCORE_FOR_MAIN
    )
    if strong_ok:
        return True, "mixed_v2_strong", [
            f"혼합형 v2 강한 점수 ({score_total:.1f}점)",
            f"당일등락 허용 범위 ({stock_gain:+.1f}%)",
            f"{_mixed_v2_market_label(stock)} 기준",
        ]

    notes: list[str] = []
    if score_total < main_threshold:
        notes.append(f"혼합형 v2 메인 점수 미달 ({score_total:.1f}점)")
    if edge_score < min_edge:
        notes.append(f"종가베팅 방어 점수 미달 ({edge_score:.1f}점)")
    if stock_gain > strong_max_gain:
        notes.append(f"{_mixed_v2_market_label(stock)} 당일 +{stock_gain:.1f}% 급등")
    if stock.get("mixed_v2_day_gain_penalty"):
        notes.append(f"당일 상승 감점 -{float(stock.get('mixed_v2_day_gain_penalty') or 0):.1f}점")
    if overnight_verdict in ("위험", "보류"):
        notes.append(f"기술엔진 판정 제외 ({overnight_verdict})")
    notes.extend(blockers)
    return False, "mixed_v2_risk", list(dict.fromkeys(notes))


def _mixed_v2_diversification_fill_ok(stock: dict) -> tuple[bool, list[str]]:
    score_total = float(stock.get("mixed_v2_score") or 0.0)
    legacy_score = float(stock.get("legacy_screen_score") or 0.0)
    edge_score = float(stock.get("overnight_edge_score") or 0.0)
    min_score = _mixed_v2_min_recommend_score(stock)
    relaxed_score = min_score - MIXED_V2_DIVERSIFICATION_SCORE_RELAX
    stock_gain = float(stock.get("stock_diff") or 0.0)
    max_gain = _mixed_v2_param(stock, MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_KRX, MIXED_V2_DIVERSIFICATION_MAX_DAILY_GAIN_NXT)
    volume_ratio = float(stock.get("volume_ratio20") or 0.0)
    trading_value = int(stock.get("trading_value") or 0)
    overnight_verdict = str(stock.get("overnight_verdict") or "")

    blockers: list[str] = []
    if score_total < relaxed_score:
        blockers.append(f"매일매매 보강 점수 미달 ({score_total:.1f}점)")
    if edge_score < MIXED_V2_DIVERSIFICATION_MIN_EDGE_SCORE:
        blockers.append(f"종가베팅 방어 점수 부족 ({edge_score:.1f}점)")
    if legacy_score < MIXED_V2_DIVERSIFICATION_MIN_LEGACY_SCORE:
        blockers.append(f"기존 점수 부족 ({legacy_score:.1f}점)")
    if stock_gain > max_gain:
        blockers.append(f"{_mixed_v2_market_label(stock)} 당일 +{stock_gain:.1f}% 과열")
    if not bool(stock.get("above_ma5", True)):
        blockers.append("5일선 이탈")
    if trading_value < HARD_MIN_TRADING_VALUE:
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if volume_ratio < MIXED_V2_DIVERSIFICATION_MIN_VOLUME_RATIO:
        blockers.append(f"거래량 부족 ({volume_ratio:.2g}배)")
    if overnight_verdict == "데이터 부족":
        blockers.append("기술 데이터 부족")
    if any("악재" in str(x) for x in (stock.get("risk_warnings") or [])):
        blockers.append("악재 뉴스")

    return not blockers, list(dict.fromkeys(blockers))


def _chase_hard_block_reason(stock: dict) -> str:
    """Block overnight picks that already look like late chase entries."""
    stock_gain = float(stock.get("stock_diff") or 0.0)
    rsi = float(stock.get("rsi") or 0.0)

    if stock_gain >= CHASE_HARD_BLOCK_DAILY_GAIN:
        return f"추격매수 차단 (당일 {stock_gain:+.1f}%)"
    if stock_gain >= CHASE_RSI_HARD_BLOCK_DAILY_GAIN and rsi > MAX_RSI_MAIN:
        return f"추격매수 차단 (당일 {stock_gain:+.1f}%, RSI {rsi:.1f})"
    return ""


def _chase_avoid_reason(stock: dict) -> str:
    """Return a soft selection warning for hot names that should rank behind calmer picks."""
    stock_gain = float(stock.get("stock_diff") or 0.0)
    rsi = float(stock.get("rsi") or 0.0)
    discipline = stock.get("discipline_json") or {}
    flags = discipline.get("flags") if isinstance(discipline, dict) else {}
    if not isinstance(flags, dict):
        flags = {}

    if stock_gain >= CHASE_AVOID_DAILY_GAIN:
        return f"추격매수 후순위 (당일 {stock_gain:+.1f}%)"
    if stock_gain >= CHASE_RSI_HARD_BLOCK_DAILY_GAIN and rsi > MAX_RSI_MAIN:
        return f"추격매수 후순위 (당일 {stock_gain:+.1f}%, RSI {rsi:.1f})"
    if stock_gain >= 10.0 and bool(flags.get("chasing_risk")):
        return f"추격매수 후순위 (당일 {stock_gain:+.1f}%, 진입위치 위험)"
    return ""


def _apply_chase_selection_penalty(pool: list[dict]) -> list[dict]:
    out: list[dict] = []
    for stock in pool or []:
        item = dict(stock)
        reason = _chase_avoid_reason(item)
        if reason:
            raw_score = float(item.get("screen_score") or 0.0)
            item["screen_score_before_chase_penalty"] = raw_score
            item["screen_score"] = round(raw_score - CHASE_SELECTION_PENALTY, 1)
            item["chase_avoid_reason"] = reason
            risk_notes = [str(x) for x in (item.get("risk_warnings") or []) if str(x).strip()]
            risk_notes.append(reason)
            item["risk_warnings"] = list(dict.fromkeys(risk_notes))
        out.append(item)
    return out


def _risk_candidate_requires_no_main_pause(stock: dict) -> bool:
    """Return True when a risk pick is too hot to recommend on a no-main day."""
    stock_gain = float(stock.get("stock_diff") or 0.0)
    rsi = float(stock.get("rsi") or 0.0)
    overnight_verdict = str(stock.get("overnight_verdict") or "")
    discipline = stock.get("discipline_json") or {}
    flags = discipline.get("flags") if isinstance(discipline, dict) else {}
    if not isinstance(flags, dict):
        flags = {}

    if stock_gain >= HIGH_DAILY_GAIN:
        return True
    if stock_gain >= TWO_WAY_MAIN_MAX_DAILY_GAIN and overnight_verdict in ("위험", "보류"):
        return True
    if stock_gain >= 10.0 and rsi > MAX_RSI_MAIN:
        return True
    if stock_gain >= TWO_WAY_MAIN_MAX_DAILY_GAIN and bool(flags.get("chasing_risk")):
        return True
    return False


def _stock_identity(stock: dict) -> tuple[str, str]:
    return (str(stock.get("stock_code") or ""), str(stock.get("name") or ""))


def _is_kiwoom_configured() -> bool:
    try:
        from stock import kiwoom_api as kw
        return bool(kw.is_configured())
    except Exception:
        return False


def _is_etf(name: str) -> bool:
    return any(kw in name.upper() for kw in _ETF_KEYWORDS)


def _fallback_issues_from_news_search(
    name: str,
    theme: str = "",
    code: str = "",
    limit: int = 3,
    until_dt: datetime | None = None,
) -> list[str]:
    """
    digest 이슈가 비었을 때 news_db 검색 결과에서 짧은 이슈 키워드를 뽑아 보강한다.
    until_dt: 주어지면 그 시각 이전 뉴스만 사용(워크포워드용).
    """
    rows = search_company_news(
        code,
        name,
        limit=max(1, limit),
        until_dt=until_dt,
    )
    if not rows and theme:
        rows = search_news(theme, limit=max(1, limit), until_dt=until_dt)
    issues: list[str] = []
    seen: set[str] = set()

    for row in rows:
        text = str(row or "")
        # "[YYYY-MM-DD] 제목 — 본문스니펫" 형식에서 제목 우선 추출
        if "—" in text:
            text = text.split("—", 1)[0]
        text = re.sub(r"^\[[^\]]+\]\s*", "", text).strip()
        if not text:
            continue

        # 종목명 제거 + 짧은 한글 토큰 추출
        text = text.replace(name, " ").replace(theme, " ")
        tokens = re.findall(r"[가-힣A-Za-z0-9]{2,16}", text)
        token = next(
            (
                t for t in tokens
                if t not in _FALLBACK_ISSUE_STOPWORDS
            ),
            None,
        )
        issue = token or text[:24]
        issue = issue.strip()
        if not issue or issue in seen:
            continue
        seen.add(issue)
        issues.append(issue)
        if len(issues) >= 3:
            break

    return issues


def _get_trading_hours(name: str, code: str = "") -> dict:
    """
    종목별 실제 매매 가능 시간 반환.

    유저에게 딱 2가지만 전달:
      1. 마지막 살 수 있는 시간 (last_buy)
      2. 첫 팔 수 있는 시간 (first_sell)

    KRX 시간외:
      장전 시간외 종가: 08:30~08:40 / 정규장: 09:00~15:30
      장후 시간외 종가: 15:40~16:00 / 시간외 단일가: 16:00~18:00

    NXT (넥스트레이드, 시총 상위 ~800종목):
      프리마켓: 08:00~08:50 / 메인: 09:00:30~15:20
      애프터마켓: 15:40~20:00
    """
    from stock.data import get_market_type, is_nxt_eligible

    market = get_market_type(code) if code else "UNKNOWN"
    nxt = is_nxt_eligible(code) if code else False

    m = str(market or "").upper()
    if _is_etf(name):
        market_label = "ETF"
    elif market in ("KOSPI", "거래소") or m == "KOSPI":
        market_label = "코스피"
    elif market in ("KOSDAQ", "KOSDAQ GLOBAL", "코스닥") or m in ("KOSDAQ", "KOSDAQ GLOBAL"):
        market_label = "코스닥"
    else:
        market_label = "불명"

    if nxt:
        return {
            "market": market_label,
            "nxt": True,
            "last_buy": "오늘 20:00 (NXT 애프터마켓)",
            "first_sell": "내일 08:00 (NXT 프리마켓)",
            "note": f"{market_label} + NXT — 매수 마감 20:00 / 매도 시작 08:00",
        }

    if _is_etf(name):
        return {
            "market": market_label,
            "nxt": False,
            "last_buy": "오늘 20:00 (ETF 시간외 단일가)",
            "first_sell": "내일 08:30 (장전 시간외)",
            "note": f"{market_label} — 매수 마감 20:00 / 매도 시작 08:30",
        }

    return {
        "market": market_label,
        "nxt": False,
        "last_buy": "오늘 18:00 (시간외 단일가)",
        "first_sell": "내일 08:30 (장전 시간외)",
        "note": f"{market_label} — 매수 마감 18:00 / 매도 시작 08:30",
    }


def _parse_trading_value(tv_raw: str) -> int:
    """거래대금 문자열 → 원 단위 정수. '14,458백만' / '753억원' / '7,527,020만원' 모두 처리."""
    if not tv_raw:
        return 0
    tv_raw = str(tv_raw).strip()
    if "백만" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("백만", "").replace(",", ""))
        return int(float(n) * 1_000_000) if n else 0
    if "조" in tv_raw:
        jo  = re.search(r"([\d,]+)조",  tv_raw)
        eok = re.search(r"([\d,]+)억",  tv_raw)
        man = re.search(r"([\d,]+)만",  tv_raw)
        v   = int(jo.group(1).replace(",",""))  * 1_000_000_000_000 if jo  else 0
        v  += int(eok.group(1).replace(",","")) * 100_000_000        if eok else 0
        v  += int(man.group(1).replace(",","")) * 10_000              if man else 0
        return v
    if "억" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("억", "").replace(",", ""))
        return int(float(n) * 100_000_000) if n else 0
    if "만" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("만원","").replace("만","").replace(",",""))
        return int(float(n) * 10_000) if n else 0
    n = re.sub(r"[^\d.]", "", tv_raw.replace(",", ""))
    return int(float(n)) if n else 0


def _parse_market_cap(cap_raw: str) -> int:
    """'486억' / '1,271조 5,656억' → 원 단위 정수."""
    return _parse_trading_value(cap_raw)   # 단위 파싱 로직 동일


def _strip_num(s: str) -> float:
    cleaned = re.sub(r"[^\d.\-]", "", str(s).replace(",", ""))
    return float(cleaned) if cleaned else 0.0


def _get_buy_ratio(code: str) -> float:
    """
    호가 잔량에서 매수비율 계산.
    = 매수잔량 / (매수잔량 + 매도잔량) × 100
    100% = 완전 매수세 (상한가), 0% = 완전 매도세, 50% = 균형.
    키움 API 우선, 네이버 fallback.
    """
    # 키움 API 우선
    try:
        from stock import kiwoom_api as kw
        if kw.is_configured():
            ob = kw.get_orderbook(code)
            if ob.get("buy_total") or ob.get("sell_total"):
                return ob["buy_ratio"]
    except Exception:
        pass

    # 네이버 fallback
    try:
        import requests
        r = requests.get(
            f"https://m.stock.naver.com/api/stock/{code}/askingPrice",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        if r.status_code != 200:
            return 50.0
        d = r.json()
        sell = int(str(d.get("totalSell", "0")).replace(",", "") or 0)
        buy  = int(str(d.get("totalBuy",  "0")).replace(",", "") or 0)
        total = sell + buy
        return round(buy / total * 100, 1) if total > 0 else 50.0
    except Exception:
        return 50.0


def _calc_execution_strength_fallback(row) -> float:
    """OHLCV 기반 체결강도 폴백: (종가-저가)/(고가-저가)*100."""
    try:
        h, l, c = float(row["High"]), float(row["Low"]), float(row["Close"])
        rng = h - l
        return round((c - l) / rng * 100, 1) if rng > 0 else 50.0
    except Exception:
        return 50.0


def _attach_entry_guidance(enriched: dict, df=None) -> dict:
    """설명용 판단만 붙인다. 점수, 버킷, 정렬에는 사용하지 않는다."""
    guidance = analyze_entry_discipline(
        df,
        enriched,
        current_price=enriched.get("current_price") or enriched.get("close_price"),
        news_texts=enriched.get("news_issues") or [],
    )
    enriched["discipline_json"] = guidance
    enriched["entry_guidance"] = guidance.get("summary", "")
    enriched["discipline_notes"] = guidance.get("notes", [])
    return enriched


def _enrich_stock_as_of(stock: dict, as_of: date, investor_cache: dict | None = None) -> dict:
    """as_of 거래일 종가까지의 일봉만 사용해 스크리너용 필드 보강(실시간·당일 키움 스냅샷 없음)."""
    code = stock["stock_code"]
    code6 = _norm_stk_cd(str(code))
    enriched = dict(stock)
    enriched["snapshot_ts"] = f"{as_of.isoformat()} walkforward"
    enriched["price_source"] = "ohlcv_as_of"
    enriched["volume_source"] = "ohlcv_as_of"

    enriched["inv_foreign"] = 0
    enriched["inv_inst"] = 0
    enriched["inv_indiv"] = 0
    enriched["program_net"] = 0
    enriched["program_ratio"] = 0

    df = get_ohlcv_as_of(code6, as_of, lookback=120)
    if df.empty:
        enriched.setdefault("overnight_score", 0)
        enriched.setdefault("overnight_verdict", "데이터 부족")
        enriched.setdefault("execution_strength", 50.0)
        enriched.setdefault("volume_ratio20", 0)
        enriched["above_ma5"] = True
        enriched["rsi"] = 50.0
        enriched["current_price"] = int(enriched.get("current_price") or 0)
        enriched["trading_value"] = int(enriched.get("trading_value") or 0)
        enriched["volume"] = int(enriched.get("volume") or 0)
        enriched["is_sanghan"] = enriched.get("stock_diff", 0) >= SANGHAN_THRESHOLD
        enriched["catchup_gap"] = round(
            enriched.get("theme_diff", 0) - enriched.get("stock_diff", 0), 2
        )
        enriched["trading_hours"] = _get_trading_hours(enriched.get("name", ""), code6)
        _attach_entry_guidance(enriched, None)
        return enriched

    latest = df.iloc[-1]
    close_d = float(latest["Close"])
    vol_d = float(latest["Volume"] or 0)
    enriched["current_price"] = int(close_d)
    enriched["close_price"] = int(close_d)
    enriched["volume"] = int(vol_d)
    enriched["trading_value"] = int(close_d * vol_d) if close_d > 0 and vol_d > 0 else 0

    overnight = analyze_overnight_setup(df, current_price=close_d)
    enriched["overnight_technical"] = overnight
    enriched["overnight_score"] = overnight.get("score", 0)
    enriched["overnight_verdict"] = overnight.get("verdict", "데이터 부족")
    enriched["overnight_phase"] = overnight.get("current_phase", "")

    enriched["execution_strength"] = _calc_execution_strength_fallback(latest)
    enriched["execution_strength_source"] = "ohlcv_as_of"

    avg20 = float(df["Volume"].iloc[-21:-1].mean()) if len(df) >= 21 else float(df["Volume"].mean())
    today_vol = vol_d if vol_d > 0 else (float(df["Volume"].iloc[-2]) if len(df) >= 2 else 0.0)
    enriched["volume_ratio20"] = round(today_vol / avg20, 2) if avg20 > 0 else 0

    if len(df) >= 5:
        ma5 = float(df["Close"].rolling(5).mean().iloc[-1])
        enriched["ma5"] = round(ma5, 0)
        enriched["above_ma5"] = close_d > ma5
    else:
        enriched["above_ma5"] = True

    if len(df) >= 15:
        delta = df["Close"].diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss
        rsi_val = float((100 - 100 / (1 + rs)).iloc[-1])
        enriched["rsi"] = round(rsi_val, 2)
    else:
        enriched["rsi"] = 50.0

    enriched["is_sanghan"] = enriched.get("stock_diff", 0) >= SANGHAN_THRESHOLD
    enriched["catchup_gap"] = round(
        enriched.get("theme_diff", 0) - enriched.get("stock_diff", 0), 2
    )
    enriched["trading_hours"] = _get_trading_hours(enriched.get("name", ""), code6)
    _attach_entry_guidance(enriched, df)
    return enriched


def enrich_stock(
    stock: dict,
    investor_cache: dict | None = None,
    as_of: date | None = None,
) -> dict:
    """키움 API + OHLCV + 수급 + RSI + MA5로 종목 데이터 보강. as_of이면 과거 일봉만 사용."""
    if as_of is not None:
        return _enrich_stock_as_of(stock, as_of, investor_cache=investor_cache)
    code = stock["stock_code"]
    code6 = _norm_stk_cd(str(code))
    enriched = dict(stock)
    enriched["snapshot_ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    enriched["price_source"] = "unknown"
    enriched["volume_source"] = "unknown"

    # ── 시세 + 펀더멘탈 (키움 우선, 네이버 fallback) ────
    _kiwoom_ok = False
    try:
        from stock import kiwoom_api as kw
        if kw.is_configured():
            info = kw.get_stock_info(code6)
            if info.get("price"):
                tv = info.get("value", 0)
                enriched["trading_value"]     = tv
                enriched["trading_value_str"] = f"{tv // 100_000_000:,}억원" if tv >= 100_000_000 else f"{tv // 10_000:,}만원"
                enriched["volume"]            = info.get("volume", 0)
                enriched["volume_source"]     = "kiwoom_info"
                enriched["prev_volume"]       = info.get("prev_volume", 0)
                enriched["current_price"]     = info.get("price", 0)
                enriched["price_source"]      = "kiwoom_info"
                shares = info.get("shares", 0)
                cap = shares * info.get("price", 0)
                enriched["market_cap_raw"]    = cap
                enriched["market_cap"]        = f"{cap // 100_000_000:,}억원" if cap else "N/A"
                enriched["per"]               = str(info.get("per", "N/A"))
                enriched["pbr"]               = str(info.get("pbr", "N/A"))
                enriched["eps"]               = str(info.get("eps", "N/A"))
                _kiwoom_ok = True
    except Exception as e:
        logger.warning("키움 enrich 실패 (%s): %s — 네이버 fallback", code, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"screener 키움 enrich 실패→네이버 대체 ({code})", e, traceback.format_exc())
        except Exception:
            pass

    if not _kiwoom_ok:
        try:
            naver = _get_naver_integration(code6)
            infos = {item["code"]: item["value"] for item in naver.get("totalInfos", [])}

            tv = _parse_trading_value(infos.get("accumulatedTradingValue", "0"))
            enriched["trading_value"]     = tv
            enriched["trading_value_str"] = f"{tv // 100_000_000:,}억원" if tv >= 100_000_000 else f"{tv // 10_000:,}만원"
            enriched["volume"]            = int(_strip_num(infos.get("accumulatedTradingVolume", "0")))
            enriched["volume_source"]     = "naver_integration"
            enriched["current_price"]     = int(_strip_num(infos.get("lastClosePrice", "0")))
            enriched["price_source"]      = "naver_integration"
            enriched["market_cap_raw"]    = _parse_market_cap(infos.get("marketValue", "0"))
            enriched["market_cap"]        = infos.get("marketValue", "N/A")
            enriched["foreign_rate"]      = infos.get("foreignRate", "N/A")
            enriched["high_52w"]          = infos.get("highPriceOf52Weeks", "N/A")
            enriched["low_52w"]           = infos.get("lowPriceOf52Weeks", "N/A")
            enriched["per"]               = infos.get("per", "N/A")
            enriched["pbr"]               = infos.get("pbr", "N/A")
            enriched["eps"]               = infos.get("eps", "N/A")
            enriched["div"]               = infos.get("dividendYieldRatio", "N/A")
        except Exception as e:
            logger.warning("Naver enrich 실패 (%s): %s", code, e)
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert(f"screener 네이버 enrich 실패 ({code})", e, traceback.format_exc())
            except Exception:
                pass
            enriched.setdefault("trading_value", 0)
            enriched.setdefault("volume", 0)
            enriched.setdefault("market_cap_raw", 0)

    # ── 실시간 스냅샷(추천 시점 기준 현재가/거래량/체결강도) ──
    # 핵심: 15:00 추천은 "그 시각" 데이터를 써야 하므로 현재가를 우선 덮어쓴다.
    try:
        rt = get_realtime_price(code6)
        rt_price = int(rt.get("price", 0) or 0)
        rt_volume = int(rt.get("volume", 0) or 0)
        rt_strength = rt.get("strength")
        if rt_price > 0:
            enriched["current_price"] = rt_price
            enriched["price_source"] = "realtime"
        if rt_volume > 0:
            enriched["volume"] = rt_volume
            enriched["volume_source"] = "realtime"
        if isinstance(rt_strength, (int, float)) and rt_strength > 0:
            enriched["execution_strength"] = round(float(rt_strength), 1)  # 체결강도(거래체결 기반)
            enriched["execution_strength_source"] = "trade_strength"
        else:
            enriched["execution_strength"] = _get_buy_ratio(code6)  # 0~100 매수잔량비율(호가 기반)
            enriched["execution_strength_source"] = "buy_ratio"
    except Exception as e:
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"screener 실시간 스냅샷 실패 ({code})", e, traceback.format_exc())
        except Exception:
            pass
        enriched["execution_strength"] = _get_buy_ratio(code6)
        enriched["execution_strength_source"] = "buy_ratio"

    # ── 투자자 수급 (외국인/기관/개인 raw int) ──
    # investor_cache가 있으면 API 재호출 없이 캐시 사용 (rate limit 방지)
    try:
        if investor_cache is not None and code6 in investor_cache:
            inv_raw = investor_cache[code6]
        else:
            inv_raw = get_investor_trading_raw(code6, days=3)
        enriched["inv_foreign"] = inv_raw.get("foreign", 0)
        enriched["inv_inst"]    = inv_raw.get("inst", 0)
        enriched["inv_indiv"]   = inv_raw.get("indiv", 0)
        enriched["investor_flow_source"] = inv_raw.get("source", "")
    except Exception as e:
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"screener 투자자 수급 조회 실패 ({code})", e, traceback.format_exc())
        except Exception:
            pass
        enriched["inv_foreign"] = 0
        enriched["inv_inst"]    = 0
        enriched["inv_indiv"]   = 0
        enriched["investor_flow_source"] = "error"

    # ── 프로그램매매 수급 (ka90004) ──
    try:
        if _is_kiwoom_configured():
            from stock import kiwoom_api as kw
            prog = kw.get_program_trading_for_code(code6)
            if prog:
                enriched["program_net"] = prog.get("net_amt", 0)
                enriched["program_ratio"] = prog.get("total_ratio", 0)
            else:
                enriched["program_net"] = 0
                enriched["program_ratio"] = 0
        else:
            enriched["program_net"] = 0
            enriched["program_ratio"] = 0
    except Exception:
        enriched["program_net"] = 0
        enriched["program_ratio"] = 0

    # ── OHLCV — 거래량비율 + RSI + MA5 ────────
    try:
        df = get_ohlcv(code6, days=30)
        if not df.empty:
            latest = df.iloc[-1]
            overnight = analyze_overnight_setup(
                df,
                current_price=enriched.get("current_price") or latest["Close"],
            )
            enriched["overnight_technical"] = overnight
            enriched["overnight_score"] = overnight.get("score", 0)
            enriched["overnight_verdict"] = overnight.get("verdict", "데이터 부족")
            enriched["overnight_phase"] = overnight.get("current_phase", "")
            # 체결강도/호가비율 모두 중립값일 때 OHLCV 폴백
            if enriched.get("execution_strength", 50.0) == 50.0:
                enriched["execution_strength"] = _calc_execution_strength_fallback(latest)
            avg20 = float(df["Volume"].iloc[-21:-1].mean()) if len(df) >= 21 else float(df["Volume"].mean())
            today_vol = float(latest["Volume"]) if float(latest["Volume"]) > 0 else float(enriched.get("volume", 0))
            if today_vol <= 0 and len(df) >= 2:
                # 장 전 or 오늘 거래 없음 — 전일 거래량으로 비율 계산
                today_vol = float(df["Volume"].iloc[-2])
            enriched["volume_ratio20"] = round(today_vol / avg20, 2) if avg20 > 0 else 0
            enriched["close_price"]    = int(latest["Close"])

            # MA5 — 종가가 5일선 위인지
            if len(df) >= 5:
                ma5 = float(df["Close"].rolling(5).mean().iloc[-1])
                enriched["ma5"] = round(ma5, 0)
                enriched["above_ma5"] = float(latest["Close"]) > ma5
            else:
                enriched["above_ma5"] = True  # 데이터 부족 시 통과

            # RSI(14) — 과매수 체크
            if len(df) >= 15:
                delta = df["Close"].diff()
                gain  = delta.clip(lower=0).rolling(14).mean()
                loss  = (-delta.clip(upper=0)).rolling(14).mean()
                rs    = gain / loss
                rsi_val = float((100 - 100 / (1 + rs)).iloc[-1])
                enriched["rsi"] = round(rsi_val, 2)
            else:
                enriched["rsi"] = 50.0  # 데이터 부족 시 중립
        else:
            enriched.setdefault("overnight_score", 0)
            enriched.setdefault("overnight_verdict", "데이터 부족")
            enriched.setdefault("execution_strength", 50.0)
            # OHLCV 없어도 ka10007 오늘/전일 거래량으로 비율 근사
            _tv = enriched.get("volume", 0)
            _pv = enriched.get("prev_volume", 0)
            if _pv > 0 and _tv > 0:
                enriched.setdefault("volume_ratio20", round(_tv / _pv, 2))
            else:
                enriched.setdefault("volume_ratio20", 0)
            enriched["above_ma5"] = True
            enriched["rsi"] = 50.0
    except Exception as e:
        logger.warning("OHLCV enrich 실패 (%s): %s", code, e)
        enriched.setdefault("execution_strength", 50.0)
        # OHLCV 완전 실패 — ka10007 오늘/전일 거래량 비율 근사
        _tv = enriched.get("volume", 0)
        _pv = enriched.get("prev_volume", 0)
        if _pv > 0 and _tv > 0:
            enriched.setdefault("volume_ratio20", round(_tv / _pv, 2))
        else:
            enriched.setdefault("volume_ratio20", 0)
            # volume_ratio를 계산할 수 없는 경우 → 알림
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert(f"screener OHLCV enrich 실패 ({code}/{enriched.get('name','')})", e, traceback.format_exc())
            except Exception:
                pass
        enriched["above_ma5"] = True
        enriched["rsi"] = 50.0
        enriched.setdefault("overnight_score", 0)
        enriched.setdefault("overnight_verdict", "데이터 부족")

    # ── 상한가 여부 ──────────────────────────
    enriched["is_sanghan"] = enriched.get("stock_diff", 0) >= SANGHAN_THRESHOLD

    # ── catch-up gap (테마 등락 - 종목 등락) ─
    enriched["catchup_gap"] = round(
        enriched.get("theme_diff", 0) - enriched.get("stock_diff", 0), 2
    )

    # ── 매매 가능 시간 ───────────────────────
    enriched["trading_hours"] = _get_trading_hours(enriched.get("name", ""), code6)
    _attach_entry_guidance(enriched, locals().get("df"))

    logger.info(
        "snapshot %s(%s) at %s | price=%s (%s) volume=%s (%s) value=%s strength=%s (%s)",
        enriched.get("name", "?"),
        code,
        enriched.get("snapshot_ts", ""),
        enriched.get("current_price", 0),
        enriched.get("price_source", "unknown"),
        enriched.get("volume", 0),
        enriched.get("volume_source", "unknown"),
        enriched.get("trading_value", 0),
        enriched.get("execution_strength", 50),
        enriched.get("execution_strength_source", "unknown"),
    )

    return enriched


def screen_stocks(
    candidates: list[dict],
    min_trading_value: int = MIN_TRADING_VALUE,
    main_top_n: int = 5,
    high_risk_top_n: int = 3,
    *,
    ultra_high_risk_top_n: int = 2,
    bucket_mode: str = "two_way",
    as_of: date | None = None,
    use_adaptive_weights: bool = True,
    include_v3_shadow: bool = False,
) -> dict:
    """
    기본은 2-way 스크리닝이다.

    메인 기준(2026-06-18 실제 체결 기준 보정):
      1. 종가베팅 기대값 점수 66점 이상
      2. 당일등락 +14% 이하
      3. MA5 위
      4. 오버나이트 기술엔진이 종가 진입 적합/조건부 진입/양호
      5. 기술엔진 점수 60점 이상
      6. 조건 미달이면 메인 0개도 허용. 위험 후보도 기대값 52점 미만이면 추천하지 않음.

    나머지는 모두 위험으로 합친다. legacy 모드는 optimizer 재현용으로만 쓴다.

    반환:
      {
        "main":         [...],  # 안전 필터 전체 통과
        "risk": [...],
      }
    """
    main_pool     = []
    high_risk_pool = []
    ultra_high_risk_pool = []
    filtered_out  = []
    total = len(candidates)

    adaptive: dict | None = None
    if use_adaptive_weights:
        try:
            adaptive = get_blended_adaptive_weight_adjustments()
            if adaptive:
                logger.info(
                    "점수표 적응(블렌드 25%%): news=%.3f flow=%.3f quant=%.3f theme=%.3f sample=%d",
                    adaptive.get("news", 1.0),
                    adaptive.get("flow", 1.0),
                    adaptive.get("quant", 1.0),
                    adaptive.get("theme", 1.0),
                    int(adaptive.get("sample", 0) or 0),
                )
        except Exception as _ae:
            logger.warning("적응 가중치 로드 실패(중립 유지): %s", _ae)

    news_cutoff: datetime | None = None
    if as_of is not None:
        news_cutoff = datetime.combine(as_of, dt_time(23, 59, 59), tzinfo=_KSTZ)

    # ── 투자자별 전 종목 1회 사전 로드 ──────────────────────────
    # 15:00 추천은 장중 최신성이 중요하므로 ka10063을 우선 사용한다.
    # 실패 시 기존 ka10066(장마감후)으로만 fallback 한다.
    investor_cache: dict = {}
    if as_of is None:
        try:
            from stock import kiwoom_api as kw
            if kw.is_configured():
                investor_cache = kw.get_intraday_investor_trading_map()
                if investor_cache:
                    # ka10063에 안 잡힌 후보는 0으로 고정해 ka10066 전일/마감후 값이 섞이지 않게 한다.
                    for _row in candidates:
                        _c = str(_row.get("stock_code") or _row.get("code") or "").strip().split("_")[0]
                        if _c and _c not in investor_cache:
                            investor_cache[_c] = {
                                "foreign": 0,
                                "inst": 0,
                                "indiv": 0,
                                "source": "ka10063",
                            }
                    logger.info("ka10063 장중 투자자별 사전 로드 완료: %d종목", len(investor_cache))
        except Exception as _e:
            logger.warning("ka10063 장중 투자자별 사전 로드 실패: %s — ka10066 fallback", _e)
            try:
                from stock import kiwoom_api as kw
                if kw.is_configured():
                    _items = kw._call_all(
                        "ka10066", "/api/dostk/mrkcond",
                        {"mrkt_tp": "000", "amt_qty_tp": "2", "trde_tp": "0", "stex_tp": "3"},
                        list_key="opaf_invsr_trde",
                    )
                    for _item in _items:
                        _c = _item.get("stk_cd", "").strip().split("_")[0]
                        if _c:
                            investor_cache[_c] = {
                                "foreign": kw._parse_int(_item.get("frgnr_invsr")),
                                "inst":    kw._parse_int(_item.get("orgn")),
                                "indiv":   kw._parse_int(_item.get("ind_invsr")),
                                "source":  "ka10066",
                            }
                    logger.info("ka10066 투자자별 fallback 사전 로드 완료: %d종목", len(investor_cache))
            except Exception:
                try:
                    from telegram_bot.sender import send_error_alert
                    send_error_alert("ka10063/ka10066 투자자별 사전 로드 실패 (종목별 fallback 전환)", _e)
                except Exception:
                    pass

    for i, stock in enumerate(candidates, 1):
        name = stock.get("name", stock.get("stock_code"))
        logger.info("스크리닝 중 (%d/%d): %s", i, total, name)
        e = enrich_stock(stock, investor_cache=investor_cache, as_of=as_of)

        tv  = e.get("trading_value", 0)
        vr  = e.get("volume_ratio20", 0)
        es  = e.get("execution_strength", 50)
        gap = e.get("catchup_gap", 0)
        stock_diff = e.get("stock_diff", 0)

        # ════════════════════════════════════
        # 뉴스 다이제스트 조회 (이슈/키워드 기반)
        # ════════════════════════════════════
        news_info = None if as_of is not None else lookup_news_digest(name)
        issues = []
        if news_info:
            raw_issues = news_info.get("issues", [])
            if isinstance(raw_issues, list):
                issues = [str(x).strip() for x in raw_issues if str(x).strip()]
            elif isinstance(raw_issues, str) and raw_issues.strip():
                issues = [raw_issues.strip()]
            # 하위호환: 구형 digest(sentiment/reason)만 있는 경우 최소 이슈를 보강한다.
            if not issues:
                reason = str(news_info.get("reason") or "").strip()
                sentiment = str(news_info.get("sentiment") or "").strip()
                if reason:
                    issues = [reason]
                elif sentiment:
                    issues = [f"감성:{sentiment}"]
        if not issues and as_of is None:
            issues = _fallback_issues_from_news_search(
                name,
                stock.get("theme", ""),
                code=str(stock.get("stock_code") or ""),
                limit=3,
                until_dt=news_cutoff,
            )
        e["news_issues"] = issues
        e["news_summary"] = str(news_info.get("summary", "")) if news_info else ""

        # 뉴스 기반 리스크 체크
        RISK_KEYWORDS = {
            "유상증자", "유증", "오너리스크", "불법", "조사", "압수수색",
            "회생", "파산", "손실", "적자", "분식회계", "배임", "횡령",
            "감사보고", "제재", "소송", "배상", "청구", "상장폐지", "퇴출",
        }
        news_risks = []
        for issue in issues:
            for rk in RISK_KEYWORDS:
                if rk in issue:
                    news_risks.append(issue)
                    break

        # 공통 전략 점수표 적용 (참고값) + 실제 종가베팅 선발 점수 계산
        score = score_stock(e, issues_to_news_texts(issues), adaptive=adaptive)
        legacy_total = float(score.get("total") or 0.0)
        edge = _overnight_edge_score(e)
        score_with_edge = dict(score)
        score_with_edge["legacy_total"] = legacy_total
        score_with_edge["overnight_edge"] = edge
        score_with_edge["total"] = edge["total"]
        e["score_breakdown"] = score_with_edge
        e["legacy_screen_score"] = legacy_total
        e["overnight_edge_score"] = edge["total"]
        e["overnight_edge_breakdown"] = edge.get("components") or {}
        e["overnight_edge_notes"] = edge.get("notes") or []
        e["screen_score"] = edge["total"]

        # ════════════════════════════════════
        # 위험등급 분류
        # ════════════════════════════════════
        rsi = e.get("rsi", 50.0)
        warnings = []
        ultra_reasons = []

        # 진짜 매도 불능에 가까운 수준만 hard block으로 두고,
        # 애매한 유동성은 위험 추천에서 작은 비중으로 다룬다.
        if e["is_sanghan"]:
            ultra_reasons.append(f"상한가 구간 ({stock_diff:+.1f}%)")
        chase_block = _chase_hard_block_reason(e)
        if chase_block:
            ultra_reasons.append(chase_block)
        if tv < HARD_MIN_TRADING_VALUE:
            ultra_reasons.append(f"거래대금 부족 ({tv//100_000_000}억)")
        elif tv < min_trading_value:
            warnings.append(f"거래대금 얇음 ({tv//100_000_000}억)")
        if vr < HARD_MIN_VOLUME_RATIO:
            ultra_reasons.append(f"거래량 미달 (20일평균 {vr}배)")
        elif vr < MIN_VOLUME_RATIO:
            warnings.append(f"거래량 약함 (20일평균 {vr}배)")
        inv_f = e.get("inv_foreign", 0)
        inv_i = e.get("inv_inst", 0)
        if inv_f < 0 and inv_i < 0:
            ultra_reasons.append(f"외국인({inv_f:+,})+기관({inv_i:+,}) 동시 매도")
        if not e.get("above_ma5", True):
            ultra_reasons.append(f"종가 < MA5({e.get('ma5',0):,.0f})")

        # 요청 반영: 악재 하나라도 있으면 즉시 초고위험
        if news_risks:
            ultra_reasons.append(f"악재 뉴스 감지: {', '.join(news_risks[:3])}")

        if rsi > MAX_RSI_MAIN:
            warnings.append(f"RSI {rsi:.1f} 과매수")
        if stock_diff >= HIGH_DAILY_GAIN:
            warnings.append(f"당일 {stock_diff:+.1f}% 급등")
        overnight_verdict = str(e.get("overnight_verdict") or "")
        overnight_score = float(e.get("overnight_score") or 0)
        if overnight_verdict == "위험":
            warnings.append(f"오버나이트 기술엔진 위험 ({overnight_score:.0f}점)")
        elif overnight_verdict in ("보류", "데이터 부족"):
            warnings.append(f"오버나이트 기술엔진 {overnight_verdict} ({overnight_score:.0f}점)")

        if ultra_reasons:
            e["bucket"] = "ultra_high_risk"
            e["legacy_bucket"] = "ultra_high_risk"
            e["risk_warnings"] = ultra_reasons + warnings
            ultra_high_risk_pool.append(e)
            filtered_out.append({"name": name, "reason": "; ".join(ultra_reasons)})
        elif warnings:
            e["bucket"] = "high_risk"
            e["legacy_bucket"] = "high_risk"
            e["risk_warnings"] = warnings
            high_risk_pool.append(e)
        else:
            e["bucket"] = "main"
            e["legacy_bucket"] = "main"
            main_pool.append(e)

    main_pool.sort(     key=lambda x: x["overnight_edge_score"], reverse=True)
    high_risk_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)
    ultra_high_risk_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)

    selected_mode = str(bucket_mode or "two_way").lower()
    v3_shadow_variants: dict[str, dict] = {}
    if include_v3_shadow or selected_mode == V3_ENGINE_NAME:
        try:
            all_enriched = main_pool + high_risk_pool + ultra_high_risk_pool
            v3_shadow_variants = {
                "score_only": select_live_v3_candidates(all_enriched),
                "gain_2_6": select_live_v3_candidates(
                    all_enriched,
                    regular_gain_range=(V3_GAIN_BAND_MIN_PCT, V3_GAIN_BAND_MAX_PCT),
                ),
                "gain_2_6_t80": select_live_v3_candidates(
                    all_enriched,
                    regular_threshold=V3_STRICT_SHADOW_THRESHOLD,
                    regular_gain_range=(V3_GAIN_BAND_MIN_PCT, V3_GAIN_BAND_MAX_PCT),
                ),
            }
        except Exception as exc:
            if selected_mode == V3_ENGINE_NAME:
                raise
            logger.warning("V3 shadow 계산 실패 (V2 결과 유지): %s", exc)

    if selected_mode == V3_ENGINE_NAME:
        # 연구 정책을 현재 후보 형식에 연결하는 명시적 그림자 모드다.
        # scheduler 기본값은 계속 mixed_v2이며, 사용자 확인 전 발송에는 쓰지 않는다.
        shadow = v3_shadow_variants["score_only"]
        main_selected = shadow["main"]
        risk_selected = shadow["risk"]
        scored = shadow["scored_candidates"]
        regular_pool = [
            item
            for item in scored
            if not item.get("v3_hard_block_reasons")
            and float(item.get("v3_score") or 0.0) >= V3_REGULAR_THRESHOLD
        ]
        reserve_pool = [item for item in scored if item not in regular_pool]
        logger.info(
            "-- v3 shadow selected regular=%d rescue=%d candidates=%d min1=%s --",
            len(main_selected),
            len(risk_selected),
            shadow["candidate_count"],
            shadow["minimum_pick_satisfied"],
        )
        filter_audit = build_filter_audit(
            mode=V3_ENGINE_NAME,
            scanned_count=total,
            strict_main_pool=main_pool,
            warning_pool=high_risk_pool,
            blocked_pool=ultra_high_risk_pool,
            two_way_main_pool=regular_pool,
            risk_pool=reserve_pool,
            main_selected=main_selected,
            risk_selected=risk_selected,
            filtered_out=filtered_out,
            thresholds={
                "engine": V3_ENGINE_NAME,
                "status": "shadow_only",
                "weights": dict(V3_WEIGHTS),
                "regular_threshold": V3_REGULAR_THRESHOLD,
                "max_regular_picks": V3_MAX_REGULAR_PICKS,
                "minimum_daily_picks": V3_MINIMUM_DAILY_PICKS,
                "minimum_pick_satisfied": shadow["minimum_pick_satisfied"],
                "data_unavailable": shadow["data_unavailable"],
            },
        )
        return {
            "main": main_selected,
            "risk": risk_selected,
            "high_risk": risk_selected,
            "ultra_high_risk": [],
            "filtered_out": [],
            "filter_audit": filter_audit,
            "v3_shadow_variants": v3_shadow_variants,
        }

    if selected_mode in ("mixed_v2", "hybrid_v2"):
        # Mixed v2 is the operational engine picked from the broad 2025-01-01~2026-07-01
        # walk-forward: legacy score 35% + overnight-edge score 65%, then day-gain penalty.
        all_pool = main_pool + high_risk_pool
        mixed_main_pool: list[dict] = []
        risk_pool: list[dict] = []
        reserve_pool: list[dict] = []
        for item in all_pool:
            s = _prepare_mixed_v2_candidate(item)
            risk_notes = list(s.get("risk_warnings") or [])
            score_total = float(s.get("mixed_v2_score") or 0.0)
            min_score = _mixed_v2_min_recommend_score(s)

            if score_total < min_score:
                reserve_ok, reserve_notes = _mixed_v2_diversification_fill_ok(s)
                if reserve_ok:
                    s["bucket"] = "risk"
                    s["two_way_bucket"] = "risk"
                    s["mixed_v2_bucket"] = "daily_fill"
                    s["diversification_fill"] = True
                    s["main_selection_reason"] = "mixed_v2_daily_fill"
                    risk_notes.append(f"혼합형 v2 매일매매 보강: 기본 점수 미달 ({score_total:.1f}점)")
                    s["risk_warnings"] = list(dict.fromkeys(str(x) for x in risk_notes if str(x).strip()))
                    reserve_pool.append(s)
                    continue
                filtered_out.append(
                    {
                        "name": s.get("name", ""),
                        "reason": "; ".join(
                            [f"혼합형 v2 추천 점수 부족 ({score_total:.1f}점 < {min_score:.1f}점)"] + reserve_notes
                        ),
                    }
                )
                continue

            main_ok, main_reason, main_notes = _mixed_v2_main_decision(
                s,
                min_trading_value=min_trading_value,
            )
            if main_ok:
                s["bucket"] = "main"
                s["two_way_bucket"] = "main"
                s["mixed_v2_bucket"] = "main"
                s["main_selection_reason"] = main_reason
                s["main_selection_notes"] = main_notes
                mixed_main_pool.append(s)
            else:
                risk_notes.extend(main_notes)
                s["bucket"] = "risk"
                s["two_way_bucket"] = "risk"
                s["mixed_v2_bucket"] = "risk"
                s["risk_warnings"] = list(dict.fromkeys(str(x) for x in risk_notes if str(x).strip()))
                risk_pool.append(s)

        mixed_main_pool.sort(key=lambda x: float(x.get("mixed_v2_score") or 0.0), reverse=True)
        risk_pool.sort(key=lambda x: float(x.get("mixed_v2_score") or 0.0), reverse=True)
        reserve_pool.sort(key=lambda x: float(x.get("mixed_v2_score") or 0.0), reverse=True)
        risk_selection_pool = _apply_chase_selection_penalty(risk_pool)
        reserve_selection_pool = _apply_chase_selection_penalty(reserve_pool)

        max_recommendations = max(1, min(MIXED_V2_MAX_RECOMMENDATIONS, TWO_WAY_MAX_RECOMMENDATIONS))
        min_recommendations = max(1, min(MIXED_V2_MIN_RECOMMENDATIONS, max_recommendations))
        main_selected = select_with_theme_diversify(
            mixed_main_pool,
            min(1, max_recommendations) if mixed_main_pool else 0,
        )
        remaining = max(0, max_recommendations - len(main_selected))
        risk_selected = select_with_theme_diversify(risk_selection_pool, remaining)

        if len(main_selected) + len(risk_selected) < min_recommendations and reserve_selection_pool:
            used = {(s.get("stock_code"), s.get("name")) for s in main_selected + risk_selected}
            reserve_fill_pool = [
                s for s in reserve_selection_pool
                if (s.get("stock_code"), s.get("name")) not in used
            ]
            reserve_fill = select_with_theme_diversify(
                reserve_fill_pool,
                min_recommendations - len(main_selected) - len(risk_selected),
            )
            for item in reserve_fill:
                risk_notes = [str(x) for x in (item.get("risk_warnings") or []) if str(x).strip()]
                risk_notes.append("혼합형 v2: 매일매매 1픽 보강")
                item["risk_warnings"] = list(dict.fromkeys(risk_notes))
            risk_selected.extend(reserve_fill)

        if not main_selected and risk_selected and all(_risk_candidate_requires_no_main_pause(s) for s in risk_selected):
            keep_n = max(1, min(CHASE_MAX_WHEN_NO_SAFE, len(risk_selected)))
            dropped = risk_selected[keep_n:]
            for item in dropped:
                filtered_out.append(
                    {
                        "name": item.get("name", ""),
                        "reason": "혼합형 v2 메인 0개 + 과열 후보 제한으로 제외",
                    }
                )
            logger.info(
                "mixed-v2 no-main chase cap: selected hot risk picks %d -> %d",
                len(risk_selected),
                keep_n,
            )
            risk_selected = risk_selected[:keep_n]
            for item in risk_selected:
                risk_notes = [str(x) for x in (item.get("risk_warnings") or []) if str(x).strip()]
                risk_notes.append("혼합형 v2: 메인 0개 과열 후보라 최대 1개 제한")
                item["risk_warnings"] = list(dict.fromkeys(risk_notes))

        logger.info(
            "-- mixed-v2 selected main=%d risk=%d pool_main=%d pool_risk=%d reserve=%d --",
            len(main_selected),
            len(risk_selected),
            len(mixed_main_pool),
            len(risk_pool),
            len(reserve_pool),
        )
        filter_audit = build_filter_audit(
            mode=MIXED_V2_ENGINE_NAME,
            scanned_count=total,
            strict_main_pool=main_pool,
            warning_pool=high_risk_pool,
            blocked_pool=ultra_high_risk_pool,
            two_way_main_pool=mixed_main_pool,
            risk_pool=risk_selection_pool + reserve_selection_pool,
            main_selected=main_selected,
            risk_selected=risk_selected,
            filtered_out=filtered_out,
            thresholds={
                "engine": MIXED_V2_ENGINE_NAME,
                "max_recommendations": max_recommendations,
                "min_recommendations": min_recommendations,
                "legacy_weight": MIXED_V2_LEGACY_WEIGHT,
                "edge_weight": MIXED_V2_EDGE_WEIGHT,
                "krx_min_recommend_score": MIXED_V2_MIN_RECOMMEND_SCORE_KRX,
                "nxt_min_recommend_score": MIXED_V2_MIN_RECOMMEND_SCORE_NXT,
                "krx_main_score_threshold": MIXED_V2_MAIN_SCORE_THRESHOLD_KRX,
                "nxt_main_score_threshold": MIXED_V2_MAIN_SCORE_THRESHOLD_NXT,
                "krx_main_max_daily_gain": MIXED_V2_MAIN_MAX_DAILY_GAIN_KRX,
                "nxt_main_max_daily_gain": MIXED_V2_MAIN_MAX_DAILY_GAIN_NXT,
                "krx_min_edge_for_main": MIXED_V2_MIN_EDGE_FOR_MAIN_KRX,
                "nxt_min_edge_for_main": MIXED_V2_MIN_EDGE_FOR_MAIN_NXT,
                "krx_day_gain_penalty_after": MIXED_V2_DAY_GAIN_PENALTY_AFTER_KRX,
                "nxt_day_gain_penalty_after": MIXED_V2_DAY_GAIN_PENALTY_AFTER_NXT,
                "krx_day_gain_penalty_per_pct": MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_KRX,
                "nxt_day_gain_penalty_per_pct": MIXED_V2_DAY_GAIN_PENALTY_PER_PCT_NXT,
                "diversification_score_relax": MIXED_V2_DIVERSIFICATION_SCORE_RELAX,
                "diversification_min_edge_score": MIXED_V2_DIVERSIFICATION_MIN_EDGE_SCORE,
                "diversification_min_legacy_score": MIXED_V2_DIVERSIFICATION_MIN_LEGACY_SCORE,
                "hard_min_trading_value": HARD_MIN_TRADING_VALUE,
                "chase_hard_block_daily_gain": CHASE_HARD_BLOCK_DAILY_GAIN,
                "chase_max_when_no_safe": CHASE_MAX_WHEN_NO_SAFE,
            },
        )
        result = {
            "main": main_selected,
            "risk": risk_selected,
            "high_risk": risk_selected,
            "ultra_high_risk": [],
            "filtered_out": [],
            "filter_audit": filter_audit,
        }
        if v3_shadow_variants:
            result["v3_shadow_variants"] = v3_shadow_variants
        return result

    if selected_mode == "two_way":
        # Ultra-high-risk rows are hard blocks: thin liquidity, bad news,
        # broken trend, or other reasons that should never refill an empty slot.
        all_pool = main_pool + high_risk_pool
        two_way_main_pool: list[dict] = []
        risk_pool: list[dict] = []
        reserve_pool: list[dict] = []
        for item in all_pool:
            s = dict(item)
            risk_notes = list(s.get("risk_warnings") or [])
            score_total = float(s.get("screen_score") or 0.0)
            stock_gain = float(s.get("stock_diff") or 0.0)
            overnight_verdict = str(s.get("overnight_verdict") or "")
            if score_total < TWO_WAY_MIN_RECOMMEND_SCORE:
                reserve_ok, reserve_notes = _two_way_diversification_fill_ok(s)
                if reserve_ok:
                    s["bucket"] = "risk"
                    s["two_way_bucket"] = "risk"
                    s["diversification_fill"] = True
                    s["main_selection_reason"] = "diversification_fill"
                    risk_notes.append(f"분산 보강 후보: 기본 점수 미달 ({score_total:.1f}점)")
                    s["risk_warnings"] = list(dict.fromkeys(str(x) for x in risk_notes if str(x).strip()))
                    reserve_pool.append(s)
                    continue
                filtered_out.append(
                    {
                        "name": s.get("name", ""),
                        "reason": "; ".join(
                            [f"종가베팅 기대값 부족 ({score_total:.1f}점)"] + reserve_notes
                        ),
                    }
                )
                continue
            main_ok, main_reason, main_notes = _two_way_main_decision(
                s,
                min_trading_value=min_trading_value,
            )
            if main_ok:
                s["bucket"] = "main"
                s["two_way_bucket"] = "main"
                s["main_selection_reason"] = main_reason
                s["main_selection_notes"] = main_notes
                two_way_main_pool.append(s)
            else:
                risk_notes.extend(main_notes)
                if not bool(s.get("above_ma5", True)):
                    risk_notes.append(f"종가 < MA5({s.get('ma5',0):,.0f})")
                if overnight_verdict in ("위험", "보류", "데이터 부족"):
                    risk_notes.append(f"오버나이트 기술엔진 {overnight_verdict} ({float(s.get('overnight_score') or 0):.0f}점)")
                s["bucket"] = "risk"
                s["two_way_bucket"] = "risk"
                # 순서를 보존하면서 중복 제거
                s["risk_warnings"] = list(dict.fromkeys(str(x) for x in risk_notes if str(x).strip()))
                risk_pool.append(s)

        two_way_main_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)
        risk_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)
        reserve_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)
        risk_selection_pool = _apply_chase_selection_penalty(risk_pool)
        reserve_selection_pool = _apply_chase_selection_penalty(reserve_pool)

        main_selected = select_with_theme_diversify(
            two_way_main_pool,
            min(1, TWO_WAY_MAX_RECOMMENDATIONS) if two_way_main_pool else 0,
        )
        remaining = max(0, TWO_WAY_MAX_RECOMMENDATIONS - len(main_selected))
        risk_selected = select_with_theme_diversify(risk_selection_pool, remaining)

        min_recommendations = min(TWO_WAY_MIN_RECOMMENDATIONS, TWO_WAY_MAX_RECOMMENDATIONS)
        if len(main_selected) + len(risk_selected) < min_recommendations and reserve_selection_pool:
            used = {(s.get("stock_code"), s.get("name")) for s in main_selected + risk_selected}
            reserve_fill_pool = [
                s for s in reserve_selection_pool
                if (s.get("stock_code"), s.get("name")) not in used
            ]
            reserve_fill = select_with_theme_diversify(
                reserve_fill_pool,
                min_recommendations - len(main_selected) - len(risk_selected),
            )
            risk_selected.extend(reserve_fill)

        if len(main_selected) + len(risk_selected) < TWO_WAY_MAX_RECOMMENDATIONS:
            used = {(s.get("stock_code"), s.get("name")) for s in main_selected + risk_selected}
            fill_pool = [
                s for s in (two_way_main_pool + risk_selection_pool)
                if (s.get("stock_code"), s.get("name")) not in used
            ]
            fill_pool.sort(key=lambda x: x["overnight_edge_score"], reverse=True)
            fill = select_with_theme_diversify(
                fill_pool,
                TWO_WAY_MAX_RECOMMENDATIONS - len(main_selected) - len(risk_selected),
            )
            for item in fill:
                if item.get("bucket") == "main":
                    main_selected.append(item)
                else:
                    risk_selected.append(item)

        if not main_selected and risk_selected and all(_risk_candidate_requires_no_main_pause(s) for s in risk_selected):
            keep_n = max(0, min(CHASE_MAX_WHEN_NO_SAFE, len(risk_selected)))
            dropped = risk_selected[keep_n:]
            for item in dropped:
                filtered_out.append(
                    {
                        "name": item.get("name", ""),
                        "reason": "메인 0개 + 과열 후보 제한으로 제외",
                    }
                )
            logger.info(
                "two-way no-main chase cap: selected hot risk picks %d -> %d",
                len(risk_selected),
                keep_n,
            )
            risk_selected = risk_selected[:keep_n]
            for item in risk_selected:
                risk_notes = [str(x) for x in (item.get("risk_warnings") or []) if str(x).strip()]
                risk_notes.append("메인 0개: 과열 후보라 최대 1개 제한 추천")
                item["risk_warnings"] = list(dict.fromkeys(risk_notes))

        logger.info(
            "-- two-way selected main=%d risk=%d pool_main=%d pool_risk=%d --",
            len(main_selected),
            len(risk_selected),
            len(two_way_main_pool),
            len(risk_pool),
        )
        filter_audit = build_filter_audit(
            mode="two_way",
            scanned_count=total,
            strict_main_pool=main_pool,
            warning_pool=high_risk_pool,
            blocked_pool=ultra_high_risk_pool,
            two_way_main_pool=two_way_main_pool,
            risk_pool=risk_selection_pool + reserve_selection_pool,
            main_selected=main_selected,
            risk_selected=risk_selected,
            filtered_out=filtered_out,
            thresholds={
                "max_recommendations": TWO_WAY_MAX_RECOMMENDATIONS,
                "min_recommendations": TWO_WAY_MIN_RECOMMENDATIONS,
                "min_main": TWO_WAY_MIN_MAIN,
                "min_recommend_score": TWO_WAY_MIN_RECOMMEND_SCORE,
                "diversification_min_score": TWO_WAY_DIVERSIFICATION_MIN_SCORE,
                "diversification_min_overnight_score": TWO_WAY_DIVERSIFICATION_MIN_OVERNIGHT_SCORE,
                "diversification_max_daily_gain": TWO_WAY_DIVERSIFICATION_MAX_DAILY_GAIN,
                "main_score_threshold": TWO_WAY_MAIN_SCORE_THRESHOLD,
                "main_max_daily_gain": TWO_WAY_MAIN_MAX_DAILY_GAIN,
                "chase_avoid_daily_gain": CHASE_AVOID_DAILY_GAIN,
                "chase_hard_block_daily_gain": CHASE_HARD_BLOCK_DAILY_GAIN,
                "chase_rsi_hard_block_daily_gain": CHASE_RSI_HARD_BLOCK_DAILY_GAIN,
                "chase_selection_penalty": CHASE_SELECTION_PENALTY,
                "chase_max_when_no_safe": CHASE_MAX_WHEN_NO_SAFE,
                "main_strong_score_threshold": TWO_WAY_MAIN_STRONG_SCORE_THRESHOLD,
                "main_strong_max_daily_gain": TWO_WAY_MAIN_STRONG_MAX_DAILY_GAIN,
                "main_min_overnight_score": TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE,
                "main_min_volume_ratio": TWO_WAY_MAIN_MIN_VOLUME_RATIO,
                "main_fallback": "disabled",
                "no_main_all_hot_pause": True,
                "min_trading_value": min_trading_value,
                "hard_min_trading_value": HARD_MIN_TRADING_VALUE,
                "min_volume_ratio": MIN_VOLUME_RATIO,
                "hard_min_volume_ratio": HARD_MIN_VOLUME_RATIO,
                "max_rsi_main": MAX_RSI_MAIN,
            },
        )
        logger.info(
            "filter audit: scanned=%d pool_main=%d pool_risk=%d selected_main=%d selected_risk=%d",
            filter_audit["scanned_count"],
            filter_audit["pool_counts"]["two_way_main"],
            filter_audit["pool_counts"]["two_way_risk"],
            filter_audit["selected_counts"]["main"],
            filter_audit["selected_counts"]["risk"],
        )
        return {
            "main": main_selected,
            "risk": risk_selected,
            # 하위호환: 아직 high_risk 키를 읽는 오래된 분석 도구는 risk와 같은 목록을 본다.
            "high_risk": risk_selected,
            "ultra_high_risk": [],
            "filtered_out": [],
            "filter_audit": filter_audit,
        }

    # 필터링 로그 출력
    if filtered_out:
        logger.info("-- hard filtered %d --", len(filtered_out))
        for f in filtered_out:
            logger.info("  X %s: %s", f["name"], f["reason"])
    if high_risk_pool:
        logger.info("-- high risk %d --", len(high_risk_pool))
        for h in high_risk_pool:
            logger.info("  ! %s: %s", h["name"], ", ".join(h.get("risk_warnings", [])))
    if ultra_high_risk_pool:
        logger.info("-- ultra high risk %d --", len(ultra_high_risk_pool))
        for u in ultra_high_risk_pool:
            logger.info("  !! %s: %s", u["name"], ", ".join(u.get("risk_warnings", [])))

    main_selected = select_with_theme_diversify(main_pool, main_top_n)
    high_risk_selected = select_with_theme_diversify(high_risk_pool, high_risk_top_n)
    if main_selected:
        logger.info(
            "메인 테마 분산 선택: %s",
            ", ".join(
                f"{s.get('name')}({s.get('theme')}, pen={s.get('theme_diversify_penalty', 0):+.0f})"
                for s in main_selected
            ),
        )

    filter_audit = build_filter_audit(
        mode="legacy",
        scanned_count=total,
        strict_main_pool=main_pool,
        warning_pool=high_risk_pool,
        blocked_pool=ultra_high_risk_pool,
        two_way_main_pool=main_pool,
        risk_pool=high_risk_pool + ultra_high_risk_pool,
        main_selected=main_selected,
        risk_selected=high_risk_selected + ultra_high_risk_pool[:max(0, int(ultra_high_risk_top_n))],
        filtered_out=filtered_out,
        thresholds={
            "main_top_n": main_top_n,
            "high_risk_top_n": high_risk_top_n,
            "ultra_high_risk_top_n": ultra_high_risk_top_n,
            "min_trading_value": min_trading_value,
            "min_volume_ratio": MIN_VOLUME_RATIO,
            "max_rsi_main": MAX_RSI_MAIN,
        },
    )

    return {
        "main":         main_selected,
        "high_risk":    high_risk_selected,
        "ultra_high_risk": ultra_high_risk_pool[:max(0, int(ultra_high_risk_top_n))],
        "filtered_out": filtered_out,
        "filter_audit": filter_audit,
    }
