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
