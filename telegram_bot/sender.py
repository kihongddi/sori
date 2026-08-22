# sender.py
# 로봇 → 나 방향으로 메시지를 보내는 파일
# A~H 파트 어디서든 이 파일을 불러와서 send_message()를 쓸 수 있어요
#
# 사용 예시:
#   from telegram_bot.sender import send_message
#   send_message("DART 공시 테스트 알림입니다")

import asyncio
import html
import logging
import os
import re
import requests
import time
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from utils.ai_output_guard import has_prompt_draft_artifacts

logger = logging.getLogger("sori.sender")


MAX_LEN = 4096
# HTML 태그 균형(close/reopen)으로 길이가 늘어나는 것을 고려한 안전 분할 길이
SAFE_CHUNK_LEN = 3200

# 텔레그램 HTML 태그 중 chunk 경계에서 균형을 맞춰야 하는 태그
_BALANCE_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "span", "tg-spoiler", "code", "pre"}
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)(?:\s[^>]*)?>")
_MODEL_SPECIAL_TOKEN_RE = re.compile(
    r"(?i)(?:"
    r"<\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*>"
    r"|&lt;\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*&gt;"
    r"|\[(?:PAD|UNK|MASK|EOS|BOS|CLS|SEP)\]"
    r"|<\|[^>|]{1,40}\|>"
    r")"
)


def _plain_text_from_html(text: str) -> str:
    """HTML 파싱 실패 시 태그를 제거하고 동적 꺾쇠문자는 안전하게 escape한다."""
    def _strip_known_tag(match: re.Match) -> str:
        tag = match.group(2).lower()
        return "" if tag in _BALANCE_TAGS else match.group(0)

    plain = _TAG_RE.sub(_strip_known_tag, str(text or ""))
    return html.escape(html.unescape(plain), quote=False)


def _is_html_parse_error(resp: requests.Response) -> bool:
    if resp.status_code != 400:
        return False
    body = ""
    try:
        body = resp.text or ""
    except Exception:
        body = ""
    lowered = body.lower()
    return (
        "can't parse entities" in lowered
        or "unsupported start tag" in lowered
        or "can't find end tag" in lowered
        or "bad request: can't parse" in lowered
    )


def _get_open_tags(text: str) -> list[str]:
    """text 끝에 열린 상태로 남아있는 HTML 태그 목록을 반환한다."""
    open_tags: list[str] = []
    for match in _TAG_RE.finditer(text):
        is_close, tag = match.group(1), match.group(2).lower()
        if tag not in _BALANCE_TAGS:
            continue
        if is_close:
            if open_tags and open_tags[-1] == tag:
                open_tags.pop()
        else:
            open_tags.append(tag)
    return open_tags


def _safe_cut_index(text: str, limit: int) -> int:
    """HTML tag/entity 중간을 피한 hard-cut 위치."""
    if len(text) <= limit:
        return len(text)
    cut = max(1, min(limit, len(text)))
    last_lt = text.rfind("<", 0, cut)
    last_gt = text.rfind(">", 0, cut)
    if last_lt > last_gt and last_lt > 0:
        cut = last_lt
    last_amp = text.rfind("&", 0, cut)
    last_semi = text.rfind(";", 0, cut)
    if last_amp > last_semi and last_amp > 0:
        cut = last_amp
    return max(1, cut)


def _split_long_piece(piece: str, limit: int = SAFE_CHUNK_LEN) -> list[str]:
    """긴 한 줄을 문장/공백 경계 우선으로 자른다."""
    out: list[str] = []
    rest = str(piece or "")
    boundaries = (
        "\n\n",
        "\n",
        ". ",
        "! ",
        "? ",
        "。 ",
        "！ ",
        "？ ",
        "다. ",
        "요. ",
        "죠. ",
        "니다. ",
        " ",
        ",",
        "，",
    )
    while len(rest) > limit:
        split_at = -1
        for marker in boundaries:
            idx = rest.rfind(marker, 0, limit + 1)
            if idx >= int(limit * 0.45):
                split_at = idx + len(marker)
                break
        if split_at <= 0:
            split_at = _safe_cut_index(rest, limit)
        out.append(rest[:split_at])
        rest = rest[split_at:]
    if rest:
        out.append(rest)
    return out


