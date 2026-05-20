"""theme_mapper 구성종목 수집·확장·폴백."""

from stock import theme_mapper as tm


def _theme(code: str, name: str, diff: float = 5.0, rank: int = 1) -> dict:
    return {
        "keyword_idx": code,
        "keyword": name,
        "diff": diff,
        "score": 1.0,
        "rank": rank,
        "_source": "kiwoom",
    }


def test_get_top_theme_stocks_naver_fallback_when_kiwoom_empty(monkeypatch):
    themes = [_theme("T1", "셋톱박스")]

    monkeypatch.setattr(tm, "get_theme_stocks", lambda _c: [])
    monkeypatch.setattr(tm, "_naver_idx_for_keyword", lambda _k: 99)
    monkeypatch.setattr(
        tm,
        "_theme_stocks_naver",
        lambda idx: [{"code": "078890", "name": "가온그룹", "change_pct": 5.0}] if idx == 99 else [],
    )
    monkeypatch.setattr(tm, "get_rising_themes", lambda *a, **k: themes)

    out = tm.get_top_theme_stocks(top_themes=1, themes=themes, min_candidates=1)
    assert len(out) == 1
    assert out[0]["stock_code"] == "078890"
    assert out[0]["theme"] == "셋톱박스"


def test_get_top_theme_stocks_expands_when_below_min_candidates(monkeypatch):
    call_limits: list[int] = []

    def fake_rising(min_diff: float = 3.0, limit: int = 10):
        call_limits.append(limit)
        if limit <= 5:
            return [_theme("A", "테마A", rank=1)]
        return [
            _theme("A", "테마A", rank=1),
            _theme("B", "테마B", rank=2),
            _theme("C", "테마C", rank=3),
        ]

    def fake_stocks(code: str):
        if code == "A":
            return [{"code": "000001", "name": "원", "change_pct": 1.0}]
        if code == "B":
            return [{"code": "000002", "name": "투", "change_pct": 2.0}]
        if code == "C":
            return [{"code": "000003", "name": "쓰리", "change_pct": 3.0}]
        return []

    monkeypatch.setattr(tm, "get_rising_themes", fake_rising)
    monkeypatch.setattr(tm, "get_theme_stocks", fake_stocks)
    monkeypatch.setattr(tm, "_naver_idx_for_keyword", lambda _k: None)
    monkeypatch.setattr(tm, "MIN_THEME_CANDIDATES", 3)

    out = tm.get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, min_candidates=3)
    assert len(out) >= 3
    assert max(call_limits) >= 10
