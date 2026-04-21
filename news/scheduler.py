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
import logging
from datetime import time, datetime
from telegram.ext import ContextTypes
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message
import pytz

logger = logging.getLogger("sori.scheduler")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)  # 월~금 (python-telegram-bot: 0=Mon, 6=Sun)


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
    try:
        from news.news_db import get_news_since, save_news

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0

        if is_monday:
            # 월요일: 금~일 3일치 (주말 동안 쌓인 것)
            news = await _run_sync(get_news_since, 3, 200)
            news_label = "주말 뉴스 요약 (금~일)"
        else:
            # 화~금: 어제 15:00 이후 ~ 지금 (약 16시간)
            news = await _run_sync(get_news_since, 1, 100)
            news_label = "밤새 뉴스 요약"

        # ── 키움 HTS 뉴스 보강 (api-id 확인 후 활성화) ──
        try:
            from stock.kiwoom_api import get_market_news
            kw_news = await _run_sync(get_market_news, 20)
            for kn in kw_news:
                if kn.get("title"):
                    await _run_sync(save_news,
                        kn["title"], "", kn.get("source", "키움HTS"),
                        kn.get("url", kn["title"]), ["키움뉴스"],
                    )
            if kw_news:
                if is_monday:
                    news = await _run_sync(get_news_since, 3, 200)
                else:
                    news = await _run_sync(get_news_since, 1, 100)
        except Exception as _ke:
            logger.warning("키움 HTS 뉴스 보강 실패 (계속 진행): %s", _ke)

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
        else:
            await _run_sync(send_message,
                "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                "채널 리더(channel_reader.py)가 실행 중인지 확인 필요"
            )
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
    try:
        from stock.backtest import evaluate_yesterday, get_report, generate_learning_report

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0
        day_label = "금요일" if is_monday else "어제"

        await _run_sync(send_message,
            f"📋 <b>[12:00 피드백]</b> {day_label} 추천 종목 결과 분석 중..."
        )

        results = await _run_sync(evaluate_yesterday)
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

        # 학습 보고서
        learning = await _run_sync(generate_learning_report, results)
        if learning:
            header = f"🎓 <b>[학습 보고서]</b> {day_label} 추천 분석\n\n"
            full = header + learning
            chunks = [full[i:i+4096] for i in range(0, len(full), 4096)]
            for chunk in chunks:
                await _run_sync(send_message, chunk)

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "12:00 피드백 오류", e, traceback.format_exc()[-600:])




