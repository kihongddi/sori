# news/news_db.py
# 뉴스 RAG 저장소 — SQLite(원문 보관) + FAISS(벡터 검색)
# 참고: worldmonitor 뉴스 피드 분류 구조, hermes-agent FTS5 세션 메모리
#
# 동작 방식:
#   1. 뉴스 수집 시 → save_news()로 DB 저장 + 벡터 임베딩
#   2. 종목 분석 시 → search_news(종목명)로 관련 뉴스 검색
#   3. analyzer.py에서 검색 결과를 AI 프롬프트에 주입

import sqlite3
import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("sori.news.news_db")

DB_PATH = Path(__file__).parent.parent / "data" / "news.db"


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS news (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            title     TEXT NOT NULL,
            body      TEXT,
            source    TEXT,
            url       TEXT UNIQUE,
            keywords  TEXT,
            collected_at TEXT
        )
    """)
    conn.commit()
    return conn


def save_news(title: str, body: str = "", source: str = "", url: str = "", keywords: list[str] = None) -> int:
    """
    뉴스 저장. 중복 URL은 무시.
    keywords: 관련 종목/테마 키워드 리스트 (예: ["삼성전자", "반도체"])
    """
    conn = _get_conn()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO news (title, body, source, url, keywords, collected_at) VALUES (?,?,?,?,?,?)",
            (title, body, source, url, json.dumps(keywords or [], ensure_ascii=False),
             datetime.now().isoformat())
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
    키워드 기반 뉴스 검색 (SQLite FTS 방식 — FAISS는 추후 추가).
    종목명/테마명으로 관련 뉴스 제목 반환.
    """
    conn = _get_conn()
    try:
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
