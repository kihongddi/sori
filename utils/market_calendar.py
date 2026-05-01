# utils/market_calendar.py
# 한국 장 개장일/휴장일 관리
#
# 원칙:
#   - 평일(월~금)이면서 공휴일이 아닌 날이 장 개장일
#   - data/holidays.json + holidays(KR) + KRX 추가 휴무(예: 5/1) 를 합집합으로 본다
#   - 매월 말일(25일)에 다음 달 공휴일 자동 업데이트
#   - 전날 저녁(20:00)에 "내일 휴장일" 알람 발송

import json
import logging
from datetime import datetime, timedelta, time
from pathlib import Path

import holidays
import pytz

logger = logging.getLogger("sori.market_calendar")

_KST = pytz.timezone("Asia/Seoul")
_HOLIDAY_PATH = Path("data/holidays.json")

# 시장 구간 타입 상수
MARKET_PRE_NXT = "MARKET_PRE_NXT"
MARKET_MAIN_KRX_NXT = "MARKET_MAIN_KRX_NXT"
MARKET_AFTER_NXT = "MARKET_AFTER_NXT"
MARKET_BREAK = "MARKET_BREAK"
MARKET_CLOSED = "MARKET_CLOSED"


def _load_all() -> dict:
    if _HOLIDAY_PATH.exists():
        try:
            return json.loads(_HOLIDAY_PATH.read_text(encoding="utf-8"))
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
    근로자의 날(5/1)은 통상 KRX 비거래일이다.
    """
    return {f"{year}-05-01"}


def _merged_calendar_dates(year: int, from_file: set[str] | None = None) -> set[str]:
    """파일 + 공휴일 패키지 + 거래소 추가 휴무."""
    f = set(from_file) if from_file is not None else set()
    return f | _kr_public_holiday_dates(year) | _krx_extra_non_trading_dates(year)


def get_holidays(year: int) -> set[str]:
    """해당 연도 휴무일(YYYY-MM-DD) 집합. 파일이 비어 있어도 패키지·거래소 휴무와 합친다."""
    data = _load_all()
    key = str(year)
    if key not in data:
        logger.info("공휴일 데이터 없음 — 자동 생성·병합: %s년", year)
        return set(update_year(year))
    return _merged_calendar_dates(year, set(data.get(key, [])))


def is_market_day(d: datetime) -> bool:
    """평일(월~금)이고 공휴일이 아니면 True."""
    if d.weekday() >= 5:  # 토(5), 일(6)
        return False
    return d.strftime("%Y-%m-%d") not in get_holidays(d.year)


def get_current_market_type(now: datetime | None = None) -> str:
    """
    현재 시각의 시장 구간 반환.

    구간 정의 (KST):
      - 08:00 ~ 08:49: MARKET_PRE_NXT
      - 08:50 ~ 08:59: MARKET_BREAK
      - 09:00 ~ 15:19: MARKET_MAIN_KRX_NXT
      - 15:20 ~ 15:30: MARKET_BREAK
      - 15:31 ~ 20:00: MARKET_AFTER_NXT
      - 그 외: MARKET_CLOSED

    휴장일(주말/공휴일)은 시간과 무관하게 MARKET_CLOSED.
    """
    now = now or datetime.now(tz=_KST)
    if now.tzinfo is None:
        now = _KST.localize(now)
    else:
        now = now.astimezone(_KST)

    if not is_market_day(now):
        return MARKET_CLOSED

    cur = now.time()

    if time(8, 0) <= cur <= time(8, 49, 59):
        return MARKET_PRE_NXT
    if time(8, 50) <= cur <= time(8, 59, 59):
        return MARKET_BREAK
    if time(9, 0) <= cur <= time(15, 19, 59):
        return MARKET_MAIN_KRX_NXT
    if time(15, 20) <= cur <= time(15, 30, 59):
        return MARKET_BREAK
    if time(15, 31) <= cur <= time(20, 0):
        return MARKET_AFTER_NXT
    return MARKET_CLOSED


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
    logger.info("공휴일 갱신 완료: %s년 %d건", year, len(merged))
    return merged


def update_next_month(today: datetime | None = None) -> list[str]:
    """다음 달 공휴일만 미리 업데이트 (매월 말일 실행)."""
    today = today or datetime.now(tz=_KST)
    next_month = today + timedelta(days=32)
    next_month = next_month.replace(day=1)
    year, month = next_month.year, next_month.month

    # 연도 단위로 전체 갱신 (holidays 패키지 효율)
    all_dates = update_year(year)
    next_month_dates = [d for d in all_dates if d.startswith(f"{year}-{month:02d}")]
    logger.info("다음 달(%d-%02d) 공휴일 %d건 업데이트", year, month, len(next_month_dates))
    return next_month_dates
