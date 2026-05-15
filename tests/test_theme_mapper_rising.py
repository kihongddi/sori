"""theme_mapper 당일 상승 테마 조회( date_tp / 임계 완화 )."""

from stock import theme_mapper as tm


def test_get_rising_themes_uses_today_sort_and_relaxes_threshold(monkeypatch):
    sample = [
        {"code": "1", "name": "A", "change_pct": 2.5, "profit_rate": 1.0},
        {"code": "2", "name": "B", "change_pct": 1.2, "profit_rate": 0.5},
        {"code": "3", "name": "C", "change_pct": -0.5, "profit_rate": 0.0},
    ]
    calls: list[tuple] = []

    def fake_search(keyword="", date_tp="1", sort_by="3"):
        calls.append((date_tp, sort_by))
        return list(sample)

    monkeypatch.setattr(tm, "search_themes", fake_search)
    monkeypatch.setattr(tm, "_rising_themes_naver", lambda *a, **k: [])

    out = tm.get_rising_themes(min_diff=3.0, limit=5)
    assert calls[0] == ("1", "3")
    assert len(out) == 1
    assert out[0]["keyword"] == "A"
    assert out[0]["diff"] == 2.5
