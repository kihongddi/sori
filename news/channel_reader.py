# channel_reader.py
# 텔레그램 속보 채널 실시간 감시 + catch-up(컴퓨터 꺼진 동안 쌓인 메시지 복구)
#
# 동작 방식:
#   1. 시작 시: last_seen.json 기준으로 쌓인 메시지 일괄 수집 (catch-up)
#   2. catch-up 완료 후: 실시간 이벤트 리스너로 신규 메시지 감시
#   3. 모든 메시지 → news_db에 저장 (오후 3시 추천에 활용)
#   4. 07:00~24:00: 속보 즉시 전달
#   5. 00:00~07:00: 버퍼에 저장 → 07:00 아침 요약에 포함

import asyncio
import logging
import threading
import json
from datetime import datetime, timezone
from pathlib import Path
from telethon import TelegramClient, events
from telethon.sessions import StringSession
import pytz
from config import TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION_STRING
from telegram_bot.sender import send_message_async, send_photo_async, close_session

logger = logging.getLogger("sori.channel_reader")

_KST = pytz.timezone("Asia/Seoul")

# 새벽 버퍼 (00:00~07:00 KST 동안 쌓인 메시지)
_overnight_buffer: list[dict] = []
_overnight_lock = threading.Lock()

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

_LAST_SEEN_PATH = Path(__file__).parent.parent / "data" / "last_seen.json"


def _load_last_seen() -> datetime | None:
    """마지막으로 읽은 메시지 시각 로드."""
    try:
        if _LAST_SEEN_PATH.exists():
            data = json.loads(_LAST_SEEN_PATH.read_text())
            ts = data.get("timestamp")
            if ts:
                return datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
    except Exception:
        pass
    return None


def _save_last_seen(dt: datetime):
    """마지막으로 읽은 메시지 시각 저장."""
    try:
        _LAST_SEEN_PATH.parent.mkdir(exist_ok=True)
        _LAST_SEEN_PATH.write_text(json.dumps({"timestamp": dt.isoformat()}))
    except Exception as e:
        logger.warning("last_seen 저장 실패: %s", e)


def _is_quiet_hours() -> bool:
    """KST 00:00~07:00 사이면 True"""
    return 0 <= datetime.now(tz=_KST).hour < 7


def flush_overnight_buffer() -> list[dict]:
    """새벽 버퍼 반환 후 초기화 — scheduler에서 07:00에 호출"""
    with _overnight_lock:
        items = list(_overnight_buffer)
        _overnight_buffer.clear()
    return items


def _save_to_news_db(text: str, topic: str):
    """메시지를 news_db에 저장 — 오후 3시 추천 분석에 활용."""
    if not text or len(text.strip()) < 5:
        return
    try:
        from news.news_db import save_news
        import re
        # 종목코드 패턴 추출 (6자리 숫자)
        codes = re.findall(r'\b\d{6}\b', text)
        # 한국어 2글자 이상 단어 추출 (키워드 후보)
        keywords = re.findall(r'[가-힣]{2,}', text)[:10]
        if codes:
            keywords = codes + keywords
        save_news(
            title=text[:200],
            body=text,
            source=f"텔레그램:{topic}",
            url=f"tg:{topic}:{hash(text)}",
            keywords=keywords,
        )
    except Exception as e:
        logger.debug("news_db 저장 실패: %s", e)


async def start_channel_reader():
    global _client

    print("📡 텔레그램 채널 리더 시작 중...")

    session = StringSession(TELEGRAM_SESSION_STRING) if TELEGRAM_SESSION_STRING else "sori_session"
    _client = TelegramClient(session, TELEGRAM_API_ID, TELEGRAM_API_HASH)
    await _client.start()

    # 채널 엔티티 확인 (이걸 해야 이벤트 필터가 제대로 작동)
    entities = []
    for ch in WATCH_CHANNELS:
        try:
            entity = await _client.get_entity(ch)
            entities.append(entity)
            print(f"   ✅ {ch}")
        except Exception as e:
            logger.error("채널 엔티티 로드 실패 (%s): %s", ch, e)

    # 엔티티 ID → topic 매핑 (메시지마다 get_chat() 호출 방지)
    id_to_topic: dict[int, str] = {}
    for entity in entities:
        raw_id = entity.id
        username = (getattr(entity, "username", None) or "").lower()
        topic = CHANNEL_TOPIC.get(username, getattr(entity, "title", "속보"))
        for eid in (raw_id, -1000000000000 - raw_id, int(f"-100{raw_id}")):
            id_to_topic[eid] = topic

    print(f"   감시 채널 {len(entities)}개 등록 완료")

    # ── catch-up: 꺼진 동안 쌓인 메시지 복구 ──────────
    last_seen = _load_last_seen()
    if last_seen:
        print(f"🔄 catch-up 시작 (기준: {last_seen.strftime('%Y-%m-%d %H:%M KST')})")
        total_catchup = 0
        for entity in entities:
            topic = id_to_topic.get(entity.id, "속보")
            try:
                # offset_date=last_seen → 그 시점 이후 메시지만 가져옴
                # reverse=True → 오래된 것부터 순서대로 (시간순 보장)
                # limit=2000 → 500개 한계 해소 (하루 분량 충분)
                async for msg in _client.iter_messages(
                    entity,
                    offset_date=last_seen,
                    reverse=True,
                    limit=2000,
                ):
                    text = msg.text or ""
                    if text:
                        _save_to_news_db(text, topic)
                        total_catchup += 1
            except Exception as e:
                logger.warning("catch-up 실패 (%s): %s", topic, e)
        print(f"   catch-up 완료: {total_catchup}건 복구 → news_db 저장")
    else:
        print("   (최초 실행 — catch-up 건너뜀)")

    _save_last_seen(datetime.now(timezone.utc))
    print("✅ 채널 리더 연결 완료!")

    @_client.on(events.NewMessage)
    async def on_new_message(event):
        try:
            topic = id_to_topic.get(event.chat_id)
            if topic:
                await _handle_channel_message(event, topic)
        except Exception as e:
            logger.error("이벤트 처리 오류: %s", e)

    await _client.run_until_disconnected()


async def _handle_channel_message(event, topic: str):
    try:
        msg = event.message
        message_text = msg.text or ""
        has_photo = msg.photo is not None

        # 새벽(00:00~07:00): 버퍼에 저장, 07:00 요약으로 전달
        if _is_quiet_hours():
            if message_text or has_photo:
                with _overnight_lock:
                    _overnight_buffer.append({"topic": topic, "text": message_text})
                print(f"🌙 [{topic}] 새벽 버퍼 저장 ({len(_overnight_buffer)}건)")
            return

        # 모든 메시지 → news_db 저장 (시간대 무관)
        if message_text:
            _save_to_news_db(message_text, topic)
            _save_last_seen(datetime.now(timezone.utc))

        # 주간(07:00~24:00): 즉시 전달
        header = f"⚡️ <b>[{topic}]</b>"
        if has_photo:
            print(f"📸 [{topic}] 사진 메시지")
            photo_bytes = await _client.download_media(msg, bytes)
            caption = f"{header}\n\n{message_text}" if message_text else header
            await send_photo_async(photo_bytes, caption)
        elif message_text:
            print(f"📩 [{topic}] {message_text[:80]}...")
            await send_message_async(f"{header}\n\n{message_text}")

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
        loop.run_until_complete(close_session())
        loop.close()
