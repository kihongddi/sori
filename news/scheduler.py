# scheduler.py
# 자동 스케줄 관리 — 평일만 실행 (주말 휴장)
#
# 타임라인 (월~금):
#   07:00 — 아침 뉴스 요약 (밤새 텔레그램 채널 뉴스 요약, raw 전송 없음)
#            ※ 월요일은 금~일 주말 뉴스 포함
#   12:00 — 어제 추천 피드백 (종목별 상세 + 학습; 성적표 /report 는 수동)
#            ※ 월요일은 금요일 추천 기준 (주말 건너뜀)
#   14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음, 15:00 스크리너에서 활용)
#   15:00 — 오버나이트 스윙 종목 추천 (테마 뉴스 수집 → 스크리닝 → AI 분석)

import asyncio
import calendar
import json
import logging
import os
import re
import time as _time_module
from datetime import time, datetime, timedelta
from functools import lru_cache, partial
from pathlib import Path
from typing import Callable
from telegram.ext import ContextTypes
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message, send_message_ok, send_status_alert, _split_message
from utils.market_calendar import is_market_day
import pytz

logger = logging.getLogger("sori.scheduler")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)  # 월~금 (python-telegram-bot: 0=Mon, 6=Sun)
_REALTIME_INTERVAL_SECONDS = 120  # 로컬 운영 기준: 2분 간격
_DAILY_RECOMM_PATH = Path("data/daily_recommendations.json")
_REALTIME_ALERT_STATE_PATH = Path("data/realtime_alert_state.json")
_MONTHLY_REPORT_STATE_PATH = Path("data/monthly_report_state.json")
_ops_counters: dict[str, dict[str, int]] = {}
_swing_reco_running: bool = False
_evening_signal_running: bool = False
_realtime_alert_running: bool = False


def _ops_day_key(now: datetime | None = None) -> str:
    now = now or datetime.now(tz=_KST)
    today = now.date()
    for old in list(_ops_counters.keys()):
        try:
            old_date = datetime.strptime(str(old), "%Y-%m-%d").date()
            if (today - old_date).days > 30:
                del _ops_counters[old]
        except Exception:
            del _ops_counters[old]
    return now.strftime("%Y-%m-%d")


def _ops_inc(counter: str, amount: int = 1) -> None:
    day = _ops_day_key()
    box = _ops_counters.setdefault(day, {})
    box[counter] = int(box.get(counter, 0)) + int(amount)


def _ops_get(counter: str, day: str | None = None) -> int:
    day_key = day or _ops_day_key()
    return int(_ops_counters.get(day_key, {}).get(counter, 0))


def _load_daily_recommendations() -> dict:
    try:
        if _DAILY_RECOMM_PATH.exists():
            return json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("daily recommendations 로드 실패: %s", e)
    return {}


def _save_daily_recommendations(payload: dict):
    try:
        _DAILY_RECOMM_PATH.parent.mkdir(parents=True, exist_ok=True)
        _DAILY_RECOMM_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("daily recommendations 저장 실패: %s", e)


def _save_today_recommendations(items: list[dict]):
    key = datetime.now(tz=_KST).strftime("%Y-%m-%d")
    store = _load_daily_recommendations()
    store[key] = {
        "created_at": datetime.now(tz=_KST).strftime("%Y-%m-%dT%H:%M:%S"),
        "items": items,
    }
    _save_daily_recommendations(store)


def _load_monthly_report_state() -> dict:
    try:
        if _MONTHLY_REPORT_STATE_PATH.exists():
            return json.loads(_MONTHLY_REPORT_STATE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("monthly_report_state 로드 실패: %s", e)
    return {}


def _save_monthly_report_state(state: dict):
    try:
        _MONTHLY_REPORT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _MONTHLY_REPORT_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("monthly_report_state 저장 실패: %s", e)


def _is_month_end_kst(now: datetime) -> bool:
    last_day = calendar.monthrange(now.year, now.month)[1]
    return now.day == last_day

def _record_job_run(job_name: str):
    """정상 스케줄 실행 후 job_state.json에 기록 (boot catch-up 중복 방지)."""
    path = Path("data/job_state.json")
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        state = {}
    state[job_name] = datetime.now(tz=_KST).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("job_state.json 기록 실패 (%s): %s", job_name, e)


def _run_sync(func, *args):
    """동기 함수를 executor에서 실행 (이벤트 루프 블로킹 방지)."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, func, *args)


def _dedupe_stocks_by_code(items: list[dict]) -> list[dict]:
    """같은 종목이 중복 포함된 경우 첫 항목만 유지."""
    out: list[dict] = []
    seen: set[str] = set()
    for row in items or []:
        code = str(row.get("stock_code") or row.get("code") or "").strip()
        if not code:
            out.append(row)
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append(row)
    return out


@lru_cache(maxsize=4096)
def _is_nxt_code(code: str) -> bool:
    try:
        from stock.data import is_nxt_eligible
        return bool(is_nxt_eligible(code))
    except Exception:
        return False


def _market_tag(name: str = "", code: str = "", payload: dict | None = None) -> str:
    payload = payload or {}
    th = payload.get("trading_hours")
    if isinstance(th, dict) and "nxt" in th:
        return "[NXT]" if bool(th.get("nxt")) else "[KRX]"
    if payload.get("market_tag") in ("[NXT]", "[KRX]"):
        return str(payload.get("market_tag"))
    if code and _is_nxt_code(str(code).strip()):
        return "[NXT]"
    return "[KRX]"


async def job_morning_review(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 07:00 — 아침 뉴스 요약
    밤새(어제 15:00 이후) 텔레그램 채널에서 수집된 뉴스를 AI 요약 후 전송.
    raw 뉴스 전송 없음 — 요약본만.
    ※ 백테스트/피드백은 12:00 job으로 분리됨.
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_morning_review skip")
        return
    logger.info("[로컬] job_morning_review 시작")
    try:
        if not await _run_sync(send_message_ok, "🌅 아침 브리핑"):
            logger.error("🌅 아침 브리핑 미전달 — job_state 미기록(이후 catch-up에서 재시도)")
            return

        from news.news_db import get_news_since

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0

        if is_monday:
            # 월요일: 금요일 15:00 이후 ~ 지금 (주말 동안 쌓인 것)
            news = await _run_sync(get_news_since, 3, 200, 15)
            news_label = "주말 뉴스 요약 (금~일)"
        else:
            # 화~금: 어제 15:00 이후 ~ 지금 (약 16시간)
            news = await _run_sync(get_news_since, 1, 100, 15)
            news_label = "밤새 뉴스 요약"

        if news:
            texts = [f"[{n.get('source','')}] {n['title']}" for n in news if n.get("title")]
            if texts:
                summary = await _run_sync(summarize_catchup, texts)
                if summary:
                    chunks = _split_message(f"📰 <b>[{news_label}]</b> {len(texts)}건\n\n{summary}")
                    for chunk in chunks:
                        if not await _run_sync(send_message_ok, chunk):
                            logger.error("아침 뉴스 본문 미전달 — job_state 미기록")
                            return
                else:
                    from telegram_bot.sender import send_error_alert
                    await _run_sync(send_error_alert, "아침 뉴스 AI 요약 실패",
                                    Exception("summarize_catchup 반환값 없음"))
                    return

                # 전날 추천 종목이 뉴스에 언급되었는지 체크
                try:
                    from stock.backtest import get_recommendations_by_date
                    yesterday = (datetime.now(tz=_KST) - timedelta(days=1)).date()
                    recs = await _run_sync(get_recommendations_by_date, yesterday)
                    if recs:
                        matched = []
                        for r in recs:
                            name = r["name"]
                            theme = r["theme"]
                            for t in texts:
                                if name in t or (theme and theme in t):
                                    tag = r.get("market_tag", "[KRX]")
                                    matched.append(f"• {tag} {name}" + (f" (테마: {theme})" if theme else ""))
                                    break
                        if matched:
                            if not await _run_sync(
                                send_message_ok,
                                f"🔔 <b>[전날 추천 종목 뉴스 언급]</b>\n" + "\n".join(matched),
                            ):
                                logger.error("추천 언급 안내 미전달 — job_state 미기록")
                                return
                except Exception:
                    pass
            else:
                if not await _run_sync(
                    send_message_ok,
                    "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                    "채널 리더(channel_reader.py)가 실행 중인지 확인 필요",
                ):
                    logger.error("뉴스 없음 안내 미전달 — job_state 미기록")
                    return
        else:
            if not await _run_sync(
                send_message_ok,
                "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                "채널 리더(channel_reader.py)가 실행 중인지 확인 필요",
            ):
                logger.error("뉴스 없음 안내 미전달 — job_state 미기록")
                return

        _record_job_run("job_morning_review")
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "07:00 아침 뉴스 요약 오류", e, traceback.format_exc()[-600:])


async def job_noon_feedback(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 12:00 — 어제 추천 피드백
    어제 15:00에 추천한 종목이 오늘 장에서 어떻게 됐는지 분석.
    ※ 월요일은 금요일 추천 기준 (주말 이틀 건너뜀)
    """
    logger.info("[로컬] job_noon_feedback 시작")
    try:
        from stock.backtest import (
            evaluate_yesterday,
            generate_learning_report,
            diagnose_noon_feedback_empty,
        )

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0
        day_label = "금요일" if is_monday else "어제"

        await _run_sync(send_message,
            f"📋 <b>[12:00 피드백]</b> {day_label} 추천 종목 결과 분석 중..."
        )

        days_back = 3 if is_monday else 1
        results = await _run_sync(evaluate_yesterday, days_back)
        if not results:
            detail = await _run_sync(diagnose_noon_feedback_empty, days_back)
            await _run_sync(send_message, detail)
            _record_job_run("job_noon_feedback")
            return

        # 성적표(get_report)는 /report 로만 보냄 (12:00에 자동 전송하지 않음)

        # 종목별 상세 피드백 (복사/재학습용)
        try:
            from stock.backtest import build_feedback_detail_report
            detail_report = await _run_sync(build_feedback_detail_report, results)
            if detail_report:
                for chunk in _split_message(detail_report):
                    await _run_sync(send_message, chunk)
        except Exception as _de:
            logger.warning("정오 상세 피드백 생성 실패 (계속 진행): %s", _de)

        # 학습 보고서
        learning = await _run_sync(generate_learning_report, results)
        if learning:
            header = f"🎓 <b>[학습 보고서]</b> {day_label} 추천 분석\n\n"
            full = header + learning
            for chunk in _split_message(full):
                await _run_sync(send_message, chunk)

        # 적응형 가중치 리포트 (공통 점수엔진 학습 상태)
        try:
            from stock.backtest import (
                get_adaptive_weight_adjustments,
                get_adaptive_weight_adjustments_by_days,
            )
            from stock.strategy_score import normalize_weights
            w = await _run_sync(get_adaptive_weight_adjustments)
            w7 = await _run_sync(get_adaptive_weight_adjustments_by_days, 7)

            def _fmt_factor(v: float) -> str:
                pct = (float(v) - 1.0) * 100.0
                return f"{float(v):.3f} ({pct:+.1f}%)"

            def _fmt_delta(now_v: float, past_v: float) -> str:
                return f"{(float(now_v) - float(past_v)) * 100:+.1f}%p"

            if _is_adaptive_weight_meaningful(w, w7):
                nw = normalize_weights(w)
                await _run_sync(
                    send_message,
                    "🧠 <b>[점수표 적응 가중치]</b>\n"
                    f"- 뉴스: {_fmt_factor(w.get('news', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('news', 1.0), w7.get('news', 1.0))}\n"
                    f"- 수급: {_fmt_factor(w.get('flow', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('flow', 1.0), w7.get('flow', 1.0))}\n"
                    f"- 퀀트: {_fmt_factor(w.get('quant', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('quant', 1.0), w7.get('quant', 1.0))}\n"
                    f"- 테마: {_fmt_factor(w.get('theme', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('theme', 1.0), w7.get('theme', 1.0))}\n"
                    f"- 학습 표본: 전체 {int(w.get('sample', 0))}건 / 최근7일 {int(w7.get('sample', 0))}건\n\n"
                    "<b>[오늘 반영 정규화 가중치]</b>\n"
                    f"- 뉴스 {nw.get('news', 0):.1f} / 수급 {nw.get('flow', 0):.1f} / "
                    f"퀀트 {nw.get('quant', 0):.1f} / 테마 {nw.get('theme', 0):.1f}\n\n"
                    "※ 1.000이 기준값, +는 비중 강화 / -는 비중 축소",
                )
            else:
                logger.info("적응 가중치 변화 없음/표본 부족 — 전송 생략")
        except Exception as _we:
            logger.warning("적응 가중치 리포트 전송 실패 (계속 진행): %s", _we)

        # 오늘 상승 테마 + 캐치업 후보 (top 3 테마, 각 top 3 종목)
        try:
            from stock.theme_mapper import get_rising_themes, find_catch_up_stocks
            rising = await _run_sync(get_rising_themes, 3.0, 3)
            if rising:
                lines = ["\n🔥 <b>[오늘 상승 테마 & 캐치업 후보]</b>"]
                for theme in rising:
                    theme_name = theme.get("keyword", "")
                    theme_diff = theme.get("diff", 0)
                    theme_code = theme.get("keyword_idx", "")
                    lines.append(f"\n#{theme['rank']} {theme_name} <b>{theme_diff:+.1f}%</b>")

                    if theme_code:
                        catch = await _run_sync(find_catch_up_stocks, theme_code, 10.0)
                        catch_up = catch.get("catch_up", [])[:3]
                        if catch_up:
                            for s in catch_up:
                                tag = _market_tag(s.get("name", ""), s.get("code", ""), s)
                                lines.append(
                                    f"  ↳ {tag} {s['name']}({s['code']}) | "
                                    f"캐치업갭 {s['catch_up_gap']}% | 현재 {s['change_pct']:+.1f}%"
                                )
                        else:
                            lines.append("  ↳ 캐치업 후보 없음")
                    else:
                        lines.append("  ↳ 테마 코드 없음")

                await _run_sync(send_message, "\n".join(lines))
        except Exception as _te:
            logger.warning("정오 테마 캐치업 분석 실패 (계속 진행): %s", _te)

        _record_job_run("job_noon_feedback")

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "12:00 피드백 오류", e, traceback.format_exc()[-600:])


