from datetime import date

from news import digest


def test_coerce_issues_deduplicates_and_strips():
    out = digest._coerce_issues([" 유상증자 ", "", "유상증자", "  ", "수주"])
    assert out == ["유상증자", "수주"]


def test_coerce_issues_from_string():
    assert digest._coerce_issues("  단일이슈  ") == ["단일이슈"]


def test_normalize_digest_entry_keeps_explicit_fields():
    info = {
        "issues": ["악재", "공시"],
        "summary": "요약",
        "sentiment": "악재",
        "reason": "근거",
    }
    out = digest._normalize_digest_entry(info)
    assert out["issues"] == ["악재", "공시"]
    assert out["summary"] == "요약"
    assert out["sentiment"] == "악재"
    assert out["reason"] == "근거"


def test_normalize_digest_entry_fallbacks_to_reason():
    out = digest._normalize_digest_entry({"sentiment": "호재", "reason": "수주 확대"})
    assert out["issues"] == ["수주 확대"]
    assert out["summary"] == "수주 확대"


def test_normalize_digest_entry_fallbacks_to_sentiment_when_reason_missing():
    out = digest._normalize_digest_entry({"sentiment": "중립"})
    assert out["issues"] == ["감성:중립"]
    assert out["summary"] == ""


def test_get_digest_metrics_returns_default_when_stale(monkeypatch):
    monkeypatch.setattr(digest, "_digest_date", "1999-01-01")
    monkeypatch.setattr(digest, "_digest_metrics", {"date": "1999-01-01", "schema_mismatch_count": 99})

    out = digest.get_digest_metrics()
    assert out["date"] == date.today().isoformat()
    assert out["schema_mismatch_count"] == 0
    assert out["issues_nonempty_ratio"] == 0.0