async def job_news_digest(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음).
    15:00 스크리너의 뉴스 감성 분석(호재/악재)에 활용됨.
    """
    try:
        from news.digest import build_daily_digest
        await _run_sync(build_daily_digest)
        logger.info("뉴스 다이제스트 빌드 완료 (15:00 스크리너에서 활용)")
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "14:50 뉴스 다이제스트 빌드 오류", e, traceback.format_exc()[-400:])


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
    loop = asyncio.get_event_loop()

    await _run_sync(send_message, "⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...")

    try:
        # 1. 테마 + 구성 종목 수집
        from stock.theme_scanner import get_top_theme_stocks, get_rising_themes
        candidates = await loop.run_in_executor(
            None, lambda: get_top_theme_stocks(top_themes=5, min_theme_diff=3.0)
        )

        if not candidates:
            await _run_sync(send_message, "⚠️ 오늘 상승 테마가 없거나 데이터를 가져올 수 없어요.")
            return

        # 2. 오늘 상승 테마 뉴스 수집 → news_db 저장 (AI 분석 시 search_news()에서 활용)
        try:
            from news.theme_news import collect_news_for_theme
            themes_for_news = await loop.run_in_executor(None, lambda: get_rising_themes(min_diff=3.0, limit=5))
            total_theme_news = 0
            for t in themes_for_news:
                kw = t.get("keyword", "")
                if kw:
                    cnt = await loop.run_in_executor(None, lambda k=kw: collect_news_for_theme(k, limit=8))
                    total_theme_news += cnt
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

        # 4. 오늘 상승 테마 요약 헤더
        themes = await loop.run_in_executor(None, lambda: get_rising_themes(min_diff=3.0, limit=5))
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
            f"오늘 종가(15:20~15:30) 매수 → 내일 <b>08:00 프장</b> 또는 <b>09:00 본장</b> 급등 시 매도\n\n"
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

        async def _analyze_and_send(stock, label_prefix, is_high_risk=False):
            """AI 리포트 생성 + 보류 판정 체크 + 전송. 승인되면 True 반환."""
            from telegram_bot.sender import send_error_alert
            stock_name = stock.get("name", "?")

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
                    await _run_sync(send_message,
                        f"⚠️ <b>{label_prefix} {stock_name}</b> — AI 분석 결과 없음 (API 오류 가능)"
                    )
                    return False

                # AI 판정 결과에서 "보류" 또는 "위험" 키워드 체크 (첫 300자 기준)
                first_300 = report[:300]
                is_rejected = any(kw in first_300 for kw in ["보류", "위험", "매수 부적합", "진입 부적합"])

                if is_rejected:
                    # 보류 이유를 정확하고 구체적으로 추출해서 전송
                    reason = _extract_reject_reason(report)
                    await _run_sync(send_message,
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
                chunks = [full[j:j+4096] for j in range(0, len(full), 4096)]
                for chunk in chunks:
                    await _run_sync(send_message, chunk)
                return True

            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                await _run_sync(send_error_alert, f"AI 분석 실패 — {stock_name}", e, tb[-600:])
                return False

        # ── 메인 추천 ──
        approved_main = 0
        if main_stocks:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📈 <b>메인 추천 — 안전 필터 통과</b>\n"
                f"(수급 양호 + RSI 정상 + 급등 미해당)"
            )
            for i, stock in enumerate(main_stocks, 1):
                ok = await _analyze_and_send(stock, f"[메인 {i}/{len(main_stocks)}]")
                if ok:
                    approved_main += 1

        # ── 고위험 종목 ──
        approved_risk = 0
        if high_risk:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ <b>고위험 — 되돌림 주의</b>\n"
                f"(RSI 과매수 또는 당일 +15%↑ 급등)\n"
                f"<b>소액만 접근, 프장 즉시 매도 권장</b>"
            )
            for i, stock in enumerate(high_risk, 1):
                ok = await _analyze_and_send(
                    stock, f"[고위험 {i}/{len(high_risk)}]", is_high_risk=True
                )
                if ok:
                    approved_risk += 1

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


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")




def setup_jobs(application):
    job_queue = application.job_queue

    job_queue.run_daily(job_morning_review,       time=time(7,  0,  tzinfo=_KST), days=_WEEKDAYS, name="아침뉴스요약")
    job_queue.run_daily(job_noon_feedback,        time=time(12, 0,  tzinfo=_KST), days=_WEEKDAYS, name="정오피드백")
    job_queue.run_daily(job_news_digest,          time=time(14, 50, tzinfo=_KST), days=_WEEKDAYS, name="뉴스다이제스트")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0,  tzinfo=_KST), days=_WEEKDAYS, name="오버나이트추천")

    print("✅ 자동 스케줄 등록 완료! (평일만 실행)")
    print("   - 07:00 아침 뉴스 요약 (밤새 채널 뉴스 AI 요약 전송)")
    print("   -        ※ 월요일은 금~일 주말 뉴스 포함")
    print("   - 12:00 정오 피드백 (어제 추천 T+1 백테스트 + 학습 보고서)")
    print("   -        ※ 월요일은 금요일 추천 기준")
    print("   - 14:50 뉴스 다이제스트 내부 빌드 (메시지 전송 없음)")
    print("   - 15:00 오버나이트 스윙 종목 추천 (테마뉴스 수집 → 스크리닝 → AI 분석)")