async def resend_noon_feedback_for_rec_date(
    rec_date_iso: str,
    *,
    include_extras: bool = True,
    intro_prefix: str = "🔄 <b>[12:00 피드백 재전송]</b>",
) -> bool:
    """
    이미 평가된 추천일(rec_date)에 대해 상세·학습(및 선택적으로 가중치·테마)만 다시 보낸다.
    DB의 entry·T+1 값은 사전에 merge_json / reprice 로 맞춰 둘 것.
    """
    from stock.backtest import (
        build_feedback_detail_report,
        generate_learning_report,
        get_evaluated_feedback_results_for_rec_date,
    )

    label = f"추천일 {rec_date_iso}"
    await _run_sync(
        send_message,
        f"{intro_prefix} {label} 기준 종목별 상세·학습을 다시 보냅니다…",
    )
    results = await _run_sync(get_evaluated_feedback_results_for_rec_date, rec_date_iso)
    if not results:
        await _run_sync(
            send_message,
            f"⚠️ {label} 에 evaluated=1 인 추천이 없습니다. DB·날짜를 확인하세요.",
        )
        return False

    try:
        detail_report = await _run_sync(build_feedback_detail_report, results)
        if detail_report:
            for chunk in _split_message(detail_report):
                await _run_sync(send_message, chunk)
    except Exception as _de:
        logger.warning("정오 상세 재전송 실패: %s", _de)

    learning = await _run_sync(generate_learning_report, results)
    if learning:
        full = f"🎓 <b>[학습 보고서]</b> {label} 분석 (재전송)\n\n" + learning
        for chunk in _split_message(full):
            await _run_sync(send_message, chunk)

    if not include_extras:
        return True

    try:
        from stock.backtest import (
            get_adaptive_weight_adjustments,
            get_adaptive_weight_adjustments_by_days,
        )
        from stock.strategy_score import normalize_weights

        w = await _run_sync(get_adaptive_weight_adjustments)
        w7 = await _run_sync(get_adaptive_weight_adjustments_by_days, 7)

        def _fmt_factor(v: float) -> str:
            pct = (float(v) - 1.0) * 100.0
            return f"{float(v):.3f} ({pct:+.1f}%)"

        def _fmt_delta(now_v: float, past_v: float) -> str:
            return f"{(float(now_v) - float(past_v)) * 100:+.1f}%p"

        if _is_adaptive_weight_meaningful(w, w7):
            nw = normalize_weights(w)
            await _run_sync(
                send_message,
                "🧠 <b>[점수표 적응 가중치]</b> (재전송)\n"
                f"- 뉴스: {_fmt_factor(w.get('news', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('news', 1.0), w7.get('news', 1.0))}\n"
                f"- 수급: {_fmt_factor(w.get('flow', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('flow', 1.0), w7.get('flow', 1.0))}\n"
                f"- 퀀트: {_fmt_factor(w.get('quant', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('quant', 1.0), w7.get('quant', 1.0))}\n"
                f"- 테마: {_fmt_factor(w.get('theme', 1.0))} | 최근7일 대비 {_fmt_delta(w.get('theme', 1.0), w7.get('theme', 1.0))}\n"
                f"- 학습 표본: 전체 {int(w.get('sample', 0))}건 / 최근7일 {int(w7.get('sample', 0))}건\n\n"
                "<b>[오늘 반영 정규화 가중치]</b>\n"
                f"- 뉴스 {nw.get('news', 0):.1f} / 수급 {nw.get('flow', 0):.1f} / "
                f"퀀트 {nw.get('quant', 0):.1f} / 테마 {nw.get('theme', 0):.1f}\n\n"
                "※ 1.000이 기준값, +는 비중 강화 / -는 비중 축소",
            )
        else:
            logger.info("적응 가중치 변화 없음/표본 부족(재전송) — 전송 생략")
    except Exception as _we:
        logger.warning("적응 가중치 재전송 실패: %s", _we)

    try:
        from stock.theme_mapper import get_rising_themes, find_catch_up_stocks

        rising = await _run_sync(get_rising_themes, 3.0, 3)
        if rising:
            lines = ["\n🔥 <b>[오늘 상승 테마 & 캐치업 후보]</b> (재전송)"]
            for theme in rising:
                theme_name = theme.get("keyword", "")
                theme_diff = theme.get("diff", 0)
                theme_code = theme.get("keyword_idx", "")
                lines.append(f"\n#{theme['rank']} {theme_name} <b>{theme_diff:+.1f}%</b>")

                if theme_code:
                    catch = await _run_sync(find_catch_up_stocks, theme_code, 10.0)
                    catch_up = catch.get("catch_up", [])[:3]
                    if catch_up:
                        for s in catch_up:
                            tag = _market_tag(s.get("name", ""), s.get("code", ""), s)
                            lines.append(
                                f"  ↳ {tag} {s['name']}({s['code']}) | "
                                f"캐치업갭 {s['catch_up_gap']}% | 현재 {s['change_pct']:+.1f}%"
                            )
                    else:
                        lines.append("  ↳ 캐치업 후보 없음")
                else:
                    lines.append("  ↳ 테마 코드 없음")

            await _run_sync(send_message, "\n".join(lines))
    except Exception as _te:
        logger.warning("정오 테마·캐치업 재전송 실패: %s", _te)

    return True


async def job_news_digest(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음).
    15:00 스크리너의 뉴스 감성 분석(호재/악재)에 활용됨.
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_news_digest skip")
        return
    logger.info("[로컬] job_news_digest 시작")
    try:
        from news.digest import build_daily_digest
        await _run_sync(build_daily_digest)
        logger.info("뉴스 다이제스트 빌드 완료 (15:00 스크리너에서 활용)")
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "14:50 뉴스 다이제스트 빌드 오류", e, traceback.format_exc()[-400:])
    finally:
        _record_job_run("job_news_digest")


