"""추천 DB 기준: 전날 종가 매수 → 다음 거래일 시초가 매도 통계."""
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from stock.data import get_ohlcv, _norm_stk_cd


def next_weekday(d: date) -> date:
    nd = d + timedelta(days=1)
    while nd.weekday() >= 5:
        nd += timedelta(days=1)
    return nd


def t1_open_pct(rec: dict) -> float | None:
    code = _norm_stk_cd(rec["stock_code"])
    entry = float(rec["entry_price"] or 0)
    if entry <= 0:
        return None
    rd = date.fromisoformat(str(rec["rec_date"])[:10])
    ed = next_weekday(rd)
    df = get_ohlcv(code, days=30)
    if df.empty:
        return None
    for idx, row in df.iterrows():
        try:
            if idx.date() == ed:
                o = float(row["Open"])
                if o > 0:
                    return round((o - entry) / entry * 100, 2)
        except Exception:
            continue
    return None


def report(subset: list, label: str) -> None:
    ok = [x for x in subset if x["open_pct"] is not None]
    if not ok:
        print(f"{label}: no data")
        return
    n = len(ok)
    win = sum(1 for x in ok if x["open_pct"] > 0)
    pcts = [x["open_pct"] for x in ok]
    avg = sum(pcts) / n
    med = sorted(pcts)[n // 2]
    print(f"=== {label} (시초가 매도, n={n}) ===")
    print(f"  시초가>진입가: {win}/{n} = {100*win/n:.1f}%")
    print(f"  평균 {avg:.2f}% / 중앙 {med:.2f}%")
    print(f"  +3% 이상: {sum(1 for p in pcts if p >= 3)}/{n}")
    print(f"  -3% 이하: {sum(1 for p in pcts if p <= -3)}/{n}")
    print()


def main() -> None:
    db = Path(__file__).resolve().parents[2] / "data" / "backtest.db"
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute(
        "select id, rec_date, stock_code, stock_name, stock_diff, entry_price, "
        "evaluated, t1_close from recommendations order by rec_date, id"
    )]

    for r in rows:
        r["open_pct"] = t1_open_pct(r)

    day_up = [r for r in rows if (r["stock_diff"] or 0) > 0]
    day_down = [r for r in rows if (r["stock_diff"] or 0) <= 0]

    report(day_up, "당일 상승 stock_diff>0")
    report(day_down, "당일 하락/보합")
    report(rows, "전체")

    comp = []
    for x in day_up:
        if x["open_pct"] is None or x["evaluated"] != 1 or not x["t1_close"]:
            continue
        entry = float(x["entry_price"])
        close_pct = round((x["t1_close"] - entry) / entry * 100, 2)
        comp.append((x["open_pct"], close_pct))
    if comp:
        o_win = sum(1 for o, _ in comp if o > 0)
        c_win = sum(1 for _, c in comp if c > 0)
        print(
            f"=== 당일상승 비교 (채점 {len(comp)}건): "
            f"시초 플러스 {100*o_win/len(comp):.1f}% | 09~10종가 {100*c_win/len(comp):.1f}% ==="
        )

    print("=== 당일등락 구간별 시초 플러스율 ===")
    for lo, hi in [(0, 5), (5, 10), (10, 15), (15, 999)]:
        sub = [
            x for x in day_up
            if x["open_pct"] is not None and lo <= (x["stock_diff"] or 0) < hi
        ]
        if not sub:
            continue
        w = sum(1 for x in sub if x["open_pct"] > 0)
        avg = sum(x["open_pct"] for x in sub) / len(sub)
        print(f"  {lo}~{hi}%: n={len(sub)} win={100*w/len(sub):.0f}% avg={avg:.2f}%")

    print("=== 당일상승 샘플 (최근) ===")
    for x in [r for r in day_up if r["open_pct"] is not None][-12:]:
        print(
            f"  {x['rec_date']} sd={x['stock_diff']:+.1f}% open={x['open_pct']:+.2f}%"
        )


if __name__ == "__main__":
    main()
