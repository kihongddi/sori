from datetime import datetime, timezone

from sqlalchemy import create_engine

from news import news_db


def test_utc_naive_now_has_no_tzinfo():
    now = news_db._utc_naive_now()
    assert now.tzinfo is None


def test_to_utc_naive_from_aware_kst():
    kst_dt = datetime(2026, 4, 24, 9, 0, 0, tzinfo=news_db._KST)
    out = news_db._to_utc_naive(kst_dt)
    assert out.tzinfo is None
    assert out.hour == 0
    assert out.minute == 0


def test_to_utc_naive_from_aware_utc():
    utc_dt = datetime(2026, 4, 24, 0, 0, 0, tzinfo=timezone.utc)
    out = news_db._to_utc_naive(utc_dt)
    assert out == datetime(2026, 4, 24, 0, 0, 0)


def test_to_utc_naive_treats_naive_as_kst():
    naive = datetime(2026, 4, 24, 9, 0, 0)
    out = news_db._to_utc_naive(naive)
    assert out == datetime(2026, 4, 24, 0, 0, 0)


def test_kst_day_start_utc_naive_maps_to_kst_midnight():
    out = news_db._kst_day_start_utc_naive()
    as_kst = out.replace(tzinfo=timezone.utc).astimezone(news_db._KST)
    assert as_kst.hour == 0
    assert as_kst.minute == 0
    assert as_kst.second == 0


def test_kst_since_utc_naive_keeps_kst_hour():
    out = news_db._kst_since_utc_naive(days_back=1, since_hour=15)
    as_kst = out.replace(tzinfo=timezone.utc).astimezone(news_db._KST)
    assert as_kst.hour == 15
    assert as_kst.minute == 0
    assert as_kst.second == 0


def test_search_company_news_rechecks_polluted_keywords(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'news.db'}")
    monkeypatch.setattr(news_db, "_engine", engine)

    def fake_extract(text_value):
        if "남성(004270)" in text_value:
            return [{"code": "004270", "name": "남성"}]
        return []

    monkeypatch.setattr("news.ner.extract_companies", fake_extract)
    news_db.save_news(
        "남성형 탈모 치료제 연구",
        "남성형 탈모를 치료하는 신약 연구",
        "test",
        "test:false",
        ["004270", "남성"],
    )
    news_db.save_news(
        "남성(004270), 신규 계약 체결",
        "남성(004270)이 공급 계약을 체결했다.",
        "test",
        "test:true",
        ["004270", "남성"],
    )

    results = news_db.search_company_news("004270", "남성", limit=5)

    assert len(results) == 1
    assert "신규 계약" in results[0]
    assert "탈모" not in results[0]


def test_mentions_company_requires_stock_context_for_short_korean_name(monkeypatch):
    def fake_extract(text_value):
        start = text_value.index("남성")
        return [{"code": "004270", "name": "남성", "start": start, "end": start + 1}]

    monkeypatch.setattr("news.ner.extract_companies", fake_extract)

    assert news_db._mentions_company("남성, 2분기 영업이익 흑자 전환", "004270", "남성")
    assert not news_db._mentions_company("자녀가 없는 남성도 대상에 포함", "004270", "남성")
    assert not news_db._mentions_company(
        "스파이 혐의 남성을 처형했다고 보도.\n다른 국가가 공급 계약 체결",
        "004270",
        "남성",
    )


def test_mentions_company_requires_explicit_code_for_short_latin_name(monkeypatch):
    def fake_extract(text_value):
        start = text_value.index("TP")
        return [{"code": "007980", "name": "TP", "start": start, "end": start + 1}]

    monkeypatch.setattr("news.ner.extract_companies", fake_extract)

    assert not news_db._mentions_company("목표주가 TP 60만원 유지", "007980", "TP")
    assert news_db._mentions_company("TP(007980), 공급 계약 공시", "007980", "TP")