async def job_swing_recommendation(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 15:00 — 오버나이트 스윙 종목 추천.

    흐름:
      1. 뉴스 다이제스트 확인 (14:50에 생성됨)
      2. 핀업 → 오늘 상승 테마 목록 수집
      3. 테마 구성 종목 수집
      4. 거래대금/거래량/체결강도/수급/뉴스로 스크리닝
      5. AI 분석 → 종목별 단기 매매 리포트
      6. 텔레그램 전송
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_swing_recommendation skip")
        return
    global _swing_reco_running
    if _swing_reco_running:
        logger.warning("job_swing_recommendation 중복 실행 감지 — 이번 호출은 건너뜀")
        return
    _swing_reco_running = True
    logger.info("[로컬] job_swing_recommendation 시작")
    loop = asyncio.get_event_loop()
    recommend_anchor_kst = datetime.now(tz=_KST).replace(hour=15, minute=0, second=0, microsecond=0)

    await _run_sync(send_message, "⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...")

    try:
        # 초기 운영에서 과민 경고를 줄이기 위해 임계치를 완화.
        DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD = 0.15
        NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD = 0.10
        NEWS_STALE_ALERT_SEC = 30 * 60

        # 1. 테마 목록 + 구성 종목 수집
        from stock.theme_mapper import get_top_theme_stocks, get_rising_themes
        from news.digest import get_digest_metrics
        themes = await loop.run_in_executor(
            None, lambda: get_rising_themes(min_diff=3.0, limit=5)
        )
        candidates = await loop.run_in_executor(
            None, lambda: get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, themes=themes)
        )

        if not candidates:
            await _run_sync(send_message, "⚠️ 오늘 상승 테마가 없거나 데이터를 가져올 수 없어요.")
            return

        # 2. 오늘 상승 테마 뉴스를 먼저 수집하고 digest를 재생성해야
        #    15:00 스크리너의 news_issues 반영률이 실제에 가깝게 나온다.
        try:
            from news.theme_news import collect_news_for_theme
            from news.digest import build_daily_digest
            counts = []
            # 네이버 차단(403/429) 완화를 위해 동시 호출 대신 순차 수집
            for t in themes:
                kw = t.get("keyword", "")
                if not kw:
                    continue
                c = await loop.run_in_executor(None, lambda k=kw: collect_news_for_theme(k, limit=8))
                counts.append(c)
                await asyncio.sleep(0.35)
            total_theme_news = sum(c for c in counts if isinstance(c, int))
            logger.info("테마 뉴스 수집 완료: %d건 → news_db", total_theme_news)
            await loop.run_in_executor(None, build_daily_digest)
        except Exception as _te:
            _ops_inc("theme_news_collect_fail")
            logger.warning("테마 뉴스 수집/리빌드 실패 (계속 진행): %s", _te)

        try:
            dm = await loop.run_in_executor(None, get_digest_metrics)
            schema_mismatch = int(dm.get("schema_mismatch_count", 0) or 0)
            if schema_mismatch > 0:
                _ops_inc("digest_schema_mismatch", schema_mismatch)
                await _run_sync(
                    send_status_alert,
                    "digest_schema_mismatch",
                    (
                        f"🧩 <b>[digest 스키마 경고]</b>\n"
                        f"- 불일치 항목: {schema_mismatch}건\n"
                        f"- digest 종목: {int(dm.get('digest_stock_count', 0) or 0)}건"
                    ),
                )
            issues_ratio = float(dm.get("issues_nonempty_ratio", 0.0) or 0.0)
            if issues_ratio < DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD:
                _ops_inc("digest_empty_issues_alert")
                await _run_sync(
                    send_status_alert,
                    "digest_empty_issues_ratio",
                    (
                        f"🧪 <b>[digest 품질 저하]</b>\n"
                        f"- issues 비어있지 않은 비율: {issues_ratio:.1%}\n"
                        f"- 임계치: {DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD:.0%}"
                    ),
                )
        except Exception as _dm_e:
            logger.warning("digest 메트릭 가드 실패 (계속 진행): %s", _dm_e)

        # 3. 스크리닝 (메인 + 고위험 + 초고위험)
        from stock.screener import screen_stocks
        buckets = await loop.run_in_executor(
            None, lambda: screen_stocks(candidates, main_top_n=5, high_risk_top_n=3)
        )

        main_stocks    = buckets.get("main", [])
        high_risk      = buckets.get("high_risk", [])
        ultra_high_risk = buckets.get("ultra_high_risk", [])
        filtered_out   = buckets.get("filtered_out", [])

        # 버킷 내부 중복 종목 제거 (동일 코드 중복 분석 방지)
        main_stocks = _dedupe_stocks_by_code(main_stocks)
        high_risk = _dedupe_stocks_by_code(high_risk)
        ultra_high_risk = _dedupe_stocks_by_code(ultra_high_risk)

        try:
            approved = list(main_stocks) + list(high_risk)
            if approved:
                nonempty = 0
                for s in approved:
                    issues = s.get("news_issues", [])
                    if isinstance(issues, list) and len(issues) > 0:
                        nonempty += 1
                ratio = nonempty / len(approved)
                if len(approved) >= 3 and ratio < NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD:
                    _ops_inc("news_reflection_alert")
                    await _run_sync(
                        send_status_alert,
                        "news_reflection_low",
                        (
                            f"🧭 <b>[뉴스 반영률 경고]</b>\n"
                            f"- 승인 후보 뉴스 반영률: {ratio:.1%} ({nonempty}/{len(approved)})\n"
                            f"- 임계치: {NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD:.0%}"
                        ),
                    )
        except Exception as _nr_e:
            logger.warning("뉴스 반영률 가드 실패 (계속 진행): %s", _nr_e)

        if not main_stocks and not high_risk and not ultra_high_risk:
            filter_summary = ""
            if filtered_out:
                filter_summary = "\n\n<b>필터링 사유:</b>\n" + "\n".join(
                    f"  ✗ {f['name']}: {f['reason']}" for f in filtered_out[:10]
                )
            await _run_sync(send_message,
                f"⚠️ 오늘은 필터를 통과한 종목이 없어요.\n"
                f"(거래대금↑ + 거래량↑ + 수급↑ + MA5↑ + 상한가✗)"
                f"{filter_summary}"
            )
            return

        # 3-1. 추천 종목별 뉴스 수집 → search_news(stock_name)로 찾을 수 있게
        # 테마 뉴스만으론 종목명 검색 시 결과가 안 나오므로, 종목명으로 직접 수집
        try:
            from news.theme_news import collect_news_for_stock
            stock_counts = []
            # 종목명 뉴스도 순차 수집해 차단 가능성 감소
            for s in main_stocks + high_risk:
                name = s.get("name", "")
                theme = s.get("theme", "")
                if not name:
                    continue
                c = await loop.run_in_executor(
                    None, lambda n=name, t=theme: collect_news_for_stock(n, t, limit=5)
                )
                stock_counts.append(c)
                await asyncio.sleep(0.25)
            logger.info("종목별 뉴스 수집 완료: %d건 → news_db", sum(c for c in stock_counts if isinstance(c, int)))
        except Exception as _e:
            _ops_inc("stock_news_collect_fail")
            logger.warning("종목별 뉴스 수집 실패 (계속 진행): %s", _e)

        try:
            latest_age = await loop.run_in_executor(None, _get_latest_news_age_sec)
            if latest_age is not None and latest_age > NEWS_STALE_ALERT_SEC:
                _ops_inc("news_stale_alert")
                await _run_sync(
                    send_status_alert,
                    "news_stale_guard",
                    (
                        f"⏱️ <b>[뉴스 신선도 경고]</b>\n"
                        f"- 최신 뉴스 경과: {latest_age // 60}분\n"
                        f"- 임계치: {NEWS_STALE_ALERT_SEC // 60}분"
                    ),
                )
        except Exception as _age_e:
            logger.warning("뉴스 신선도 가드 실패 (계속 진행): %s", _age_e)

        # 4. 오늘 상승 테마 요약 헤더
        theme_summary = "\n".join(
            f"  #{t['rank']} {t['keyword']} <b>{t['diff']:+.1f}%</b>"
            for t in themes
        )

        filter_note = ""
        if filtered_out:
            filter_note = f"\n🚫 하드 필터 제외 {len(filtered_out)}종목"

        header = (
            f"📊 <b>[오버나이트 추천] {_get_today_str()}</b>\n\n"
            f"🔥 오늘 상승 테마\n{theme_summary}\n\n"
            f"─────────────────────\n"
            f"추천 시각 현재가(실시간 스냅샷) 기준 진입 → 내일 <b>08:00 프장</b> 또는 <b>09:00 본장</b> 급등 시 매도\n\n"
            f"📌 메인 추천 {len(main_stocks)}종목"
            + (f" + ⚠️ 고위험 {len(high_risk)}종목" if high_risk else "")
            + (f" + 🚨 초고위험 {len(ultra_high_risk)}종목" if ultra_high_risk else "")
            + filter_note
        )
        await _run_sync(send_message, header)

        # 5. 종목별 AI 리포트 + "보류/위험" 판정 시 제거
        from stock.analyzer import analyze_swing
        from news.news_db import search_news
        from stock.backtest import record_recommendation
        _analysis_cache: dict[str, str] = {}
        held_reports: list[dict] = []

        def _extract_reject_reason(report: str) -> str:
            """
            AI 보류 판단 시 '판단 근거' 섹션을 추출.
            첫 줄(판단 선언) + 섹션 1 내용(근거 서술)을 합쳐서 반환.
            """
            if not report:
                return "AI 판정: 보류 (상세 이유 없음)"

            lines = report.splitlines()
            # 첫 번째 비어있지 않은 줄 = 판단 선언
            verdict_line = next((l for l in lines if l.strip()), "오버나이트 진입 판단: 보류")

            # 섹션 1 본문 추출 ("1. **오버나이트 진입 판단**" 이후 ~ 다음 섹션 전)
            body_lines = []
            in_section1 = False
            for line in lines[1:]:
                stripped = line.strip()
                # 섹션1 시작 감지 (숫자. **판단** 패턴)
                if stripped.startswith("1.") and "판단" in stripped:
                    in_section1 = True
                    continue
                # 다음 섹션 감지 ("2." 또는 "---" 또는 새 ##)
                if in_section1:
                    if (stripped.startswith("2.") or
                            stripped.startswith("##") or
                            stripped.startswith("---")):
                        break
                    if stripped:  # 빈 줄 제외
                        body_lines.append(stripped)
                    if len(body_lines) >= 8:  # 최대 8줄
                        break

            reason_body = "\n".join(body_lines) if body_lines else report[len(verdict_line):500].strip()
            return f"{verdict_line}\n\n{reason_body}" if reason_body else verdict_line

        async def _analyze_and_dispatch(
            stock,
            label_prefix,
            is_high_risk: bool = False,
            dispatch: Callable[[str], asyncio.Future] | None = None,
        ):
            """AI 리포트 생성 + 보류 판정 체크 + 분배. 승인되면 True 반환."""
            from telegram_bot.sender import send_error_alert
            stock_name = stock.get("name", "?")
            stock_code = stock.get("stock_code", "")
            tagged_stock_name = f"{_market_tag(stock_name, stock_code, stock)} {stock_name}"
            dispatch = dispatch or (lambda msg: _run_sync(send_message, msg))

            def _compact_report(raw_report: str) -> str:
                """
                가독성 개선: 요약 우선 전송.
                """
                text = str(raw_report or "").strip()
                if not text:
                    return ""

                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                if not lines:
                    return text[:600]

                verdict = re.sub(r"\s+", " ", lines[0])[:120]
                points: list[str] = []
                for ln in lines[1:]:
                    if ln.startswith(("1.", "2.", "3.", "4.", "##", "---")):
                        continue
                    clean = ln.lstrip("-• ").strip()
                    if not clean:
                        continue
                    clean = re.sub(r"\s+", " ", clean)
                    points.append(clean[:90])
                    if len(points) >= 3:
                        break

                body = "\n".join(f"• {p}" for p in points) if points else "• 핵심 근거 요약 생성 실패"
                return f"{verdict}\n{body}"

            def _compact_reject_reason(raw_reason: str) -> str:
                """
                보류 사유를 짧게 요약해 메시지 잘림 방지.
                """
                text = str(raw_reason or "").strip()
                if not text:
                    return "AI 보류 사유 요약 생성 실패"
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                if not lines:
                    return text[:500]
                head = re.sub(r"\s+", " ", lines[0])[:120]
                points: list[str] = []
                for ln in lines[1:]:
                    clean = ln.lstrip("-• ").strip()
                    if not clean:
                        continue
                    clean = re.sub(r"\s+", " ", clean)
                    points.append(clean[:90])
                    if len(points) >= 3:
                        break
                body = "\n".join(f"• {p}" for p in points) if points else "• 상세 사유 없음"
                return f"{head}\n{body}"

            try:
                # DM/AI/DB가 같은 숫자를 쓰도록: 당일 15:00 가격으로 고정 갱신
                from stock.data import refresh_stock_price_snapshot_for_dispatch

                await loop.run_in_executor(
                    None,
                    partial(
                        refresh_stock_price_snapshot_for_dispatch,
                        stock,
                        lock_dt=recommend_anchor_kst,
                    ),
                )
                # 종목명 + 테마명 동시 검색 → 관련 뉴스 풍부하게 수집
                theme_name = stock.get("theme", "")
                news_by_stock = await loop.run_in_executor(
                    None, lambda n=stock_name: search_news(n, limit=4)
                )
                news_by_theme = await loop.run_in_executor(
                    None, lambda t=theme_name: search_news(t, limit=3)
                ) if theme_name else []
                # 중복 제거 후 합산
                seen = set()
                news_snippets = []
                for s in news_by_stock + news_by_theme:
                    key = s[:40]
                    if key not in seen:
                        seen.add(key)
                        news_snippets.append(s)
                news_snippets = news_snippets[:6]

                snapshot = str(stock.get("snapshot_ts", ""))
                dedupe_key = f"{stock.get('stock_code','')}|{snapshot}|{'||'.join(news_snippets)}"
                report = _analysis_cache.get(dedupe_key)
                if report is None:
                    report = await analyze_swing(stock, news_snippets)
                    _analysis_cache[dedupe_key] = report or ""

                if not report:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {tagged_stock_name}</b> — AI 분석 결과 없음 (API 오류 가능)"
                    )
                    return False
                # analyze_swing이 실패 문자열(❌ ...)을 반환하는 경우, 성공 리포트로 처리하지 않는다.
                if report.strip().startswith("❌"):
                    await dispatch(f"{label_prefix}\n{report}")
                    return False

                # AI 판정 결과에서 "보류" 또는 "위험" 키워드 체크 (첫 300자 기준)
                first_300 = report[:300]
                is_rejected = any(kw in first_300 for kw in ["보류", "위험", "매수 부적합", "진입 부적합"])

                if is_rejected:
                    # 보류 이유를 정확하고 구체적으로 추출해서 전송
                    reason = _extract_reject_reason(report)
                    compact_reason = _compact_reject_reason(reason)
                    held_reports.append(
                        {
                            "name": tagged_stock_name,
                            "code": stock.get("stock_code", ""),
                            "bucket": "고위험" if is_high_risk else "메인",
                            "reason": compact_reason,
                        }
                    )
                    await dispatch(
                        f"🚫 <b>{label_prefix} {tagged_stock_name}</b> — AI 판정 보류\n\n"
                        f"<b>보류 근거:</b>\n{compact_reason}"
                    )
                    return False

                # 승인 직전 가격을 잠근다: DM 표기값과 DB entry_price를 동일하게 고정.
                locked_price = int(stock.get("current_price") or 0)
                if locked_price <= 0:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {tagged_stock_name}</b> — 실시간 가격 잠금에 실패했습니다. "
                        "(current_price 없음) 추천을 건너뜁니다."
                    )
                    return False
                stock["entry_price_locked"] = locked_price
                stock["current_price"] = locked_price

                # 승인 → 백테스트 기록 + 리포트 전송 (DB 실패 시 승인 취소 — JSON만 있고 DB 비는 현상 방지)
                rec_ok = await _run_sync(record_recommendation, stock)
                if not rec_ok:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {tagged_stock_name}</b> — 추천 DB 기록에 실패했습니다. "
                        "(진입가 없음 또는 DB 오류) 12:00 피드백에 반영되지 않을 수 있어요."
                    )
                    return False

                # 고위험이면 경고 딱지 추가
                warning_tag = ""
                if is_high_risk and stock.get("risk_warnings"):
                    warning_tag = "\n⚠️ <b>고위험:</b> " + " / ".join(stock["risk_warnings"]) + "\n"

                compact = _compact_report(report)
                price_lock_line = f"\n🎯 <b>진입 기준가(고정):</b> {locked_price:,.0f}원\n"
                full = f"<b>{label_prefix}</b> {warning_tag}{price_lock_line}{compact}"
                for chunk in _split_message(full):
                    await dispatch(chunk)
                return True

            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                await _run_sync(send_error_alert, f"AI 분석 실패 — {tagged_stock_name}", e, tb[-600:])
                return False

        approved_items: list[dict] = []
        ultra_items_for_feedback: list[dict] = []

        # ── 메인 추천 (15:00 일괄) ──
        approved_main = 0
        if main_stocks:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📈 <b>메인 추천 — 안전 필터 통과</b>\n"
                f"(수급 양호 + RSI 정상 + 급등 미해당)"
            )
            for i, stock in enumerate(main_stocks, 1):
                ok = await _analyze_and_dispatch(stock, f"[메인 {i}/{len(main_stocks)}]")
                if ok:
                    approved_main += 1
                    approved_items.append(stock)

        # ── 고위험 종목 (15:00 일괄) ──
        approved_risk = 0
        if high_risk:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ <b>고위험 — 되돌림 주의</b>\n"
                f"(RSI 과매수 또는 당일 +15%↑ 급등)\n"
                f"<b>소액만 접근, 프장 즉시 매도 권장</b>"
            )
            for i, stock in enumerate(high_risk, 1):
                ok = await _analyze_and_dispatch(
                    stock, f"[고위험 {i}/{len(high_risk)}]", is_high_risk=True
                )
                if ok:
                    approved_risk += 1
                    approved_items.append(stock)

        # ── 초고위험 종목 (관찰 전용) ──
        if ultra_high_risk:
            await _run_sync(
                send_message,
                "━━━━━━━━━━━━━━━━━━━━\n"
                "🚨 <b>초고위험 — 관찰 전용</b>\n"
                "(악재/유동성/수급 등 구조적 리스크 감지)\n"
                "<b>자동 추천 제외급</b>, 반드시 수동 판단",
            )
            for i, stock in enumerate(ultra_high_risk, 1):
                risks = stock.get("risk_warnings", []) or ["초고위험 사유 없음"]
                # 사용자 요청: 초고위험도 다음날 12:00 성과 피드백에 포함되도록 저장 대상에 넣는다.
                stock["bucket"] = stock.get("bucket") or "ultra_high_risk"
                ultra_items_for_feedback.append(stock)
                await _run_sync(
                    send_message,
                    f"[초고위험 {i}/{len(ultra_high_risk)}] <b>{_market_tag(stock.get('name','?'), stock.get('stock_code',''), stock)} {stock.get('name','?')}({stock.get('stock_code','')})</b>\n"
                    f"- 테마: {stock.get('theme','')} ({stock.get('theme_diff',0):+.1f}%)\n"
                    f"- 스코어: {stock.get('screen_score',0)}점\n"
                    f"- 사유: {' / '.join(risks[:4])}",
                )

        # 20:00 재점검/12:00 피드백용으로 15시 추천/관찰 종목 저장
        to_save_items = approved_items + ultra_items_for_feedback
        if to_save_items:
            _save_today_recommendations(to_save_items)

        total_approved = approved_main + approved_risk
        if total_approved == 0:
            brief_lines: list[str] = []
            for i, h in enumerate(held_reports[:4], 1):
                reason_lines = [ln.strip() for ln in str(h.get("reason") or "").splitlines() if ln.strip()]
                reason_head = reason_lines[0] if reason_lines else "보류 사유 요약 없음"
                reason_head = re.sub(r"\s+", " ", reason_head)
                if len(reason_head) > 72:
                    reason_head = reason_head[:69] + "..."
                detail_points: list[str] = []
                for ln in reason_lines[1:]:
                    t = re.sub(r"\s+", " ", ln.lstrip("-• ").strip())
                    if not t:
                        continue
                    if len(t) > 68:
                        t = t[:65] + "..."
                    detail_points.append(f"   - {t}")
                    if len(detail_points) >= 2:
                        break
                if not detail_points:
                    detail_points = ["   - 세부 근거: 변동성/수급/오버나이트 적합성 점검에서 보수 판정"]
                brief_lines.append(
                    f"{i}) [{h.get('bucket','?')}] <b>{h.get('name','?')}({h.get('code','')})</b>\n"
                    f"   - 요약: {reason_head}\n"
                    + "\n".join(detail_points)
                )
            hold_report = (
                "\n\n🧾 <b>AI 보류 요약 보고서</b>\n"
                f"- 검토: {len(main_stocks) + len(high_risk)}종목\n"
                f"- 보류: {len(held_reports)}종목\n"
                + ("\n".join(brief_lines) if brief_lines else "1) 보류 상세 사유 수집 실패")
                + "\n\n※ 공통적으로 리스크/변동성/오버나이트 적합성 기준 미충족으로 판단되었습니다."
            )
            await _run_sync(send_message,
                "⚠️ 스크리너 통과 종목이 있었으나 AI 분석 결과 모두 보류 판정되었습니다.\n"
                "오늘은 쉬어가는 날!"
                + hold_report
            )
        else:
            await _run_sync(send_message,
                f"✅ <b>추천 완료 (메인 {approved_main} + 고위험 {approved_risk})</b>\n\n"
                "📌 <b>매매 원칙 리마인드</b>\n"
                "1. 진입 전 <b>-5% 손절 조건주문</b> 반드시 설정\n"
                "2. 한 종목 시드의 <b>51% 이상 투자 금지</b>\n"
                "3. 매도는 <b>최대 보유수량 20% 단위</b> 분할매도\n"
                "4. ⚠️ 고위험 종목은 <b>시드 10% 이하</b>, 프장 즉시 매도"
            )

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "15:00 오버나이트 추천 오류", e, traceback.format_exc()[-600:])
    finally:
        _swing_reco_running = False
        _record_job_run("job_swing_recommendation")


