# 2026-04-22 15:00 텔레그램에 전송됐으나 DB/JSON이 비어 있던 경우 — 로그로 복구
# 프로젝트 루트: py archive/tools/backfill_2026_04_22_from_tg_log.py
#
# 출처: 사용자 텔레그램(메인2 + 고위험2, HD한국조선 AI보류는 제외)

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from stock.backtest import record_recommendation  # noqa: E402

_REC_DATE = "2026-04-22"
_DAILY = _ROOT / "data" / "daily_recommendations.json"

# 텔래그램에 나온 진입가·구분(메인/고위험)
ITEMS: list[dict] = [
    {
        "stock_code": "010140_AL",
        "name": "삼성중공업",
        "theme": "조선_Eco선",
        "theme_diff": 7.1,
        "current_price": 31650,
        "trading_value": 830_400_000_000,
        "stock_diff": 4.6,
        "volume_ratio20": 3.13,
        "rsi": 72.86,
        "screen_score": 64.0,
        "catchup_gap": 0.0,
        "bucket": "main",
    },
    {
        "stock_code": "137950_AL",
        "name": "제이씨케미칼",
        "theme": "바이오_디젤/에탄올",
        "theme_diff": 9.2,
        "current_price": 4820,
        "trading_value": 45_400_000_000,
        "stock_diff": 10.4,
        "volume_ratio20": 2.34,
        "rsi": 33.63,
        "screen_score": 62.0,
        "catchup_gap": -1.2,
        "bucket": "main",
    },
    {
        "stock_code": "097230_AL",
        "name": "HJ중공업",
        "theme": "조선_Eco선",
        "theme_diff": 7.1,
        "current_price": 30450,
        "trading_value": 3_156_000_000_000,
        "stock_diff": 8.8,
        "volume_ratio20": 6.58,
        "rsi": 77.03,
        "screen_score": 58.0,
        "catchup_gap": 0.0,
        "bucket": "high_risk",
        "risk_warnings": ["RSI 76.8 과매수"],
    },
    {
        "stock_code": "007660_AL",
        "name": "이수페타시스",
        "theme": "PCB(인쇄회로기판)",
        "theme_diff": 6.0,
        "current_price": 161400,
        "trading_value": 1_974_800_000_000,
        "stock_diff": 20.4,
        "volume_ratio20": 7.05,
        "rsi": 83.14,
        "screen_score": 60.0,
        "catchup_gap": 0.0,
        "bucket": "high_risk",
        "risk_warnings": ["RSI 83.1 과매수", "당일 +20.4% 급등"],
    },
]


def _merge_json():
    store = {}
    if _DAILY.exists():
        try:
            store = json.loads(_DAILY.read_text(encoding="utf-8"))
        except Exception:
            store = {}
    if _REC_DATE in store and store[_REC_DATE].get("items"):
        print("JSON에 이미 2026-04-22 항목이 있음 — JSON 병합 스킵")
        return
    store[_REC_DATE] = {
        "created_at": "2026-04-22T15:12:00",
        "source": "backfill_2026_04_22_from_tg_log",
        "items": ITEMS,
    }
    _DAILY.parent.mkdir(parents=True, exist_ok=True)
    _DAILY.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    print("data/daily_recommendations.json 에 2026-04-22 병합 완료")


def main():
    _merge_json()
    ok = 0
    for s in ITEMS:
        if record_recommendation(s, rec_date=_REC_DATE):
            ok += 1
            print("DB OK", s["stock_code"], s["name"])
        else:
            print("DB FAIL", s.get("stock_code"))
    print(f"record_recommendation 성공 {ok}/{len(ITEMS)}")


if __name__ == "__main__":
    main()
