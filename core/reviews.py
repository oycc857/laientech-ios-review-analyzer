from __future__ import annotations

import base64
import csv
import hashlib
import html as html_lib
import io
import json
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from urllib.parse import unquote
from dataclasses import dataclass
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup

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
    """Known legacy Apple customer-review RSS JSON URL shapes."""
    urls = [
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/json",
        f"https://itunes.apple.com/us/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json",
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/page={page}/sortby=mostrecent/json",
    ]
    if page == 1:
        urls.append(f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/json")
    return urls


def _rss_xml_candidate_urls(app_id: str, page: int) -> list[str]:
    """XML variants sometimes remain usable when Apple's JSON shell is empty."""
    urls = [
        f"https://itunes.apple.com/us/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/xml",
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/xml",
        f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/page={page}/sortby=mostrecent/xml",
    ]
    if page == 1:
        urls.append(f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/xml")
    return urls


def _parse_rss_xml_reviews(xml_text: str, source_url: str) -> list[dict[str, Any]]:
    """Parse Apple's Atom customer-review XML into the project review schema."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    atom = "{http://www.w3.org/2005/Atom}"
    im = "{http://itunes.apple.com/rss}"

    def text(node: ET.Element, path: str) -> str:
        found = node.find(path)
        return (found.text or "").strip() if found is not None and found.text else ""

    result: list[dict[str, Any]] = []
    entries = root.findall(f"{atom}entry") or root.findall("entry")
    for entry in entries:
        rating = text(entry, f"{im}rating")
        content = text(entry, f"{atom}content") or text(entry, "content")
        if not rating or not content:
            continue
        author = ""
        author_node = entry.find(f"{atom}author") or entry.find("author")
        if author_node is not None:
            author = text(author_node, f"{atom}name") or text(author_node, "name")
        result.append({
            "review_id": text(entry, f"{atom}id") or text(entry, "id"),
            "rating": rating,
            "title": text(entry, f"{atom}title") or text(entry, "title"),
            "content": content,
            "author": author,
            "version": text(entry, f"{im}version"),
            "updated": text(entry, f"{atom}updated") or text(entry, "updated"),
            "country": "us",
            "source": source_url,
        })
    return result



def _coerce_rating(value: Any) -> float | str:
    """Normalize a rating-like value without inventing one when unavailable."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return float(value) if 1 <= float(value) <= 5 else ""
    text = str(value).strip()
    m = re.search(r"([1-5](?:\.\d+)?)\s*(?:out of 5|stars?|/\s*5)?", text, flags=re.I)
    if not m:
        return ""
    try:
        rating = float(m.group(1))
        return rating if 1 <= rating <= 5 else ""
    except ValueError:
        return ""


def _review_from_mapping(item: dict[str, Any], source_url: str) -> dict[str, Any] | None:
    """Convert a review-like JSON object from Apple hydration data to our schema."""
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
    if not isinstance(attrs, dict):
        return None

    body = (
        attrs.get("review")
        or attrs.get("body")
        or attrs.get("text")
        or attrs.get("content")
        or attrs.get("reviewText")
        or ""
    )
    if isinstance(body, dict):
        body = body.get("text") or body.get("value") or body.get("label") or ""
    body = str(body).strip()
    if len(body) < 20:
        return None

    title = attrs.get("title") or attrs.get("reviewTitle") or ""
    author = (
        attrs.get("userName")
        or attrs.get("reviewerNickname")
        or attrs.get("authorName")
        or attrs.get("nickname")
        or ""
    )
    if isinstance(attrs.get("author"), dict):
        author = author or attrs["author"].get("name") or attrs["author"].get("nickname") or ""
    date = attrs.get("date") or attrs.get("createdDate") or attrs.get("updated") or attrs.get("postedAt") or ""
    version = attrs.get("version") or attrs.get("appVersion") or attrs.get("reviewedVersion") or ""
    rating = _coerce_rating(attrs.get("rating") or attrs.get("score") or attrs.get("stars"))

    raw_id = item.get("id") or attrs.get("id") or attrs.get("reviewId") or ""
    if not raw_id:
        basis = "|".join([str(author), str(title), body, str(date)])
        raw_id = "web-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    return {
        "review_id": str(raw_id),
        "rating": rating,
        "title": str(title or "").strip(),
        "content": body,
        "author": str(author or "").strip(),
        "version": str(version or "").strip(),
        "updated": str(date or "").strip(),
        "country": "us",
        "source": source_url,
    }


def _extract_reviews_from_json_tree(obj: Any, source_url: str) -> list[dict[str, Any]]:
    """Recursively find review-like objects in Apple page hydration JSON."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            review = _review_from_mapping(node, source_url)
            if review:
                key = review["review_id"] or hashlib.sha1(
                    (review["title"] + "|" + review["content"]).encode("utf-8")
                ).hexdigest()
                if key not in seen:
                    seen.add(key)
                    found.append(review)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(obj)
    return found


def _extract_reviews_from_page_html(page_html: str, source_url: str) -> list[dict[str, Any]]:
    """Extract reviews from Apple's server-rendered review page.

    Preference order is structured hydration JSON, then semantic review-card HTML.
    This is deliberately a last-resort fallback after Apple's public RSS feed.
    """
    soup = BeautifulSoup(page_html, "html.parser")
    reviews: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    # 1) Structured page hydration / JSON blobs. This is more stable than text scraping
    # when Apple includes the review objects in server-rendered bootstrap data.
    for script in soup.find_all("script"):
        raw = script.string or script.get_text("", strip=True)
        if not raw or len(raw) < 20:
            continue
        raw = html_lib.unescape(raw).strip()
        candidates = [raw]
        # Some bootstrap scripts assign JSON to a variable. Try the object/array slice.
        first_obj = min([i for i in [raw.find("{"), raw.find("[")] if i >= 0], default=-1)
        if first_obj > 0:
            candidates.append(raw[first_obj:])
        for candidate in candidates:
            try:
                obj = json.loads(candidate)
            except Exception:
                continue
            for review in _extract_reviews_from_json_tree(obj, source_url):
                key = review["review_id"] or hashlib.sha1(
                    (review["title"] + "|" + review["content"]).encode("utf-8")
                ).hexdigest()
                if key not in seen_keys:
                    seen_keys.add(key)
                    reviews.append(review)

    if reviews:
        return reviews

    # 2) Semantic HTML cards. Apple has changed class names several times, so use
    # both known legacy classes and inferred containers around review-title headings.
    candidates: list[Any] = []
    selectors = [
        ".we-customer-review",
        "article",
        "[data-testid*='review']",
        "[class*='customer-review']",
    ]
    for selector in selectors:
        try:
            candidates.extend(soup.select(selector))
        except Exception:
            pass

    # Modern server-rendered pages may not keep the old class names. Infer a card by
    # climbing from h3/h4 review-title headings to the smallest ancestor containing
    # a date and substantial review text.
    date_re = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b")
    for heading in soup.find_all(["h3", "h4"]):
        title_text = heading.get_text(" ", strip=True)
        if not title_text or title_text.lower() in {"ratings & reviews", "app privacy", "information"}:
            continue
        node = heading
        for _ in range(6):
            node = node.parent
            if node is None:
                break
            text = node.get_text(" ", strip=True)
            if len(text) >= 80 and date_re.search(text):
                candidates.append(node)
                break

    for card in candidates:
        try:
            full_text = card.get_text(" ", strip=True)
        except Exception:
            continue
        if len(full_text) < 50:
            continue

        title_el = card.find(["h3", "h4"])
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title or title.lower() == "ratings & reviews":
            continue

        # Rating is normally exposed as an accessibility label even when stars are SVG.
        rating: float | str = ""
        for star_el in card.find_all(attrs={"aria-label": True}):
            label = str(star_el.get("aria-label", ""))
            if re.search(r"out of 5|stars?", label, flags=re.I):
                rating = _coerce_rating(label)
                if rating != "":
                    break

        time_el = card.find("time")
        updated = ""
        if time_el is not None:
            updated = str(time_el.get("datetime") or time_el.get_text(" ", strip=True) or "").strip()
        if not updated:
            m = date_re.search(full_text)
            updated = m.group(0) if m else ""

        author = ""
        for selector in ["[class*='user']", "[class*='author']", "[data-testid*='author']"]:
            el = card.select_one(selector)
            if el:
                candidate = el.get_text(" ", strip=True)
                if candidate and candidate != title:
                    author = candidate
                    break

        # Pick the longest paragraph/blockquote as the review body. This avoids
        # confusing short metadata labels with the review itself.
        body_candidates: list[str] = []
        for el in card.find_all(["blockquote", "p"]):
            text = el.get_text(" ", strip=True)
            if len(text) >= 20:
                body_candidates.append(text)
        if not body_candidates:
            continue
        content = max(body_candidates, key=len)

        # If the page renders the same card twice for responsive layouts, stable hash
        # IDs plus downstream dedupe collapse those duplicates.
        basis = "|".join([author, title, content, updated])
        review_id = "web-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]
        key = hashlib.sha1((title + "|" + content).encode("utf-8")).hexdigest()
        if key in seen_keys:
            continue
        seen_keys.add(key)
        reviews.append({
            "review_id": review_id,
            "rating": rating,
            "title": title,
            "content": content,
            "author": author,
            "version": "",
            "updated": updated,
            "country": "us",
            "source": source_url,
        })

    return reviews


def _collect_store_page_reviews(
    session: requests.Session,
    app_id: str,
    pages: int,
) -> CollectionResult:
    """Last-resort live fallback using Apple's own public review page.

    Apple began returning empty legacy customer-review RSS shells for many apps
    in 2026. The public ?see-all=reviews page still server-renders review content.
    We parse structured hydration JSON first and semantic HTML second, clearly
    label this source, and never fabricate missing fields such as app version.
    """
    url = f"https://apps.apple.com/us/app/id{app_id}?see-all=reviews"
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://apps.apple.com/",
    }
    response = session.get(url, headers=headers, timeout=30, allow_redirects=True)
    response.raise_for_status()
    source_url = response.url
    reviews = _extract_reviews_from_page_html(response.text, source_url)

    # Keep the UI's page control meaningful as an analysis-size cap even though the
    # HTML fallback is not an RSS page API. One logical page ~= 20 review rows.
    cap = max(20, min(int(pages), 10) * 20)
    reviews = reviews[:cap]
    warnings = [
        "Apple's legacy public customer-review RSS returned no rows. "
        "Used Apple's public U.S. App Store ?see-all=reviews page as a documented fallback "
        "(structured hydration JSON first, semantic HTML second).",
        "The HTML fallback may expose fewer reviews and may omit app-version metadata; "
        "those fields are left blank rather than inferred.",
    ]
    if not reviews:
        warnings.append("Apple review page loaded but no review cards/structured review objects could be parsed.")
    return CollectionResult(reviews=reviews, warnings=warnings, source_urls=[source_url])

def _extract_media_api_token(page_html: str) -> str:
    """Extract an Apple web Media API token from several known page shapes.

    Older App Store builds exposed a percent-encoded environment meta tag.
    Newer builds may move the same token into bootstrap JSON. We support both
    and only accept generic JWT candidates that identify Apple's web player.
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

    # Search bootstrap/script JSON after HTML and URL decoding. This catches
    # moves of MEDIA_API without assuming one exact tag name.
    decoded = html_lib.unescape(page_html)
    for _ in range(2):
        decoded = unquote(decoded)
    media_patterns = [
        r'["\']MEDIA_API["\']\s*:\s*\{[^{}]{0,1200}?["\']token["\']\s*:\s*["\']([^"\']+)["\']',
        r'["\']mediaApi["\']\s*:\s*\{[^{}]{0,1200}?["\']token["\']\s*:\s*["\']([^"\']+)["\']',
    ]
    for pattern in media_patterns:
        m = re.search(pattern, decoded, flags=re.IGNORECASE | re.DOTALL)
        if m and m.group(1).count(".") == 2:
            return m.group(1).strip()

    # Last HTML-only fallback: inspect JWTs but accept only Apple's web-player
    # identity, avoiding unrelated session/analytics tokens.
    jwt_candidates = re.findall(r'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}', decoded)
    for token in jwt_candidates:
        try:
            h64, p64, _ = token.split(".", 2)
            def decode_part(part: str) -> dict[str, Any]:
                part += "=" * (-len(part) % 4)
                return json.loads(base64.urlsafe_b64decode(part.encode()).decode("utf-8"))
            header = decode_part(h64)
            payload = decode_part(p64)
            kid = str(header.get("kid", "")).lower()
            issuer = str(payload.get("iss", "")).lower()
            if "webplay" in kid or "ampwebplay" in issuer:
                return token
        except Exception:
            continue

    raise ReviewInputError("Could not extract Apple's web Media API token from App Store HTML/bootstrap data.")

def _fetch_media_api_token_from_html(session: requests.Session, app_id: str) -> tuple[str, str]:
    """Try the older App Store web config token path.

    Apple has changed this page several times. Keep this as a cheap first
    attempt, but do not rely on it as the only live path.
    """
    token_pages = [
        f"https://apps.apple.com/us/app/id{app_id}",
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
    raise ReviewInputError("HTML token extraction failed. " + " | ".join(errors))


def _fetch_media_api_token_via_browser(app_id: str) -> tuple[str, str, str]:
    """Capture the App Store web review request from a real browser.

    Modern apps.apple.com builds no longer consistently expose MEDIA_API.token
    in HTML. The web app still has to make an authenticated structured review
    request, so we let the installed Edge/Chrome execute Apple's own code and
    capture the Authorization header from that request. No visible review text
    is scraped from the DOM.

    Returns: (bearer_token, token_source_url, reviews_endpoint)
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise ReviewInputError(
            "Browser fallback needs the 'playwright' package. Run pip install -r requirements.txt."
        ) from exc

    capture: dict[str, str] = {"token": "", "request_url": ""}
    launch_errors: list[str] = []
    target = f"https://apps.apple.com/us/app/id{app_id}?see-all=reviews"

    def is_review_request(url: str) -> bool:
        u = (url or "").lower()
        return (
            f"/apps/{app_id}/reviews" in u
            and "apple.com" in u
            and ("amp-api" in u or "api-edge" in u or "/v1/catalog/" in u)
        )

    with sync_playwright() as pw:
        attempts: list[tuple[str, dict[str, Any]]] = [
            ("Microsoft Edge", {"channel": "msedge"}),
            ("Google Chrome", {"channel": "chrome"}),
        ]

        # Channel discovery normally finds Windows Edge/Chrome, but explicit
        # executable paths make the fallback resilient to unusual installations.
        explicit_candidates = [
            ("Microsoft Edge (Program Files x86)", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            ("Microsoft Edge (Program Files)", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            ("Google Chrome (Program Files)", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            ("Google Chrome (Program Files x86)", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ]
        for name, exe in explicit_candidates:
            if os.path.exists(exe):
                attempts.append((name, {"executable_path": exe}))

        for cmd in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
            exe = shutil.which(cmd)
            if exe:
                attempts.append((f"system {cmd}", {"executable_path": exe}))

        attempts.append(("Playwright Chromium", {}))

        for browser_name, launch_kwargs in attempts:
            browser = None
            try:
                browser = pw.chromium.launch(headless=True, **launch_kwargs)
                context = browser.new_context(
                    locale="en-US",
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"
                    ),
                    extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
                )
                page = context.new_page()

                def on_request(request):
                    if not is_review_request(request.url):
                        return
                    try:
                        headers = request.all_headers()
                    except Exception:
                        headers = request.headers
                    auth = (headers.get("authorization") or headers.get("Authorization") or "").strip()
                    if auth.lower().startswith("bearer "):
                        capture["token"] = auth.split(" ", 1)[1].strip()
                        capture["request_url"] = request.url

                page.on("request", on_request)
                page.goto(target, wait_until="domcontentloaded", timeout=45000)

                # The reviews request may be lazy. Give Apple's JS time, scroll,
                # and click a see-all link if the page rendered one.
                page.wait_for_timeout(3500)
                for _ in range(4):
                    if capture["token"]:
                        break
                    page.mouse.wheel(0, 2400)
                    page.wait_for_timeout(1200)

                if not capture["token"]:
                    try:
                        links = page.locator('a[href*="see-all=reviews"]')
                        if links.count() > 0:
                            links.first.click(timeout=5000)
                            page.wait_for_timeout(5000)
                    except Exception:
                        pass

                # Some responses are delayed until after initial rendering.
                if not capture["token"]:
                    page.wait_for_timeout(4000)

                if capture["token"]:
                    request_url = capture["request_url"]
                    endpoint = request_url.split("?", 1)[0]
                    context.close()
                    browser.close()
                    return capture["token"], request_url, endpoint

                current = page.url
                context.close()
                browser.close()
                launch_errors.append(
                    f"{browser_name}: App Store loaded ({current}) but no structured reviews request was observed"
                )
            except Exception as exc:
                launch_errors.append(f"{browser_name}: {type(exc).__name__}: {exc}")
                try:
                    if browser is not None:
                        browser.close()
                except Exception:
                    pass

    raise ReviewInputError(
        "Could not capture Apple's web review API authorization with an installed browser. "
        + " | ".join(launch_errors)
    )


def _fetch_media_api_access(session: requests.Session, app_id: str) -> tuple[str, str, str]:
    """Resolve a usable token and reviews endpoint.

    First try the historic HTML config because it is fast. If Apple no longer
    embeds the token, fall back to observing the structured request generated by
    the real App Store web application in Edge/Chrome.
    """
    html_error = ""
    try:
        token, source = _fetch_media_api_token_from_html(session, app_id)
        return token, source, f"https://amp-api.apps.apple.com/v1/catalog/us/apps/{app_id}/reviews"
    except Exception as exc:
        html_error = f"{type(exc).__name__}: {exc}"

    try:
        return _fetch_media_api_token_via_browser(app_id)
    except Exception as exc:
        raise ReviewInputError(
            "Failed to obtain Apple web review API authorization. "
            f"HTML method: {html_error} | Browser method: {type(exc).__name__}: {exc}"
        ) from exc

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

    token, token_source, endpoint = _fetch_media_api_access(session, app_id)
    warnings.append(
        "Legacy Apple RSS was empty; switched to Apple web Media API structured review endpoint. "
        f"Authorization source: {token_source}"
    )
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
                token, token_source, endpoint = _fetch_media_api_access(session, app_id)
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
    """Collect U.S. App Store reviews with layered, source-transparent fallbacks.

    1) Try Apple's legacy customer-review RSS JSON/XML feed.
    2) If RSS is an empty shell, use Apple's public ?see-all=reviews page,
       preferring structured hydration JSON and then semantic review-card HTML.
    3) Keep the historical Media API token/browser path as a final optional fallback.

    No missing review rows or fields are fabricated.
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
            xml_failures: list[str] = []
            xml_reviews: list[dict[str, Any]] = []
            for xml_index, xml_url in enumerate(_rss_xml_candidate_urls(app_id, page), start=1):
                source_urls.append(xml_url)
                try:
                    xml_response = session.get(xml_url, timeout=15)
                    xml_response.raise_for_status()
                    parsed = _parse_rss_xml_reviews(xml_response.text, xml_url)
                    if parsed:
                        xml_reviews = parsed
                        warnings.append(f"Page {page} used Apple RSS XML fallback route {xml_index}.")
                        break
                    xml_failures.append(f"xml route {xml_index}: empty/non-review feed")
                except Exception as exc:
                    xml_failures.append(f"xml route {xml_index}: {type(exc).__name__}: {exc}")

            if xml_reviews:
                reviews.extend(xml_reviews)
                if page < pages:
                    time.sleep(sleep_seconds)
                continue

            if page == 1:
                warnings.append(
                    "Legacy Apple RSS page 1 was empty in JSON and XML forms "
                    f"({'; '.join(failures + xml_failures)}). Trying the public App Store review page fallback next."
                )
                try:
                    web = _collect_store_page_reviews(session, app_id, pages)
                    if web.reviews:
                        return CollectionResult(
                            reviews=web.reviews,
                            warnings=warnings + web.warnings,
                            source_urls=source_urls + web.source_urls,
                        )
                    warnings.extend(web.warnings)
                    source_urls.extend(web.source_urls)
                except Exception as exc:
                    warnings.append(f"Public App Store review page fallback failed: {type(exc).__name__}: {exc}")

                # Keep the historical Media API attempt as a final optional fallback.
                # It may work on some storefront/browser combinations, but current
                # App Store builds no longer guarantee a capturable token/request.
                try:
                    amp = _collect_amp_reviews(session, app_id, pages, sleep_seconds)
                    if amp.reviews:
                        return CollectionResult(
                            reviews=amp.reviews,
                            warnings=warnings + amp.warnings,
                            source_urls=source_urls + amp.source_urls,
                        )
                    warnings.extend(amp.warnings)
                    source_urls.extend(amp.source_urls)
                except Exception as exc:
                    warnings.append(f"Optional Apple Media API fallback failed: {type(exc).__name__}: {exc}")

                raise ReviewInputError(
                    "Apple live collection returned no review rows. "
                    "The legacy RSS feed was empty and the public review-page/Media API fallbacks did not yield rows. "
                    "Use import mode if Apple changes the public surface again."
                )
            warnings.append(
                f"Legacy RSS page {page} returned no entries "
                f"({'; '.join(failures + xml_failures)})."
            )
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
