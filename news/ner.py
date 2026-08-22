# news/ner.py
# 뉴스 텍스트에서 상장법인명을 자동 추출 — Aho-Corasick 기반
#
# Hugging Face 한국어 NER 모델이 금융 도메인에서 정확도가 낮아
# SORI가 이미 보유한 3,000+ 상장법인명 사전을 직접 매칭하는 방식으로 구현.
#
# 사용 예:
#   from news.ner import extract_companies
#   extract_companies("삼성전자 반도체 호조에 라온시큐어도 강세")
#   # → [{"code": "005930", "name": "삼성전자", "start": 0, "end": 4},
#   #    {"code": "042510", "name": "라온시큐어", "start": 13, "end": 18}]

import logging
import re
from typing import Optional

logger = logging.getLogger("sori.ner")


_KOREAN_PARTICLES = (
    "으로부터", "에서부터", "에게서는", "한테서는", "께서는",
    "으로는", "에서는", "에게서", "한테서", "로부터",
    "으로도", "으로만", "이라도", "이라고", "이라는",
    "까지는", "부터는", "보다는", "처럼은",
    "으로", "에서", "에게", "한테", "께서", "보다", "처럼",
    "이라", "라고", "이며", "이고", "에는", "에도", "에만",
    "까지", "부터", "마저", "조차",
    "은", "는", "이", "가", "을", "를", "의", "와", "과",
    "도", "만", "에", "로", "께", "랑",
)
_HANGUL_RE = re.compile(r"[가-힣]")


def _is_valid_company_span(text: str, start: int, end: int) -> bool:
    """회사명이 다른 단어의 일부로 우연히 걸린 경우를 제외한다."""
    if start > 0 and text[start - 1].isalnum():
        return False
    next_index = end + 1
    if next_index >= len(text):
        return True
    next_char = text[next_index]
    if not next_char.isalnum():
        return True
    if not _HANGUL_RE.fullmatch(next_char):
        return False
    suffix = text[next_index:]
    for particle in _KOREAN_PARTICLES:
        if not suffix.startswith(particle):
            continue
        after_particle = len(particle)
        if after_particle >= len(suffix) or not suffix[after_particle].isalnum():
            return True
    return False


class CompanyExtractor:
    """Aho-Corasick 기반 상장법인명 추출기 (싱글턴)."""

    _instance: Optional["CompanyExtractor"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        self._automaton = None
        self._names: set[str] = set()
        try:
            from ahocorasick import Automaton
            from stock.data import _load_ticker_map

            ticker_map = _load_ticker_map()
            self._automaton = Automaton()
            count = 0
            for name, code in ticker_map.items():
                if len(name) >= 2:
                    self._automaton.add_word(name, (code, name))
                    self._names.add(name)
                    count += 1
            self._automaton.make_automaton()
            logger.info("CompanyExtractor 초기화 완료: %d개 종목명 로드", count)
        except Exception as e:
            logger.error("CompanyExtractor 초기화 실패: %s", e)
            try:
                import traceback
                from telegram_bot.sender import send_error_alert

                send_error_alert(
                    "ner.py CompanyExtractor 초기화 실패",
                    e,
                    traceback.format_exc(),
                )
            except Exception:
                pass

    def extract(self, text: str) -> list[dict]:
        """텍스트에서 상장법인명을 추출. 중복 제거, 위치 정보 포함."""
        if not text or self._automaton is None:
            return []
        try:
            raw: list[dict] = []
            # Aho-Corasick으로 모든 매칭 위치 탐색
            for end_index, (code, name) in self._automaton.iter(text):
                start_index = end_index - len(name) + 1
                if not _is_valid_company_span(text, start_index, end_index):
                    continue
                raw.append({
                    "code": code,
                    "name": name,
                    "start": start_index,
                    "end": end_index,
                })
            # 시작 위치 오름차순, 길이 내림차순 정렬
            raw.sort(key=lambda x: (x["start"], -(x["end"] - x["start"])))
            # 겹치는 구간은 더 긴 매칭만 유지
            filtered: list[dict] = []
            for r in raw:
                if filtered and r["start"] <= filtered[-1]["end"]:
                    # 겹침: 더 긴 것으로 교체
                    if (r["end"] - r["start"]) > (filtered[-1]["end"] - filtered[-1]["start"]):
                        filtered[-1] = r
                else:
                    filtered.append(r)
            # 종목코드 기준 중복 제거 (같은 종목은 첫 등장만)
            seen: set[str] = set()
            result: list[dict] = []
            for r in filtered:
                if r["code"] not in seen:
                    seen.add(r["code"])
                    result.append(r)
            return result
        except Exception as e:
            logger.warning("기업명 추출 실패: %s", e)
            return []


def extract_companies(text: str) -> list[dict]:
    """편의 함수 — 싱글턴 인스턴스를 통해 추출."""
    return CompanyExtractor().extract(text)
