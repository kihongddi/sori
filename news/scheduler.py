# scheduler.py
# 자동 스케줄 관리 — 평일만 실행 (주말 휴장)
#
# 타임라인 (월~금):
#   07:00 — 아침 뉴스 요약 (밤새 텔레그램 채널 뉴스 요약, raw 전송 없음)
#            ※ 월요일은 금~일 주말 뉴스 포함
#   12:00 — 어제 추천 피드백 (T+1 백테스트 + 학습 보고서)
#            ※ 월요일은 금요일 추천 기준 (주말 건너뜀)
#   14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음, 15:00 스크리너에서 활용)
#   15:00 — 오버나이트 스윙 종목 추천 (테마 뉴스 수집 → 스크리닝 → AI 분석)

import asyncio
import json
import logging
import os
from datetime import time, datetime, timedelta
from pathlib import Path
from typing import Callable
from telegram.ext import ContextTypes
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message, _split_message
from utils.market_calendar import is_market_day
import pytz

logger = logging.getLogger("sori.scheduler")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)  # 월~금 (python-telegram-bot: 0=Mon, 6=Sun)
_REALTIME_INTERVAL_SECONDS = 120  # 로컬 운영 기준: 2분 간격
_EVENING_QUEUE_PATH = Path("data/evening_recommendations.json")


def _load_evening_queue() -> dict:
    try:
        if _EVENING_QUEUE_PATH.exists():
            return json.loads(_EVENING_QUEUE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("evening queue 로드 실패: %s", e)
    return {}


def _save_evening_queue(payload: dict):
    try:
        _EVENING_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _EVENING_QUEUE_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("evening queue 저장 실패: %s", e)


def _is_extended_tradable(stock: dict) -> bool:
    """
    19:30 이월 기준:
    - trading_hours.last_buy에 20:00이 포함되면 "시외(애프터) 연장 가능"으로 간주.
    """
    th = stock.get("trading_hours", {}) or {}
    last_buy = str(th.get("last_buy", ""))
    return "20:00" in last_buy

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
        await _run_sync(send_message, "🌅 아침 브리핑")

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
                    await _run_sync(send_message,
                        f"📰 <b>[{news_label}]</b> {len(texts)}건\n\n{summary}"
                    )
                else:
                    from telegram_bot.sender import send_error_alert
                    await _run_sync(send_error_alert, "아침 뉴스 AI 요약 실패",
                                    Exception("summarize_catchup 반환값 없음"))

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
                                    matched.append(f"• {name}" + (f" (테마: {theme})" if theme else ""))
                                    break
                        if matched:
                            await _run_sync(send_message,
                                f"🔔 <b>[전날 추천 종목 뉴스 언급]</b>\n" + "\n".join(matched)
                            )
                except Exception:
                    pass
        else:
            await _run_sync(send_message,
                "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                "채널 리더(channel_reader.py)가 실행 중인지 확인 필요"
            )
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "07:00 아침 뉴스 요약 오류", e, traceback.format_exc()[-600:])
    finally:
        _record_job_run("job_morning_review")


