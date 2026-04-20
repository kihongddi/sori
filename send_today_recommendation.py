# send_today_recommendation.py
# 오늘치 오버나이트 추천을 수동으로 텔레그램에 전송
#
# 사용법:
#   py send_today_recommendation.py
#
# 스케줄러가 실행 안 됐거나 오류 났을 때 수동 트리거용

import asyncio
import logging
import sys
import os

# 프로젝트 루트를 sys.path에 추가
sys.path.insert(0, os.path.dirname(__file__))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)

logger = logging.getLogger("manual_send")


async def main():
    from news.scheduler import job_swing_recommendation
    logger.info("=== 오버나이트 추천 수동 전송 시작 ===")
    await job_swing_recommendation(None)
    logger.info("=== 전송 완료 ===")


if __name__ == "__main__":
    asyncio.run(main())
