# stock/backtest.py
# 백테스트 + 학습 — T+1 검증 + AI 학습 보고서
#
# 핵심: "내가 보기에 수익 날 것 같다"는 개발자의 감일 뿐.
# 추천 기록을 쌓고, 다음날 실제 결과를 자동 기록해서 전략을 객관적으로 검증.
# 검증 결과를 AI가 분석해서 학습 보고서를 남기고, 다음 추천에 반영.
#
# 사용 흐름:
#   1. 오후 3시 추천 시 → record_recommendation() 호출 (스크리너 컨텍스트 전체 저장)
#   2. 다음날 16:00 → evaluate_yesterday() → generate_learning_report()
#   3. 학습 보고서 → learning_reports 테이블에 누적
#   4. 다음날 15:00 추천 시 → get_recent_learnings() → AI 프롬프트에 주입

import sqlite3
import json
import logging
from datetime import datetime, date, timedelta
from pathlib import Path
import threading

logger = logging.getLogger("sori.stock.backtest")

DB_PATH = Path(__file__).parent.parent / "data" / "backtest.db"
_db_init_lock = threading.Lock()
_db_initialized = False


def _init_db():
    """테이블/인덱스/마이그레이션 초기화는 프로세스당 1회."""
    global _db_initialized
    if _db_initialized:
        return
    with _db_init_lock:
        if _db_initialized:
            return
        DB_PATH.parent.mkdir(exist_ok=True)
        conn = sqlite3.connect(DB_PATH)
        try:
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
                    rsi            REAL,
                    volume_ratio   REAL,
                    inv_foreign    INTEGER,
                    inv_inst       INTEGER,
                    inv_indiv      INTEGER,
                    news_issues    TEXT,
                    risk_warnings  TEXT,
                    stock_diff     REAL,
                    t1_open        REAL,
                    t1_high        REAL,
                    t1_low         REAL,
                    t1_close       REAL,
                    t1_return_pct  REAL,
                    t1_max_pct     REAL,
                    t1_hit_target1 INTEGER,
                    t1_hit_target2 INTEGER,
                    t1_hit_stop    INTEGER,
                    evaluated      INTEGER DEFAULT 0,
                    created_at     TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS learning_reports (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_date TEXT NOT NULL UNIQUE,
                    total       INTEGER,
                    wins        INTEGER,
                    losses      INTEGER,
                    avg_return   REAL,
                    win_rate     REAL,
                    report_text TEXT NOT NULL,
                    key_lessons TEXT,
                    created_at  TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_date ON recommendations(rec_date DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lr_date ON learning_reports(report_date DESC)")

            # ── 마이그레이션: 기존 DB에 새 컬럼 추가 ──
            existing = {row[1] for row in conn.execute("PRAGMA table_info(recommendations)").fetchall()}
            new_cols = {
                "rsi":            "REAL DEFAULT 0",
                "volume_ratio":   "REAL DEFAULT 0",
                "inv_foreign":    "INTEGER DEFAULT 0",
                "inv_inst":       "INTEGER DEFAULT 0",
                "inv_indiv":      "INTEGER DEFAULT 0",
                "news_issues":    "TEXT DEFAULT '[]'",
                "risk_warnings":  "TEXT DEFAULT '[]'",
                "stock_diff":     "REAL DEFAULT 0",
                "t1_low":         "REAL",
                "t1_max_pct":     "REAL",
            }
            for col, typedef in new_cols.items():
                if col not in existing:
                    conn.execute(f"ALTER TABLE recommendations ADD COLUMN {col} {typedef}")
            conn.commit()
            _db_initialized = True
        finally:
            conn.close()


def _get_conn() -> sqlite3.Connection:
    _init_db()
    return sqlite3.connect(DB_PATH)


def record_recommendation(stock: dict, rec_date: str = None):
    """
    추천 종목 기록. scheduler.py에서 추천 시 호출.
    stock: screener.py가 반환한 enriched dict — 스크리너 컨텍스트 전체 저장.
    """
    conn = _get_conn()
    try:
        if not rec_date:
            rec_date = date.today().isoformat()
        conn.execute(
            """INSERT INTO recommendations
            (rec_date, stock_code, stock_name, theme, bucket,
             entry_price, screen_score, catchup_gap, trading_value,
             rsi, volume_ratio, inv_foreign, inv_inst, inv_indiv,
             news_issues, risk_warnings, stock_diff,
             created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                stock.get("rsi", 0),
                stock.get("volume_ratio20", 0),
                stock.get("inv_foreign", 0),
                stock.get("inv_inst", 0),
                stock.get("inv_indiv", 0),
                json.dumps(stock.get("news_issues", []), ensure_ascii=False),
                json.dumps(stock.get("risk_warnings", []), ensure_ascii=False),
                stock.get("stock_diff", 0),
                datetime.now().isoformat(),
            )
        )
        conn.commit()
    except Exception as e:
        logger.error("추천 기록 실패 (%s): %s", stock.get("stock_code"), e)
    finally:
        conn.close()


def evaluate_yesterday(days_back: int = 1) -> list[dict]:
    """
    어제(또는 지정일) 추천 종목의 T+1 결과를 평가.
    다음날 시가/고가/저가/종가를 가져와서 수익률 계산.
    스크리너 컨텍스트(RSI, 수급 등)도 함께 반환 → 학습 보고서용.
    """
    conn = _get_conn()
    try:
        target = (date.today() - timedelta(days=days_back)).isoformat()
        rows = conn.execute(
            """SELECT id, stock_code, stock_name, entry_price, bucket, theme,
                      screen_score, catchup_gap, rsi, volume_ratio,
                      inv_foreign, inv_inst, inv_indiv,
                      news_issues, risk_warnings, stock_diff
            FROM recommendations WHERE rec_date = ? AND evaluated = 0""",
            (target,)
        ).fetchall()

        if not rows:
            return []

        from stock.data import get_ohlcv
        results = []

        for row in rows:
            (row_id, code, name, entry, bucket, theme,
             score, gap, rsi, vr,
             inv_f, inv_i, inv_d,
             news_issues, risk_warn, stock_diff) = row
            try:
                df = get_ohlcv(code, days=5)
                if df.empty or len(df) < 1:
                    continue

                latest = df.iloc[-1]
                t1_open  = float(latest["Open"])
                t1_high  = float(latest["High"])
                t1_low   = float(latest["Low"])
                t1_close = float(latest["Close"])

                if entry <= 0:
                    continue

                t1_return = round((t1_close - entry) / entry * 100, 2)
                t1_max    = round((t1_high  - entry) / entry * 100, 2)
                t1_min    = round((t1_low   - entry) / entry * 100, 2)
                hit_t1    = 1 if t1_max >= 3.0 else 0
                hit_t2    = 1 if t1_max >= 5.0 else 0
                hit_stop  = 1 if t1_min <= -5.0 else 0

                conn.execute(
                    """UPDATE recommendations SET
                    t1_open=?, t1_high=?, t1_low=?, t1_close=?,
                    t1_return_pct=?, t1_max_pct=?,
                    t1_hit_target1=?, t1_hit_target2=?, t1_hit_stop=?, evaluated=1
                    WHERE id=?""",
                    (t1_open, t1_high, t1_low, t1_close,
                     t1_return, t1_max, hit_t1, hit_t2, hit_stop, row_id)
                )

                results.append({
                    "code": code, "name": name, "bucket": bucket, "theme": theme,
                    "entry": entry, "t1_open": t1_open, "t1_high": t1_high,
                    "t1_low": t1_low, "t1_close": t1_close,
                    "return_pct": t1_return, "max_pct": t1_max, "min_pct": t1_min,
                    "hit_target1": hit_t1, "hit_target2": hit_t2, "hit_stop": hit_stop,
                    # 스크리너 컨텍스트 (학습용)
                    "screen_score": score, "catchup_gap": gap,
                    "rsi": rsi, "volume_ratio": vr,
                    "inv_foreign": inv_f, "inv_inst": inv_i, "inv_indiv": inv_d,
                    "news_issues": json.loads(news_issues) if news_issues else [],
                    "risk_warnings": risk_warn, "stock_diff": stock_diff,
                    "rec_date": target,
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


def generate_learning_report(results: list[dict]) -> str | None:
    """
    백테스트 결과를 AI가 분석해서 학습 보고서 생성.
    - 왜 맞았고 왜 틀렸는지
    - 어떤 필터/지표가 유효했는지
    - 다음에 고칠 점
    """
    if not results:
        return None

    from news.summarizer import call_ai

    # 결과 데이터를 텍스트로 정리
    stock_details = []
    for r in results:
        icon = "O" if r["return_pct"] > 0 else "X"
        warnings = r.get("risk_warnings", "[]")
        issues = r.get('news_issues', [])
        issues_str = ', '.join(issues) if issues else '없음'
        stock_details.append(
            f"[{icon}] {r['name']} ({r['theme']}) [{r['bucket']}]\n"
            f"  진입가 {r['entry']:,.0f} -> T+1종가 {r['t1_close']:,.0f} ({r['return_pct']:+.2f}%)\n"
            f"  T+1 고가 {r['t1_high']:,.0f}({r['max_pct']:+.1f}%) / 저가 {r['t1_low']:,.0f}({r['min_pct']:+.1f}%)\n"
            f"  스크리너: score={r['screen_score']}, RSI={r['rsi']}, "
            f"거래량배율={r['volume_ratio']}x, catch-up gap={r['catchup_gap']}\n"
            f"  수급: 외국인={r['inv_foreign']:+,} 기관={r['inv_inst']:+,} 개인={r['inv_indiv']:+,}\n"
            f"  뉴스 이슈: {issues_str}\n"
            f"  당일등락: {r.get('stock_diff',0):+.1f}% / 경고: {warnings}\n"
            f"  목표1(+3%) {'도달' if r['hit_target1'] else '미달'} / 손절(-5%) {'터치' if r['hit_stop'] else '안전'}"
        )

    total = len(results)
    wins  = sum(1 for r in results if r["return_pct"] > 0)
    avg_ret = sum(r["return_pct"] for r in results) / total

    # 최근 학습 보고서 가져와서 AI에게 같이 줌 (연속 학습)
    prev_lessons = get_recent_learnings(days=7)
    prev_context = ""
    if prev_lessons:
        prev_context = f"\n\n## 최근 7일간 학습 교훈 (누적)\n{prev_lessons}\n"

    prompt = f"""아래는 어제 SORI 오버나이트 스윙 추천의 T+1 백테스트 결과이다.

## 성적 요약
전체 {total}건 | 승 {wins} | 패 {total - wins} | 승률 {wins/total*100:.0f}% | 평균수익률 {avg_ret:+.2f}%

## 종목별 상세 (스크리너 데이터 포함)
{chr(10).join(stock_details)}
{prev_context}
## 분석 지침

아래 항목을 반드시 포함해서 학습 보고서를 작성해라.

1. **승패 원인 분석** — 각 종목이 왜 올랐거나 왜 빠졌는지. RSI/수급/뉴스/당일등락률 등 어떤 요인이 결정적이었는지.

2. **필터 유효성 검증** — 현재 스크리너 필터들(수급, RSI, MA5, 거래량, 뉴스)이 이 결과에서 유효했는지. 필터를 통과한 종목 중 손실이 났으면 필터가 뭘 놓쳤는지.

3. **패턴 발견** — 성공/실패 종목에서 공통되는 패턴이 있는지. 예: "당일 +10% 이상이면 다음날 90% 확률로 하락" 같은.

4. **다음에 고칠 점** (구체적 제안 3가지 이내) — "RSI 기준을 70으로 낮춰라", "거래량 배율 3배 이상만 통과시켜라" 같은 숫자가 포함된 구체적 제안.

5. **핵심 교훈 한 줄** — 이번 백테스트에서 가장 중요한 교훈 한 문장.

한국어로 작성. 군더더기 없이."""

    report = call_ai(
        "너는 주식 오버나이트 스윙 전략을 백테스트하는 퀀트 애널리스트야. 데이터 기반으로만 판단해.",
        prompt,
        max_tokens=2000,
    )

    if not report:
        logger.warning("학습 보고서 AI 응답 없음")
        return None

    # 핵심 교훈 추출 — "고칠 점"과 "핵심 교훈" 섹션의 본문까지 수집
    key_lessons = ""
    capturing = False
    for line in report.split("\n"):
        if "고칠 점" in line or "핵심 교훈" in line:
            capturing = True
            key_lessons += line + "\n"
        elif capturing:
            if line.strip() and not line.startswith("###") and not line.startswith("## "):
                key_lessons += line + "\n"
            elif line.startswith("###") or line.startswith("## "):
                # 다음 섹션 시작 → "핵심 교훈"이면 계속, 아니면 중단
                if "핵심 교훈" in line:
                    key_lessons += line + "\n"
                else:
                    capturing = False

    # DB 저장
    conn = _get_conn()
    try:
        report_date = results[0].get("rec_date") if results else (date.today() - timedelta(days=1)).isoformat()
        conn.execute(
            """INSERT OR REPLACE INTO learning_reports
            (report_date, total, wins, losses, avg_return, win_rate,
             report_text, key_lessons, created_at)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                report_date, total, wins, total - wins,
                round(avg_ret, 2), round(wins / total * 100, 1),
                report, key_lessons,
                datetime.now().isoformat(),
            )
        )
        conn.commit()
    except Exception as e:
        logger.error("학습 보고서 저장 실패: %s", e)
    finally:
        conn.close()

    logger.info("학습 보고서 생성 완료 (%s): %d건, 승률 %.0f%%", yesterday, total, wins/total*100)
    return report


def get_recent_learnings(days: int = 7) -> str:
    """
    최근 N일간 학습 보고서의 핵심 교훈 모음.
    스크리너/AI 프롬프트에 주입해서 과거 실수를 반복하지 않도록.
    """
    conn = _get_conn()
    try:
        since = (date.today() - timedelta(days=days)).isoformat()
        rows = conn.execute(
            """SELECT report_date, wins, losses, avg_return, win_rate, key_lessons
            FROM learning_reports
            WHERE report_date >= ?
            ORDER BY report_date DESC
            LIMIT 7""",
            (since,)
        ).fetchall()

        if not rows:
            return ""

        lines = []
        for dt, wins, losses, avg_ret, wr, lessons in rows:
            lines.append(
                f"[{dt}] {wins}승 {losses}패 (승률{wr:.0f}%, 평균{avg_ret:+.1f}%)"
            )
            if lessons:
                for line in lessons.strip().split("\n"):
                    if line.strip():
                        lines.append(f"  {line.strip()}")
        return "\n".join(lines)

    except Exception as e:
        logger.error("학습 교훈 조회 실패: %s", e)
        return ""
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
            return f"최근 {days}일 이내에 평가 완료된 추천 기록이 없습니다. (보통 추천 다음날 12:00에 평가됩니다)"

        total = len(rows)
        wins  = sum(1 for r in rows if r[4] and r[4] > 0)
        losses = total - wins
        avg_return = sum(r[4] for r in rows if r[4]) / total if total else 0
        hit_t1 = sum(1 for r in rows if r[5])
        hit_stop = sum(1 for r in rows if r[6])

        lines = [
            f"📊 <b>백테스트 성적표 (최근 {days}일 이내 평가 완료)</b>\n",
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


def get_recommendations_by_date(dt: date) -> list[dict]:
    """특정 날짜의 추천 종목 목록 조회."""
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT stock_name, theme FROM recommendations WHERE rec_date = ?",
            (dt.isoformat(),)
        ).fetchall()
        return [{"name": r[0], "theme": r[1] or ""} for r in rows]
    except Exception:
        return []
    finally:
        conn.close()
