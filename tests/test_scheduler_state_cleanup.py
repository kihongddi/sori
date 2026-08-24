from scheduler.state import _clean_recommendation_store


def test_recommendation_store_drops_retired_context_fields():
    payload = {
        "2026-08-24": {
            "items": [
                {
                    "stock_code": "005930",
                    "news_issues": ["old"],
                    "news_summary": "old",
                    "ai_verdict": "approved",
                    "score_breakdown": {
                        "news": 0,
                        "news_count": 1,
                        "weights": {"news": 0, "flow": 25},
                        "factors": {"negative_news_hits": 0},
                    },
                }
            ]
        }
    }

    item = _clean_recommendation_store(payload)["2026-08-24"]["items"][0]
    assert item == {
        "stock_code": "005930",
        "score_breakdown": {"weights": {"flow": 25}, "factors": {}},
    }