def _parse_at_to_kst(at: str) -> datetime | None:
    if not at:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(str(at), fmt)
            # news_db의 collected_at은 UTC naive 문자열이므로 UTC로 간주 후 KST 변환.
            dt_utc = pytz.UTC.localize(dt)
            return dt_utc.astimezone(_KST)
        except Exception:
            continue
    return None


def _get_latest_news_age_sec(limit: int = 1) -> int | None:
    """news_db 최신 뉴스 시각 기준 경과 초(없으면 None)."""
    from news.news_db import get_recent_news

    rows = get_recent_news(limit=max(1, limit))
    if not rows:
        return None
    at = str(rows[0].get("at", ""))
    dt = _parse_at_to_kst(at)
    if not dt:
        return None
    now = datetime.now(tz=_KST)
    age = int((now - dt).total_seconds())
    return max(0, age)


def _build_ops_summary_text() -> str:
    day = _ops_day_key()
    return (
        f"🧪 <b>[운영 가드레일 요약]</b> {day}\n"
        f"- digest 스키마 불일치: {_ops_get('digest_schema_mismatch')}\n"
        f"- digest 빈 issues 경고: {_ops_get('digest_empty_issues_alert')}\n"
        f"- 뉴스 신선도 경고: {_ops_get('news_stale_alert')}\n"
        f"- 반영률 경고: {_ops_get('news_reflection_alert')}\n"
        f"- 테마 뉴스 수집 실패: {_ops_get('theme_news_collect_fail')}\n"
        f"- 종목 뉴스 수집 실패: {_ops_get('stock_news_collect_fail')}\n"
        f"- 실시간 느린 틱: {_ops_get('realtime_slow_tick')}\n"
        f"- 실시간 겹침 스킵: {_ops_get('realtime_overlap_skip')}"
    )