def _split_message(text: str) -> list[str]:
    """한 splitter: 줄/문단/문장 경계를 우선하는 Telegram 안전 분할."""
    text = str(text or "")
    if len(text) <= SAFE_CHUNK_LEN:
        return [text] if text else []
    chunks: list[str] = []
    current = ""
    for piece in text.splitlines(keepends=True):
        parts = _split_long_piece(piece) if len(piece) > SAFE_CHUNK_LEN else [piece]
        for part in parts:
            if len(current) + len(part) > SAFE_CHUNK_LEN:
                if current:
                    chunks.append(current)
                    current = ""
                if len(part) > SAFE_CHUNK_LEN:
                    chunks.extend(_split_long_piece(part))
                    continue
            current += part
    if current:
        chunks.append(current)
    return chunks


def split_and_balance_html(text: str) -> list[str]:
    """
    텍스트를 줄 단위로 분할하고, 각 chunk의 HTML 태그를 균형 맞춘다.
    chunk 경계에서 열린 태그는 닫았다가 다음 chunk에서 다시 연다.
    """
    raw_chunks = _split_message(text)
    if not raw_chunks:
        return raw_chunks

    carry_over: list[str] = []
    balanced: list[str] = []
    for chunk in raw_chunks:
        if carry_over:
            chunk = "".join(f"<{t}>" for t in carry_over) + chunk

        open_at_end = _get_open_tags(chunk)
        if open_at_end:
            chunk = chunk + "".join(f"</{t}>" for t in reversed(open_at_end))

        # 태그 균형으로 길이가 제한을 넘는 경우에도 같은 splitter만 사용한다.
        if len(chunk) > MAX_LEN:
            balanced.extend(_split_message(chunk))
            carry_over = []
            continue

        balanced.append(chunk)
        carry_over = open_at_end

    return balanced


def _looks_encoding_corrupted(text: str) -> bool:
    """한글이 깨져 물음표 덩어리로 바뀐 메시지는 전송 전에 차단한다."""
    body = str(text or "")
    if not body:
        return False
    if "\ufffd" in body:
        return True

    question_count = body.count("?")
    if question_count < 8:
        return False

    question_runs = re.findall(r"\?{3,}", body)
    if not question_runs:
        return False

    hangul_count = len(re.findall(r"[가-힣]", body))
    if hangul_count == 0:
        return True

    run_chars = sum(len(x) for x in question_runs)
    return run_chars >= 12 and question_count > hangul_count * 2


def _looks_model_artifact_corrupted(text: str) -> bool:
    """모델 특수토큰/디코딩 찌꺼기가 보이면 전송 전에 차단한다."""
    body = str(text or "")
    if not body:
        return False
    if _MODEL_SPECIAL_TOKEN_RE.search(body):
        return True
    lowered = f" {body.lower()} "
    standalone_de = len(re.findall(r"(?<![a-z])de(?![a-z])", lowered))
    hangul_count = len(re.findall(r"[가-힣]", body))
    return hangul_count >= 8 and standalone_de >= 4


def _message_block_reason(text: str) -> str:
    if _looks_encoding_corrupted(text):
        return "인코딩 깨짐 의심"
    if _looks_model_artifact_corrupted(text):
        return "모델 특수토큰/디코딩 찌꺼기 의심"
    if has_prompt_draft_artifacts(text):
        return "AI 내부 작성 메모 노출 의심"
    return ""


def _tg_url():
    return f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"


def _post_send_message_chunks(
    text: str, *, max_attempts: int = 3, timeout_sec: float = 10
) -> bool:
    """청크별 전송. 모든 청크가 성공하면 True (일부 실패 시 False)."""
    import time

    block_reason = _message_block_reason(text)
    if block_reason:
        logger.error("메시지 전송 차단: %s: %r", block_reason, str(text or "")[:160])
        return False

    ok_all = True
    for chunk in split_and_balance_html(text):
        chunk_ok = False
        for attempt in range(max_attempts):
            try:
                resp = requests.post(
                    f"{_tg_url()}/sendMessage",
                    json={"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"},
                    timeout=timeout_sec,
                )
                if resp.status_code == 200:
                    logger.info("메시지 전송 성공: %s...", chunk[:50])
                    chunk_ok = True
                    break
                if _is_html_parse_error(resp):
                    logger.warning(
                        "HTML 파싱 실패 — 일반 텍스트로 재전송: %s",
                        (resp.text or "")[:160],
                    )
                    plain_resp = requests.post(
                        f"{_tg_url()}/sendMessage",
                        json={
                            "chat_id": TELEGRAM_CHAT_ID,
                            "text": _plain_text_from_html(chunk),
                            "parse_mode": "HTML",
                        },
                        timeout=timeout_sec,
                    )
                    if plain_resp.status_code == 200:
                        logger.info("메시지 일반 텍스트 재전송 성공: %s...", chunk[:50])
                        chunk_ok = True
                        break
                    logger.error(
                        "메시지 일반 텍스트 재전송 실패 (%s): %s",
                        plain_resp.status_code,
                        plain_resp.text,
                    )
                    break
                if resp.status_code == 429:
                    wait = 5
                    try:
                        body = resp.json()
                        wait = int(body.get("parameters", {}).get("retry_after", 5))
                    except Exception:
                        pass
                    logger.warning("Rate limit(send_message) — %s초 후 재시도", wait)
                    if attempt < max_attempts - 1:
                        time.sleep(wait)
                        continue
                logger.error("메시지 전송 실패 (%s): %s", resp.status_code, resp.text)
                break
            except Exception as e:
                logger.error("메시지 전송 오류 (%s/%s): %s", attempt + 1, max_attempts, e)
                if attempt < max_attempts - 1:
                    time.sleep(min(2 * (attempt + 1), 10))
        if not chunk_ok:
            ok_all = False
    return ok_all


