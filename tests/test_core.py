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



def test_extract_media_api_token_from_percent_encoded_meta():
    from urllib.parse import quote
    from core.reviews import _extract_media_api_token
    import json

    cfg = {"MEDIA_API": {"token": "abc.def.ghi"}}
    encoded = quote(json.dumps(cfg), safe="")
    html = f'<html><head><meta name="web-experience-app/config/environment" content="{encoded}"></head></html>'
    assert _extract_media_api_token(html) == "abc.def.ghi"


def test_live_collector_uses_amp_api_when_rss_is_empty(monkeypatch):
    from urllib.parse import quote
    import json
    from core import reviews as review_module

    token_meta = quote(json.dumps({"MEDIA_API": {"token": "abc.def.ghi"}}), safe="")

    class FakeResponse:
        def __init__(self, payload=None, text="", status_code=200, url="https://example.test"):
            self._payload = payload
            self.text = text
            self.status_code = status_code
            self.url = url
        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")
        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self):
            self.headers = {}
            self.calls = []
        def get(self, url, timeout=15, params=None, headers=None):
            self.calls.append((url, params, headers))
            if "itunes.apple.com" in url:
                return FakeResponse({"feed": {"entry": []}}, url=url)
            if "apps.apple.com" in url and "amp-api" not in url:
                page = f'<meta name="web-experience-app/config/environment" content="{token_meta}">' 
                return FakeResponse(text=page, url=url)
            if "amp-api.apps.apple.com" in url:
                return FakeResponse({
                    "data": [{
                        "id": "amp-r1",
                        "type": "user-reviews",
                        "attributes": {
                            "review": "Subscription screen is confusing.",
                            "rating": 2,
                            "title": "Too many prompts",
                            "date": "2026-08-20T10:00:00Z",
                            "userName": "USReviewer",
                            "isEdited": False,
                        },
                    }]
                }, url="https://amp-api.apps.apple.com/v1/catalog/us/apps/839285684/reviews?offset=0")
            raise AssertionError(url)

    fake = FakeSession()
    monkeypatch.setattr(review_module.requests, "Session", lambda: fake)
    result = review_module.collect_us_reviews("839285684", pages=1, sleep_seconds=0)
    assert len(result.reviews) == 1
    assert result.reviews[0]["review_id"] == "amp-r1"
    assert result.reviews[0]["rating"] == 2
    assert result.reviews[0]["country"] == "us"
    assert "amp-api.apps.apple.com" in result.reviews[0]["source"]
    assert any("web Media API" in w for w in result.warnings)


def test_extract_reviews_from_server_rendered_app_store_html():
    from core.reviews import _extract_reviews_from_page_html

    html = """
    <html><body>
      <section>
        <div class="review-card">
          <h3>Timer problem</h3>
          <span class="stars" aria-label="2 out of 5 stars"></span>
          <time datetime="2026-08-20T10:00:00Z">08/20/2026</time>
          <span class="review-author">RealUser</span>
          <p>The workout timer freezes after I pause and resume a session.</p>
        </div>
        <div class="review-card">
          <h3>Good workouts</h3>
          <span class="stars" aria-label="5 out of 5 stars"></span>
          <time datetime="2026-08-19T10:00:00Z">08/19/2026</time>
          <span class="review-author">AnotherUser</span>
          <p>The short beginner workouts are easy to fit into my schedule and feel useful.</p>
        </div>
      </section>
    </body></html>
    """
    rows = _extract_reviews_from_page_html(html, "https://apps.apple.com/us/app/id839285684?see-all=reviews")
    assert len(rows) == 2
    assert rows[0]["title"] == "Timer problem"
    assert rows[0]["rating"] == 2
    assert rows[0]["author"] == "RealUser"
    assert rows[0]["review_id"].startswith("web-")
