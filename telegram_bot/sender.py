# sender.py
# 로봇 → 나 방향으로 메시지를 보내는 파일
# A~H 파트 어디서든 이 파일을 불러와서 send_message()를 쓸 수 있어요
#
# 사용 예시:
#   from telegram_bot.sender import send_message
#   send_message("추천 점검 알림입니다")

import html
import logging
import os
import re
import requests
import time
from contextvars import ContextVar
from threading import RLock
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from utils.ai_output_guard import ai_output_quality_error

logger = logging.getLogger("sori.sender")


MAX_LEN = 4096
# HTML 태그 균형(close/reopen)으로 길이가 늘어나는 것을 고려한 안전 분할 길이
SAFE_CHUNK_LEN = 3200

# 텔레그램 HTML 태그 중 chunk 경계에서 균형을 맞춰야 하는 태그
_BALANCE_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "span", "tg-spoiler", "code", "pre"}
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)(?:\s[^>]*)?>")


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


def _message_block_reason(text: str) -> str:
    return {
        "empty_output": "빈 메시지",
        "encoding_corrupted_output": "인코딩 깨짐 의심",
        "model_artifact_output": "모델 특수토큰/디코딩 찌꺼기 의심",
        "prompt_draft_output": "AI 내부 작성 메모 노출 의심",
    }.get(ai_output_quality_error(text), "")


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


def format_ai_issue_message(
    location: str,
    *,
    targets: list[str] | tuple[str, ...] | None = None,
    reasons: list[str] | tuple[str, ...] | None = None,
    handling: str = "계산된 수치 설명으로 대신 전송",
    impact: str = "종목 선정에는 영향 없음",
) -> str:
    """AI 원문 오류나 프롬프트를 노출하지 않는 짧은 사용자 안내."""
    safe_location = html.escape(str(location or "AI 설명"), quote=False)
    clean_targets = list(dict.fromkeys(str(item).strip() for item in (targets or []) if str(item).strip()))
    clean_reasons = list(dict.fromkeys(str(item).strip() for item in (reasons or []) if str(item).strip()))
    lines = [
        "⚠️ <b>[AI 설명 대체]</b>",
        f"위치: {safe_location}",
    ]
    if clean_targets:
        lines.append(
            "대상: "
            + html.escape(", ".join(clean_targets[:8]), quote=False)
            + (f" 외 {len(clean_targets) - 8}건" if len(clean_targets) > 8 else "")
        )
    lines.append(
        "원인: "
        + html.escape(", ".join(clean_reasons[:3]) if clean_reasons else "AI 설명 생성 오류", quote=False)
    )
    lines.append(f"처리: {html.escape(str(handling), quote=False)}")
    lines.append(f"영향: {html.escape(str(impact), quote=False)}")
    return "\n".join(lines)


def send_ai_issue_alert(
    location: str,
    *,
    targets: list[str] | tuple[str, ...] | None = None,
    reasons: list[str] | tuple[str, ...] | None = None,
    handling: str = "계산된 수치 설명으로 대신 전송",
    impact: str = "종목 선정에는 영향 없음",
) -> bool:
    return bool(
        send_message(
            format_ai_issue_message(
                location,
                targets=targets,
                reasons=reasons,
                handling=handling,
                impact=impact,
            )
        )
    )

_ERROR_COOLDOWN_SECONDS = 6 * 60 * 60
_error_last_sent: dict[str, float] = {}
_error_pending: dict[str, str] = {}
_error_lock = RLock()

# 추천 작업에만 적용한다. 다른 명령·정기 작업의 오류 알림은 그대로 유지한다.
_recommendation_issues = ContextVar("recommendation_issues", default=None)


def record_recommendation_issue(stage: str, reason: str, *, target: str = "",
                                handling: str = "", location: str = "", kind: str = "", code: str = "") -> bool:
    """원문 응답·프롬프트 없이 확인 항목을 묶는다. 수집 중이 아니면 전송하지 않는다."""
    active = _recommendation_issues.get()
    if active is None or not active["active"]:
        return False
    issues, lock = active["issues"], active["lock"]
    fields = dict(stage=stage, reason=reason, handling=handling, location=location, kind=kind)
    with lock:
        if not active["active"]:
            return False
        item = next((row for row in issues if all(row.get(key, "") == value for key, value in fields.items())), None)
        if item is None:
            item = {**fields, "targets": []}
            issues.append(item)
        if target and target not in item["targets"]:
            item["targets"].append(target)
        if code and code not in item.setdefault("codes", []):
            item["codes"].append(code)
    return True


class _RecommendationIssueHandler(logging.Handler):
    def emit(self, record):
        if record.name == "sori.sender" or record.levelno < logging.WARNING:
            return
        name = record.name
        stage = ("AI 처리" if name == "sori.llm" or "analyzer" in name
                 else "키움 조회" if "kiwoom" in name
                 else "토스 조회" if "toss" in name
                 else "테마 자료" if "theme" in name
                 else "거래량 자료" if "volume" in name
                 else "후보 계산" if "screener" in name
                 else "추천 작업" if "scheduler" in name
                 else "시세·차트·수급" if "stock.data" in name
                 else "보조 처리")
        # getMessage()/args는 읽지 않는다. API 원문·키·AI 입력이 섞일 수 있다.
        record_recommendation_issue(
            stage, "처리 경고" if record.levelno < logging.ERROR else "처리 오류",
            location=f"{os.path.basename(record.pathname)}:{record.lineno}",
            kind=record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else "")


