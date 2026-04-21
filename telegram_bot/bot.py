# bot.py
# 나 → 로봇 방향으로 메시지를 받아서 처리하는 파일
# 종목명/코드를 보내면 뉴스 RAG + 기술적 지표 분석 → 매수/매도/관망 추천

import asyncio
import re
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes
from config import TELEGRAM_BOT_TOKEN
from telegram_bot.sender import send_message

# 한국 종목코드 패턴 (6자리 숫자)
_STOCK_CODE_RE = re.compile(r"^\d{6}$")
_ANALYSIS_SEMAPHORE = asyncio.Semaphore(2)


# ─────────────────────────────────────────
# 명령어 핸들러 (슬래시로 시작하는 것들)
# ─────────────────────────────────────────

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /help — 전체 명령어 안내
    """
    text = (
        "🤖 <b>소리(SORI) 명령어 안내</b>\n\n"
        "<b>📊 기존 기능</b>\n"
        "/start — 인사 메시지\n"
        "/ping — 봇 상태 확인\n"
        "/analyze [종목명] — 종목 상세 분석\n"
        "/report [일수] — 백테스트 성적표\n"
        "/token — AI 토큰 사용량 (Kimi + Groq fallback)\n\n"
        "<b>🔥 신규 기능 (1~9번)</b>\n\n"
        "<b>1. 조건검색 자동화</b>\n"
        "/condition — HTS 조건식 목록 조회\n"
        "/condition [번호] — 해당 조건식 즉시 실행\n\n"
        "<b>2. 실시간 시세 웹소켓</b>\n"
        "(백그라운드 자동 실행, 별도 명령어 없음)\n\n"
        "<b>3. 수급 기반 스마트 필터</b>\n"
        "(스크리너 자동 적용, 별도 명령어 없음)\n\n"
        "<b>4. 계좌 자동 모니터링</b> (시스템 안정화 중)\n"
        "/account — 일시 중단\n\n"
        "<b>5. 거래량 급증 실시간 랭킹</b>\n"
        "/surge — 거래량 급증 종목 속보\n\n"
        "<b>6. 테마+종목 매핑 자동화</b>\n"
        "/theme [키워드] — 테마 검색\n"
        "/themestock [코드] — 테마 catch-up 분석\n\n"
        "<b>7. ETF/NAV 차익 스캐너</b>\n"
        "/etf — ETF NAV 괴리율 스캔\n\n"
        "<b>8. 대차거래+공매도 추이</b>\n"
        "/fear [종목코드] — 공매도 공포 지수\n"
        "/squeeze — 쇼트 스퀴즈 후보 종목\n\n"
        "<b>9. 고빈도 차트 데이터</b>\n"
        "(백테스트 엔진 난부 사용, 별도 명령어 없음)\n\n"
        "💡 종목명을 그냥 입력핸면 AI 분석이 실행돼요!"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /start 명령어를 받으면 실행돼요.
    봇을 처음 시작했을 때 인사 메시지를 보냅니다.
    """
    await update.message.reply_text(
        "안녕하세요! 저는 소리(SORI)예요 🎵\n"
        "종목명을 보내면 매수/매도/관망을 분석해드려요!\n\n"
        "전체 명령어는 /help를 입력해주세요."
    )


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /ping 명령어를 받으면 실행돼요.
    봇이 정상 작동 중인지 확인할 때 씁니다.
    """
    await update.message.reply_text("🟢 소리가 잘 듣고 있어요! 정상 작동 중입니다.")


async def _run_analysis(update: Update, query: str):
    """종목 분석 공통 로직 — analyze_command와 handle_message 둘 다 여기로."""
    if not query:
        await update.message.reply_text("종목명 또는 종목코드를 입력해주세요.\n예: 삼성전자 / 005930")
        return

    msg = await update.message.reply_text(f"⏳ <b>{query}</b> 분석 중...", parse_mode="HTML")

    try:
        import asyncio
        from stock.analyzer import analyze_stock
        from news.news_db import search_news

        # 분석 동시 실행 수 제한으로 CPU/API/DB 폭주 방지
        async with _ANALYSIS_SEMAPHORE:
            # search_news는 SQLite 동기 호출 → executor로 감싸서 봇 멈춤 방지
            loop = asyncio.get_event_loop()
            news_snippets = await loop.run_in_executor(None, search_news, query, 5)
            result = await analyze_stock(query, news_snippets)

        # Telegram editMessage 한도: 4096자 → 초과 시 분할 전송
        if len(result) <= 4096:
            await msg.edit_text(result, parse_mode="HTML")
        else:
            # 첫 파트는 edit, 나머지는 reply
            await msg.edit_text(result[:4096], parse_mode="HTML")
            remaining = result[4096:]
            while remaining:
                await update.message.reply_text(remaining[:4096], parse_mode="HTML")
                remaining = remaining[4096:]

    except Exception as e:
        import traceback
        traceback.print_exc()
        await msg.edit_text(f"❌ 분석 중 오류 발생: {e}")


async def analyze_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /analyze [종목명or코드]
    예: /analyze 삼성전자  /  /analyze 005930
    """
    query = " ".join(context.args).strip() if context.args else ""
    if not query:
        await update.message.reply_text("종목명 또는 종목코드를 입력해주세요.\n예: /analyze 삼성전자")
        return
    await _run_analysis(update, query)


