# news/news_db.py
# 뉴스 RAG 저장소 — SQLite / PostgreSQL 겸용
#
# SQLite: FTS5 전문 검색
# PostgreSQL: ILIKE 검색 (Railway 공용 DB)

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import List

from sqlalchemy import (
    create_engine, Column, Integer, Text, String, DateTime,
    text, inspect, event,
)
from sqlalchemy.orm import declarative_base, Session
from sqlalchemy.dialects.postgresql import insert as pg_insert

from config import DATABASE_URL

logger = logging.getLogger("sori.news.news_db")

Base = declarative_base()

# ─────────────────────────────────────────
# 모델
# ─────────────────────────────────────────

class News(Base):
    __tablename__ = "news"
    id = Column(Integer, primary_key=True)
    title = Column(Text, nullable=False)
    body = Column(Text)
    source = Column(Text)
    url = Column(Text, unique=True)
    keywords = Column(Text)
    collected_at = Column(DateTime, default=datetime.utcnow)

# ─────────────────────────────────────────
# 엔진 생성
# ─────────────────────────────────────────

_engine = None

def _get_engine():
    global _engine
    if _engine is not None:
        return _engine

    if DATABASE_URL:
        # PostgreSQL (Railway) — psycopg2 사용
        url = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://")
        _engine = create_engine(url, pool_pre_ping=True, echo=False)
        logger.info("PostgreSQL 연결: %s...", DATABASE_URL[:30])
    else:
        # SQLite (로컬 fallback)
        db_path = Path(__file__).parent.parent / "data" / "news.db"
        db_path.parent.mkdir(exist_ok=True)
        _engine = create_engine(f"sqlite:///{db_path}", echo=False)
        logger.info("SQLite 연결: %s", db_path)

    return _engine


def _is_postgres() -> bool:
    return DATABASE_URL is not None and DATABASE_URL.startswith("postgresql")


# ─────────────────────────────────────────
# 초기화
# ─────────────────────────────────────────

