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
from typing import Optional

logger = logging.getLogger("sori.ner")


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