def send_message_ok(text: str) -> bool:
    """텔레그램 전송 성공 여부(재시도 포함). job_state 등 ‘실제 도착’ 판별용."""
    return _post_send_message_chunks(text, max_attempts=3, timeout_sec=10)


def deliver_shutdown_notice(text: str) -> bool:
    """
    프로세스 종료 직전 전송 — 네트워크/OS 지연에 대비해 재시도·타임아웃 여유.
    (여전히 작업 끝내기·즉시 전원 등으로 프로세스가 즉사하면 불가능할 수 있음)
    """
    return _post_send_message_chunks(text, max_attempts=18, timeout_sec=15)


_ERROR_REPEAT_WINDOW_SECONDS = 15 * 60
_ERROR_COOLDOWN_SECONDS = 6 * 60 * 60
_ERROR_REPEAT_THRESHOLD = 3
_error_last_sent: dict[str, float] = {}
_error_events: dict[str, list[float]] = {}

_STATUS_COOLDOWN_SECONDS = 6 * 60 * 60
_status_last_sent: dict[str, float] = {}


def _error_alert_group(context: str) -> tuple[str, str, bool]:
    """Return stable key, Korean user label, and whether the whole scheduled job failed."""
    raw = str(context or "").strip()
    lowered = raw.lower()
    if "15:00" in raw and "추천" in raw:
        return "job_swing", "15시 추천 생성", True
    if "12:00" in raw and ("피드백" in raw or "복기" in raw):
        return "job_noon", "정오 추천 복기", True
    if "07:00" in raw or "아침 뉴스" in raw:
        return "job_morning", "아침 뉴스 요약", True
    if "20:00" in raw or "야간" in raw:
        return "job_night", "야간 추천 점검", True
    if "월말" in raw:
        return "job_monthly", "월말 추천 보고", True
    if any(word in lowered for word in ("openrouter", "groq", "summar", "analy")) or "AI" in raw:
        return "ai_analysis", "AI 종목 분석", False
    if any(word in lowered for word in ("channel_reader", "news_db", "theme_news", "news")) or "뉴스" in raw:
        return "news_collection", "뉴스 수집", False
    if any(word in lowered for word in ("screener", "kiwoom", "toss", "ohlcv", "investor", "data.")) or any(
        word in raw for word in ("시세", "수급", "스크리너", "키움", "토스")
    ):
        return "market_data", "시세·종목 자료 조회", False
    if any(word in lowered for word in ("save", "database", "sqlite", "db")) or "저장" in raw:
        return "data_storage", "분석 자료 저장", False
    return "general", "일부 보조 기능", False


