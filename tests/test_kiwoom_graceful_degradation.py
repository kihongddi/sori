import pytest

from stock import etf_nav, kiwoom_api as kw, short_squeeze, theme_mapper


def test_call_without_credentials_stops_before_network(monkeypatch):
    monkeypatch.setattr(kw, "KIWOOM_APP_KEY", "")
    monkeypatch.setattr(kw, "KIWOOM_SECRET_KEY", "")
    monkeypatch.setattr(
        kw.requests,
        "post",
        lambda *args, **kwargs: pytest.fail("키움 미설정 환경에서 네트워크 호출 금지"),
    )
    kw._circuit_failure_count = 0

    with pytest.raises(kw.KiwoomUnavailable):
        kw._call("kaTEST", "/api/test", {})

    assert kw._circuit_failure_count == 0


def test_kiwoom_only_scanners_skip_when_unconfigured(monkeypatch):
    monkeypatch.setattr(kw, "is_configured", lambda: False)
    monkeypatch.setattr(
        kw,
        "_call_all",
        lambda *args, **kwargs: pytest.fail("키움 미설정 환경에서 _call_all 호출 금지"),
    )
    monkeypatch.setattr(
        kw,
        "_call",
        lambda *args, **kwargs: pytest.fail("키움 미설정 환경에서 _call 호출 금지"),
    )

    assert etf_nav.scan_etf_arbitrage() == []
    assert theme_mapper.search_themes() == []
    assert theme_mapper.get_theme_stocks("001") == []
    assert short_squeeze.get_short_selling_trend("005930") == []
    assert short_squeeze.get_securities_loan_by_stock() == []