async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/report — 백테스트 성적표 조회."""
    import asyncio
    from stock.backtest import get_report
    loop = asyncio.get_event_loop()
    days = int(context.args[0]) if context.args and context.args[0].isdigit() else 7
    report = await loop.run_in_executor(None, get_report, days)
    await update.message.reply_text(report, parse_mode="HTML")


async def token_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/token — AI 토큰 사용량 조회."""
    from news.summarizer import get_token_usage
    usage = get_token_usage()
    await update.message.reply_text(
        f"🤖 <b>AI 사용 현황</b>\n\n"
        f"{usage['kimi_status']} (Primary)\n"
        f"├ 모델: kimi-k2.6 (via OpenRouter)\n"
        f"└ 상태: 정상 작동\n\n"
        f"🔑 <b>Groq Fallback</b>\n"
        f"├ 사용: {usage['groq_used']:,} / {usage['groq_limit']:,}\n"
        f"└ 잔여: {usage['groq_remaining']:,} ({100-usage['groq_pct']:.0f}%)",
        parse_mode="HTML"
    )


async def condition_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /조건 — HTS 조건식 목록 조회 및 실행
    /조건         → 조건식 목록
    /조건 [번호]  → 해당 조건식 실행 → 결과 텔레그램
    """
    from stock import condition_search as cs

    if not context.args:
        conditions = cs.get_conditions()
        if not conditions:
            await update.message.reply_text("❌ 조건식 목록을 가져올 수 없어요.")
            return
        lines = ["📋 <b>HTS 조건식 목록</b>\n"]
        for c in conditions:
            lines.append(f"  [{c['seq']}] {c['name']}")
        lines.append("\n실행하려면: /조건 [번호]")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    seq = context.args[0].strip()
    msg = await update.message.reply_text(f"⏳ 조건식 [{seq}] 실행 중...")

    try:
        results = cs.scan_and_enrich(seq)
        if not results:
            await msg.edit_text(f"📭 조건식 [{seq}] 결과 없음")
            return

        lines = [f"📊 <b>조건식 [{seq}] 결과</b> ({len(results)}종목)\n"]
        for r in results[:20]:
            code = r.get("stock_code", "")
            name = r.get("name", "")
            risks = r.get("risk_warnings", [])
            risk_tag = f" ⚠️{', '.join(risks)}" if risks else ""
            lines.append(f"  • {name} ({code}){risk_tag}")

        text = "\n".join(lines)
        if len(text) <= 4096:
            await msg.edit_text(text, parse_mode="HTML")
        else:
            await msg.edit_text(text[:4096], parse_mode="HTML")
            remaining = text[4096:]
            while remaining:
                await update.message.reply_text(remaining[:4096], parse_mode="HTML")
                remaining = remaining[4096:]
    except Exception as e:
        await msg.edit_text(f"❌ 조건식 실행 오류: {e}")


async def account_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/내계좌 — 계좌 요약 조회 (시스템 안정화 중)"""
    await update.message.reply_text(
        "🔒 <b>계좌 API 연동 보류 중</b>\n\n"
        "시스템 안정화 및 주문 로직 검증이 완료될 때까지\n"
        "계좌 조회/자동매매 기능은 잠시 중단됩니다.\n\n"
        "📊 스크리너, 뉴스 분석, 백테스트 등\n"
        "조회/분석 기능은 정상 사용 가능합니다.",
        parse_mode="HTML"
    )


