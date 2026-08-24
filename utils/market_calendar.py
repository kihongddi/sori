# utils/market_calendar.py
# 한국 거래일/휴장일 관리
#
# 원칙:
#   - 평일(월~금)이면서 공휴일이 아닌 날이 장 개장일
#   - data/holidays.json + holidays(KR) + KRX 추가 휴무(예: 5/1) 를 합집합으로 본다
#   - 매월 25일에 다음 달 공휴일 자동 업데이트

import json
import logging
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import holidays
import pytz

logger = logging.getLogger("sori.market_calendar")

_KST = pytz.timezone("Asia/Seoul")
_HOLIDAY_PATH = Path(__file__).resolve().parents[1] / "data" / "holidays.json"


def _load_all() -> dict:
    if _HOLIDAY_PATH.exists():
        try:
            data = json.loads(_HOLIDAY_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.warning("holidays.json 로드 실패: %s", e)
    return {}


def _save_all(data: dict):
    try:
        _HOLIDAY_PATH.parent.mkdir(parents=True, exist_ok=True)
        _HOLIDAY_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.error("holidays.json 저장 실패: %s", e)


def _kr_public_holiday_dates(year: int) -> set[str]:
    """holidays 패키지 기준 대한민국 법정/대체휴일 등."""
    kr = holidays.KR(years=year)
    return {d.strftime("%Y-%m-%d") for d in kr.keys()}


def _krx_extra_non_trading_dates(year: int) -> set[str]:
    """
    거래소 휴무이나 holidays(KR)에 빠져 있을 수 있는 날.
    근로자의 날과 연말 마지막 영업일은 KRX 비거래일이다.
    """
    public_holidays = _kr_public_holiday_dates(year)
    year_end = datetime(year, 12, 31)
    while year_end.weekday() >= 5 or year_end.strftime("%Y-%m-%d") in public_holidays:
        year_end -= timedelta(days=1)
    return {f"{year}-05-01", year_end.strftime("%Y-%m-%d")}


def _merged_calendar_dates(year: int, from_file: set[str] | None = None) -> set[str]:
    """파일 + 공휴일 패키지 + 거래소 추가 휴무."""
    f = set(from_file) if from_file is not None else set()
    return f | _kr_public_holiday_dates(year) | _krx_extra_non_trading_dates(year)


@lru_cache(maxsize=16)
def _get_holidays_cached(year: int) -> frozenset[str]:
    """파일을 쓰지 않고 연도별 휴장일을 계산해 메모리에 보관한다."""
    data = _load_all()
    return frozenset(_merged_calendar_dates(year, set(data.get(str(year), []))))


def get_holidays(year: int) -> set[str]:
    """해당 연도 휴장일 집합을 반환한다. 조회만으로 파일을 만들거나 고치지 않는다."""
    return set(_get_holidays_cached(year))


def is_market_day(d: datetime) -> bool:
    """평일(월~금)이고 공휴일이 아니면 True."""
    if d.weekday() >= 5:  # 토(5), 일(6)
        return False
    return d.strftime("%Y-%m-%d") not in get_holidays(d.year)


def is_tomorrow_market_day(today: datetime | None = None) -> bool:
    today = today or datetime.now(tz=_KST)
    tomorrow = today + timedelta(days=1)
    return is_market_day(tomorrow)


def update_year(year: int) -> list[str]:
    """기존 파일 연도 목록 ∪ holidays(KR) ∪ 거래소 추가 휴무 로 갱신·저장."""
    data = _load_all()
    key = str(year)
    prev = set(data.get(key, []))
    merged = sorted(_merged_calendar_dates(year, prev))
    data[key] = merged
    _save_all(data)
    _get_holidays_cached.cache_clear()
    logger.info("공휴일 갱신 완료: %s년 %d건", year, len(merged))
    return merged


def update_next_month(today: datetime | None = None) -> list[str]:
    """다음 달 공휴일을 미리 업데이트한다."""
    today = today or datetime.now(tz=_KST)
    if today.month == 12:
        year, month = today.year + 1, 1
    else:
        year, month = today.year, today.month + 1

    # 연도 단위로 전체 갱신 (holidays 패키지 효율)
    all_dates = update_year(year)
    next_month_dates = [d for d in all_dates if d.startswith(f"{year}-{month:02d}")]
    logger.info("다음 달(%d-%02d) 공휴일 %d건 업데이트", year, month, len(next_month_dates))
    return next_month_dates