def begin_recommendation_issues(issues: list[dict]):
    if not isinstance(issues, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("targets"), list)
        or any(not isinstance(value, str) for value in row["targets"])
        or not isinstance(row.get("codes", []), list)
        or any(not isinstance(value, str) for value in row.get("codes", []))
        or any(not isinstance(row.get(key, ""), str) for key in ("stage", "reason", "handling", "location", "kind"))
        for row in issues
    ):
        raise ValueError("추천 오류 기록 형식 오류")
    token = _recommendation_issues.set({"issues": issues, "lock": RLock(), "active": True})
    handler = _RecommendationIssueHandler()
    logging.getLogger("sori").addHandler(handler)
    return token, handler


def end_recommendation_issues(scope) -> None:
    token, handler = scope
    active = _recommendation_issues.get()
    with active["lock"]:
        active["active"] = False
    logging.getLogger("sori").removeHandler(handler)
    handler.close()
    _recommendation_issues.reset(token)


def format_recommendation_issues(issues: list[dict], day: str) -> str:
    """긴 목록도 한 통으로 요약한다. 전체 확인 항목은 기존 추천 검사 기록에 남긴다."""
    groups = {}
    for item in issues:
        key = (item.get("stage", "확인"), item.get("reason", "처리 오류"), item.get("handling", ""))
        group = groups.setdefault(key, {"targets": [], "locations": []})
        for target in item.get("targets", []):
            if target not in group["targets"]:
                group["targets"].append(target)
        if item.get("location") and item["location"] not in group["locations"]:
            group["locations"].append(item["location"])
    if not groups:
        return ""
    lines = [f"⚠️ <b>[추천 후 오류 요약]</b> {html.escape(day)}"]
    for index, ((stage, reason, handling), group) in enumerate(groups.items()):
        block = [f"• {html.escape(stage)}: {html.escape(reason)}"]
        targets = group["targets"]
        if targets:
            block.append("  대상: " + html.escape(", ".join(str(x)[:60] for x in targets[:3]))
                         + (f" 외 {len(targets) - 3}종목" if len(targets) > 3 else ""))
        if handling:
            block.append(f"  처리: {html.escape(handling)}")
        elif group["locations"]:
            block.append("  확인 위치: " + html.escape(", ".join(group["locations"][:2])))
        if len("\n".join(lines + block)) > 2800:
            lines.append(f"• 나머지 {len(groups) - index}종류는 추천 검사 기록에 보관했습니다.")
            break
        lines.extend(block)
    return "\n".join(lines)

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
    if "20:00" in raw or "야간" in raw:
        return "job_night", "야간 추천 점검", True
    if "주간" in raw:
        return "job_weekly", "주간 추천 보고", True
    if any(word in lowered for word in ("openrouter", "groq", "summar", "analy")) or "AI" in raw:
        return "ai_analysis", "AI 종목 분석", False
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


def retry_pending_error_alerts() -> None:
    """텔레그램 자체 장애 때 못 보낸 오류만 기존 복구 주기에서 재전송한다."""
    with _error_lock:
        for key, message in list(_error_pending.items()):
            if send_message(message):
                _error_last_sent[key] = time.time()
                _error_pending.pop(key, None)


def send_error_alert(context: str, error: Exception, tb_str: str = "") -> bool:
    """원문 대신 오류 종류·코드 위치·확인번호를 즉시 알리고 같은 사건은 묶는다."""
    import hashlib
    import traceback

    group, label, critical = _error_alert_group(context)
    frames = traceback.extract_tb(error.__traceback__) if error.__traceback__ else []
    frame = frames[-1] if frames else None
    location = f"{os.path.basename(frame.filename)}:{frame.lineno} / {frame.name}" if frame else group
    kind = type(error).__name__
    key = hashlib.sha256(f"{group}:{kind}:{location}".encode()).hexdigest()[:10]
    logger.error("오류 확인번호=%s 작업=%s 위치=%s 종류=%s", key, label, location, kind)
    if not critical and record_recommendation_issue(label, "처리 오류", location=location, kind=kind):
        return True
    now = time.time()
    with _error_lock:
        # 오래된 사건만 버린다. 못 보낸 오류는 연결 회복 시 다시 안내한다.
        for expired, sent_at in list(_error_last_sent.items()):
            if now - sent_at >= _ERROR_COOLDOWN_SECONDS:
                _error_last_sent.pop(expired, None)
        if key in _error_last_sent:
            return False
        cause = (
            "응답 시간 초과" if isinstance(error, (TimeoutError, requests.Timeout))
            else "연결 실패" if isinstance(error, (ConnectionError, requests.ConnectionError))
            else "저장 또는 입출력 실패" if isinstance(error, OSError)
            else "자료 형식 또는 값 오류" if isinstance(error, (ValueError, TypeError, KeyError))
            else "작업 처리 오류"
        )
        impact = "이번 작업이 완료되지 않았습니다." if critical else "일부 자료나 처리 결과가 누락될 수 있습니다."
        handling = "정기 작업은 기존 복구 때 미완료 단계를 다시 확인합니다." if critical else "원인 확인이 필요합니다. 같은 오류 안내는 묶어서 보냅니다."
        message = (
            f"⚠️ <b>[오류 확인]</b> {label}\n"
            f"위치: <code>{html.escape(location)}</code>\n"
            f"원인: {cause} ({html.escape(kind)})\n"
            f"영향: {impact}\n"
            f"처리: {handling}\n"
            f"확인번호: <code>{key}</code>"
        )
        _error_pending[key] = message
        sent = bool(send_message(message))
        if sent:
            _error_last_sent[key] = now
            _error_pending.pop(key, None)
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
        send_message("추천 알림: 삼성전자 점수 기준 통과")
    """
    return _post_send_message_chunks(text, max_attempts=3, timeout_sec=10)
