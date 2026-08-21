from __future__ import annotations

import csv
import hashlib
import html as html_lib
import io
import json
import re
import time
from urllib.parse import unquote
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
    """Known legacy Apple customer-review RSS URL shapes."""
    urls = [
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/json",
        f"https://itunes.apple.com/us/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json",
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/page={page}/sortby=mostrecent/json",
    ]
    if page == 1:
        urls.append(f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/json")
    return urls


def _extract_media_api_token(page_html: str) -> str:
    """Extract Apple's web Media API token from App Store HTML.

    Apple embeds a percent-encoded JSON config in a meta tag. The token is used
    by the App Store web experience to call amp-api.apps.apple.com. We only
    extract configuration from the page; review text itself is retrieved from
    the JSON reviews endpoint rather than scraped from visible HTML.
    """
    patterns = [
        r'<meta[^>]+name=["\']web-experience-app/config/environment["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']web-experience-app/config/environment["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, page_html, flags=re.IGNORECASE)
        if not match:
            continue
        encoded = html_lib.unescape(match.group(1))
        try:
            config = json.loads(unquote(encoded))
        except json.JSONDecodeError:
            continue
        token = ((config.get("MEDIA_API") or {}).get("token") or "").strip()
        if token:
            return token
    raise ReviewInputError("Could not extract Apple's web Media API token from App Store HTML.")


def _fetch_media_api_token(session: requests.Session, app_id: str) -> tuple[str, str]:
    """Fetch a reusable short-lived Media API token from Apple-hosted HTML."""
    token_pages = [
        f"https://apps.apple.com/us/app/id{app_id}",
        "https://apps.apple.com/404",
        "https://apps.apple.com/story/id1538632801",
        "https://apps.apple.com/us/app/facebook/id284882215",
    ]
    errors: list[str] = []
    for url in token_pages:
        try:
            response = session.get(url, timeout=20)
            response.raise_for_status()
            token = _extract_media_api_token(response.text)
            return token, response.url
        except Exception as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    raise ReviewInputError("Failed to obtain Apple Media API token. " + " | ".join(errors))


def _collect_amp_reviews(
    session: requests.Session,
    app_id: str,
    pages: int,
    sleep_seconds: float,
) -> CollectionResult:
    """Collect reviews from the JSON endpoint used by the App Store web UI."""
    warnings: list[str] = []
    source_urls: list[str] = []
    reviews: list[dict[str, Any]] = []

    token, token_source = _fetch_media_api_token(session, app_id)
    warnings.append(f"Legacy Apple RSS was empty; switched to Apple web Media API. Token source: {token_source}")

    endpoint = f"https://amp-api.apps.apple.com/v1/catalog/us/apps/{app_id}/reviews"
    per_page = 20
    for page in range(1, pages + 1):
        offset = (page - 1) * per_page
        params = {
            "l": "en-US",
            "offset": offset,
            "limit": per_page,
            "platform": "web",
            "additionalPlatforms": "appletv,ipad,iphone,mac",
        }
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Origin": "https://apps.apple.com",
            "Referer": f"https://apps.apple.com/us/app/id{app_id}",
        }
        try:
            response = session.get(endpoint, params=params, headers=headers, timeout=20)
            # Token can expire/change. Refresh once on auth failure.
            if response.status_code in (401, 403):
                token, token_source = _fetch_media_api_token(session, app_id)
                headers["Authorization"] = f"Bearer {token}"
                response = session.get(endpoint, params=params, headers=headers, timeout=20)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            warnings.append(f"Apple web Media API page {page} failed: {type(exc).__name__}: {exc}")
            break

        data = payload.get("data", [])
        if not isinstance(data, list):
            data = []
        request_url = response.url
        source_urls.append(request_url)
        if not data:
            warnings.append(f"Apple web Media API page {page} returned no review records.")
            break

        for item in data:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") or {}
            if not isinstance(attrs, dict):
                attrs = {}
            body = attrs.get("review") or attrs.get("body") or ""
            if not str(body).strip():
                continue
            reviews.append({
                "review_id": str(item.get("id", "")),
                "rating": attrs.get("rating", ""),
                "title": str(attrs.get("title", "") or ""),
                "content": str(body),
                "author": str(attrs.get("userName", attrs.get("reviewerNickname", "")) or ""),
                "version": str(attrs.get("version", attrs.get("appVersion", "")) or ""),
                "updated": str(attrs.get("date", attrs.get("createdDate", "")) or ""),
                "country": "us",
                "source": request_url,
            })

        if len(data) < per_page:
            break
        if page < pages:
            time.sleep(sleep_seconds)

    return CollectionResult(reviews=reviews, warnings=warnings, source_urls=source_urls)


def collect_us_reviews(app_id: str, pages: int = 3, sleep_seconds: float = 0.6) -> CollectionResult:
    """Collect US App Store reviews with a two-stage Apple-hosted strategy.

    1) Try Apple's legacy customer-review RSS JSON feed because it is simple and
       unauthenticated when it works.
    2) If page 1 is an empty RSS shell, automatically use the JSON reviews API
       used by apps.apple.com itself. A temporary Apple Media API token is
       extracted from Apple-hosted page configuration; no review text is scraped
       from visible page HTML.
    """
    pages = max(1, min(int(pages), 10))
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153 Safari/537.36",
        "Accept": "application/json,text/html,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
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
                        warnings.append(f"Page {page} used legacy RSS fallback route {candidate_index}.")
                    break
                failures.append(f"route {candidate_index}: empty feed")
            except Exception as exc:
                failures.append(f"route {candidate_index}: {type(exc).__name__}: {exc}")

        if not page_entries:
            if page == 1:
                warnings.append(
                    "Legacy Apple RSS page 1 was empty from all route variants "
                    f"({'; '.join(failures)}). Trying Apple web Media API next."
                )
                amp = _collect_amp_reviews(session, app_id, pages, sleep_seconds)
                return CollectionResult(
                    reviews=amp.reviews,
                    warnings=warnings + amp.warnings,
                    source_urls=source_urls + amp.source_urls,
                )
            warnings.append(f"Legacy RSS page {page} returned no entries ({'; '.join(failures)}).")
            break

        for entry in page_entries:
            reviews.append({
                "review_id": _label(entry, "id"),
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
