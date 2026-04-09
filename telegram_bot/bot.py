# bot.py
# 나 → 로봇 방향으로 메시지를 받아서 처리하는 파일
# 내가 텔레그램에서 메시지를 보내면 봇이 읽고 응답해요
#
# 나중에 H파트(종목 상세 분석 대화형)에서 이 파일을 확장할 거예요
# 예: "삼성전자 분석해줘" → A~G 종합 분석 답변

import asyncio
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes
from config import TELEGRAM_BOT_TOKEN
from telegram_bot.sender import send_message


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
        "주식 정보를 실시간으로 알려드릴게요!\n\n"
        "사용 가능한 명령어:\n"
        "/start - 봇 시작\n"
        "/ping - 봇이 살아있는지 확인"
    )


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /ping 명령어를 받으면 실행돼요.
    봇이 정상 작동 중인지 확인할 때 씁니다.
    """
    await update.message.reply_text("🟢 소리가 잘 듣고 있어요! 정상 작동 중입니다.")


# ─────────────────────────────────────────
# 일반 메시지 핸들러
# ─────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    명령어(/로 시작)가 아닌 일반 텍스트 메시지를 받으면 실행돼요.
    나중에 H파트(대화형 분석)에서 이 부분을 확장할 거예요.

    지금은 간단한 테스트 응답만 합니다:
    - "테스트" → "소리가 잘 듣고 있어요! 🎵"
    - 그 외 → 에코(그대로 따라함)
    """
    # 내가 보낸 메시지 텍스트 가져오기
    received_text = update.message.text

    # 누가 보냈는지 터미널에 출력 (확인용)
    user_name = update.effective_user.first_name
    print(f"📩 '{user_name}'님이 보낸 메시지: {received_text}")

    # ── 응답 로직 ──────────────────────────
    # "테스트" 라고 보내면 정해진 응답
    if "테스트" in received_text:
        await update.message.reply_text("소리가 잘 듣고 있어요! 🎵")

    # TODO: 나중에 여기에 H파트 로직 추가 예정
    # 예: "삼성전자 분석해줘" → analyze_stock("삼성전자") 호출
    else:
        # 그 외 메시지는 일단 따라함 (나중에 제거 예정)
        await update.message.reply_text(f"받았어요: {received_text}")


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

        # 명령어 핸들러 등록 (/start, /ping)
        app.add_handler(CommandHandler("start", start_command))
        app.add_handler(CommandHandler("ping", ping_command))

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