def _get_news_after_1530(name: str, theme: str = "", limit: int = 300) -> list[dict]:
    """당일 15:30 이후 뉴스 중 종목/테마 관련 기사만 필터."""
    from news.news_db import get_news_since
    now = datetime.now(tz=_KST)
    start = now.replace(hour=15, minute=30, second=0, microsecond=0)
    rows = get_news_since(1, limit, 15)
    out = []
    for n in rows:
        at_dt = _parse_at_to_kst(str(n.get("at", "")))
        if at_dt and at_dt < start:
            continue
        title = n.get("title", "") or ""
        body = n.get("body", "") or ""
        text = f"{title} {body}"
        if name and name in text:
            out.append(n)
            continue
        if theme and theme in text:
            out.append(n)
    return out


def _score_unusual_stock(stock: dict, news_items: list[dict], weight_adj: dict) -> dict:
    from stock.strategy_score import score_stock
    texts = [f"{n.get('title','')} {n.get('body','')}" for n in news_items]
    return score_stock(stock, texts, adaptive=weight_adj)


async def job_swing_recommendation_evening(context: ContextTypes.DEFAULT_TYPE):
    """19:30 — 야간 시그널(갭상 가능성) 종목 탐지 알림."""
    global _evening_signal_running
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS or not is_market_day(now):
        return
    if _evening_signal_running:
        logger.warning("job_swing_recommendation_evening 중복 실행 감지 — 이번 호출은 건너뜀")
        return
    _evening_signal_running = True
    logger.info("[로컬] job_swing_recommendation_evening 시작")
    loop = asyncio.get_event_loop()
    try:
        from stock.theme_mapper import get_top_theme_stocks, get_rising_themes
        from stock.screener import screen_stocks
        from stock.backtest import get_adaptive_weight_adjustments

        themes = await loop.run_in_executor(None, lambda: get_rising_themes(min_diff=2.0, limit=8))
        if not themes:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 상승 테마 데이터를 가져오지 못해 분석을 건너뜁니다.\n"
                "키움 토큰/연결 상태를 확인해 주세요.",
            )
            return

        candidates = await loop.run_in_executor(None, lambda: get_top_theme_stocks(top_themes=8, min_theme_diff=2.0, themes=themes))
        if not candidates:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 테마 종목 데이터를 가져오지 못해 분석을 건너뜁니다.\n"
                "키움 토큰/연결 상태를 확인해 주세요.",
            )
            return

        buckets = await loop.run_in_executor(None, lambda: screen_stocks(candidates, main_top_n=20, high_risk_top_n=10))
        universe = buckets.get("main", []) + buckets.get("high_risk", [])
        if not universe:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 스크리닝 가능한 종목이 없어 분석을 건너뜁니다.",
            )
            return

        weight_adj = await loop.run_in_executor(None, get_adaptive_weight_adjustments)
        cutoff = 70.0
        scored = []
        for s in universe:
            news_items = await loop.run_in_executor(None, lambda n=s.get("name", ""), t=s.get("theme", ""): _get_news_after_1530(n, t))
            score = _score_unusual_stock(s, news_items, weight_adj)
            scored.append((s, score))
        scored.sort(key=lambda x: x[1]["total"], reverse=True)
        top = [item for item in scored if item[1]["total"] >= cutoff][:3]
        report_top = scored[:5]

        lines = [
            "🌙 <b>[19:30 야간 시그널]</b>",
            f"선정 기준: 총점 {cutoff:.0f}점 이상 (총점=뉴스+수급+퀀트+테마+리스크)",
            f"점수 기준: 뉴스25·수급30·퀀트20·테마15·리스크(-15) / 적응샘플 {weight_adj.get('sample',0)}건",
            "",
        ]
        if top:
            lines.append("✅ 기준 통과 종목 (내일 시초 갭상 가능성 후보, 참고용)")
            lines.append("")
            for i, (s, sc) in enumerate(top, 1):
                tag = _market_tag(s.get("name", ""), s.get("stock_code", ""), s)
                lines.append(
                    f"{i}) <b>{tag} {s.get('name','?')}({s.get('stock_code','')})</b> — {sc['total']}점\n"
                    f"   뉴스 {sc['news']} / 수급 {sc['flow']} / 퀀트 {sc['quant']} / 테마 {sc['theme']} / 리스크 {sc['risk']}\n"
                    f"   거래량 {s.get('volume_ratio20',0)}배 | RSI {s.get('rsi',0)} | 테마 {s.get('theme','')}({s.get('theme_diff',0):+.1f}%) | 뉴스 {sc.get('news_count',0)}건"
                )
        else:
            lines.append("⚠️ 기준 통과 종목 없음")
            lines.append("아래는 상위 후보 분석 리포트입니다. (부족 점수 함께 표시)")
            lines.append("")

        lines.append("")
        lines.append("📊 상위 후보 분석 리포트 (Top 5)")
        lines.append("")
        for i, (s, sc) in enumerate(report_top, 1):
            gap = round(cutoff - float(sc["total"]), 1)
            gap_text = "통과" if gap <= 0 else f"{gap}점 부족"
            tag = _market_tag(s.get("name", ""), s.get("stock_code", ""), s)
            lines.append(
                f"{i}) <b>{tag} {s.get('name','?')}({s.get('stock_code','')})</b> — {sc['total']}점 ({gap_text})\n"
                f"   뉴스 {sc['news']} / 수급 {sc['flow']} / 퀀트 {sc['quant']} / 테마 {sc['theme']} / 리스크 {sc['risk']}\n"
                f"   거래량 {s.get('volume_ratio20',0)}배 | RSI {s.get('rsi',0)} | 테마 {s.get('theme','')}({s.get('theme_diff',0):+.1f}%) | 뉴스 {sc.get('news_count',0)}건"
            )
        await _run_sync(send_message, "\n".join(lines))
    except Exception as e:
        logger.warning("19:30 야간 시그널 탐지 실패: %s", e, exc_info=True)
    finally:
        _evening_signal_running = False
        _record_job_run("job_swing_recommendation_evening")


