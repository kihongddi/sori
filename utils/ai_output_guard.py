"""AI 답변에 섞인 내부 작성 메모를 공통으로 감지한다."""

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
    re.compile(r"\bthen\s+(?:the\s+)?(?:theme|sections?|technical|volume|news|risk|strategy)\b", re.IGNORECASE),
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


def has_prompt_draft_artifacts(text: str) -> bool:
    """모델의 계획·작성 지침 문구가 사용자 본문에 노출됐는지 판정한다."""
    body = str(text or "")
    return bool(body) and any(pattern.search(body) for pattern in _PROMPT_DRAFT_PATTERNS)
