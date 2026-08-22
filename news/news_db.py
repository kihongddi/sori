# news/news_db.py
# 뉴스 RAG 저장소 — 로컬 SQLite 전용
#
# SQLite: FTS5 전문 검색

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List

from sqlalchemy import create_engine, Column, Integer, Text, DateTime, text
from sqlalchemy.orm import declarative_base, Session

logger = logging.getLogger("sori.news.news_db")

Base = declarative_base()
_KST = timezone(timedelta(hours=9))


def _utc_naive_now() -> datetime:
    """UTC aware now를 DB 비교용 naive UTC로 변환."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_utc_naive(dt: datetime) -> datetime:
    """
    datetime을 DB 기준(naive UTC)으로 통일한다.
    - aware: UTC 변환 후 tz 제거
    - naive: KST로 간주해 UTC naive로 변환
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_KST)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _kst_day_start_utc_naive() -> datetime:
    """KST 오늘 00:00 경계를 UTC naive로 반환."""
    now_kst = datetime.now(timezone.utc).astimezone(_KST)
    start_kst = now_kst.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_kst.astimezone(timezone.utc).replace(tzinfo=None)


def _kst_since_utc_naive(days_back: int, since_hour: int) -> datetime:
    """KST 기준 N일 전 since_hour 경계를 UTC naive로 반환."""
    now_kst = datetime.now(timezone.utc).astimezone(_KST)
    base_kst = (now_kst - timedelta(days=days_back)).replace(
        hour=since_hour, minute=0, second=0, microsecond=0
    )
    return base_kst.astimezone(timezone.utc).replace(tzinfo=None)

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

    db_path = Path(__file__).parent.parent / "data" / "news.db"
    db_path.parent.mkdir(exist_ok=True)
    _engine = create_engine(f"sqlite:///{db_path}", echo=False)
    logger.info("SQLite 연결: %s", db_path)

    return _engine

# ─────────────────────────────────────────
# 초기화
# ─────────────────────────────────────────

def _init_db():
    """테이블 생성 (프로세스당 1회)."""
    engine = _get_engine()
    Base.metadata.create_all(engine)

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


# ─────────────────────────────────────────
# 공개 함수
# ─────────────────────────────────────────

