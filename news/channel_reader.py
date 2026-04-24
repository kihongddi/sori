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
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from config import TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION_STRING

logger = logging.getLogger("sori.channel_reader")
_KST = timezone(timedelta(hours=9))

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

# ── 배치 저장 버퍼 ──────────────────────────
_BUFFER_MAX_SIZE = 50
_FLUSH_INTERVAL_SEC = 5.0

_news_buffer: list[dict] = []
_buffer_lock = asyncio.Lock()
_flush_task = None

# ── 채널별 하루 수집 상한 ───────────────────
# 오늘 하루 이 이상 쌓이면 나머지는 버림 (AI 토큰/DB 용량 보호)
_DAILY_CAP: dict[str, int] = {
    "텔레그램:프리마켓 뉴스": 50,    # @insidertracking — 미국 뉴스가 너무 많음
    "텔레그램:퀀트알고": 20,        # @quantum_ALGO — 매매 신호, 뉴스 아님
    "텔레그램:미국 속보": 80,       # @FastStockNewsUSA
    "텔레그램:속보": 50,            # @bornlupin
    "텔레그램:테마주": 80,          # @moneythemestock
    "텔레그램:가치분석": 30,        # @corevalue — 보고서는 길어서 제목만 잘림
    "텔레그램:국내 속보": 100,      # @FastStockNews
}

_daily_counts: dict[str, int] = {}
_daily_cap_date: str = ""


def _safe_print(text: str):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe)


def _save_to_news_db(text: str, topic: str):
    """catch-up 메시지를 news_db에 개별 저장."""
    try:
        from news.news_db import save_news
        save_news(title=text[:200], body=text, source=topic)
    except Exception:
        logger.exception("catch-up 메시지 저장 실패")


def _check_daily_cap(topic: str) -> bool:
    """해당 토픽이 오늘 상한에 도달했는지 확인. 도달 안 했으면 카운터 +1."""
    global _daily_counts, _daily_cap_date
    today = datetime.now(timezone.utc).astimezone(_KST).strftime("%Y-%m-%d")
    if today != _daily_cap_date:
        _daily_cap_date = today
        _daily_counts = {}
    cap = _DAILY_CAP.get(topic)
    if cap is None:
        return True
    current = _daily_counts.get(topic, 0)
    if current >= cap:
        if current == cap:
            msg = f"📛 <b>[채널 수집 상한]</b> {topic}\n하루 {cap}건 도달 — 이후 메시지는 저장하지 않습니다."
            try:
                from telegram_bot.sender import send_status_alert
                send_status_alert(f"cap:{topic}", msg)
            except Exception:
                pass
            logger.warning("[%s] 하루 수집 상한(%d건) 도달 — 이후 메시지 버림", topic, cap)
            _daily_counts[topic] = current + 1  # 로그 중복 방지
        return False
    _daily_counts[topic] = current + 1
    return True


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


def _build_news_item(text: str, topic: str) -> dict | None:
    """텍스트 → news_db 저장용 dict 변환 (순수 함수)."""
    if not text or len(text.strip()) < 5:
        return None
    import re
    from news.ner import extract_companies
    # 종목코드 패턴 추출 (6자리 숫자)
    codes = re.findall(r'\b\d{6}\b', text)
    # NER로 상장법인명 추출 (Aho-Corasick 기반)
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
    return {
        "title": text[:200],
        "body": text,
        "source": f"텔레그램:{topic}",
        "url": f"tg:{topic}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}",
        "keywords": keywords,
    }


async def _flush_buffer():
    """버퍼를 비워 news_db에 배치 저장."""
    global _news_buffer
    async with _buffer_lock:
        batch = _news_buffer
        _news_buffer = []
    if not batch:
        return
    loop = asyncio.get_event_loop()
    try:
        from news.news_db import save_news_batch
        saved = await loop.run_in_executor(None, save_news_batch, batch)
        logger.debug("뉴스 배치 저장: %d건 중 %d건 성공", len(batch), saved)
    except Exception as e:
        logger.warning("뉴스 배치 저장 실패: %s", e)


async def _periodic_flush():
    """주기적으로 버퍼를 flush하는 백그라운드 태스크."""
    while True:
        await asyncio.sleep(_FLUSH_INTERVAL_SEC)
        try:
            await _flush_buffer()
        except Exception as e:
            logger.warning("주기적 flush 오류: %s", e)


async def start_channel_reader():
    global _client, _flush_task

    _safe_print("📡 텔레그램 채널 리더 시작 중...")

    session = StringSession(TELEGRAM_SESSION_STRING) if TELEGRAM_SESSION_STRING else "sori_session"
    _client = TelegramClient(session, TELEGRAM_API_ID, TELEGRAM_API_HASH)
    await _client.start()

    # 채널 엔티티 확인 (이걸 해야 이벤트 필터가 제대로 작동)
    entities = []
    for ch in WATCH_CHANNELS:
        try:
            entity = await _client.get_entity(ch)
            entities.append(entity)
            _safe_print(f"   ✅ {ch}")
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

    _safe_print(f"   감시 채널 {len(entities)}개 등록 완료")

    # ── catch-up: 꺼진 동안 쌓인 메시지 복구 ──────────
    last_seen = _load_last_seen()
    if last_seen:
        _safe_print(f"🔄 catch-up 시작 (기준: {last_seen.strftime('%Y-%m-%d %H:%M KST')})")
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
        _safe_print(f"   catch-up 완료: {total_catchup}건 복구 → news_db 저장")
    else:
        _safe_print("   (최초 실행 — catch-up 건너뜀)")

    _save_last_seen(datetime.now(timezone.utc))
    _safe_print("✅ 채널 리더 연결 완료!")

    if _flush_task is None or _flush_task.done():
        _flush_task = asyncio.create_task(_periodic_flush())

    @_client.on(events.NewMessage)
    async def on_new_message(event):
        try:
            topic = id_to_topic.get(event.chat_id)
            if topic and _check_daily_cap(topic):
                await _handle_channel_message(event, topic)
        except Exception as e:
            logger.error("이벤트 처리 오류: %s", e)
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert("channel_reader 실시간 이벤트 처리 오류", e, traceback.format_exc())
            except Exception:
                pass

    try:
        await _client.run_until_disconnected()
    finally:
        if _flush_task and not _flush_task.done():
            _flush_task.cancel()
            try:
                await _flush_task
            except asyncio.CancelledError:
                pass
        _flush_task = None
        await _flush_buffer()


async def _handle_channel_message(event, topic: str):
    """채널 메시지 → 버퍼에 추가 (배치 저장). 유저에게 직접 전송 안 함."""
    global _last_seen_flush_ts
    try:
        message_text = event.message.text or ""
        if message_text:
            item = _build_news_item(message_text, topic)
            if item:
                async with _buffer_lock:
                    _news_buffer.append(item)
                    should_flush = len(_news_buffer) >= _BUFFER_MAX_SIZE
                if should_flush:
                    await _flush_buffer()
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
        # 종료 시 남은 버퍼 강제 저장
        if _news_buffer:
            try:
                from news.news_db import save_news_batch
                save_news_batch(_news_buffer)
            except Exception as e:
                logger.warning("종료 시 버퍼 저장 실패: %s", e)
        loop.close()
