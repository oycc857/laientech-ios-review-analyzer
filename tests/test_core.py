from core.reviews import clean_reviews, dataframe_records, extract_app_id
from core.ai_analysis import has_usable_openai_key
from core.validation import validate_traceability


def test_extract_app_id():
    assert extract_app_id("https://apps.apple.com/us/app/example/id839285684") == "839285684"


def test_clean_reviews_deduplicates_and_creates_local_id():
    rows = [
        {"review_id": "", "rating": 2, "title": "Bug", "content": "App crashes", "author": "A"},
        {"review_id": "", "rating": 2, "title": "Bug", "content": "App crashes", "author": "A"},
    ]
    df, stats = clean_reviews(rows)
    records = dataframe_records(df)
    assert len(records) == 1
    assert records[0]["review_id"].startswith("local-")
    assert stats["removed_duplicate_id"] + stats["removed_duplicate_text"] == 1


def test_traceability_removes_unsupported_finding_and_bad_test():
    reviews = [{"review_id": "r1", "content": "x"}]
    result = {
        "findings": [
            {"finding_id": "F1", "source_review_ids": ["r1"], "support_count": 99},
            {"finding_id": "F2", "source_review_ids": ["missing"], "support_count": 1},
        ],
        "requirements": [
            {"requirement_id": "REQ1", "source_review_ids": ["r1"], "assumption": False}
        ],
        "test_cases": [
            {"test_id": "TC1", "requirement_id": "REQ1", "source_review_ids": []},
            {"test_id": "TC2", "requirement_id": "NOPE", "source_review_ids": ["r1"]},
        ],
        "topics": [],
    }
    cleaned, logs = validate_traceability(result, reviews)
    assert [f["finding_id"] for f in cleaned["findings"]] == ["F1"]
    assert cleaned["findings"][0]["support_count"] == 1
    assert [t["test_id"] for t in cleaned["test_cases"]] == ["TC1"]
    assert cleaned["test_cases"][0]["source_review_ids"] == ["r1"]
    assert logs


def test_placeholder_api_keys_are_not_treated_as_valid():
    assert not has_usable_openai_key("")
    assert not has_usable_openai_key("replace_me")
    assert not has_usable_openai_key("your_api_key")
    assert has_usable_openai_key("sk-test-value-for-unit-test")


def test_live_collector_falls_back_when_first_apple_route_is_empty(monkeypatch):
    from core import reviews as review_module

    class FakeResponse:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self):
            self.headers = {}
            self.calls = []
        def get(self, url, timeout=15):
            self.calls.append(url)
            if "/sortBy=mostRecent/page=1/json" in url:
                return FakeResponse({"feed": {"entry": []}})
            return FakeResponse({
                "feed": {
                    "entry": [{
                        "id": {"label": "r-live-1"},
                        "im:rating": {"label": "2"},
                        "title": {"label": "Needs work"},
                        "content": {"label": "The workout timer sometimes freezes."},
                        "author": {"name": {"label": "Tester"}},
                        "im:version": {"label": "9.1"},
                        "updated": {"label": "2026-08-20T12:00:00Z"},
                    }]
                }
            })

    fake = FakeSession()
    monkeypatch.setattr(review_module.requests, "Session", lambda: fake)
    result = review_module.collect_us_reviews("839285684", pages=1, sleep_seconds=0)
    assert len(result.reviews) == 1
    assert result.reviews[0]["review_id"] == "r-live-1"
    assert "page=1/id=839285684" in result.reviews[0]["source"]
    assert any("fallback route 2" in w for w in result.warnings)
