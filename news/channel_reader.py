# channel_reader.py
# 텔레그램 속보 채널 ��시 → news_db 저장 전용
#
# 동작 방식:
#   1. 시작 시: last_seen.json 기준으로 쌓인 메시지 일괄 수집 (catch-up)
#   2. catch-up 완료 후: 실시간 이벤트 리스너로 신규 메시지 감시
#   3. 모든 메시지 → news_db에 저장 (스케줄 잡에서 활용)
#
# ※ 유저에게 직접 전송하지 않음 — 스케줄러(07:00/14:00/15:00)에서 분석 후 전달

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from config import TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION_STRING

logger = logging.getLogger("sori.channel_reader")

WATCH_CHANNELS = [
    "@FastStockNews",       # 🔴 최우선 — 국내 주식 속보
    "@moneythemestock",     # 테마주 속보
    "@FastStockNewsUSA",    # 미국 주식 속보
    "@bornlupin",           # 속보
    "@insidertracking",     # 내부자 거래 추적
    "@quantum_ALGO",        # 퀀트/알고 매매 신호
    "@corevalue",           # 가치투자 분석
]

CHANNEL_TOPIC = {
    "faststocknews":    "국내 속보",
    "moneythemestock":  "테마주",
    "faststocknewsusa": "미국 속보",
    "bornlupin":        "속보",
    "insidertracking":  "프리마켓 뉴스",
    "quantum_algo":     "퀀트알고",
    "corevalue":        "가치분석",
}

_client = None

_LAST_SEEN_PATH = Path(__file__).parent.parent / "data" / "last_seen.json"
_LAST_SEEN_FLUSH_INTERVAL_SEC = 5
_last_seen_flush_ts = 0.0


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
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert("channel_reader last_seen 저장 실패", e, traceback.format_exc())
        except Exception:
            pass


def _save_to_news_db(text: str, topic: str):
    """메시지를 news_db에 저장 — 오후 3시 추천 분석에 활용."""
    if not text or len(text.strip()) < 5:
        return
    try:
        from news.news_db import save_news
        import re
        # 종목코드 패턴 추출 (6자리 숫자)
        codes = re.findall(r'\b\d{6}\b', text)
        # NER로 상장법인명 추출 (Aho-Corasick 기반)
        from news.ner import extract_companies
        companies = extract_companies(text)
        company_codes = [c["code"] for c in companies]
        company_names = [c["name"] for c in companies]
        # 키워드 추출: 한글 2글자 이상 / 영어 2글자 이상 / 숫자 3글자 이상
        keywords = re.findall(r'[가-힣]{2,}|[A-Za-z]{2,}|\d{3,}', text)[:15]
        # 종목코드 + 기업명 + 키워드 병합, 중복 제거, 최대 20개
        seen: set[str] = set()
        merged: list[str] = []
        for item in company_codes + company_names + codes + keywords:
            if item not in seen:
                seen.add(item)
                merged.append(item)
        keywords = merged[:20]
        save_news(
            title=text[:200],
            body=text,
            source=f"텔레그램:{topic}",
            url=f"tg:{topic}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}",
            keywords=keywords,
        )
    except Exception as e:
        logger.debug("news_db 저장 실패: %s", e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"channel_reader 뉴스 저장 실패 ({topic})", e, traceback.format_exc())
        except Exception:
            pass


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
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert(f"channel_reader 채널 엔티티 로드 실패 ({ch})", e, traceback.format_exc())
            except Exception:
                pass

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
                try:
                    import traceback
                    from telegram_bot.sender import send_error_alert
                    send_error_alert(f"channel_reader catch-up 실패 ({topic})", e, traceback.format_exc())
                except Exception:
                    pass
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
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert("channel_reader 실시간 이벤트 처리 오류", e, traceback.format_exc())
            except Exception:
                pass

    await _client.run_until_disconnected()


async def _handle_channel_message(event, topic: str):
    """채널 메시지 → news_db에 저장만. 유저에게 직접 전송 안 함."""
    global _last_seen_flush_ts
    try:
        message_text = event.message.text or ""
        if message_text:
            _save_to_news_db(message_text, topic)
            now = datetime.now(timezone.utc)
            now_ts = now.timestamp()
            # 메시지 폭주 시 디스크 쓰기 과부하 방지 (최대 5초에 1회 flush)
            if now_ts - _last_seen_flush_ts >= _LAST_SEEN_FLUSH_INTERVAL_SEC:
                _save_last_seen(now)
                _last_seen_flush_ts = now_ts
    except Exception as e:
        logger.error("채널 메시지 처리 오류: %s", e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert("channel_reader 채널 메시지 처리 오류", e, traceback.format_exc())
        except Exception:
            pass


def run_channel_reader():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(start_channel_reader())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()
