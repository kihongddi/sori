"""SORI 외부 서비스 연결 설정."""

import os
from pathlib import Path

from dotenv import load_dotenv

_ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(_ENV_PATH, encoding="utf-8-sig")


def _env(name: str, default: str = "") -> str:
    """환경값 앞뒤의 실수로 들어간 공백을 제거해 읽는다."""
    return os.getenv(name, default).strip()

# 텔레그램 봇 토큰 (BotFather에서 받은 것)
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")

# 내 텔레그램 채팅 ID (메시지를 받을 곳)
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID")

# OpenRouter API 키 (openrouter.ai)
OPENROUTER_API_KEY = _env("OPENROUTER_API_KEY")

# Groq API 키 (console.groq.com에서 발급) — fallback 전용
GROQ_API_KEY = _env("GROQ_API_KEY")

# 키움증권 REST API (openapi.kiwoom.com에서 발급)
KIWOOM_APP_KEY = _env("KIWOOM_APP_KEY")
KIWOOM_SECRET_KEY = _env("KIWOOM_SECRET_KEY")

# KRX 무료 OPEN API (전체 상장 명단·과거 일봉)
KRX_API_KEY = _env("KRX_API_KEY")

# 토스증권 Open API (토스증권 WTS > Open API에서 발급)
# 실제 키는 절대 코드에 쓰지 않고 .env 에만 둔다.
TOSS_CLIENT_ID = _env("TOSS_CLIENT_ID")
TOSS_CLIENT_SECRET = _env("TOSS_CLIENT_SECRET")
TOSS_ACCOUNT_SEQ = _env("TOSS_ACCOUNT_SEQ")
TOSS_API_BASE_URL = _env("TOSS_API_BASE_URL", "https://openapi.tossinvest.com")
SORI_BROKER = _env("SORI_BROKER", "toss").lower()


def check_config():
    """프로그램 시작에 꼭 필요한 연결 설정만 확인한다."""
    required = {
        "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN,
        "TELEGRAM_CHAT_ID": TELEGRAM_CHAT_ID,
    }
    missing = [name for name, value in required.items() if not value or value.startswith("여기에_")]
    if missing:
        raise ValueError(f"❌ 필수 설정 누락: {', '.join(missing)}")

    if SORI_BROKER not in {"toss", "kiwoom"}:
        raise ValueError("❌ SORI_BROKER는 toss 또는 kiwoom만 사용할 수 있습니다.")
