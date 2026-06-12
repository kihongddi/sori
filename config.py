# config.py
# .env 파일에서 설정값을 불러오는 파일
# 봇 토큰, 채팅 ID 같은 중요한 값들을 여기서 관리해요

import io
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# .env — UTF-8 꼬임(BOM/복붙/CP949)에도 import 단계에서 죽지 않게 (python-dotenv + 보조 디코딩)
_env_path = Path(__file__).resolve().parent / ".env"
if _env_path.is_file():
    try:
        load_dotenv(_env_path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        _raw = _env_path.read_bytes()
        _text = None
        for _enc in ("cp949", "utf-16", "utf-16-le", "utf-16-be", "latin-1"):
            try:
                _text = _raw.decode(_enc)
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        if _text is None:
            _text = _raw.decode("utf-8", errors="replace")
        load_dotenv(stream=io.StringIO(_text))
else:
    load_dotenv()

# 텔레그램 봇 토큰 (BotFather에서 받은 것)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# 내 텔레그램 채팅 ID (메시지를 받을 곳)
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# DART 공시 API 키 (opendart.fss.or.kr에서 발급)
DART_API_KEY = os.getenv("DART_API_KEY")

# Telethon API 키 (my.telegram.org에서 발급)
TELEGRAM_API_ID = int(os.getenv("TELEGRAM_API_ID", "0"))
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH")

# OpenRouter API 키 (openrouter.ai)
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

# Groq API 키 (console.groq.com에서 발급) — fallback 전용
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

# Telethon StringSession 문자열 (generate_session.py로 생성, 로컬 영구 세션용)
TELEGRAM_SESSION_STRING = os.getenv("TELEGRAM_SESSION_STRING", "")

# 키움증권 REST API (openapi.kiwoom.com에서 발급)
KIWOOM_APP_KEY = os.getenv("KIWOOM_APP_KEY")
KIWOOM_SECRET_KEY = os.getenv("KIWOOM_SECRET_KEY")

# 토스증권 Open API (토스증권 WTS > Open API에서 발급)
# 실제 키는 절대 코드에 쓰지 않고 .env 에만 둔다.
TOSS_CLIENT_ID = os.getenv("TOSS_CLIENT_ID")
TOSS_CLIENT_SECRET = os.getenv("TOSS_CLIENT_SECRET")
TOSS_ACCOUNT_SEQ = os.getenv("TOSS_ACCOUNT_SEQ", "")
TOSS_API_BASE_URL = os.getenv("TOSS_API_BASE_URL", "https://openapi.tossinvest.com")
SORI_BROKER = os.getenv("SORI_BROKER", "toss").strip().lower()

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
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "여기에_봇_토큰_입력":
        raise ValueError("❌ TELEGRAM_BOT_TOKEN을 입력해주세요!")

    if not TELEGRAM_CHAT_ID or TELEGRAM_CHAT_ID == "여기에_채팅ID_입력":
        raise ValueError("❌ TELEGRAM_CHAT_ID를 입력해주세요!")

    _safe_print("✅ 설정값 확인 완료!")
