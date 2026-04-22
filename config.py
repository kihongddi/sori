# config.py
# .env 파일에서 설정값을 불러오는 파일
# 봇 토큰, 채팅 ID 같은 중요한 값들을 여기서 관리해요

import os
import sys
from dotenv import load_dotenv

# .env 파일을 읽어서 환경변수로 등록
load_dotenv()

# 텔레그램 봇 토큰 (BotFather에서 받은 것)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# Railway / 로컬 환경별 봇 토큰 (없으면 기존 토큰 fallback)
TELEGRAM_NEWS_BOT_TOKEN = os.getenv("TELEGRAM_NEWS_BOT_TOKEN") or TELEGRAM_BOT_TOKEN
TELEGRAM_ALERT_BOT_TOKEN = os.getenv("TELEGRAM_ALERT_BOT_TOKEN") or TELEGRAM_BOT_TOKEN

# Railway 환경 감지
IS_RAILWAY = bool(os.getenv("RAILWAY_ENVIRONMENT"))

# 봇 역할 (full: 전체 | news: 뉴스/브리핑/추천 | alert: 실시간 알림만)
BOT_ROLE = os.getenv("BOT_ROLE", "full")

# 내 텔레그램 채팅 ID (메시지를 받을 곳)
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# DART 공시 API 키 (opendart.fss.or.kr에서 발급)
DART_API_KEY = os.getenv("DART_API_KEY")

# Telethon API 키 (my.telegram.org에서 발급)
TELEGRAM_API_ID = int(os.getenv("TELEGRAM_API_ID", "0"))
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH")

# Gemini API 키 (aistudio.google.com에서 발급)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Groq API 키 (console.groq.com에서 발급) — fallback 전용
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

# Kimi (Moonshot) API 키 — primary AI
KIMI_API_KEY = os.getenv("KIMI_API_KEY")

# DeepSeek API 키 (platform.deepseek.com에서 발급)
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

# Anthropic (Claude) API 키 (console.anthropic.com에서 발급)
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

# OpenRouter API 키 (openrouter.ai) — Kimi/Groq/Claude 통합
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

# Telethon StringSession 문자열 (generate_session.py로 생성, 서버 배포용)
TELEGRAM_SESSION_STRING = os.getenv("TELEGRAM_SESSION_STRING", "")

# 키움증권 REST API (openapi.kiwoom.com에서 발급)
KIWOOM_APP_KEY = os.getenv("KIWOOM_APP_KEY")
KIWOOM_SECRET_KEY = os.getenv("KIWOOM_SECRET_KEY")

# PostgreSQL (Railway 제공, 없으면 SQLite fallback)
DATABASE_URL = os.getenv("DATABASE_URL")


def _safe_print(text: str):
    """cp949 콘솔에서도 이모지 출력 시 예외를 방지."""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe)


# 설정값이 제대로 들어왔는지 확인하는 함수
def check_config():
    """
    .env 파일에 값이 제대로 입력됐는지 확인해요.
    프로그램 시작할 때 한 번 호출하면 됩니다.
    """
    if IS_RAILWAY:
        # Railway: TELEGRAM_NEWS_BOT_TOKEN 필수
        if not TELEGRAM_NEWS_BOT_TOKEN:
            raise ValueError("❌ Railway 환경에서 TELEGRAM_NEWS_BOT_TOKEN이 설정되지 않았습니다!")
    else:
        # 로컬: TELEGRAM_BOT_TOKEN 필수
        if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "여기에_봇_토큰_입력":
            raise ValueError("❌ .env 파일에 TELEGRAM_BOT_TOKEN을 입력해주세요!")

    if not TELEGRAM_CHAT_ID or TELEGRAM_CHAT_ID == "여기에_채팅ID_입력":
        raise ValueError("❌ .env 파일에 TELEGRAM_CHAT_ID를 입력해주세요!")

    _safe_print("✅ 설정값 확인 완료!")
