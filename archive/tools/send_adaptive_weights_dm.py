# -*- coding: utf-8 -*-
"""점수표 적응 가중치를 한글 DM으로 1회 전송."""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from stock.backtest import (
    get_adaptive_weight_adjustments,
    get_adaptive_weight_adjustments_by_days,
)
from stock.strategy_score import normalize_weights
from telegram_bot.sender import send_message


def _fmt(v: float) -> str:
    v = float(v)
    return f"{v:.3f} ({(v - 1.0) * 100:+.1f}%)"


def _delta(now_v: float, past_v: float) -> str:
    return f"{(float(now_v) - float(past_v)) * 100:+.1f}%p"


def main() -> None:
    w = get_adaptive_weight_adjustments()
    w7 = get_adaptive_weight_adjustments_by_days(7)
    nw = normalize_weights(w)
    msg = (
        "🧠 <b>[점수표 적응 가중치] 수동 재계산</b>\n"
        f"- 뉴스: {_fmt(w.get('news', 1.0))} | 최근7일 대비 {_delta(w.get('news', 1.0), w7.get('news', 1.0))}\n"
        f"- 수급: {_fmt(w.get('flow', 1.0))} | 최근7일 대비 {_delta(w.get('flow', 1.0), w7.get('flow', 1.0))}\n"
        f"- 퀀트: {_fmt(w.get('quant', 1.0))} | 최근7일 대비 {_delta(w.get('quant', 1.0), w7.get('quant', 1.0))}\n"
        f"- 테마: {_fmt(w.get('theme', 1.0))} | 최근7일 대비 {_delta(w.get('theme', 1.0), w7.get('theme', 1.0))}\n"
        f"- 학습 표본: 전체 {int(w.get('sample', 0))}건 / 최근7일 {int(w7.get('sample', 0))}건\n\n"
        "<b>[오늘 반영 정규화 가중치]</b>\n"
        f"- 뉴스 {nw.get('news', 0):.1f} / 수급 {nw.get('flow', 0):.1f} / "
        f"퀀트 {nw.get('quant', 0):.1f} / 테마 {nw.get('theme', 0):.1f}"
    )
    send_message(msg)


if __name__ == "__main__":
    main()

