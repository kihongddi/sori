"""AI 답변에 섞인 내부 작성 메모와 깨진 모델 문자를 공통으로 감지한다."""

from __future__ import annotations

import re


_PROMPT_DRAFT_PATTERNS = (
    re.compile(r"\bwe\s+(?:must|need\s+to|will)\b", re.IGNORECASE),
    re.compile(r"\blet['’]?s\s+(?:outline|draft|write|aim|start)\b", re.IGNORECASE),
    re.compile(r"\bstructure\s*:", re.IGNORECASE),
    re.compile(r"\b(?:start|first)\s+line\s*:", re.IGNORECASE),
    re.compile(r"\bthus\s+start\s*:", re.IGNORECASE),
    re.compile(r"\bneed\s+justification\s*:", re.IGNORECASE),
    re.compile(r"\bwe['’]?ll\s+write\b", re.IGNORECASE),
    re.compile(r"\bthen\s+(?:the\s+)?(?:theme|sections?|technical|volume|risk|strategy)\b", re.IGNORECASE),
    re.compile(r"\bthen\s+maybe\b", re.IGNORECASE),
    re.compile(r"\beach\s+(?:section|part)\b", re.IGNORECASE),
    re.compile(r"\ball\s+sections?\b", re.IGNORECASE),
    re.compile(r"\b2\s*[-~]\s*3\s+sentences?\b", re.IGNORECASE),
    re.compile(r"\bthat['’]?s\s+(?:one|1)\s+sentence\b", re.IGNORECASE),
    re.compile(r"\bbut\s+need\s+2\s*[-~]\s*3\b", re.IGNORECASE),
    re.compile(r"\b(?:full|final)\s+report\b", re.IGNORECASE),
    re.compile(r"\bwithout\s+headings\b", re.IGNORECASE),
    re.compile(r"\b(?:system\s+prompt|system\s+instruction|answer\s+in\s+korean)\b", re.IGNORECASE),
)

_MODEL_SPECIAL_TOKEN_RE = re.compile(
    r"(?i)(?:"
    r"<\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*>"
    r"|&lt;\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*&gt;"
    r"|\[(?:PAD|UNK|MASK|EOS|BOS|CLS|SEP)\]"
    r"|<\|[^>|]{1,40}\|>"
    r")"
)


def contains_encoding_artifacts(text: str) -> bool:
    """한글이 물음표 덩어리나 대체 문자로 깨졌는지 판정한다."""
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
    run_chars = sum(len(run) for run in question_runs)
    return run_chars >= 12 and question_count > hangul_count * 2


def has_prompt_draft_artifacts(text: str) -> bool:
    """모델의 계획·작성 지침 문구가 사용자 본문에 노출됐는지 판정한다."""
    body = str(text or "")
    return bool(body) and any(pattern.search(body) for pattern in _PROMPT_DRAFT_PATTERNS)


def contains_model_artifacts(text: str) -> bool:
    """특수 토큰이나 반복 디코딩 찌꺼기가 섞였는지 판정한다."""
    body = str(text or "")
    if not body:
        return False
    if _MODEL_SPECIAL_TOKEN_RE.search(body):
        return True
    lowered = f" {body.lower()} "
    standalone_de = len(re.findall(r"(?<![a-z])de(?![a-z])", lowered))
    hangul_count = len(re.findall(r"[가-힣]", body))
    return hangul_count >= 8 and standalone_de >= 4


def ai_output_quality_error(text: str) -> str:
    """AI 답변을 버려야 하는 이유를 내부용 짧은 코드로 반환한다."""
    body = str(text or "").strip()
    if not body:
        return "empty_output"
    if contains_encoding_artifacts(body):
        return "encoding_corrupted_output"
    if contains_model_artifacts(body):
        return "model_artifact_output"
    if has_prompt_draft_artifacts(body):
        return "prompt_draft_output"
    return ""
