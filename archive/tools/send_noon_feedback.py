# send_noon_feedback.py
# 12:00 정오 피드백(어제 추천 T+1)을 수동으로 텔레그램에 전송
#
# 사용법 (저장소 루트에서):
#   py archive/tools/send_noon_feedback.py

import asyncio
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("manual_noon")


async def main():
    from news.scheduler import job_noon_feedback

    logger.info("=== 12:00 정오 피드백 수동 전송 시작 ===")
    await job_noon_feedback(None)
    logger.info("=== 전송 완료 ===")


if __name__ == "__main__":
    asyncio.run(main())
