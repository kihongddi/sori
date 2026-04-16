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


# ─────────────────────────────────────────
# 명령어 핸들러 (슬래시로 시작하는 것들)
# ─────────────────────────────────────────

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /start 명령어를 받으면 실행돼요.
    봇을 처음 시작했을 때 인사 메시지를 보냅니다.
    """
    await update.message.reply_text(
        "안녕하세요! 저는 소리(SORI)예요 🎵\n"
        "종목명이나 코드를 보내면 매수/매도/관망을 분석해드려요!\n\n"
        "사용 가능한 명령어:\n"
        "/analyze [종목명or코드] - 종목 분석\n"
        "/ping - 봇 상태 확인\n\n"
        "예시: 삼성전자 / 005930 / 삼성전자 분석해줘"
    )


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /ping 명령어를 받으면 실행돼요.
    봇이 정상 작동 중인지 확인할 때 씁니다.
    """
    await update.message.reply_text("🟢 소리가 잘 듣고 있어요! 정상 작동 중입니다.")


async def analyze_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /analyze [종목명or코드] 또는 그냥 종목명/코드 입력 시 실행.
    예: /analyze 삼성전자  /  005930  /  삼성전자
    """
    # /분석 뒤 인자 or 메시지 전체
    if context.args:
        query = " ".join(context.args).strip()
    else:
        query = update.message.text.strip()

    if not query:
        await update.message.reply_text("종목명 또는 종목코드를 입력해주세요.\n예: 삼성전자 / 005930")
        return

    # 분석 시작 알림
    msg = await update.message.reply_text(f"⏳ <b>{query}</b> 분석 중...", parse_mode="HTML")

    try:
        from stock.analyzer import analyze_stock
        from news.news_db import search_news

        # RAG: 관련 뉴스 검색
        news_snippets = search_news(query, limit=5)

        # 종목 분석 실행
        result = await analyze_stock(query, news_snippets)

        await msg.edit_text(result, parse_mode="HTML")

    except Exception as e:
        await msg.edit_text(f"❌ 분석 중 오류 발생: {e}")


# ─────────────────────────────────────────
# 일반 메시지 핸들러
# ─────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    일반 텍스트 메시지 처리.
    - 6자리 숫자 → 종목코드로 바로 분석
    - "삼성전자", "삼성전자 분석", "005930 분석해줘" → 종목 분석
    - 그 외 → 안내 메시지
    """
    text = update.message.text.strip()
    user_name = update.effective_user.first_name
    print(f"📩 '{user_name}'님: {text}")

    # 종목코드(6자리) 또는 "분석" 키워드 포함 시 분석 실행
    is_stock_code = bool(_STOCK_CODE_RE.match(text))
    has_analyze_keyword = any(kw in text for kw in ["분석", "봐줘", "어때", "매수", "매도"])

    if is_stock_code or has_analyze_keyword:
        # "삼성전자 분석해줘" → "삼성전자" 추출
        query = re.sub(r"(분석|봐줘|해줘|어때|매수|매도|알려줘)", "", text).strip()
        if not query:
            query = text

        context.args = None
        update.message.text = query
        await analyze_command(update, context)
    else:
        await update.message.reply_text(
            "종목명이나 종목코드를 보내주세요!\n"
            "예시:\n"
            "• <code>005930</code>\n"
            "• <code>삼성전자</code>\n"
            "• <code>삼성전자 분석해줘</code>",
            parse_mode="HTML"
        )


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
        app.add_handler(CommandHandler("start", start_command))
        app.add_handler(CommandHandler("ping", ping_command))
        app.add_handler(CommandHandler("analyze", analyze_command))

        # 일반 텍스트 메시지 핸들러 등록
        # filters.TEXT & ~filters.COMMAND = 명령어가 아닌 텍스트만 처리
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

        # 자동 스케줄 등록 (아침 브리핑, DART 2분마다, 장 마감)
        from news.scheduler import setup_jobs
        setup_jobs(app)

        print("✅ 봇 준비 완료! 텔레그램에서 메시지를 보내보세요.")
        print("⏹️  종료하려면 Ctrl+C를 누르세요.")

        # 봇 실행 (메시지가 올 때마다 자동으로 핸들러 호출)
        # poll_interval=1.0 → 1초마다 새 메시지 확인
        app.run_polling(poll_interval=1.0)

    except Exception as e:
        print(f"❌ 봇 실행 중 오류 발생: {e}")
        raise
