from news.digest import _parse_digest_json


def test_parse_digest_json_extracts_object_from_wrapped_ai_text():
    raw = """아래 JSON입니다.
```json
{
  "삼성전자": {
    "issues": ["HBM 공급"],
    "summary": "HBM 기대",
    "sentiment": "호재",
    "reason": "수요 증가"
  }
}
```
끝"""

    out = _parse_digest_json(raw)

    assert out["삼성전자"]["issues"] == ["HBM 공급"]


def test_parse_digest_json_returns_empty_for_non_object():
    assert _parse_digest_json("설명만 있음") == {}