async def surge_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/급등 — 거래량 급증 실시간 랭킹"""
    from stock.volume_screener import scan_and_report
    msg = await update.message.reply_text("⏳ 거래량 급증 종목 스캔 중...")
    try:
        text = scan_and_report(top_n=10)
        if len(text) <= 4096:
            await msg.edit_text(text, parse_mode="HTML")
        else:
            await msg.edit_text(text[:4096], parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 거래량 스캔 오류: {e}")


async def theme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /테마 — 테마 검색 및 catch-up 분석
    /테마           → 테마 상위 목록
    /테마 [키워드]  → 키워드로 테마 검색
    """
    from stock.theme_mapper import search_themes, find_catch_up_stocks

    keyword = " ".join(context.args).strip() if context.args else ""
    msg = await update.message.reply_text("⏳ 테마 검색 중...")

    try:
        themes = search_themes(keyword=keyword, top_n=15) if hasattr(search_themes, '__code__') else search_themes(keyword=keyword)
        if not themes:
            await msg.edit_text("📭 테마 검색 결과 없음")
            return

        lines = [f"📂 <b>테마 검색 결과</b> ({len(themes)}건)\n"]
        for t in themes[:10]:
            lines.append(
                f"• <b>{t['name']}</b> ({t['code']})\n"
                f"  종목수: {t['stock_count']} | 등락률: {t['change_pct']:+.1f}% | 수익률: {t['profit_rate']:+.1f}%\n"
                f"  대표종목: {t['main_stock']} | 상승/하락: {t['rising_count']}/{t['falling_count']}"
            )
        lines.append("\n상세 보기: /테마종목 [테마코드]")
        await msg.edit_text("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 테마 검색 오류: {e}")