async def job_close_issue_check(context: ContextTypes.DEFAULT_TYPE):
    """20:00 — 15시 추천 종목 재점검(이슈/언급 체크)"""
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS or not is_market_day(now):
        return
    key = now.strftime("%Y-%m-%d")
    store = _load_daily_recommendations()
    payload = store.get(key, {})
    items = payload.get("items", [])
    if not items:
        _record_job_run("job_close_issue_check")
        return

    medium_kw = {"유상증자", "실적", "공시", "수주", "소송", "조사", "압수수색", "감사의견", "배임", "횡령", "신규계약", "정정"}
    negative_kw = {"하향", "악재", "적자", "감소", "중단", "리콜", "제재", "불성실", "연체", "미수금", "환불", "취소", "급락"}
    def _summarize_mentions(news_items: list[dict]) -> str:
        if not news_items:
            return ""
        titles = [str(n.get("title", "")).strip() for n in news_items if n.get("title")]
        if not titles:
            return ""
        top = titles[:2]
        if len(top) == 1:
            return f"요약: {top[0][:80]}"
        return f"요약: {top[0][:46]} / {top[1][:46]}"

    lines = [f"🌃 <b>[20:00 장마감 재점검]</b> 15시 추천 {len(items)}종목", ""]
    issue_cnt = 0
    neutral_cnt = 0
    for idx, s in enumerate(items, 1):
        if idx > 1:
            lines.append("────────────────────")
        name = s.get("name", "")
        theme = s.get("theme", "")
        news_items = await _run_sync(_get_news_after_1530, name, theme)
        tagged = []
        for n in news_items[:8]:
            title = n.get("title", "")
            body = n.get("body", "")
            text = f"{title} {body}"
            if any(k in text for k in medium_kw) or any(k in text for k in negative_kw):
                tagged.append(title[:80])
        status = "이슈 없음"
        if tagged:
            issue_cnt += 1
            status = "이슈 감지"
        elif news_items:
            # 키워드 매칭은 없지만, 언급 증가 자체는 참고 신호로 분리 표기
            status = "언급 증가(중립)"
            neutral_cnt += 1
        tag = _market_tag(name, s.get("stock_code", ""), s)
        lines.append(f"• <b>{tag} {name}</b>({s.get('stock_code','')}) — {status} / 15:30 이후 언급 {len(news_items)}건")
        if tagged:
            for t in tagged[:2]:
                lines.append(f"   - {t}")
        elif news_items:
            for n in news_items[:2]:
                lines.append(f"   - {(n.get('title','') or '')[:80]}")
        mention_summary = _summarize_mentions(news_items)
        if mention_summary:
            lines.append(f"   - {mention_summary}")

    lines.append("")
    lines.append(
        f"요약: 이슈 감지 {issue_cnt}종목 / 언급 증가(중립) {neutral_cnt}종목 / 무이슈 {len(items)-issue_cnt-neutral_cnt}종목"
    )
    await _run_sync(send_message, "\n".join(lines))
    try:
        await _run_sync(send_message, _build_ops_summary_text())
    except Exception as _ops_e:
        logger.warning("운영 가드레일 요약 전송 실패: %s", _ops_e)
    _record_job_run("job_close_issue_check")


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")


# ─────────────────────────────────────────
# 실시간 알림 (ETF 괴리율 / 공포지수 / 쇼트스퀴즈)
# ─────────────────────────────────────────

# ETF: 여전히 잦은 편 → 상위 1개만, 약한 괴리(info)는 알림 생략, 쿨다운 연장
_REALTIME_ETF_TOP_N = 1
_REALTIME_ETF_COOLDOWN_MULT = 6.0
_REALTIME_ETF_MIN_GAP_PCT_ABS = 3.0
_REALTIME_ETF_MAX_ALERTS_PER_DAY = 2
# 실시간 잡은 2분마다 돌지만, 무거운 키움 스캔은 TTL/분할로 숨을 쉬게 한다.
_REALTIME_ETF_SCAN_INTERVAL_SEC = 180
_REALTIME_LOAN_CACHE_TTL_SEC = 900
_REALTIME_FEAR_SCAN_INTERVAL_SEC = 240
_REALTIME_SHORT_SQ_SCAN_INTERVAL_SEC = 900
# 공포: 한 번에 50종을 모두 분석하지 않고 작은 묶음으로 회전 스캔한다.
_REALTIME_FEAR_LOAN_N = 40
_REALTIME_FEAR_BATCH_SIZE = 8
_REALTIME_FEAR_Z_MIN = 2.5
_REALTIME_FEAR_MAX_PER_TICK = 2
_REALTIME_SHORT_SQ_SCAN_LIMIT = 20

_alert_last_sent: dict[str, datetime] = {}
_alert_daily_count: dict[str, dict[str, int]] = {}
_alert_state_loaded = False
_realtime_cache: dict[str, tuple[float, object]] = {}
_realtime_last_scan: dict[str, datetime] = {}
_realtime_fear_cursor: int = 0


async def _run_realtime_cached(cache_key: str, ttl_sec: int, func: Callable, *args):
    """무거운 실시간 스캔 결과를 짧게 재사용해 키움 API 호출량을 줄인다."""
    now_mono = _time_module.monotonic()
    cached = _realtime_cache.get(cache_key)
    if cached and now_mono - cached[0] < ttl_sec:
        _ops_inc("realtime_cache_hit")
        return cached[1]

    value = await _run_sync(func, *args)
    _realtime_cache[cache_key] = (now_mono, value)
    _ops_inc("realtime_cache_miss")
    return value


def _is_realtime_scan_due(bucket: str, now: datetime, interval_sec: int) -> bool:
    """각 실시간 하위 스캔별 최소 간격을 둬 한 틱에 모든 일을 몰지 않는다."""
    last = _realtime_last_scan.get(bucket)
    if last and (now - last).total_seconds() < interval_sec:
        return False
    _realtime_last_scan[bucket] = now
    return True


def _next_realtime_fear_batch(loans: list[dict]) -> list[dict]:
    """대차 상위 후보를 작은 묶음으로 나눠 다음 틱에서 이어서 본다."""
    global _realtime_fear_cursor
    if not loans:
        return []

    pool = list(loans[:_REALTIME_FEAR_LOAN_N])
    if not pool:
        return []
    if len(pool) <= _REALTIME_FEAR_BATCH_SIZE:
        _realtime_fear_cursor = 0
        return pool

    start = _realtime_fear_cursor % len(pool)
    end = start + _REALTIME_FEAR_BATCH_SIZE
    batch = pool[start:end]
    if len(batch) < _REALTIME_FEAR_BATCH_SIZE:
        batch.extend(pool[: _REALTIME_FEAR_BATCH_SIZE - len(batch)])
    _realtime_fear_cursor = (start + _REALTIME_FEAR_BATCH_SIZE) % len(pool)
    return batch


def _load_realtime_alert_state() -> None:
    global _alert_state_loaded, _alert_last_sent, _alert_daily_count
    if _alert_state_loaded:
        return
    _alert_state_loaded = True
    if not _REALTIME_ALERT_STATE_PATH.exists():
        return
    try:
        data = json.loads(_REALTIME_ALERT_STATE_PATH.read_text(encoding="utf-8"))
        raw_last = data.get("last_sent", {}) if isinstance(data, dict) else {}
        raw_daily = data.get("daily_count", {}) if isinstance(data, dict) else {}
        if isinstance(raw_daily, dict):
            for bucket, by_day in raw_daily.items():
                if isinstance(by_day, dict):
                    _alert_daily_count[str(bucket)] = {
                        str(day): int(cnt) for day, cnt in by_day.items()
                    }
        if isinstance(raw_last, dict):
            for key, ts in raw_last.items():
                try:
                    dt = datetime.fromisoformat(str(ts))
                    if dt.tzinfo is None:
                        dt = _KST.localize(dt)
                    else:
                        dt = dt.astimezone(_KST)
                    _alert_last_sent[str(key)] = dt
                except Exception:
                    continue
    except Exception as e:
        logger.warning("realtime alert state 로드 실패: %s", e)


def _save_realtime_alert_state() -> None:
    try:
        _REALTIME_ALERT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now(tz=_KST).isoformat(),
            "last_sent": {k: v.isoformat() for k, v in _alert_last_sent.items()},
            "daily_count": _alert_daily_count,
        }
        _REALTIME_ALERT_STATE_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("realtime alert state 저장 실패: %s", e)

# 신호 중요도별 쿨다운(분)
_COOLDOWN_BY_IMPORTANCE = {
    "strong": 7,   # 강신호/급변
    "normal": 15,  # 일반 신호
    "info": 30,    # 정보성
}


def _get_importance_by_etf_gap(gap_pct_abs: float, threshold: float) -> str:
    if gap_pct_abs >= threshold * 2.0:
        return "strong"
    if gap_pct_abs >= threshold * 1.3:
        return "normal"
    return "info"


def _get_importance_by_fear_z(z_score: float) -> str:
    if z_score >= 4.5:
        return "strong"
    if z_score >= 3.5:
        return "normal"
    return "info"


def _get_importance_by_squeeze(change_pct: float, volume_ratio: float) -> str:
    if change_pct >= 10 or volume_ratio >= 5:
        return "strong"
    if change_pct >= 5 or volume_ratio >= 3:
        return "normal"
    return "info"