def save_news(title: str, body: str = "", source: str = "", url: str = "", keywords: list[str] = None) -> int:
    """뉴스 저장. 중복 URL은 무시."""
    _init_db()
    engine = _get_engine()
    kw_str = json.dumps(keywords or [], ensure_ascii=False)
    now = _utc_naive_now()

    with Session(engine) as session:
        try:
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
    반환: 성공 저장 건수 (FTS5 포함).
    """
    if not items:
        return 0

    _init_db()
    engine = _get_engine()
    now = _utc_naive_now()

    with Session(engine) as session:
        try:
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


def search_news(query: str, limit: int = 5, until_dt: datetime | None = None) -> list[str]:
    """뉴스 검색. SQLite FTS5 우선, 실패 시 LIKE 폴백.

    until_dt가 주어지면 해당 시각(UTC, naive로 변환) 이전 뉴스만 조회한다.
    """
    if not query or not query.strip():
        return []
    _init_db()
    engine = _get_engine()

    cutoff = None
    if until_dt is not None:
        cutoff = _to_utc_naive(until_dt)

    with Session(engine) as session:
        try:
            clean = re.sub(r"[^\w\s가-힣]", "", query.strip())
            words = [w.replace('"', '""') for w in clean.split() if w]
            if not words:
                return []
            fts_match = " OR ".join(words)
            if cutoff is None:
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
            else:
                rows = session.execute(
                    text("""
                        SELECT n.title, n.body, n.collected_at
                        FROM news_fts f
                        JOIN news n ON f.rowid = n.id
                        WHERE news_fts MATCH :match
                          AND n.collected_at <= :cutoff
                        ORDER BY n.collected_at DESC
                        LIMIT :limit
                    """),
                    {"match": fts_match, "cutoff": cutoff, "limit": limit},
                ).fetchall()

            if not rows:
                like_q = f"%{query}%"
                if cutoff is None:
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
                else:
                    rows = session.execute(
                        text("""
                            SELECT title, body, collected_at
                            FROM news
                            WHERE (title LIKE :q OR body LIKE :q OR keywords LIKE :q)
                              AND collected_at <= :cutoff
                            ORDER BY collected_at DESC
                            LIMIT :limit
                        """),
                        {"q": like_q, "cutoff": cutoff, "limit": limit},
                    ).fetchall()

            results = []
            for title, body, ts in rows:
                snippet = body[:100] if body else ""
                results.append(f"[{str(ts)[:10]}] {title} — {snippet}")
            return results
        except Exception as e:
            logger.error("뉴스 검색 실패: %s", e)
            return []


_STOCK_CONTEXT_RE = re.compile(
    r"주가|주식|종목|특징주|관련주|테마주|치료주|대장주|코스피|코스닥|상한가|하한가|급등|급락|"
    r"증권|투자의견|목표가|실적|매출|영업이익|순이익|수주|공급|계약|"
    r"공시|배당|유상증자|무상증자|상장|거래정지|신고가|시가총액|외국인|기관"
)


def _is_ambiguous_company_name(name: str) -> bool:
    compact = re.sub(r"[^0-9A-Za-z가-힣]", "", str(name or ""))
    if re.fullmatch(r"[A-Za-z]{1,3}", compact):
        return True
    return bool(compact) and len(compact) <= 2


def _mentions_company(text_value: str, stock_code: str = "", stock_name: str = "") -> bool:
    """저장된 키워드 대신 원문을 다시 읽어 특정 상장사를 확인한다."""
    body = str(text_value or "")
    code_digits = re.sub(r"\D", "", str(stock_code or ""))[-6:]
    code = code_digits.zfill(6) if code_digits else ""
    if code and re.search(rf"(?<!\d){re.escape(code)}(?!\d)", body):
        return True
    try:
        from news.ner import extract_companies

        companies = extract_companies(body)
    except Exception:
        return False
    name = str(stock_name or "").strip()
    matched = [
        item
        for item in companies
        if (
            code and str(item.get("code") or "").zfill(6) == code
        ) or (
            name and str(item.get("name") or "").strip() == name
        )
    ]
    if not matched:
        return False
    if not _is_ambiguous_company_name(name):
        return True
    if re.fullmatch(r"[A-Za-z]{1,3}", re.sub(r"[^A-Za-z]", "", name)):
        return False
    for item in matched:
        match_start = max(0, int(item.get("start", 0)))
        match_end = min(len(body), int(item.get("end", 0)) + 1)
        sentence_start = max(body.rfind(mark, 0, match_start) for mark in ("\n", ".", "!", "?", "。")) + 1
        sentence_ends = [body.find(mark, match_end) for mark in ("\n", ".", "!", "?", "。")]
        sentence_ends = [position for position in sentence_ends if position >= 0]
        sentence_end = min(sentence_ends) if sentence_ends else len(body)
        if _STOCK_CONTEXT_RE.search(body[sentence_start:sentence_end]):
            return True
    return False


def search_company_news(
    stock_code: str,
    stock_name: str,
    limit: int = 5,
    until_dt: datetime | None = None,
) -> list[str]:
    """본문에 해당 회사가 실제로 언급된 뉴스만 반환한다.

    과거 keywords에는 짧은 종목명이 일반 단어 안에서 잡힌 기록이 있으므로
    FTS는 후보 탐색에만 사용하고 최종 결과는 현재 NER 경계 규칙으로 재검증한다.
    """
    name = str(stock_name or "").strip()
    code_digits = re.sub(r"\D", "", str(stock_code or ""))[-6:]
    code = code_digits.zfill(6) if code_digits else ""
    if not name and not code:
        return []
    _init_db()
    engine = _get_engine()
    cutoff = _to_utc_naive(until_dt) if until_dt is not None else None
    terms = []
    if name:
        terms.append(f'"{name.replace(chr(34), chr(34) * 2)}"')
    if code:
        terms.append(f'"{code}"')
    match = " OR ".join(terms)
    scan_limit = max(50, min(500, max(1, int(limit)) * 20))

    with Session(engine) as session:
        try:
            cutoff_clause = " AND n.collected_at <= :cutoff" if cutoff is not None else ""
            params = {"match": match, "scan_limit": scan_limit}
            if cutoff is not None:
                params["cutoff"] = cutoff
            rows = session.execute(
                text(
                    "SELECT n.title, n.body, n.collected_at "
                    "FROM news_fts f JOIN news n ON f.rowid = n.id "
                    "WHERE news_fts MATCH :match"
                    + cutoff_clause
                    + " ORDER BY n.collected_at DESC LIMIT :scan_limit"
                ),
                params,
            ).fetchall()
            if not rows and name:
                like_params = {"query": f"%{name}%", "scan_limit": scan_limit}
                if cutoff is not None:
                    like_params["cutoff"] = cutoff
                rows = session.execute(
                    text(
                        "SELECT title, body, collected_at FROM news "
                        "WHERE (title LIKE :query OR body LIKE :query)"
                        + (" AND collected_at <= :cutoff" if cutoff is not None else "")
                        + " ORDER BY collected_at DESC LIMIT :scan_limit"
                    ),
                    like_params,
                ).fetchall()

            results = []
            for title, body, ts in rows:
                full_text = f"{title or ''}\n{body or ''}"
                if not _mentions_company(full_text, code, name):
                    continue
                results.append(f"[{str(ts)[:10]}] {title} — {(body or '')[:100]}")
                if len(results) >= max(1, int(limit)):
                    break
            return results
        except Exception as e:
            logger.error("종목 뉴스 정밀 검색 실패: %s", e)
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
    since = _kst_day_start_utc_naive()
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


def get_news_since(days_back: int = 1, limit: int = 200, since_hour: int = 0) -> list[dict]:
    """N일 전부터 현재까지 수집된 뉴스."""
    _init_db()
    engine = _get_engine()
    since = _kst_since_utc_naive(days_back, since_hour)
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
    """FTS5 재구축."""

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