async def theme_stocks_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/테마종목 [코드] — 테마 구성 종목 + catch-up 분석"""
    from stock.theme_mapper import find_catch_up_stocks

    if not context.args:
        await update.message.reply_text("테마 코드를 입력해주세요.\n예: /테마종목 100")
        return

    code = context.args[0].strip()
    msg = await update.message.reply_text(f"⏳ 테마 [{code}] 분석 중...")

    try:
        result = find_catch_up_stocks(code)
        leader = result.get("leader")
        catch_up = result.get("catch_up", [])

        lines = [f"📊 <b>테마 [{code}] 분석</b>\n"]
        if leader:
            lines.append(
                f"👑 <b>선두주</b>: {leader['name']}({leader['code']})\n"
                f"   기간수익률: {leader['period_return']:+.1f}% | 현재가: {leader['price']:,}원\n"
            )

        if catch_up:
            lines.append(f"\n🎯 <b>2차 수혜주 (catch-up 후보)</b> ({len(catch_up)}건)")
            for s in catch_up[:5]:
                lines.append(
                    f"  • {s['name']}({s['code']}) | 수익률: {s['period_return']:+.1f}% (gap {s['catch_up_gap']:.1f}%p)\n"
                    f"    현재가: {s['price']:,}원 | 당일: {s['change_pct']:+.1f}%"
                )
        else:
            lines.append("\n📭 2차 수혜주 후보 없음")

        await msg.edit_text("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 테마 분석 오류: {e}")


async def etf_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/etf — ETF NAV 차익 스캔"""
    from stock.etf_nav import get_etf_report
    msg = await update.message.reply_text("⏳ ETF NAV 차익 스캔 중...")
    try:
        text = get_etf_report(top_n=10)
        if len(text) <= 4096:
            await msg.edit_text(text, parse_mode="HTML")
        else:
            await msg.edit_text(text[:4096], parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ ETF 스캔 오류: {e}")


async def fear_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/공포지수 [종목코드] — 공매도 공포 지수 분석"""
    from stock.short_squeeze import analyze_fear_index
    if not context.args:
        await update.message.reply_text("종목코드를 입력해주세요.\n예: /공포지수 005930")
        return

    code = context.args[0].strip()
    msg = await update.message.reply_text(f"⏳ {code} 공포 지수 분석 중...")
    try:
        result = analyze_fear_index(code)
        text = (
            f"📊 <b>{code} 공포 지수</b>: {result['fear_index']}/100\n"
            f"공매도 추이: {result['shorts_trend']} | 주가 추이: {result['price_trend']}\n"
            f"최근 공매도: {result['recent_shorts_avg']:,}주 | 이전: {result['prev_shorts_avg']:,}주\n"
            f"신호: {result['signal']}"
        )
        await msg.edit_text(text, parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 분석 오류: {e}")


async def squeeze_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/스퀴즈 — 쇼트 스퀴즈 후보 종목"""
    from stock.short_squeeze import get_short_squeeze_candidates
    msg = await update.message.reply_text("⏳ 쇼트 스퀴즈 후보 스캔 중...")
    try:
        candidates = get_short_squeeze_candidates(top_n=10)
        if not candidates:
            await msg.edit_text("📭 쇼트 스퀴즈 후보 없음")
            return

        lines = [f"🎯 <b>쇼트 스퀴즈 후보</b> ({len(candidates)}건)\n"]
        for c in candidates:
            lines.append(
                f"• <b>{c['name']}</b>({c['code']}) | 공포지수: {c['fear_index']}\n"
                f"  대차잔고: {c['balance_qty']:,}주 | 공매도추이: {c['shorts_trend']} | 주가: {c['price_trend']}"
            )
        await msg.edit_text("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 스캔 오류: {e}")


# ─────────────────────────────────────────
# 일반 메시지 핸들러
# ─────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    일반 텍스트 메시지 → 전부 종목 분석으로 처리.
    "삼성전자 분석해줘" → "삼성전자" 추출 후 분석
    """
    text = update.message.text.strip()
    user_name = update.effective_user.first_name
    print(f"📩 '{user_name}'님: {text}")

    # "분석해줘", "봐줘" 등 불필요한 말 제거 → 순수 종목명/코드만 추출
    query = re.sub(r"(분석|봐줘|해줘|어때|알려줘|매수|매도)", "", text).strip()
    if not query:
        query = text

    await _run_analysis(update, query)


# ─────────────────────────────────────────
# 봇 실행 함수
# ─────────────────────────────────────────

def run_bot():
    """
    텔레그램 봇을 시작하는 함수예요.
    main.py에서 이 함수를 호출해서 봇을 켭니다.
    """
    print("🤖 소리(SORI) 봇을 시작합니다...")

    try:
        # Python 3.10+ 에서 이벤트 루프를 명시적으로 만들어줘야 해요
        asyncio.set_event_loop(asyncio.new_event_loop())

        # 봇 애플리케이션 만들기
        app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

        # 명령어 핸들러 등록
        app.add_handler(CommandHandler("help", help_command))
        app.add_handler(CommandHandler("start", start_command))
        app.add_handler(CommandHandler("ping", ping_command))
        app.add_handler(CommandHandler("analyze", analyze_command))
        app.add_handler(CommandHandler("report", report_command))
        app.add_handler(CommandHandler("token", token_command))
        app.add_handler(CommandHandler("condition", condition_command))
        app.add_handler(CommandHandler("account", account_command))
        app.add_handler(CommandHandler("surge", surge_command))
        app.add_handler(CommandHandler("theme", theme_command))
        app.add_handler(CommandHandler("themestock", theme_stocks_command))
        app.add_handler(CommandHandler("etf", etf_command))
        app.add_handler(CommandHandler("fear", fear_command))
        app.add_handler(CommandHandler("squeeze", squeeze_command))

        # 일반 텍스트 메시지 핸들러 등록
        # filters.TEXT & ~filters.COMMAND = 명령어가 아닌 텍스트만 처리
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

        # 자동 스케줄 등록 (아침 브리핑, DART 2분마다, 장 마감)
        from news.scheduler import setup_jobs
        setup_jobs(app)

        print("✅ 봇 준비 완료! 텔레그램에서 메시지를 보내보세요.")
        print("⏹️  종료하려면 Ctrl+C를 누르세요.")

        # 슬래시 메뉴 (/ 버튼)에 명령어 목록 등록
        from telegram import BotCommand
        async def _setup_commands():
            await app.bot.set_my_commands([
                BotCommand("help", "전체 명령어 안내"),
                BotCommand("start", "인사 메시지"),
                BotCommand("ping", "봇 상태 확인"),
                BotCommand("analyze", "종목 상세 분석"),
                BotCommand("report", "백테스트 성적표"),
                BotCommand("token", "AI 토큰 사용량"),
                BotCommand("condition", "HTS 조건식 목록"),
                BotCommand("account", "계좌 요약 (안정화 중)"),
                BotCommand("surge", "거래량 급증 종목"),
                BotCommand("theme", "테마 검색"),
                BotCommand("themestock", "테마 catch-up 분석"),
                BotCommand("etf", "ETF NAV 스캔"),
                BotCommand("fear", "공매도 공포 지수"),
                BotCommand("squeeze", "쇼트 스퀴즈 후보"),
            ])
        asyncio.get_event_loop().run_until_complete(_setup_commands())

        # 봇 실행 (메시지가 올 때마다 자동으로 핸들러 호출)
        # poll_interval=1.0 → 1초마다 새 메시지 확인
        app.run_polling(poll_interval=1.0)

    except Exception as e:
        print(f"❌ 봇 실행 중 오류 발생: {e}")
        raise
