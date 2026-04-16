# stock/backtest.py
# 간이 백테스트 — "추천 시점 대비 T+1 종가" 자동 검증
#
# 핵심: "내가 보기에 수익 날 것 같다"는 개발자의 감일 뿐.
# 추천 기록을 쌓고, 다음날 실제 결과를 자동 기록해서 전략을 객관적으로 검증.
#
# 사용 흐름:
#   1. 오후 3시 추천 시 → record_recommendation() 호출
#   2. 다음날 오후 → evaluate_yesterday() 호출 (자동 스케줄)
#   3. 텔레그램으로 성적표 전송

import sqlite3
import logging
from datetime import datetime, date, timedelta
from pathlib import Path

logger = logging.getLogger("sori.stock.backtest")

DB_PATH = Path(__file__).parent.parent / "data" / "backtest.db"


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS recommendations (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            rec_date       TEXT NOT NULL,
            stock_code     TEXT NOT NULL,
            stock_name     TEXT NOT NULL,
            theme          TEXT,
            bucket         TEXT,
            entry_price    REAL NOT NULL,
            target_pct_1   REAL DEFAULT 3.0,
            target_pct_2   REAL DEFAULT 5.0,
            stop_loss_pct  REAL DEFAULT -5.0,
            screen_score   REAL,
            catchup_gap    REAL,
            trading_value  INTEGER,
            t1_open        REAL,
            t1_high        REAL,
            t1_close       REAL,
            t1_return_pct  REAL,
            t1_hit_target1 INTEGER,
            t1_hit_target2 INTEGER,
            t1_hit_stop    INTEGER,
            evaluated      INTEGER DEFAULT 0,
            created_at     TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rec_date
        ON recommendations(rec_date DESC)
    """)
    conn.commit()
    return conn


def record_recommendation(stock: dict, rec_date: str = None):
    """
    추천 종목 기록. scheduler.py에서 추천 시 호출.
    stock: screener.py가 반환한 enriched dict
    """
    conn = _get_conn()
    try:
        if not rec_date:
            rec_date = date.today().isoformat()
        conn.execute(
            """INSERT INTO recommendations
            (rec_date, stock_code, stock_name, theme, bucket,
             entry_price, screen_score, catchup_gap, trading_value, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                rec_date,
                stock.get("stock_code", ""),
                stock.get("name", ""),
                stock.get("theme", ""),
                stock.get("bucket", "main"),
                stock.get("current_price") or stock.get("close_price", 0),
                stock.get("screen_score", 0),
                stock.get("catchup_gap", 0),
                stock.get("trading_value", 0),
                datetime.now().isoformat(),
            )
        )
        conn.commit()
    except Exception as e:
        logger.error("추천 기록 실패 (%s): %s", stock.get("stock_code"), e)
    finally:
        conn.close()


def evaluate_yesterday() -> list[dict]:
    """
    어제 추천 종목의 T+1 결과를 평가.
    다음날 시가/고가/종가를 가져와서 수익률 계산.
    """
    conn = _get_conn()
    try:
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        rows = conn.execute(
            "SELECT id, stock_code, stock_name, entry_price, bucket, theme "
            "FROM recommendations WHERE rec_date = ? AND evaluated = 0",
            (yesterday,)
        ).fetchall()

        if not rows:
            return []

        from stock.data import get_ohlcv
        results = []

        for row_id, code, name, entry, bucket, theme in rows:
            try:
                df = get_ohlcv(code, days=5)
                if df.empty or len(df) < 1:
                    continue

                latest = df.iloc[-1]
                t1_open  = float(latest["Open"])
                t1_high  = float(latest["High"])
                t1_close = float(latest["Close"])

                if entry <= 0:
                    continue

                t1_return = round((t1_close - entry) / entry * 100, 2)
                t1_max    = round((t1_high  - entry) / entry * 100, 2)
                hit_t1    = 1 if t1_max >= 3.0  else 0
                hit_t2    = 1 if t1_max >= 5.0  else 0
                hit_stop  = 1 if round((float(df.iloc[-1]["Low"]) - entry) / entry * 100, 2) <= -5.0 else 0

                conn.execute(
                    """UPDATE recommendations SET
                    t1_open=?, t1_high=?, t1_close=?, t1_return_pct=?,
                    t1_hit_target1=?, t1_hit_target2=?, t1_hit_stop=?, evaluated=1
                    WHERE id=?""",
                    (t1_open, t1_high, t1_close, t1_return, hit_t1, hit_t2, hit_stop, row_id)
                )

                results.append({
                    "code": code, "name": name, "bucket": bucket, "theme": theme,
                    "entry": entry, "t1_close": t1_close, "return_pct": t1_return,
                    "max_pct": t1_max, "hit_target1": hit_t1, "hit_stop": hit_stop,
                })

            except Exception as e:
                logger.warning("T+1 평가 실패 (%s): %s", code, e)

        conn.commit()
        return results

    except Exception as e:
        logger.error("백테스트 평가 실패: %s", e)
        return []
    finally:
        conn.close()


def get_report(days: int = 7) -> str:
    """최근 N일 성적표 생성."""
    conn = _get_conn()
    try:
        since = (date.today() - timedelta(days=days)).isoformat()
        rows = conn.execute(
            """SELECT stock_name, bucket, entry_price, t1_close, t1_return_pct,
                      t1_hit_target1, t1_hit_stop, theme, rec_date
            FROM recommendations
            WHERE rec_date >= ? AND evaluated = 1
            ORDER BY rec_date DESC""",
            (since,)
        ).fetchall()

        if not rows:
            return f"최근 {days}일간 평가 완료된 추천 기록이 없습니다."

        total = len(rows)
        wins  = sum(1 for r in rows if r[4] and r[4] > 0)
        losses = total - wins
        avg_return = sum(r[4] for r in rows if r[4]) / total if total else 0
        hit_t1 = sum(1 for r in rows if r[5])
        hit_stop = sum(1 for r in rows if r[6])

        lines = [
            f"📊 <b>백테스트 성적표 (최근 {days}일)</b>\n",
            f"전체 {total}건 | 승 {wins} | 패 {losses} | 승률 {wins/total*100:.0f}%",
            f"평균 수익률: {avg_return:+.2f}%",
            f"+3% 목표 도달: {hit_t1}건 ({hit_t1/total*100:.0f}%)",
            f"-5% 손절 터치: {hit_stop}건 ({hit_stop/total*100:.0f}%)",
            "",
            "<b>종목별 상세:</b>",
        ]

        for name, bucket, entry, close, ret, t1, stop, theme, dt in rows:
            icon = "✅" if ret and ret > 0 else "❌"
            tag  = f"[{bucket}]" if bucket else ""
            lines.append(f"  {icon} {dt} {tag} {name} | {entry:,.0f}→{close:,.0f} ({ret:+.1f}%)")

        return "\n".join(lines)

    except Exception as e:
        logger.error("성적표 생성 실패: %s", e)
        return "성적표 생성 중 오류 발생"
    finally:
        conn.close()
