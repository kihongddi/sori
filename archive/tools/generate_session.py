# generate_session.py
# Telethon StringSession 생성 스크립트 — 최초 1회만 실행
#
# 실행: py generate_session.py
# 출력된 세션 문자열을 Railway 환경변수 TELEGRAM_SESSION_STRING에 입력

import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession
import os
from dotenv import load_dotenv

load_dotenv()

api_id = int(os.getenv("TELEGRAM_API_ID", "0"))
api_hash = os.getenv("TELEGRAM_API_HASH", "")

if not api_id or not api_hash:
    print("❌ .env 파일에 TELEGRAM_API_ID와 TELEGRAM_API_HASH를 입력해주세요.")
    exit(1)

print("📱 텔레그램 로그인이 필요합니다.")
print("   전화번호 입력 후 인증코드를 받으세요.\n")


async def generate():
    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_string = client.session.save()

    print("\n" + "=" * 60)
    print("✅ 세션 생성 완료!")
    print("아래 문자열을 Railway 환경변수 TELEGRAM_SESSION_STRING에 입력하세요:")
    print("=" * 60)
    print(session_string)
    print("=" * 60)


asyncio.run(generate())