def _diagnostic_status_dm_enabled() -> bool:
    return str(os.getenv("SORI_TELEGRAM_DIAGNOSTIC_ALERTS", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def send_error_alert(context: str, error: Exception, tb_str: str = "") -> bool:
    """
    Keep raw exceptions/tracebacks in sori.log only.

    A whole scheduled-job failure is sent immediately as one short Korean DM.
    Granular fallback errors are sent only after the same functional group fails
    three times inside 15 minutes, then at most once per six hours.
    """
    logger.error(
        "기능 오류 context=%s error=%r%s",
        context,
        error,
        f"\n{tb_str}" if tb_str else "",
    )
    group, label, critical = _error_alert_group(context)
    now = time.time()
    recent = [
        timestamp
        for timestamp in _error_events.get(group, [])
        if now - timestamp <= _ERROR_REPEAT_WINDOW_SECONDS
    ]
    recent.append(now)
    _error_events[group] = recent
    threshold = 1 if critical else _ERROR_REPEAT_THRESHOLD
    if len(recent) < threshold:
        logger.info(
            "세부 오류 DM 생략 (%s %d/%d): %s",
            group,
            len(recent),
            threshold,
            context,
        )
        return False

    last = _error_last_sent.get(group)
    if last is not None and now - last < _ERROR_COOLDOWN_SECONDS:
        logger.info("오류 DM 장시간 쿨다운 (%s): %s", group, context)
        return False

    text = (
        f"⚠️ <b>[작업 실패]</b> {label} 작업을 완료하지 못했습니다. 다음 실행 전 확인이 필요합니다."
        if critical
        else f"⚠️ <b>[일부 기능 제한]</b> {label} 기능이 반복 실패해 오늘 자료가 일부 빠질 수 있습니다."
    )
    sent = bool(send_message(text))
    if sent:
        _error_last_sent[group] = now
    return sent


def send_status_alert(context: str, text: str) -> bool:
    """
    Developer diagnostics are log-only by default.

    Set SORI_TELEGRAM_DIAGNOSTIC_ALERTS=1 only while actively debugging to
    restore their Telegram delivery. Investment/market alerts do not use this
    helper and are unaffected.
    """
    logger.warning("진단 상태 context=%s: %s", context, _plain_text_from_html(text))
    if not _diagnostic_status_dm_enabled():
        logger.info("진단 상태 DM 생략 (%s)", context)
        return False

    now = time.time()
    last = _status_last_sent.get(context)
    if last is not None and now - last < _STATUS_COOLDOWN_SECONDS:
        logger.info("상태 알림 쿨다운 (%s)", context)
        return False
    sent = bool(send_message(text))
    if sent:
        _status_last_sent[context] = now
    return sent


def send_message(text: str) -> bool:
    """
    텔레그램으로 메시지를 보내는 함수예요 (동기 버전).
    스케줄러, 브리핑 등 어디서든 이벤트 루프 없이 안전하게 사용 가능.

    사용법:
        send_message("공시 알림: 삼성전자 대규모 수주 발표")
    """
    return _post_send_message_chunks(text, max_attempts=3, timeout_sec=10)


async def send_message_async(text: str):
    """channel_reader 전용 — aiohttp로 순수 async 전송"""
    block_reason = _message_block_reason(text)
    if block_reason:
        logger.error("비동기 메시지 전송 차단: %s: %r", block_reason, str(text or "")[:160])
        return
    for chunk in split_and_balance_html(text):
        await _tg_post("sendMessage", json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "parse_mode": "HTML",
        })


async def send_photo_async(photo: bytes, caption: str = ""):
    """channel_reader 전용 사진 전송"""
    import aiohttp
    data = aiohttp.FormData()
    data.add_field("chat_id", str(TELEGRAM_CHAT_ID))
    data.add_field("caption", caption[:1024])
    data.add_field("parse_mode", "HTML")
    data.add_field("photo", photo, filename="photo.jpg", content_type="image/jpeg")
    await _tg_post("sendPhoto", data=data)


_aiohttp_session = None  # 프로그램 전체에서 1개만 유지


async def _get_session():
    global _aiohttp_session
    import aiohttp
    if _aiohttp_session is None or _aiohttp_session.closed:
        _aiohttp_session = aiohttp.ClientSession()
    return _aiohttp_session


async def close_session():
    """봇 종료 시 aiohttp 세션을 정상적으로 닫아요."""
    global _aiohttp_session
    if _aiohttp_session and not _aiohttp_session.closed:
        await _aiohttp_session.close()
        _aiohttp_session = None


async def _tg_post(endpoint: str, **kwargs):
    """텔레그램 API POST — 세션 재사용 + rate limit 자동 재시도"""
    url = f"{_tg_url()}/{endpoint}"
    session = await _get_session()
    for attempt in range(3):
        try:
            async with session.post(url, **kwargs) as resp:
                if resp.status == 429:
                    body = await resp.json()
                    wait = body.get("parameters", {}).get("retry_after", 5)
                    logger.warning("Rate limit — %s초 후 재시도", wait)
                    await asyncio.sleep(wait)
                    continue
                if resp.status == 200:
                    logger.info("전송 성공 (%s)", endpoint)
                else:
                    body = await resp.text()
                    logger.error("전송 실패 (%s): %s", endpoint, body)
                return
        except Exception as e:
            logger.error("전송 오류 (%s/%s): %s", attempt + 1, 3, e)
            if attempt < 2:
                await asyncio.sleep(2)
