"""수동 1회 실행: 15:00 오버나이트 추천 (텔레그램 + daily_recommendations.json + backtest.db)."""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)


async def main() -> None:
    from news.scheduler import job_swing_recommendation

    await job_swing_recommendation(None)  # context 미사용


if __name__ == "__main__":
    asyncio.run(main())
