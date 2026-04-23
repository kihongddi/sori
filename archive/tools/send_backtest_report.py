# 백테스트 성적표(get_report)를 텔레그램으로 수동 전송
# 프로젝트 루트: py archive/tools/send_backtest_report.py
#
# 인자(선택): py archive/tools/send_backtest_report.py 14   → 최근 14일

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
logger = logging.getLogger("send_backtest_report")


def main() -> None:
    days = 7
    if len(sys.argv) > 1:
        try:
            days = int(sys.argv[1])
        except ValueError:
            pass

    from stock.backtest import get_report, reprice_evaluated_recommendations
    from telegram_bot.sender import send_message, split_and_balance_html

    n = reprice_evaluated_recommendations()
    logger.info("기존 성적 T+1 기준가 재계산: %d건", n)

    report = get_report(days=days, as_of=None)
    if not report:
        logger.error("성적표 내용이 비어 있음")
        return

    intro = (
        f"📊 <b>백테스트 성적표 (수동·최근 {days}일)</b>\n"
        f"DB 재계산: <b>{n}건</b> (이미 있던 성적에 다음날 시가 기준 반영)\n"
        "기준: 추천 시각 진입가 → 익일 <b>시가</b> · "
        "+3%/-5%는 당일 고/저\n\n"
    )
    for chunk in split_and_balance_html(intro + report):
        send_message(chunk)
    logger.info("전송 완료 (총 %d자)", len(intro + report))


if __name__ == "__main__":
    main()