async def job_noon_feedback(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 12:00 — 어제 추천 피드백
    어제 15:00에 추천한 종목이 오늘 장에서 어떻게 됐는지 분석.
    ※ 월요일은 금요일 추천 기준 (주말 이틀 건너뜀)
    """
    logger.info("[로컬] job_noon_feedback 시작")
    try:
        from stock.backtest import evaluate_yesterday, get_report, generate_learning_report

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0
        day_label = "금요일" if is_monday else "어제"

        await _run_sync(send_message,
            f"📋 <b>[12:00 피드백]</b> {day_label} 추천 종목 결과 분석 중..."
        )

        days_back = 3 if is_monday else 1
        results = await _run_sync(evaluate_yesterday, days_back)
        if not results:
            await _run_sync(send_message,
                f"📋 <b>[피드백]</b> {day_label} 추천 기록이 없습니다.\n"
                "어제 15:00 추천이 실행됐는지 확인하세요."
            )
            return

        # 성적표
        report = await _run_sync(get_report, 7)
        if report:
            await _run_sync(send_message, report)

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

        # 오늘 상승 테마 + 캐치업 후보 (top 3 테마, 각 top 3 종목)
        try:
            from stock.theme_mapper import get_rising_themes, find_catch_up_stocks
            rising = await _run_sync(get_rising_themes, min_diff=3.0, limit=3)
            if rising:
                lines = ["\n🔥 <b>[오늘 상승 테마 & 캐치업 후보]</b>"]
                for theme in rising:
                    theme_name = theme.get("keyword", "")
                    theme_diff = theme.get("diff", 0)
                    theme_code = theme.get("keyword_idx", "")
                    lines.append(f"\n#{theme['rank']} {theme_name} <b>{theme_diff:+.1f}%</b>")

                    if theme_code:
                        catch = await _run_sync(find_catch_up_stocks, theme_code, threshold_gap=10.0)
                        catch_up = catch.get("catch_up", [])[:3]
                        if catch_up:
                            for s in catch_up:
                                lines.append(
                                    f"  ↳ {s['name']}({s['code']}) | "
                                    f"캐치업갭 {s['catch_up_gap']}% | 현재 {s['change_pct']:+.1f}%"
                                )
                        else:
                            lines.append("  ↳ 캐치업 후보 없음")
                    else:
                        lines.append("  ↳ 테마 코드 없음")

                await _run_sync(send_message, "\n".join(lines))
        except Exception as _te:
            logger.warning("정오 테마 캐치업 분석 실패 (계속 진행): %s", _te)

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "12:00 피드백 오류", e, traceback.format_exc()[-600:])
    finally:
        _record_job_run("job_noon_feedback")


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
    logger.info("[로컬] job_swing_recommendation 시작")
    loop = asyncio.get_event_loop()

    await _run_sync(send_message, "⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...")

    try:
        # 1. 테마 목록 + 구성 종목 수집
        from stock.theme_mapper import get_top_theme_stocks, get_rising_themes
        themes = await loop.run_in_executor(
            None, lambda: get_rising_themes(min_diff=3.0, limit=5)
        )
        candidates = await loop.run_in_executor(
            None, lambda: get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, themes=themes)
        )

        if not candidates:
            await _run_sync(send_message, "⚠️ 오늘 상승 테마가 없거나 데이터를 가져올 수 없어요.")
            return

        # 2. 오늘 상승 테마 뉴스 수집 → news_db 저장 (AI 분석 시 search_news()에서 활용)
        try:
            from news.theme_news import collect_news_for_theme
            tasks = []
            for t in themes:
                kw = t.get("keyword", "")
                if kw:
                    tasks.append(loop.run_in_executor(None, lambda k=kw: collect_news_for_theme(k, limit=8)))
            counts = await asyncio.gather(*tasks) if tasks else []
            total_theme_news = sum(c for c in counts if isinstance(c, int))
            logger.info("테마 뉴스 수집 완료: %d건 → news_db", total_theme_news)
        except Exception as _te:
            logger.warning("테마 뉴스 수집 실패 (계속 진행): %s", _te)

        # 3. 스크리닝 (메인 + 고위험 + 하드 제외)
        from stock.screener import screen_stocks
        buckets = await loop.run_in_executor(
            None, lambda: screen_stocks(candidates, main_top_n=5, high_risk_top_n=3)
        )

        main_stocks    = buckets.get("main", [])
        high_risk      = buckets.get("high_risk", [])
        filtered_out   = buckets.get("filtered_out", [])

        if not main_stocks and not high_risk:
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
            stock_tasks = []
            for s in main_stocks + high_risk:
                name = s.get("name", "")
                theme = s.get("theme", "")
                if name:
                    stock_tasks.append(
                        loop.run_in_executor(None, lambda n=name, t=theme: collect_news_for_stock(n, t, limit=5))
                    )
            stock_counts = await asyncio.gather(*stock_tasks) if stock_tasks else []
            logger.info("종목별 뉴스 수집 완료: %d건 → news_db", sum(c for c in stock_counts if isinstance(c, int)))
        except Exception as _e:
            logger.warning("종목별 뉴스 수집 실패 (계속 진행): %s", _e)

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
            + filter_note
        )
        await _run_sync(send_message, header)

        # 5. 종목별 AI 리포트 + "보류/위험" 판정 시 제거
        from stock.analyzer import analyze_swing
        from news.news_db import search_news
        from stock.backtest import record_recommendation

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
            dispatch = dispatch or (lambda msg: _run_sync(send_message, msg))

            try:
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

                report = await analyze_swing(stock, news_snippets)

                if not report:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {stock_name}</b> — AI 분석 결과 없음 (API 오류 가능)"
                    )
                    return False

                # AI 판정 결과에서 "보류" 또는 "위험" 키워드 체크 (첫 300자 기준)
                first_300 = report[:300]
                is_rejected = any(kw in first_300 for kw in ["보류", "위험", "매수 부적합", "진입 부적합"])

                if is_rejected:
                    # 보류 이유를 정확하고 구체적으로 추출해서 전송
                    reason = _extract_reject_reason(report)
                    await dispatch(
                        f"🚫 <b>{label_prefix} {stock_name}</b> — AI 판정 보류\n\n"
                        f"<b>보류 근거:</b>\n{reason}"
                    )
                    return False

                # 승인 → 백테스트 기록 + 리포트 전송
                await _run_sync(record_recommendation, stock)

                # 고위험이면 경고 딱지 추가
                warning_tag = ""
                if is_high_risk and stock.get("risk_warnings"):
                    warning_tag = "\n⚠️ <b>고위험:</b> " + " / ".join(stock["risk_warnings"]) + "\n"

                full = f"<b>{label_prefix}</b> {warning_tag}" + report
                for chunk in _split_message(full):
                    await dispatch(chunk)
                return True

            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                await _run_sync(send_error_alert, f"AI 분석 실패 — {stock_name}", e, tb[-600:])
                return False

        # 15:00 즉시 전송군 / 19:30 이월군 분리
        now_send_main = [s for s in main_stocks if not _is_extended_tradable(s)]
        now_send_risk = [s for s in high_risk if not _is_extended_tradable(s)]
        evening_main = [s for s in main_stocks if _is_extended_tradable(s)]
        evening_risk = [s for s in high_risk if _is_extended_tradable(s)]

        # ── 메인 추천 (15:00 즉시) ──
        approved_main = 0
        if now_send_main:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📈 <b>메인 추천 — 안전 필터 통과</b>\n"
                f"(수급 양호 + RSI 정상 + 급등 미해당)"
            )
            for i, stock in enumerate(now_send_main, 1):
                ok = await _analyze_and_dispatch(stock, f"[메인 {i}/{len(now_send_main)}]")
                if ok:
                    approved_main += 1

        # ── 고위험 종목 (15:00 즉시) ──
        approved_risk = 0
        if now_send_risk:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ <b>고위험 — 되돌림 주의</b>\n"
                f"(RSI 과매수 또는 당일 +15%↑ 급등)\n"
                f"<b>소액만 접근, 프장 즉시 매도 권장</b>"
            )
            for i, stock in enumerate(now_send_risk, 1):
                ok = await _analyze_and_dispatch(
                    stock, f"[고위험 {i}/{len(now_send_risk)}]", is_high_risk=True
                )
                if ok:
                    approved_risk += 1

        # ── 19:30 이월군 분석 및 큐 저장 ──
        evening_messages: list[str] = []

        async def _collect_message(msg: str):
            evening_messages.append(msg)

        approved_evening_main = 0
        approved_evening_risk = 0

        if evening_main:
            evening_messages.append(
                "━━━━━━━━━━━━━━━━━━━━\n"
                "🌙 <b>19:30 예약 메인 추천</b>\n"
                "(20:00까지 매수 가능한 종목만 이 시간에 발송)"
            )
            for i, stock in enumerate(evening_main, 1):
                ok = await _analyze_and_dispatch(
                    stock,
                    f"[메인(야간) {i}/{len(evening_main)}]",
                    dispatch=_collect_message,
                )
                if ok:
                    approved_evening_main += 1

        if evening_risk:
            evening_messages.append(
                "━━━━━━━━━━━━━━━━━━━━\n"
                "🌙⚠️ <b>19:30 예약 고위험 추천</b>\n"
                "(20:00까지 매수 가능한 고위험 종목)"
            )
            for i, stock in enumerate(evening_risk, 1):
                ok = await _analyze_and_dispatch(
                    stock,
                    f"[고위험(야간) {i}/{len(evening_risk)}]",
                    is_high_risk=True,
                    dispatch=_collect_message,
                )
                if ok:
                    approved_evening_risk += 1

        # 오늘 날짜 큐 저장
        if evening_messages:
            key = datetime.now(tz=_KST).strftime("%Y-%m-%d")
            queue = _load_evening_queue()
            queue[key] = {
                "created_at": datetime.now(tz=_KST).strftime("%Y-%m-%dT%H:%M:%S"),
                "messages": evening_messages,
                "meta": {
                    "approved_main": approved_evening_main,
                    "approved_risk": approved_evening_risk,
                },
            }
            _save_evening_queue(queue)
            await _run_sync(
                send_message,
                f"🌙 <b>[19:30 예약 완료]</b> 야간 전송 대기 "
                f"(메인 {approved_evening_main} + 고위험 {approved_evening_risk})",
            )

        total_approved = approved_main + approved_risk
        if total_approved == 0:
            await _run_sync(send_message,
                "⚠️ 스크리너 통과 종목이 있었으나 AI 분석 결과 모두 보류 판정되었습니다.\n"
                "오늘은 쉬어가는 날!"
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
        _record_job_run("job_swing_recommendation")


async def job_swing_recommendation_evening(context: ContextTypes.DEFAULT_TYPE):
    """매일 19:30 — 15:00에 예약된 '20:00까지 매수 가능' 종목 전송."""
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS:
        return
    if not is_market_day(now):
        return

    key = now.strftime("%Y-%m-%d")
    queue = _load_evening_queue()
    payload = queue.get(key)
    if not payload:
        logger.info("19:30 예약 전송 없음 (%s)", key)
        return

    messages = payload.get("messages", [])
    if not messages:
        return

    await _run_sync(send_message, f"🌙 <b>[19:30 야간 추천]</b> 시간외 가능 종목 전송")
    for msg in messages:
        for chunk in _split_message(msg):
            await _run_sync(send_message, chunk)

    # 전송 후 큐 정리
    queue.pop(key, None)
    _save_evening_queue(queue)
    _record_job_run("job_swing_recommendation_evening")


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")


# ─────────────────────────────────────────
# 실시간 알림 (ETF 괴리율 / 공포지수 / 쇼트스퀴즈)
# ─────────────────────────────────────────

_alert_last_sent: dict[str, datetime] = {}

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
    last = _alert_last_sent.get(key)
    if not last:
        return True
    return (now - last) > timedelta(minutes=cooldown_minutes)


async def job_realtime_alerts(context: ContextTypes.DEFAULT_TYPE):
    """
    2분마다 실행 — 장중(08:00~20:00) 평일에만 동작.
    1) ETF NAV 괴리율 >= 0.3%
    2) 공포지수 >= 75 (공매도 세력 급증)
    3) 쇼트 스퀴즈 후보 등장
    """
    logger.info("[로컬] job_realtime_alerts 시작")
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS:
        return
    if not is_market_day(now):
        return
    if not (time(8, 0) <= now.time() <= time(20, 0)):
        return

    # 1. ETF NAV 괴리율 (국내 1.0% / 테마·해외 2.0%)
    try:
        from stock.etf_nav import scan_etf_arbitrage
        etfs = await _run_sync(scan_etf_arbitrage)
        for etf in etfs[:5]:
            key = f"etf:{etf['code']}"
            gap_abs = abs(float(etf.get("gap_pct", 0) or 0))
            threshold = float(etf.get("threshold", 1.0) or 1.0)
            level = _get_importance_by_etf_gap(gap_abs, threshold)
            cooldown = _COOLDOWN_BY_IMPORTANCE[level]
            if _should_alert(key, now, cooldown):
                await _run_sync(send_message,
                    f"[알림] ETF NAV 괴리율 ({etf['threshold']:.1f}% 기준, {level}, {cooldown}분 쿨다운)\n"
                    f"{etf['name']}({etf['code']}) | {etf['direction']}\n"
                    f"현재가: {etf['price']:,}원 | NAV: {etf['nav']:,}원 | 괴리율: {etf['gap_pct']:+.2f}%"
                )
                _alert_last_sent[key] = now
    except Exception as e:
        logger.warning("ETF 알림 오류: %s", e)

    # 2. 공포지수 급등 (Z-Score >= 3.0)
    try:
        from stock.short_squeeze import get_securities_loan_by_stock, analyze_fear_index
        loans = await _run_sync(get_securities_loan_by_stock)
        alerted = 0
        for s in loans[:20]:
            analysis = await _run_sync(analyze_fear_index, s["code"])
            if analysis.get("z_score", 0) >= 3.0:
                key = f"fear:{s['code']}"
                z = float(analysis.get("z_score", 0) or 0)
                level = _get_importance_by_fear_z(z)
                cooldown = _COOLDOWN_BY_IMPORTANCE[level]
                if _should_alert(key, now, cooldown):
                    await _run_sync(send_message,
                        f"[알림] 공포지수 폭발 (Z-Score, {level}, {cooldown}분 쿨다운)\n"
                        f"{s['name']}({s['code']}) | Z-Score: {analysis['z_score']}\n"
                        f"ATR(20): {analysis['atr_20']:,}원 | 당일TR: {analysis['today_tr']:,}원\n"
                        f"신호: {analysis['signal']}"
                    )
                    _alert_last_sent[key] = now
                    alerted += 1
                    if alerted >= 3:
                        break
    except Exception as e:
        logger.warning("공포지수 알림 오류: %s", e)

    # 3. 쇼트 스퀴즈 후보 (3조건 교집합)
    try:
        from stock.short_squeeze import get_short_squeeze_candidates
        candidates = await _run_sync(get_short_squeeze_candidates, top_n=5)
        for c in candidates:
            key = f"sq:{c['code']}"
            change_pct = float(c.get("change_pct", 0) or 0)
            volume_ratio = float(c.get("volume_ratio", 0) or 0)
            level = _get_importance_by_squeeze(change_pct, volume_ratio)
            cooldown = _COOLDOWN_BY_IMPORTANCE[level]
            if _should_alert(key, now, cooldown):
                await _run_sync(send_message,
                    f"[알림] 쇼트 스퀴즈 후보 (3조건, {level}, {cooldown}분 쿨다운)\n"
                    f"{c['name']}({c['code']}) | +{c['change_pct']}% | 거래량 {c['volume_ratio']}x\n"
                    f"대차잔고: {c['balance_qty']:,}주 | 공매도: {c.get('shorts_qty', 0):,}주"
                )
                _alert_last_sent[key] = now
    except Exception as e:
        logger.warning("숏스퀴즈 알림 오류: %s", e)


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
            return
        tomorrow = datetime.now(tz=_KST) + timedelta(days=1)
        date_str = tomorrow.strftime("%m월 %d일")
        await _run_sync(send_message,
            f"📅 <b>[휴장 안내]</b>\n\n"
            f"내일 {date_str}은 휴장일입니다.\n"
            f"아침 브리핑과 실시간 알림은 발송되지 않습니다.\n\n"
            f"편안한 밤 되세요 🌙"
        )
    except Exception as e:
        logger.error("휴장 안내 오류: %s", e, exc_info=True)


def setup_jobs(application):
    job_queue = application.job_queue

    # v2.0: 단일 로컬 인스턴스 — 전체 기능 등록
    job_queue.run_repeating(job_realtime_alerts, interval=_REALTIME_INTERVAL_SECONDS, first=10, name="실시간알림")
    job_queue.run_daily(job_morning_review,       time=time(7,  0,  tzinfo=_KST), days=_WEEKDAYS, name="아침뉴스요약")
    job_queue.run_daily(job_noon_feedback,        time=time(12, 0,  tzinfo=_KST), days=_WEEKDAYS, name="정오피드백")
    job_queue.run_daily(job_news_digest,          time=time(14, 50, tzinfo=_KST), days=_WEEKDAYS, name="뉴스다이제스트")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0,  tzinfo=_KST), days=_WEEKDAYS, name="오버나이트추천")
    job_queue.run_daily(job_swing_recommendation_evening, time=time(19, 30, tzinfo=_KST), days=_WEEKDAYS, name="오버나이트추천_야간")
    # 공휴일 관리 (매일 체크, 25일에만 업데이트 실행)
    job_queue.run_daily(job_update_holidays,      time=time(10, 0, tzinfo=_KST), days=tuple(range(7)), name="공휴일업데이트")
    job_queue.run_daily(job_holiday_notice,       time=time(20, 0, tzinfo=_KST), days=tuple(range(7)), name="휴장일안내")
    logger.info("봇 잡 등록 완료 (전체 기능)")

    logger.info("자동 스케줄 등록 완료 (로컬 단일봇)")
    logger.info(" - 07:00 아침 뉴스 요약")
    logger.info(" - 12:00 정오 피드백")
    logger.info(" - 14:50 뉴스 다이제스트")
    logger.info(" - 15:00 오버나이트 스윙 추천")
    logger.info(" - 19:30 오버나이트 야간 추천 (20:00까지 매수 가능 종목)")
    logger.info(" - 08:00~20:00 실시간 알림 (ETF NAV / 공포지수 / 쇼트스퀴즈, 2분간격)")
    logger.info(" - 매월 25일 10:00 공휴일 업데이트")
    logger.info(" - 매일 20:00 휴장일 안내")
