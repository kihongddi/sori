# channel_reader.py
# 텔레그램 속보 채널을 실시간으로 읽는 파일
#
# 동작 방식:
#   - 채널 메시지 100% 신뢰, 필터링 없이 전부 즉시 전달
#   - AI가 원문 + 한 줄 요약 + 관련 종목 태그 추가

import asyncio
import json
import logging
import os
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from config import TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION_STRING
from telegram_bot.sender import send_message_async, send_photo_async, close_session
from news.summarizer import summarize_catchup

logger = logging.getLogger("sori.channel_reader")

_LAST_SEEN_FILE = os.path.join(os.path.dirname(__file__), "..", "last_seen.json")
_MAX_CATCHUP_HOURS = 12  # 최대 12시간치만 수집


def _load_last_seen() -> float:
    try:
        if os.path.exists(_LAST_SEEN_FILE):
            with open(_LAST_SEEN_FILE) as f:
                return json.load(f).get("timestamp", 0)
    except Exception:
        pass
    return 0


def _save_last_seen():
    try:
        with open(_LAST_SEEN_FILE, "w") as f:
            json.dump({"timestamp": datetime.now(tz=timezone.utc).timestamp()}, f)
    except Exception:
        pass


async def _fetch_missed(entities: list, since_ts: float) -> list[str]:
    """마지막 접속 이후 놓친 채널 메시지 수집"""
    if since_ts == 0:
        return []

    since_dt = datetime.fromtimestamp(since_ts, tz=timezone.utc)
    cutoff_dt = datetime.now(tz=timezone.utc) - timedelta(hours=_MAX_CATCHUP_HOURS)
    since_dt = max(since_dt, cutoff_dt)

    # 5분 이내 재시작은 스킵
    gap_minutes = (datetime.now(tz=timezone.utc) - since_dt).total_seconds() / 60
    if gap_minutes < 5:
        return []

    missed = []
    for entity in entities:
        try:
            msgs = await _client.get_messages(entity, limit=100)
            for msg in reversed(msgs):  # 오래된 것부터
                if msg.text and msg.date > since_dt:
                    missed.append(msg.text)
        except Exception as e:
            logger.warning("catch-up 수집 실패 (%s): %s", entity, e)
    return missed

WATCH_CHANNELS = [
    "@FastStockNews",       # 🔴 최우선 — 국내 주식 속보
    "@moneythemestock",     # 테마주 속보
    "@FastStockNewsUSA",    # 미국 주식 속보
    "@bornlupin",           # 속보
    "@insidertracking",     # 내부자 거래 추적
]

CHANNEL_TOPIC = {
    "faststocknews":    "국내 속보",
    "moneythemestock":  "테마주",
    "faststocknewsusa": "미국 속보",
    "bornlupin":        "속보",
    "insidertracking":  "프리마켓 뉴스",
}

_client = None


async def start_channel_reader():
    global _client

    print("📡 텔레그램 채널 리더 시작 중...")

    # StringSession: 환경변수에 저장된 세션 문자열 사용 (서버 배포용)
    # 로컬 파일 방식(sori_session.session)은 서버 재시작 시 유실됨
    if TELEGRAM_SESSION_STRING:
        session = StringSession(TELEGRAM_SESSION_STRING)
    else:
        # 개발 환경 폴백: 로컬 파일 세션
        session = "sori_session"

    _client = TelegramClient(session, TELEGRAM_API_ID, TELEGRAM_API_HASH)
    await _client.start()

    # 채널 엔티티 미리 확인 (이걸 해야 이벤트 필터가 제대로 작동)
    entities = []
    for ch in WATCH_CHANNELS:
        try:
            entity = await _client.get_entity(ch)
            entities.append(entity)
            print(f"   ✅ {ch}")
        except Exception as e:
            logger.error("채널 엔티티 로드 실패 (%s): %s", ch, e)

    # 엔티티 ID → topic 매핑 캐시 (메시지마다 get_chat() 호출 방지)
    id_to_topic: dict[int, str] = {}
    for entity in entities:
        raw_id = entity.id
        username = (getattr(entity, "username", None) or "").lower()
        topic = CHANNEL_TOPIC.get(username, getattr(entity, "title", "속보"))
        for eid in (raw_id, -1000000000000 - raw_id, int(f"-100{raw_id}")):
            id_to_topic[eid] = topic

    print(f"   감시 채널 {len(entities)}개 등록 완료")

    @_client.on(events.NewMessage)
    async def on_new_message(event):
        try:
            sender_id = event.chat_id
            topic = id_to_topic.get(sender_id)
            if topic:
                await _handle_channel_message(event, topic)
        except Exception as e:
            logger.error("이벤트 처리 오류: %s", e)

    # 마지막 접속 시간 로드
    last_seen = _load_last_seen()

    print("✅ 채널 리더 연결 완료!")

    # 오프라인 동안 놓친 메시지 catch-up (실패해도 채널 리더는 계속 실행)
    try:
        missed = await _fetch_missed(entities, last_seen)
        if missed:
            print(f"📬 놓친 메시지 {len(missed)}건 — AI 요약 중...")
            summary = summarize_catchup(missed)
            if summary:
                gap_min = int((datetime.now(tz=timezone.utc).timestamp() - last_seen) / 60)
                gap_str = f"{gap_min // 60}시간 {gap_min % 60}분" if gap_min >= 60 else f"{gap_min}분"
                await send_message_async(
                    f"📬 <b>[{gap_str} 동안 놓친 속보 요약]</b>\n\n{summary}"
                )
    except Exception as e:
        logger.warning("catch-up 실패 (채널 리더는 계속 실행): %s", e)
    finally:
        # catch-up 완료(또는 실패) 후 저장 — 크래시 시 메시지 소실 방지
        _save_last_seen()

    await _client.run_until_disconnected()

    # 정상 종료 시에도 저장 — 다음 재연결 시 정확한 시점부터 catch-up
    _save_last_seen()


async def _handle_channel_message(event, topic: str):
    try:
        msg = event.message
        message_text = msg.text or ""
        has_photo = msg.photo is not None
        header = f"⚡️ <b>[{topic}]</b>"

        if has_photo:
            print(f"📸 [{topic}] 사진 메시지")
            photo_bytes = await _client.download_media(msg, bytes)
            caption = f"{header}\n\n{message_text}" if message_text else header
            await send_photo_async(photo_bytes, caption)
        elif message_text:
            print(f"📩 [{topic}] {message_text[:80]}...")
            await send_message_async(f"{header}\n\n{message_text}")
        else:
            print(f"⚠️ [{topic}] 텍스트/사진 없는 메시지 (동영상 등) — 무시")

    except Exception as e:
        logger.error("채널 메시지 처리 오류: %s", e, exc_info=True)


def run_channel_reader():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(start_channel_reader())
    except KeyboardInterrupt:
        pass
    finally:
        # aiohttp 세션 정상 종료 (루프 닫기 전에 실행해야 함)
        loop.run_until_complete(close_session())
        loop.close()
