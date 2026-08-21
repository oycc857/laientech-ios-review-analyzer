from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
from dataclasses import dataclass
from typing import Any

import pandas as pd
import requests

APP_ID_RE = re.compile(r"id(\d{5,})")

STANDARD_COLUMNS = [
    "review_id",
    "rating",
    "title",
    "content",
    "author",
    "version",
    "updated",
    "country",
    "source",
]

ALIASES = {
    "id": "review_id",
    "reviewid": "review_id",
    "review_id": "review_id",
    "stars": "rating",
    "star": "rating",
    "rating": "rating",
    "review_title": "title",
    "headline": "title",
    "title": "title",
    "body": "content",
    "text": "content",
    "review": "content",
    "content": "content",
    "reviewer": "author",
    "author": "author",
    "nickname": "author",
    "appversion": "version",
    "app_version": "version",
    "version": "version",
    "date": "updated",
    "createddate": "updated",
    "created_at": "updated",
    "updated": "updated",
    "country": "country",
    "territory": "country",
    "source": "source",
}


class ReviewInputError(ValueError):
    pass


@dataclass
class CollectionResult:
    reviews: list[dict[str, Any]]
    warnings: list[str]
    source_urls: list[str]


def extract_app_id(app_store_url: str) -> str:
    match = APP_ID_RE.search(app_store_url or "")
    if not match:
        raise ReviewInputError("Could not find an App Store app id in the URL. Expected .../id123456789")
    return match.group(1)


def _label(entry: dict[str, Any], key: str, default: str = "") -> str:
    value = entry.get(key, default)
    if isinstance(value, dict):
        return str(value.get("label", default))
    return str(value or default)


def _nested_author(entry: dict[str, Any]) -> str:
    author = entry.get("author", {})
    if isinstance(author, dict):
        name = author.get("name", {})
        if isinstance(name, dict):
            return str(name.get("label", ""))
    return ""


def _rss_candidate_urls(app_id: str, page: int) -> list[str]:
    """Known public Apple customer-review RSS URL shapes.

    Apple has historically accepted multiple path orders. In 2026 the legacy
    feed is inconsistent across apps, so live collection tries a small set of
    equivalent US-storefront routes before declaring a page empty.
    """
    urls = [
        # This ordering is used by currently working public implementations.
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/json",
        # Older/common variants retained as fallbacks for compatibility.
        f"https://itunes.apple.com/us/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json",
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/page={page}/sortby=mostrecent/json",
    ]
    if page == 1:
        urls.append(
            f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/json"
        )
    return urls


def collect_us_reviews(app_id: str, pages: int = 3, sleep_seconds: float = 0.35) -> CollectionResult:
    """Collect US App Store reviews from Apple's public customer-review RSS feed.

    The RSS feed is public but legacy/undocumented and may return an empty shell
    for one URL shape while an equivalent path still works. We therefore try a
    bounded set of Apple-hosted URL variants for each page and surface the
    fallback in diagnostics. No visible review-page HTML is scraped.
    """
    pages = max(1, min(int(pages), 10))
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/153 Safari/537.36",
        "Accept": "application/json,text/plain,*/*",
        "Cache-Control": "no-cache",
    })

    reviews: list[dict[str, Any]] = []
    warnings: list[str] = []
    source_urls: list[str] = []

    for page in range(1, pages + 1):
        page_entries: list[dict[str, Any]] = []
        successful_url = ""
        failures: list[str] = []

        for candidate_index, url in enumerate(_rss_candidate_urls(app_id, page), start=1):
            source_urls.append(url)
            try:
                response = session.get(url, timeout=15)
                response.raise_for_status()
                payload = response.json()
                entries = payload.get("feed", {}).get("entry", [])
                if isinstance(entries, dict):
                    entries = [entries]
                entries = [e for e in entries if isinstance(e, dict) and "im:rating" in e]
                if entries:
                    page_entries = entries
                    successful_url = url
                    if candidate_index > 1:
                        warnings.append(
                            f"Page {page} used Apple RSS fallback route {candidate_index} after an earlier route returned no reviews."
                        )
                    break
                failures.append(f"route {candidate_index}: empty feed")
            except Exception as exc:
                failures.append(f"route {candidate_index}: {type(exc).__name__}: {exc}")

        if not page_entries:
            warnings.append(
                f"Page {page} returned no review entries from all Apple RSS routes ({'; '.join(failures)})."
            )
            # If the first requested page is empty, later pages are very unlikely
            # to contain usable data. Avoid needless requests/rate-limit pressure.
            if page == 1:
                break
            continue

        for entry in page_entries:
            review_id = _label(entry, "id")
            reviews.append({
                "review_id": review_id,
                "rating": _label(entry, "im:rating"),
                "title": _label(entry, "title"),
                "content": _label(entry, "content"),
                "author": _nested_author(entry),
                "version": _label(entry, "im:version"),
                "updated": _label(entry, "updated"),
                "country": "us",
                "source": successful_url,
            })

        if page < pages:
            time.sleep(sleep_seconds)

    return CollectionResult(reviews=reviews, warnings=warnings, source_urls=source_urls)