def _init_db():
    """테이블 생성 (프로세스당 1회)."""
    engine = _get_engine()
    Base.metadata.create_all(engine)

    # SQLite 전용: FTS5 가상 테이블
    if not _is_postgres():
        with engine.connect() as conn:
            conn.execute(text("""
                CREATE VIRTUAL TABLE IF NOT EXISTS news_fts USING fts5(
                    title, body, keywords,
                    content='news',
                    content_rowid='id',
                    tokenize='unicode61'
                )
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_news_collected_at
                ON news(collected_at DESC)
            """))
            conn.commit()

    # PostgreSQL 전용: collected_at 인덱스
    if _is_postgres():
        with engine.connect() as conn:
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_news_collected_at
                ON news(collected_at DESC)
            """))
            conn.commit()


# ─────────────────────────────────────────
# 공개 함수
# ─────────────────────────────────────────

def save_news(title: str, body: str = "", source: str = "", url: str = "", keywords: list[str] = None) -> int:
    """뉴스 저장. 중복 URL은 무시."""
    _init_db()
    engine = _get_engine()
    kw_str = json.dumps(keywords or [], ensure_ascii=False)
    now = datetime.utcnow()

    with Session(engine) as session:
        try:
            if _is_postgres():
                # PostgreSQL: ON CONFLICT DO NOTHING + RETURNING id
                result = session.execute(
                    text("""
                        INSERT INTO news (title, body, source, url, keywords, collected_at)
                        VALUES (:title, :body, :source, :url, :keywords, :collected_at)
                        ON CONFLICT (url) DO NOTHING
                        RETURNING id
                    """),
                    {
                        "title": title, "body": body, "source": source,
                        "url": url, "keywords": kw_str, "collected_at": now,
                    },
                )
                row = result.fetchone()
                session.commit()
                return row[0] if row else -1
            else:
                # SQLite: INSERT OR IGNORE
                result = session.execute(
                    text("""
                        INSERT OR IGNORE INTO news (title, body, source, url, keywords, collected_at)
                        VALUES (:title, :body, :source, :url, :keywords, :collected_at)
                    """),
                    {
                        "title": title, "body": body, "source": source,
                        "url": url, "keywords": kw_str, "collected_at": now.isoformat(),
                    },
                )
                last_id = result.lastrowid
                if last_id and last_id > 0:
                    # FTS5 인덱스에도 추가
                    session.execute(
                        text("INSERT INTO news_fts (rowid, title, body, keywords) VALUES (:rowid, :title, :body, :keywords)"),
                        {"rowid": last_id, "title": title, "body": body, "keywords": kw_str},
                    )
                session.commit()
                return last_id or -1
        except Exception as e:
            logger.error("뉴스 저장 실패: %s", e)
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert("news_db.save_news 실패", e, traceback.format_exc())
            except Exception:
                pass
            return -1


def save_news_batch(items: list[dict]) -> int:
    """
    뉴스 배치 저장. 중복 URL은 무시.
    SQLite: 단일 트랜잭션 내 반복 INSERT (executemany는 FTS5 rowid 추적 어려움).
    PostgreSQL: multi-row INSERT + ON CONFLICT DO NOTHING.
    반환: 성공 저장 건수 (FTS5 포함).
    """
    if not items:
        return 0

    _init_db()
    engine = _get_engine()
    now = datetime.utcnow()

    with Session(engine) as session:
        try:
            if _is_postgres():
                # PostgreSQL: multi-row INSERT + ON CONFLICT
                from sqlalchemy.dialects.postgresql import insert as pg_insert
                stmt = pg_insert(News).values([
                    {
                        "title": it["title"][:200],
                        "body": it.get("body", ""),
                        "source": it.get("source", ""),
                        "url": it["url"],
                        "keywords": json.dumps(it.get("keywords", []), ensure_ascii=False),
                        "collected_at": now,
                    }
                    for it in items
                ])
                stmt = stmt.on_conflict_do_nothing(index_elements=["url"])
                result = session.execute(stmt)
                session.commit()
                return result.rowcount
            else:
                # SQLite: 단일 트랜잭션으로 개별 INSERT + FTS5 동기화
                count = 0
                for it in items:
                    result = session.execute(
                        text("""
                            INSERT OR IGNORE INTO news (title, body, source, url, keywords, collected_at)
                            VALUES (:title, :body, :source, :url, :keywords, :collected_at)
                        """),
                        {
                            "title": it["title"][:200],
                            "body": it.get("body", ""),
                            "source": it.get("source", ""),
                            "url": it["url"],
                            "keywords": json.dumps(it.get("keywords", []), ensure_ascii=False),
                            "collected_at": now.isoformat(),
                        },
                    )
                    last_id = result.lastrowid
                    if last_id and last_id > 0:
                        session.execute(
                            text("INSERT INTO news_fts (rowid, title, body, keywords) VALUES (:rowid, :title, :body, :keywords)"),
                            {
                                "rowid": last_id,
                                "title": it["title"][:200],
                                "body": it.get("body", ""),
                                "keywords": json.dumps(it.get("keywords", []), ensure_ascii=False),
                            },
                        )
                        count += 1
                session.commit()
                return count
        except Exception as e:
            session.rollback()
            logger.error("뉴스 배치 저장 실패: %s", e)
            try:
                import traceback
                from telegram_bot.sender import send_error_alert
                send_error_alert("news_db.save_news_batch 실패", e, traceback.format_exc())
            except Exception:
                pass
            return 0


def search_news(query: str, limit: int = 5) -> list[str]:
    """뉴스 검색. PostgreSQL: ILIKE, SQLite: FTS5."""
    if not query or not query.strip():
        return []
    _init_db()
    engine = _get_engine()

    with Session(engine) as session:
        try:
            if _is_postgres():
                # PostgreSQL: ILIKE + OR
                words = query.strip().split()
                conditions = []
                params = {"limit": limit}
                for i, word in enumerate(words):
                    key = f"w{i}"
                    params[key] = f"%{word}%"
                    conditions.append(
                        f"(title ILIKE :{key} OR body ILIKE :{key} OR keywords ILIKE :{key})"
                    )
                where_clause = " AND ".join(conditions)
                sql = text(f"""
                    SELECT title, body, collected_at::text
                    FROM news
                    WHERE {where_clause}
                    ORDER BY collected_at DESC
                    LIMIT :limit
                """)
                rows = session.execute(sql, params).fetchall()
            else:
                # SQLite: FTS5 MATCH
                # 특수문자 제거 (/, -, . 등 FTS5 문법 오류 방지)
                clean = re.sub(r"[^\w\s가-힣]", "", query.strip())
                words = [w.replace('"', '""') for w in clean.split() if w]
                if not words:
                    return []
                fts_match = " OR ".join(words)
                rows = session.execute(
                    text("""
                        SELECT n.title, n.body, n.collected_at
                        FROM news_fts f
                        JOIN news n ON f.rowid = n.id
                        WHERE news_fts MATCH :match
                        ORDER BY n.collected_at DESC
                        LIMIT :limit
                    """),
                    {"match": fts_match, "limit": limit},
                ).fetchall()

                # FTS5 결과 없으면 LIKE 폰백
                if not rows:
                    like_q = f"%{query}%"
                    rows = session.execute(
                        text("""
                            SELECT title, body, collected_at
                            FROM news
                            WHERE title LIKE :q OR body LIKE :q OR keywords LIKE :q
                            ORDER BY collected_at DESC
                            LIMIT :limit
                        """),
                        {"q": like_q, "limit": limit},
                    ).fetchall()

            results = []
            for title, body, ts in rows:
                snippet = body[:100] if body else ""
                results.append(f"[{str(ts)[:10]}] {title} — {snippet}")
            return results
        except Exception as e:
            logger.error("뉴스 검색 실패: %s", e)
            return []


def get_recent_news(limit: int = 20) -> list[dict]:
    """최근 뉴스 목록."""
    _init_db()
    engine = _get_engine()
    with Session(engine) as session:
        rows = session.execute(
            text("SELECT title, source, url, collected_at FROM news ORDER BY collected_at DESC LIMIT :limit"),
            {"limit": limit},
        ).fetchall()
        return [{"title": r[0], "source": r[1], "url": r[2], "at": str(r[3])} for r in rows]


def get_today_news(limit: int = 100) -> list[dict]:
    """오늘 수집된 뉴스."""
    _init_db()
    engine = _get_engine()
    today = datetime.now().strftime("%Y-%m-%d")
    with Session(engine) as session:
        rows = session.execute(
            text("""
                SELECT title, body, source, keywords, collected_at
                FROM news WHERE collected_at >= :today
                ORDER BY collected_at DESC LIMIT :limit
            """),
            {"today": today, "limit": limit},
        ).fetchall()
        return [{"title": r[0], "body": r[1], "source": r[2], "keywords": r[3], "at": str(r[4])} for r in rows]


def get_news_since(days_back: int = 1, limit: int = 200, since_hour: int = 0) -> list[dict]:
    """N일 전부터 현재까지 수집된 뉴스."""
    _init_db()
    engine = _get_engine()
    base = datetime.now() - timedelta(days=days_back)
    since = base.replace(hour=since_hour, minute=0, second=0, microsecond=0)
    with Session(engine) as session:
        rows = session.execute(
            text("""
                SELECT title, body, source, keywords, collected_at
                FROM news WHERE collected_at >= :since
                ORDER BY collected_at DESC LIMIT :limit
            """),
            {"since": since, "limit": limit},
        ).fetchall()
        return [{"title": r[0], "body": r[1], "source": r[2], "keywords": r[3], "at": str(r[4])} for r in rows]


def get_news_count() -> int:
    """전체 뉴스 수."""
    _init_db()
    engine = _get_engine()
    with Session(engine) as session:
        result = session.execute(text("SELECT COUNT(*) FROM news")).scalar()
        return result or 0


def rebuild_fts() -> int:
    """FTS5 재구축 (SQLite only). PostgreSQL에서는 no-op."""
    if _is_postgres():
        logger.info("PostgreSQL에서는 FTS5 재구축이 필요 없습니다.")
        return get_news_count()

    _init_db()
    engine = _get_engine()
    with Session(engine) as session:
        session.execute(text("DELETE FROM news_fts"))
        session.execute(text("""
            INSERT INTO news_fts (rowid, title, body, keywords)
            SELECT id, title, body, keywords FROM news
        """))
        session.commit()
        count = session.execute(text("SELECT COUNT(*) FROM news")).scalar()
        logger.info("FTS5 재구축 완료: %d건", count)
        return count or -1