def _should_alert(key: str, now: datetime, cooldown_minutes: int) -> bool:
    """동일 알림은 쿨다운 시간 동안 중복 전송 방지."""
    _load_realtime_alert_state()
    last = _alert_last_sent.get(key)
    if not last:
        return True
    return (now - last) > timedelta(minutes=cooldown_minutes)


def _today_key(now: datetime) -> str:
    return now.strftime("%Y-%m-%d")


def _daily_count(bucket: str, now: datetime) -> int:
    _load_realtime_alert_state()
    return int(_alert_daily_count.get(bucket, {}).get(_today_key(now), 0))


def _inc_daily_count(bucket: str, now: datetime) -> None:
    _load_realtime_alert_state()
    day = _today_key(now)
    box = _alert_daily_count.setdefault(bucket, {})
    box[day] = int(box.get(day, 0)) + 1
    _save_realtime_alert_state()


def _already_alerted_today(key: str, now: datetime) -> bool:
    """재시작/상태누락 상황에서도 '종목당 하루 1회'를 강제."""
    _load_realtime_alert_state()
    last = _alert_last_sent.get(key)
    if not last:
        return False
    return last.astimezone(_KST).date() == now.date()


def _is_adaptive_weight_meaningful(w: dict, w7: dict) -> bool:
    """학습 신호가 없으면(전부 1.0) 가중치 메시지를 생략한다."""
    keys = ("news", "flow", "quant", "theme")
    if int(w.get("sample", 0) or 0) < 4:
        return False
    for k in keys:
        now_v = float(w.get(k, 1.0) or 1.0)
        prev_v = float(w7.get(k, 1.0) or 1.0)
        if abs(now_v - 1.0) >= 0.005:
            return True
        if abs(now_v - prev_v) >= 0.005:
            return True
    return False


