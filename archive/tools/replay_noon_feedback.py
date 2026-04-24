# replay_noon_feedback.py
# JSON 진입가 반영 → T+1 재계산 → 12:00 피드백(상세·학습) 텔레그램 재전송
#
# 사용 (저장소 루트):
#   py archive/tools/replay_noon_feedback.py --date 2026-04-23
#   py archive/tools/replay_noon_feedback.py   # 기본: KST 기준 전 거래일 추천일

import argparse
import asyncio
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("replay_noon")

try:
    import pytz

    _KST = pytz.timezone("Asia/Seoul")
except Exception:
    _KST = None


def _default_rec_date() -> str:
    if _KST is None:
        return (date.today() - timedelta(days=1)).isoformat()
    from datetime import datetime

    t = datetime.now(tz=_KST).date()
    # 주말이면 가장 가까운 금요일 추천일이 아니라 "어제" 캘린더일(작업용)
    return (t - timedelta(days=1)).isoformat()


async def main():
    p = argparse.ArgumentParser(description="JSON·DB 정리 후 정오 피드백 재전송")
    p.add_argument(
        "--date",
        type=str,
        default=None,
        help="추천일 YYYY-MM-DD (기본: 어제 KST)",
    )
    p.add_argument(
        "--no-extras",
        action="store_true",
        help="적응 가중치·테마 블록 생략 (상세+학습만)",
    )
    args = p.parse_args()
    iso = (args.date or _default_rec_date()).strip()

    from stock.backtest import merge_json_into_db_recommendations, reprice_evaluated_recommendations
    from news.scheduler import resend_noon_feedback_for_rec_date

    logger.info("=== 정오 피드백 재생: rec_date=%s ===", iso)
    m = await asyncio.get_event_loop().run_in_executor(
        None, lambda: merge_json_into_db_recommendations(iso)
    )
    logger.info("merge_json: %s", m)
    n = await asyncio.get_event_loop().run_in_executor(
        None, lambda: reprice_evaluated_recommendations(rec_date_eq=iso)
    )
    logger.info("reprice_evaluated: %d건", n)
    ok = await resend_noon_feedback_for_rec_date(
        iso, include_extras=not args.no_extras
    )
    logger.info("=== 완료 ok=%s ===", ok)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