def _read_uploaded_bytes(filename: str, raw: bytes) -> list[dict[str, Any]]:
    lower = filename.lower()
    if lower.endswith(".csv"):
        text = raw.decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text)))
    if lower.endswith(".json"):
        parsed = json.loads(raw.decode("utf-8-sig"))
        if isinstance(parsed, dict):
            for key in ("reviews", "data", "items"):
                if isinstance(parsed.get(key), list):
                    return parsed[key]
            return [parsed]
        if isinstance(parsed, list):
            return parsed
        raise ReviewInputError("JSON must be an array, an object, or contain reviews/data/items as an array.")
    raise ReviewInputError("Only .csv and .json review files are supported.")


def normalize_import(filename: str, raw: bytes) -> list[dict[str, Any]]:
    rows = _read_uploaded_bytes(filename, raw)
    normalized: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        mapped: dict[str, Any] = {col: "" for col in STANDARD_COLUMNS}
        for key, value in row.items():
            compact = str(key).replace(" ", "").replace("-", "_").lower()
            target = ALIASES.get(compact)
            if target:
                mapped[target] = value
        mapped["country"] = mapped["country"] or "unknown"
        mapped["source"] = mapped["source"] or f"uploaded:{filename}"
        normalized.append(mapped)
    return normalized


def _stable_id(row: dict[str, Any]) -> str:
    basis = "|".join([
        str(row.get("author", "")),
        str(row.get("title", "")),
        str(row.get("content", "")),
        str(row.get("updated", "")),
    ])
    return "local-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:14]


def clean_reviews(rows: list[dict[str, Any]]) -> tuple[pd.DataFrame, dict[str, Any]]:
    df = pd.DataFrame(rows)
    for column in STANDARD_COLUMNS:
        if column not in df.columns:
            df[column] = ""
    df = df[STANDARD_COLUMNS].copy()

    raw_count = len(df)
    for column in ["review_id", "title", "content", "author", "version", "updated", "country", "source"]:
        df[column] = df[column].fillna("").astype(str).str.strip()
    df["rating"] = pd.to_numeric(df["rating"], errors="coerce")
    df = df[df["content"].str.len() > 0].copy()
    df = df[df["rating"].between(1, 5, inclusive="both") | df["rating"].isna()].copy()

    missing_id = df["review_id"].eq("")
    if missing_id.any():
        df.loc[missing_id, "review_id"] = df.loc[missing_id].apply(lambda r: _stable_id(r.to_dict()), axis=1)

    before_id_dedupe = len(df)
    df = df.drop_duplicates(subset=["review_id"], keep="first").copy()

    df["_text_key"] = (
        df["title"].str.lower().str.replace(r"\s+", " ", regex=True)
        + "|"
        + df["content"].str.lower().str.replace(r"\s+", " ", regex=True)
    )
    before_text_dedupe = len(df)
    df = df.drop_duplicates(subset=["_text_key"], keep="first").drop(columns=["_text_key"])
    df = df.reset_index(drop=True)

    stats = {
        "raw_count": raw_count,
        "clean_count": len(df),
        "removed_empty_or_invalid": raw_count - before_id_dedupe,
        "removed_duplicate_id": before_id_dedupe - before_text_dedupe,
        "removed_duplicate_text": before_text_dedupe - len(df),
        "average_rating": None if df["rating"].dropna().empty else round(float(df["rating"].mean()), 2),
        "low_rating_count": int((df["rating"] <= 2).sum()),
        "version_count": int(df.loc[df["version"].ne(""), "version"].nunique()),
    }
    return df, stats


def dataframe_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    output = df.copy()
    output["rating"] = output["rating"].where(output["rating"].notna(), None)
    return output.to_dict(orient="records")
