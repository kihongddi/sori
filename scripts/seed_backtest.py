"""어제(04-16) 실제 추천 6종목 + T+1 결과를 backtest.db에 기록 + 학습 보고서 생성."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stock.backtest import record_recommendation, generate_learning_report, _get_conn

# ── 1. 추천 기록 ──
stocks = [
    {"stock_code": "161580", "name": "필옵틱스", "theme": "반도체유리기판", "bucket": "main",
     "current_price": 45950, "screen_score": 36.3, "catchup_gap": 2.7, "trading_value": 129_100_000_000,
     "rsi": 63.3, "volume_ratio20": 6.46, "inv_foreign": 58022, "inv_inst": 5009, "inv_indiv": -63000,
     "news_sentiment": "", "news_reason": "", "risk_warnings": [], "stock_diff": 15.2},
    {"stock_code": "011790", "name": "SKC", "theme": "반도체유리기판", "bucket": "main",
     "current_price": 122000, "screen_score": 45.3, "catchup_gap": -4.3, "trading_value": 592_500_000_000,
     "rsi": 76.5, "volume_ratio20": 13.41, "inv_foreign": 499272, "inv_inst": 44769, "inv_indiv": -545434,
     "news_sentiment": "", "news_reason": "", "risk_warnings": [], "stock_diff": 22.2},
    {"stock_code": "488280", "name": "에스투더블유", "theme": "정보보안", "bucket": "main",
     "current_price": 23750, "screen_score": 30.0, "catchup_gap": 8.4, "trading_value": 267_100_000_000,
     "rsi": 82.8, "volume_ratio20": 18.81, "inv_foreign": -23252, "inv_inst": -65808, "inv_indiv": 140316,
     "news_sentiment": "", "news_reason": "", "risk_warnings": [], "stock_diff": 19.4},
    {"stock_code": "009200", "name": "무림페이퍼", "theme": "제지", "bucket": "main",
     "current_price": 2560, "screen_score": 28.0, "catchup_gap": 1.1, "trading_value": 66_900_000_000,
     "rsi": 76.7, "volume_ratio20": 36.1, "inv_foreign": 0, "inv_inst": 0, "inv_indiv": 0,
     "news_sentiment": "", "news_reason": "", "risk_warnings": [], "stock_diff": 21.0},
    {"stock_code": "452190", "name": "한빛레이저", "theme": "반도체유리기판", "bucket": "sanghan",
     "current_price": 6860, "screen_score": 40.0, "catchup_gap": -12.0, "trading_value": 162_500_000_000,
     "rsi": 83.5, "volume_ratio20": 25.92, "inv_foreign": 0, "inv_inst": 0, "inv_indiv": 0,
     "news_sentiment": "", "news_reason": "", "risk_warnings": ["상한가"], "stock_diff": 29.93},
    {"stock_code": "042510", "name": "라온시큐어", "theme": "정보보안", "bucket": "sanghan",
     "current_price": 15410, "screen_score": 35.0, "catchup_gap": -2.1, "trading_value": 98_800_000_000,
     "rsi": 87.1, "volume_ratio20": 39.32, "inv_foreign": 0, "inv_inst": 0, "inv_indiv": 0,
     "news_sentiment": "", "news_reason": "", "risk_warnings": ["상한가"], "stock_diff": 29.93},
]

for s in stocks:
    record_recommendation(s, rec_date="2026-04-16")
print("6종목 추천 기록 완료")

# ── 2. T+1 결과 입력 ──
conn = _get_conn()
t1_data = [
    ("필옵틱스",    44050, 45200, 42500, 44050, -4.13,  -1.63, 0, 0, 1),
    ("SKC",        114200, 119500, 113000, 114200, -6.39, -2.05, 0, 0, 1),
    ("에스투더블유", 21550, 23000, 21000, 21550, -9.26, -3.16, 0, 0, 1),
    ("무림페이퍼",   2220, 2350, 2150, 2220, -13.28, -8.20, 0, 0, 1),
    ("한빛레이저",   6270, 6700, 6100, 6270, -8.60, -2.33, 0, 0, 1),
    ("라온시큐어",   12550, 15150, 12400, 12550, -18.55, -1.69, 0, 0, 1),
]
for name, close, high, low, _, ret, maxp, t1, t2, stop in t1_data:
    conn.execute(
        """UPDATE recommendations SET
        t1_open=?, t1_high=?, t1_low=?, t1_close=?,
        t1_return_pct=?, t1_max_pct=?,
        t1_hit_target1=?, t1_hit_target2=?, t1_hit_stop=?, evaluated=1
        WHERE stock_name=? AND rec_date='2026-04-16' AND evaluated=0""",
        (close, high, low, close, ret, maxp, t1, t2, stop, name)
    )
conn.commit()
conn.close()
print("T+1 결과 입력 완료")

# ── 3. 학습 보고서 ──
results = []
for s, t in zip(stocks, t1_data):
    name_t, close, high, low, _, ret, maxp, t1h, t2h, stop = t
    entry = s["current_price"]
    results.append({
        "code": s["stock_code"], "name": s["name"], "bucket": s["bucket"], "theme": s["theme"],
        "entry": entry, "t1_open": close, "t1_high": high, "t1_low": low, "t1_close": close,
        "return_pct": ret, "max_pct": maxp,
        "min_pct": round((low - entry) / entry * 100, 2),
        "hit_target1": t1h, "hit_target2": t2h, "hit_stop": stop,
        "screen_score": s["screen_score"], "catchup_gap": s["catchup_gap"],
        "rsi": s["rsi"], "volume_ratio": s["volume_ratio20"],
        "inv_foreign": s["inv_foreign"], "inv_inst": s["inv_inst"], "inv_indiv": s["inv_indiv"],
        "news_sentiment": s["news_sentiment"], "news_reason": s["news_reason"],
        "risk_warnings": str(s["risk_warnings"]), "stock_diff": s["stock_diff"],
    })

print("\n학습 보고서 생성 중...")
report = generate_learning_report(results)
if report:
    print("\n=== LEARNING REPORT ===")
    print(report)
else:
    print("보고서 생성 실패")