async def job_realtime_alerts(context: ContextTypes.DEFAULT_TYPE):
    """
    2분마다 실행 — 장중(08:00~20:00) 평일에만 동작.
    1) ETF NAV: 3분 간격, 괴리 강도 strong만
    2) 공포지수: 대차 상위 후보를 8종씩 회전 분석
    3) 쇼트 스퀴즈: 15분 간격, 대차 캐시 재사용 + 후보 수 제한
    """
    global _realtime_alert_running
    if _realtime_alert_running:
        _ops_inc("realtime_overlap_skip")
        logger.info("job_realtime_alerts 스킵: 이전 실행이 아직 진행 중")
        return

    _realtime_alert_running = True
    started = _time_module.monotonic()
    now = datetime.now(tz=_KST)
    try:
        logger.info("[로컬] job_realtime_alerts 시작")
        if now.weekday() not in _WEEKDAYS:
            return
        if not is_market_day(now):
            return
        if not (time(8, 0) <= now.time() <= time(20, 0)):
            return

        loans: list[dict] | None = None

        # 1. ETF NAV 괴리율: 별도 최소 간격을 두고 스캔한다.
        if _is_realtime_scan_due("etf", now, _REALTIME_ETF_SCAN_INTERVAL_SEC):
            try:
                from stock.etf_nav import scan_etf_arbitrage
                etfs = await _run_realtime_cached("etf_arbitrage", 60, scan_etf_arbitrage)
                for etf in list(etfs or [])[:_REALTIME_ETF_TOP_N]:
                    key = f"etf:{etf['code']}"
                    gap_abs = abs(float(etf.get("gap_pct", 0) or 0))
                    threshold = float(etf.get("threshold", 1.0) or 1.0)
                    level = _get_importance_by_etf_gap(gap_abs, threshold)
                    if level != "strong":
                        continue
                    if gap_abs < _REALTIME_ETF_MIN_GAP_PCT_ABS:
                        continue
                    if _daily_count("etf", now) >= _REALTIME_ETF_MAX_ALERTS_PER_DAY:
                        break
                    cooldown = max(
                        180,
                        int(_COOLDOWN_BY_IMPORTANCE[level] * _REALTIME_ETF_COOLDOWN_MULT + 0.5),
                    )
                    if _should_alert(key, now, cooldown):
                        await _run_sync(send_message,
                            f"[알림] ETF NAV 괴리율 ({etf['threshold']:.1f}% 기준, {level}, {cooldown}분 쿨다운)\n"
                            f"{etf['name']}({etf['code']}) | {etf['direction']}\n"
                            f"현재가: {etf['price']:,}원 | NAV: {etf['nav']:,}원 | 괴리율: {etf['gap_pct']:+.2f}%"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count("etf", now)
                        _save_realtime_alert_state()
            except Exception as e:
                logger.warning("ETF 알림 오류: %s", e)

        # 2. 공포지수: 대차 리스트는 15분 캐시, 분석은 8종씩 회전.
        if _is_realtime_scan_due("fear", now, _REALTIME_FEAR_SCAN_INTERVAL_SEC):
            try:
                from stock.short_squeeze import get_securities_loan_by_stock, analyze_fear_index
                loans = await _run_realtime_cached(
                    "securities_loan_by_stock",
                    _REALTIME_LOAN_CACHE_TTL_SEC,
                    get_securities_loan_by_stock,
                )
                alerted = 0
                for s in _next_realtime_fear_batch(list(loans or [])):
                    analysis = await _run_sync(analyze_fear_index, s["code"])
                    if analysis.get("z_score", 0) < _REALTIME_FEAR_Z_MIN:
                        continue
                    key = f"fear:{s['code']}"
                    z = float(analysis.get("z_score", 0) or 0)
                    level = _get_importance_by_fear_z(z)
                    cooldown = _COOLDOWN_BY_IMPORTANCE[level]
                    if _daily_count(key, now) >= 1 or _already_alerted_today(key, now):
                        continue
                    if _should_alert(key, now, cooldown):
                        label = "폭발" if z >= 3.0 else "주의"
                        await _run_sync(send_message,
                            f"[알림] 공포/변동성 {label} (Z-Score, {level}, {cooldown}분 쿨다운)\n"
                            f"{_market_tag(s.get('name',''), s.get('code',''), s)} {s['name']}({s['code']}) | Z-Score: {analysis['z_score']}\n"
                            f"ATR(20): {analysis['atr_20']:,}원 | 당일TR: {analysis['today_tr']:,}원\n"
                            f"신호: {analysis['signal']}"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count(key, now)
                        _save_realtime_alert_state()
                        alerted += 1
                        if alerted >= _REALTIME_FEAR_MAX_PER_TICK:
                            break
            except Exception as e:
                logger.warning("공포지수 알림 오류: %s", e)

        # 3. 쇼트 스퀴즈 후보: 15분 간격 + 대차 캐시 재사용 + 후보 20종 제한.
        if _is_realtime_scan_due("short_squeeze", now, _REALTIME_SHORT_SQ_SCAN_INTERVAL_SEC):
            try:
                from stock.short_squeeze import get_securities_loan_by_stock, get_short_squeeze_candidates
                if loans is None:
                    loans = await _run_realtime_cached(
                        "securities_loan_by_stock",
                        _REALTIME_LOAN_CACHE_TTL_SEC,
                        get_securities_loan_by_stock,
                    )
                candidates = await _run_sync(
                    partial(
                        get_short_squeeze_candidates,
                        top_n=3,
                        loan_stocks=list(loans or []),
                        scan_limit=_REALTIME_SHORT_SQ_SCAN_LIMIT,
                    )
                )
                for c in candidates:
                    if _daily_count("sq", now) >= 2:
                        break
                    key = f"sq:{c['code']}"
                    change_pct = float(c.get("change_pct", 0) or 0)
                    volume_ratio = float(c.get("volume_ratio", 0) or 0)
                    level = _get_importance_by_squeeze(change_pct, volume_ratio)
                    if level != "strong":
                        continue
                    if change_pct < 8.0 or volume_ratio < 4.0:
                        continue
                    cooldown = max(180, _COOLDOWN_BY_IMPORTANCE[level] * 4)
                    if _should_alert(key, now, cooldown):
                        await _run_sync(send_message,
                            f"[알림] 쇼트 스퀴즈 후보 (3조건, {level}, {cooldown}분 쿨다운)\n"
                            f"{_market_tag(c.get('name',''), c.get('code',''), c)} {c['name']}({c['code']}) | +{c['change_pct']}% | 거래량 {c['volume_ratio']}x\n"
                            f"대차잔고: {c['balance_qty']:,}주 | 공매도: {c.get('shorts_qty', 0):,}주"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count("sq", now)
                        _save_realtime_alert_state()
            except Exception as e:
                logger.warning("숏스퀴즈 알림 오류: %s", e)
    finally:
        elapsed = _time_module.monotonic() - started
        if elapsed > _REALTIME_INTERVAL_SECONDS:
            _ops_inc("realtime_slow_tick")
            logger.warning("job_realtime_alerts 느린 실행: %.1f초", elapsed)
        else:
            logger.info("job_realtime_alerts 완료: %.1f초", elapsed)
        _realtime_alert_running = False


async def job_update_holidays(context: ContextTypes.DEFAULT_TYPE):
    """매일 10:00 — (1) 매월 25일 다음 달 공휴일 갱신, (2) 내일 휴장일이면 안내."""
    now = datetime.now(tz=_KST)
    try:
        from utils.market_calendar import update_next_month, is_tomorrow_market_day

        # 1) 매월 25일: 다음 달 공휴일 갱신
        if now.day == 25:
            updated = await _run_sync(update_next_month, now)
            if updated:
                await _run_sync(send_message,
                    f"📅 <b>[공휴일 업데이트]</b>\n"
                    f"다음 달 공휴일 {len(updated)}건이 등록되었습니다.\n"
                    f"{', '.join(updated[:5])}" +
                    (" …" if len(updated) > 5 else "")
                )
            else:
                await _run_sync(send_message,
                    "📅 <b>[공휴일 업데이트]</b>\n다음 달은 등록된 공휴일이 없습니다."
                )

        # 2) 매일: 다음날 휴장 여부 DM 안내
        if not is_tomorrow_market_day():
            tomorrow = now + timedelta(days=1)
            date_str = tomorrow.strftime("%m월 %d일")
            await _run_sync(send_message,
                f"📅 <b>[내일 휴장 안내(10시)]</b>\n\n"
                f"내일 {date_str}은 휴장일입니다.\n"
                f"아침 브리핑과 실시간 알림은 발송되지 않습니다."
            )
    except Exception as e:
        logger.error("공휴일 업데이트 오류: %s", e, exc_info=True)


async def job_holiday_notice(context: ContextTypes.DEFAULT_TYPE):
    """매일 20:00 — 내일이 휴장일이면 알람."""
    try:
        from utils.market_calendar import is_tomorrow_market_day
        if is_tomorrow_market_day():
            _record_job_run("job_holiday_notice")
            return
        tomorrow = datetime.now(tz=_KST) + timedelta(days=1)
        date_str = tomorrow.strftime("%m월 %d일")
        await _run_sync(send_message,
            f"📅 <b>[휴장 안내]</b>\n\n"
            f"내일 {date_str}은 휴장일입니다.\n"
            f"아침 브리핑과 실시간 알림은 발송되지 않습니다.\n\n"
            f"편안한 밤 되세요 🌙"
        )
        _record_job_run("job_holiday_notice")
    except Exception as e:
        logger.error("휴장 안내 오류: %s", e, exc_info=True)


async def _send_month_end_report(*, now_kst: datetime, force: bool = False) -> bool:
    from stock.backtest import (
        generate_monthly_ai_report,
        get_period_outcome_stats,
        get_report_for_period,
    )

    month_key = now_kst.strftime("%Y-%m")
    loop = asyncio.get_event_loop()
    state = _load_monthly_report_state()
    if not force and state.get("last_sent_month") == month_key:
        logger.info("월말 리포트 이미 전송됨 (%s)", month_key)
        return False
    if not force and not _is_month_end_kst(now_kst):
        return False

    since_date = now_kst.date().replace(day=1)
    until_date = now_kst.date()
    as_of_utc = now_kst.astimezone(pytz.UTC)

    await _run_sync(
        send_message,
        f"📆 <b>[월말 자동 리포트]</b> {month_key} 월간 성과를 정리해 보냅니다...",
    )

    report = await loop.run_in_executor(
        None,
        lambda: get_report_for_period(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
            title=f"백테스트 성적표 ({month_key} 월간)",
        ),
    )
    for chunk in _split_message(report):
        await _run_sync(send_message, chunk)

    stats = await loop.run_in_executor(
        None,
        lambda: get_period_outcome_stats(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
        ),
    )
    by_bucket = stats.get("by_bucket") or {}
    bucket_lines: list[str] = []
    label_map = {
        "main": "메인",
        "high_risk": "고위험",
        "ultra_high_risk": "초고위험",
    }
    for key in ("main", "high_risk", "ultra_high_risk"):
        b = by_bucket.get(key)
        if not b:
            continue
        bucket_lines.append(
            f"- {label_map.get(key,key)}: {int(b.get('wins',0))}승/{int(b.get('losses',0))}패/{int(b.get('liquidations',0))}청산"
        )
    bucket_block = ("\n" + "\n".join(bucket_lines)) if bucket_lines else ""
    await _run_sync(
        send_message,
        (
            "📈 <b>[월간 확률 분석]</b>\n"
            f"- 기간: {stats.get('since_date')} ~ {stats.get('until_date')}\n"
            f"- 평균 수익률: {float(stats.get('avg_return', 0.0)):+.2f}%\n"
            f"- 승: {int(stats.get('wins', 0))}건 ({float(stats.get('win_rate', 0.0)):.1f}%)\n"
            f"- 패: {int(stats.get('losses', 0))}건 ({float(stats.get('loss_rate', 0.0)):.1f}%)\n"
            f"- 청산: {int(stats.get('liquidations', 0))}건 ({float(stats.get('liquidation_rate', 0.0)):.1f}%)"
            + bucket_block
        ),
    )

    ai_report = await loop.run_in_executor(
        None,
        lambda: generate_monthly_ai_report(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
        ),
    )
    if ai_report:
        header = (
            f"🧠 <b>[월말 AI 상세 보고]</b> {month_key}\n"
            "요청사항: 쉬운 단어로, 끊기지 않게 분할 전송\n\n"
        )
        for chunk in _split_message(header + ai_report):
            await _run_sync(send_message, chunk)

    state["last_sent_month"] = month_key
    state["last_sent_at"] = now_kst.strftime("%Y-%m-%dT%H:%M:%S")
    _save_monthly_report_state(state)
    return True


async def job_month_end_report(context: ContextTypes.DEFAULT_TYPE):
    """매일 20:00 체크. 말일이면 월간 리포트 자동 전송."""
    try:
        now = datetime.now(tz=_KST)
        sent = await _send_month_end_report(now_kst=now, force=False)
        if sent:
            _record_job_run("job_month_end_report")
    except Exception as e:
        logger.error("월말 리포트 오류: %s", e, exc_info=True)


async def send_month_end_report_now(force: bool = True) -> bool:
    """수동 테스트/재전송용."""
    now = datetime.now(tz=_KST)
    return await _send_month_end_report(now_kst=now, force=force)


async def job_missed_schedule_catchup(context: ContextTypes.DEFAULT_TYPE):
    """
    절전/슬립 등으로 `run_daily` 틱이 사라질 때 12:00 정오 피드백 등이 통째로 빠질 수 있다.
    `main.py` 부팅 시 `boot_catchup`은 재시작할 때만 돌기 때문에, **이미 봇이 켜진 채**로 낮잠만 잔 경우
    복구되지 않는다. `boot_catchup`과 동일한 `_should_run` 판정으로 주기적으로 누락을 메운다.
    (async job을 `await`하므로 `asyncio.run` 중첩이 없다.)
    """
    try:
        from boot_catchup import _load_state, _should_run, _JOBS, _is_market_day
    except Exception as e:
        logger.error("missed catch-up import 실패: %s", e)
        return
    if not _is_market_day():
        return
    state = _load_state()
    for job_name, scheduled, desc in _JOBS:
        if not _should_run(job_name, scheduled, state):
            continue
        func = globals().get(job_name)
        if not callable(func):
            logger.error("missed catch-up: unknown job %s", job_name)
            continue
        logger.info(
            "[로컬] missed schedule catch-up: %s (%s, %s)",
            job_name,
            desc,
            scheduled.strftime("%H:%M"),
        )
        try:
            await func(context)
        except Exception as e:
            logger.error("missed catch-up 실패 %s: %s", job_name, e, exc_info=True)
        state = _load_state()


def setup_jobs(application):
    job_queue = application.job_queue
    job_names = [
        "실시간알림",
        "놓친스케줄복구",
        "아침뉴스요약",
        "정오피드백",
        "뉴스다이제스트",
        "오버나이트추천",
        "야간시그널탐지",
        "장마감재점검",
        "월말리포트",
        "공휴일업데이트",
        "휴장일안내",
    ]
    # 재초기화/재연결 시 동일 이름 잡이 누적되지 않도록 선제 제거.
    for name in job_names:
        for job in job_queue.get_jobs_by_name(name):
            job.schedule_removal()

    # v2.0: 단일 로컬 인스턴스 — 전체 기능 등록
    job_queue.run_repeating(
        job_realtime_alerts,
        interval=_REALTIME_INTERVAL_SECONDS,
        first=10,
        name="실시간알림",
        job_kwargs={"max_instances": 2, "coalesce": True, "misfire_grace_time": 60},
    )
    job_queue.run_repeating(
        job_missed_schedule_catchup,
        interval=600,
        first=120,
        name="놓친스케줄복구",
    )
    job_queue.run_daily(job_morning_review,       time=time(7,  0,  tzinfo=_KST), days=_WEEKDAYS, name="아침뉴스요약")
    job_queue.run_daily(job_noon_feedback,        time=time(12, 0,  tzinfo=_KST), days=_WEEKDAYS, name="정오피드백")
    job_queue.run_daily(job_news_digest,          time=time(14, 50, tzinfo=_KST), days=_WEEKDAYS, name="뉴스다이제스트")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0,  tzinfo=_KST), days=_WEEKDAYS, name="오버나이트추천")
    job_queue.run_daily(job_swing_recommendation_evening, time=time(19, 30, tzinfo=_KST), days=_WEEKDAYS, name="야간시그널탐지")
    job_queue.run_daily(job_close_issue_check,    time=time(20, 0,  tzinfo=_KST), days=_WEEKDAYS, name="장마감재점검")
    job_queue.run_daily(job_month_end_report,     time=time(20, 0,  tzinfo=_KST), days=tuple(range(7)), name="월말리포트")
    # 공휴일 관리 (매일 체크, 25일에만 업데이트 실행)
    job_queue.run_daily(job_update_holidays,      time=time(10, 0, tzinfo=_KST), days=tuple(range(7)), name="공휴일업데이트")
    job_queue.run_daily(job_holiday_notice,       time=time(20, 0, tzinfo=_KST), days=tuple(range(7)), name="휴장일안내")
    logger.info("봇 잡 등록 완료 (전체 기능)")

    logger.info("자동 스케줄 등록 완료 (로컬 단일봇)")
    logger.info(" - 07:00 아침 뉴스 요약")
    logger.info(" - 12:00 정오 피드백")
    logger.info(" - 14:50 뉴스 다이제스트")
    logger.info(" - 15:00 오버나이트 스윙 추천 (모든 승인 종목)")
    logger.info(" - 19:30 야간 시그널 탐지 (뉴스/지표/수급 종합 점수)")
    logger.info(" - 20:00 장마감 재점검 (15시 추천 종목 이슈 확인)")
    logger.info(" - 20:00 월말 자동 리포트 (말일만 전송)")
    logger.info(" - 08:00~20:00 실시간 알림 (ETF NAV / 공포지수 / 쇼트스퀴즈, 2분간격)")
    logger.info(" - 10분마다 누락 스케줄 점검(절전/슬립 복구, boot_catchup와 동일 판정)")
    logger.info(" - 매월 25일 10:00 공휴일 업데이트")
    logger.info(" - 매일 20:00 휴장일 안내")
