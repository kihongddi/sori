# news/news_db.py
# 뉴스 RAG 저장소 — SQLite FTS5 전문 검색
#
# FTS5: LIKE '%keyword%' 대비 10~100배 빠름 (인덱스 기반 토큰 매칭)
# 뉴스 1만건 이상에서도 ms 단위 검색 가능
#
# 동작 방식:
#   1. save_news() → news 테이블 + news_fts 가상 테이블 동시 저장
#   2. search_news() → FTS5 MATCH 쿼리로 관련 뉴스 검색
#   3. analyzer.py / scheduler.py에서 결과를 AI 프롬프트에 주입

import sqlite3
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger("sori.news.news_db")

DB_PATH = Path(__file__).parent.parent / "data" / "news.db"


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)

    # 원본 테이블
    conn.execute("""
        CREATE TABLE IF NOT EXISTS news (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            title        TEXT NOT NULL,
            body         TEXT,
            source       TEXT,
            url          TEXT UNIQUE,
            keywords     TEXT,
            collected_at TEXT
        )
    """)

    # FTS5 가상 테이블 (전문 검색용)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS news_fts USING fts5(
            title, body, keywords,
            content='news',
            content_rowid='id',
            tokenize='unicode61'
        )
    """)

    # collected_at 인덱스 (최신순 정렬 가속)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_news_collected_at
        ON news(collected_at DESC)
    """)

    conn.commit()
    return conn


def save_news(title: str, body: str = "", source: str = "", url: str = "", keywords: list[str] = None) -> int:
    """
    뉴스 저장. 중복 URL은 무시.
    news 테이블 + news_fts 동시 업데이트.
    """
    conn = _get_conn()
    try:
        kw_str = json.dumps(keywords or [], ensure_ascii=False)
        cur = conn.execute(
            "INSERT OR IGNORE INTO news (title, body, source, url, keywords, collected_at) VALUES (?,?,?,?,?,?)",
            (title, body, source, url, kw_str, datetime.now().isoformat())
        )
        if cur.lastrowid and cur.lastrowid > 0:
            # FTS5 인덱스에도 추가
            conn.execute(
                "INSERT INTO news_fts (rowid, title, body, keywords) VALUES (?,?,?,?)",
                (cur.lastrowid, title, body, kw_str)
            )
        conn.commit()
        return cur.lastrowid
    except Exception as e:
        logger.error("뉴스 저장 실패: %s", e)
        return -1
    finally:
        conn.close()


def search_news(query: str, limit: int = 5) -> list[str]:
    """
    FTS5 전문 검색. LIKE 대비 10~100배 빠름.
    종목명/테마명으로 관련 뉴스 제목+본문 스니펫 반환.
    """
    if not query or not query.strip():
        return []
    conn = _get_conn()
    try:
        # FTS5 MATCH 쿼리 — 토큰 기반 매칭
        fts_query = query.strip().replace('"', '""')
        rows = conn.execute(
            """
            SELECT n.title, n.body, n.collected_at
            FROM news_fts f
            JOIN news n ON f.rowid = n.id
            WHERE news_fts MATCH ?
            ORDER BY n.collected_at DESC
            LIMIT ?
            """,
            (f'"{fts_query}"', limit)
        ).fetchall()

        # FTS5 결과 없으면 기존 LIKE 폴백 (기존 데이터 호환)
        if not rows:
            rows = conn.execute(
                """
                SELECT title, body, collected_at
                FROM news
                WHERE title LIKE ? OR body LIKE ? OR keywords LIKE ?
                ORDER BY collected_at DESC
                LIMIT ?
                """,
                (f"%{query}%", f"%{query}%", f"%{query}%", limit)
            ).fetchall()

        results = []
        for title, body, ts in rows:
            snippet = body[:100] if body else ""
            results.append(f"[{ts[:10]}] {title} — {snippet}")
        return results
    except Exception as e:
        logger.error("뉴스 검색 실패: %s", e)
        return []
    finally:
        conn.close()


def get_recent_news(limit: int = 20) -> list[dict]:
    """최근 뉴스 목록 반환 (스케줄러/브리핑용)."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT title, source, url, collected_at FROM news ORDER BY collected_at DESC LIMIT ?",
            (limit,)
        ).fetchall()
        return [{"title": r[0], "source": r[1], "url": r[2], "at": r[3]} for r in rows]
    except Exception as e:
        logger.error("최근 뉴스 조회 실패: %s", e)
        return []
    finally:
        conn.close()


def get_today_news(limit: int = 100) -> list[dict]:
    """오늘 수집된 뉴스 전체 (오후 3시 추천용)."""
    conn = _get_conn()
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        rows = conn.execute(
            "SELECT title, body, source, keywords, collected_at FROM news WHERE collected_at >= ? ORDER BY collected_at DESC LIMIT ?",
            (today, limit)
        ).fetchall()
        return [{"title": r[0], "body": r[1], "source": r[2], "keywords": r[3], "at": r[4]} for r in rows]
    except Exception as e:
        logger.error("오늘 뉴스 조회 실패: %s", e)
        return []
    finally:
        conn.close()


def get_news_since(days_back: int = 1, limit: int = 200) -> list[dict]:
    """N일 전부터 현재까지 수집된 뉴스 (월요일 주말 뉴스 조회용)."""
    conn = _get_conn()
    try:
        since = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
        rows = conn.execute(
            "SELECT title, body, source, keywords, collected_at FROM news WHERE collected_at >= ? ORDER BY collected_at DESC LIMIT ?",
            (since, limit)
        ).fetchall()
        return [{"title": r[0], "body": r[1], "source": r[2], "keywords": r[3], "at": r[4]} for r in rows]
    except Exception as e:
        logger.error("뉴스 조회 실패 (since %d days): %s", days_back, e)
        return []
    finally:
        conn.close()


def get_news_count() -> int:
    """전체 뉴스 수 (모니터링용)."""
    conn = _get_conn()
    try:
        return conn.execute("SELECT COUNT(*) FROM news").fetchone()[0]
    except Exception:
        return 0
    finally:
        conn.close()


def rebuild_fts():
    """기존 news 데이터로 FTS5 인덱스 재구축 (마이그레이션용, 1회 실행)."""
    conn = _get_conn()
    try:
        conn.execute("DELETE FROM news_fts")
        conn.execute("INSERT INTO news_fts (rowid, title, body, keywords) SELECT id, title, body, keywords FROM news")
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM news").fetchone()[0]
        logger.info("FTS5 재구축 완료: %d건", count)
        return count
    except Exception as e:
        logger.error("FTS5 재구축 실패: %s", e)
        return -1
    finally:
        conn.close()
