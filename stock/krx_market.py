"""KRX 전 시장 명단·일봉. 키는 환경설정에서 읽고 새로 받은 조회 자료만 캐시한다."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from threading import RLock

import pandas as pd
import requests

from config import KRX_API_KEY
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.stock.krx_market")
_CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "market_history.json"
_LOCK = RLock()
_ENDPOINTS = {"KOSPI": ("stk_isu_base_info", "stk_bydd_trd"),
              "KOSDAQ": ("ksq_isu_base_info", "ksq_bydd_trd")}
_COLUMNS = ("Open", "High", "Low", "Close", "Volume", "Value")


class MarketDataError(RuntimeError):
    """전체 시장 자료의 누락·형식을 명시한다."""


def _number(value) -> float:
    try:
        number = float(str(value).replace(",", ""))
    except (ValueError, TypeError):
        raise MarketDataError("KRX 숫자 형식 오류") from None
    if not pd.notna(number) or not -float("inf") < number < float("inf"):
        raise MarketDataError("KRX 숫자가 유효하지 않습니다")
    return number


def _request(api: str, day: date) -> list[dict]:
    key = KRX_API_KEY
    if not key:
        raise MarketDataError("KRX_API_KEY 설정이 없습니다")
    for attempt in range(3):
        try:
            response = requests.get(
                "https://data-dbg.krx.co.kr/svc/apis/sto/" + api,
                params={"basDd": day.strftime("%Y%m%d")}, headers={"AUTH_KEY": key},
                timeout=20, allow_redirects=False)
            if response.status_code == 429:
                raise MarketDataError("KRX 호출 한도 도달 — 기존 복구 주기에서 다시 확인합니다")
            if response.status_code >= 500 and attempt < 2:
                time.sleep(attempt + 1)
                continue
            if response.status_code != 200:
                raise MarketDataError(f"KRX {api} HTTP {response.status_code}")
            payload = response.json()
            rows = payload.get("OutBlock_1") if isinstance(payload, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise MarketDataError(f"KRX {api} 응답 형식 오류")
            return rows
        except (requests.RequestException, ValueError) as error:
            if attempt == 2:
                raise MarketDataError(f"KRX {api} 조회 실패: {type(error).__name__}") from None
            time.sleep(attempt + 1)
    raise MarketDataError(f"KRX {api} 조회 실패")


def exclusion_reason(row: dict) -> str:
    """시총은 제한하지 않는다. 우선주·외국 기업 주식도 포함한다."""
    security = str(row.get("SECUGRP_NM") or "")
    name = str(row.get("ISU_ABBRV") or row.get("ISU_NM") or "")
    sector = str(row.get("SECT_TP_NM") or "").upper()
    if security not in {"주권", "외국주권", "주식예탁증권"}:
        return "excluded_security_type"
    if "SPAC" in sector or "스팩" in name or "기업인수목적" in name:
        return "excluded_spac"
    return ""


def get_universe(day: date) -> tuple[dict, dict]:
    members, excluded, market_counts, seen = {}, {}, {}, set()
    for market, (api, _) in _ENDPOINTS.items():
        rows = _request(api, day)
        if not rows:
            raise MarketDataError(f"{market} 명단 미공개: {day}")
        market_counts[market] = len(rows)
        for raw in rows:
            code = str(raw.get("ISU_SRT_CD") or "").strip()
            if len(code) != 6 or not code.isascii() or not code.isalnum() or raw.get("MKT_TP_NM") != market or code in seen:
                raise MarketDataError(f"{market} 종목 명단 형식 또는 중복 오류")
            seen.add(code)
            reason = exclusion_reason(raw)
            if reason:
                excluded[code] = reason
                continue
            members[code] = {
                "stock_code": code, "name": raw.get("ISU_ABBRV") or raw.get("ISU_NM"),
                "market": market, "share_kind": raw.get("KIND_STKCERT_TP_NM"),
                "listed_at": raw.get("LIST_DD"), "universe_date": day.isoformat(),
                "universe_source": "KRX", "security_type": raw.get("SECUGRP_NM"),
            }
    return members, {"listed": sum(market_counts.values()), "listed_by_market": market_counts,
                     "eligible": len(members), "excluded": excluded}


def _daily_rows(day: date) -> dict:
    result, counts = {}, []
    for market, (_, api) in _ENDPOINTS.items():
        rows = _request(api, day)
        counts.append(len(rows))
        for row in rows:
            if row.get("BAS_DD") != day.strftime("%Y%m%d"):
                raise MarketDataError("KRX 일봉 기준일 불일치")
            code = str(row.get("ISU_CD") or "").strip()
            if len(code) != 6 or code in result:
                raise MarketDataError("KRX 일봉 종목코드 중복 또는 형식 오류")
            values = [_number(row[k]) for k in (
                "TDD_OPNPRC", "TDD_HGPRC", "TDD_LWPRC", "TDD_CLSPRC", "ACC_TRDVOL", "ACC_TRDVAL")]
            # 거래정지 종목 등의 0은 유지하며 추천 가능 여부는 별도로 판단한다.
            result[code] = values
    if any(counts) and not all(counts):
        raise MarketDataError(f"KRX 한쪽 시장 일봉 누락: {day}")
    return result


def _save_cache(payload: dict) -> None:
    _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=_CACHE_PATH.parent,
                                         prefix=".market_history.", delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, _CACHE_PATH)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def get_history(as_of: date, *, bars: int = 90) -> tuple[dict[str, pd.DataFrame], dict]:
    """전 시장 일봉을 날짜별 두 요청으로 받는다. 기존 날짜는 한 번 읽어 재사용한다."""
    if not 2 <= bars <= 90:
        raise ValueError("현재 운영 지표의 자료 범위는 2~90봉입니다")
    with _LOCK:
        payload = {"version": 1, "days": {}}
        if _CACHE_PATH.exists():
            try:
                payload = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
                if payload.get("version") != 1 or not isinstance(payload.get("days"), dict):
                    raise ValueError()
            except (OSError, ValueError, TypeError):
                raise MarketDataError("시장 차트 캐시 읽기 실패 — 기존 파일을 보존합니다") from None
        cache = payload["days"]
        selected, downloaded = {}, 0
        cursor = as_of
        # 주말/휴일과 당일 미공개가 있어도 이전 실제 데이터 날짜를 찾는다.
        for _ in range(bars * 3 + 14):
            if cursor.weekday() < 5:
                key = cursor.isoformat()
                rows = cache.get(key)
                if rows is None and is_market_day(cursor):
                    rows = _daily_rows(cursor)
                    if rows:
                        cache[key] = rows
                        downloaded += 1
                        if downloaded % 10 == 0:
                            _save_cache(payload)
                            logger.info("전 시장 차트 준비: %d/%d거래일", len(selected) + 1, bars)
                if rows:
                    selected[key] = rows
                    if len(selected) == bars:
                        break
            cursor -= timedelta(days=1)
        if not selected:
            raise MarketDataError("KRX 전 시장 일봉이 없습니다")
        if len(selected) < bars:
            raise MarketDataError(f"전 시장 공통 차트 부족: {len(selected)}/{bars}")
        # 새 조회 캐시만 최근 90일로 교체한다. 추천·성과·체결 원장은 접근하지 않는다.
        payload["days"] = {day: cache[day] for day in sorted(cache)[-90:]}
        if downloaded:
            _save_cache(payload)
        records = {}
        for day, rows in sorted(selected.items()):
            for code, values in rows.items():
                records.setdefault(code, []).append((day, *values))
        frames = {}
        for code, rows in records.items():
            frame = pd.DataFrame(rows, columns=("Date", *_COLUMNS)).set_index("Date")
            frame.index = pd.to_datetime(frame.index)
            frames[code] = frame
        return frames, {"history_end": max(selected), "history_start": min(selected),
                        "history_days": len(selected), "downloaded_days": downloaded,
                        "history_source": "KRX regular-session raw daily bars"}
