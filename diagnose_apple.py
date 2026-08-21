from __future__ import annotations

import argparse

from core.reviews import ReviewInputError, collect_us_reviews, extract_app_id


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose live U.S. App Store review collection.")
    parser.add_argument(
        "url",
        nargs="?",
        default="https://apps.apple.com/us/app/workout-for-women-home-gym/id839285684",
        help="U.S. App Store URL",
    )
    parser.add_argument("--pages", type=int, default=1, help="Logical pages to request (default: 1)")
    args = parser.parse_args()

    app_id = extract_app_id(args.url)
    print(f"App ID: {app_id}")
    print("Trying Apple live collector (RSS JSON -> RSS XML -> App Store review page -> optional Media API fallback)...")
    try:
        result = collect_us_reviews(app_id, pages=args.pages, sleep_seconds=0.2)
    except ReviewInputError as exc:
        print("\nLIVE COLLECTION FAILED")
        print(f"Reason: {exc}")
        print("\nTip: this version falls back to Apple's public ?see-all=reviews page when RSS is empty.")
        print("Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt")
        return 1
    except Exception as exc:
        print("\nLIVE COLLECTION FAILED")
        print(f"Unexpected error: {type(exc).__name__}: {exc}")
        return 1

    print(f"\nReviews collected: {len(result.reviews)}")
    if result.warnings:
        print("\nDiagnostics:")
        for warning in result.warnings:
            print(f"- {warning}")
    if result.source_urls:
        print("\nAttempted/successful source URLs:")
        for url in result.source_urls:
            print(f"- {url}")

    if result.reviews:
        print("\nFirst review:")
        first = result.reviews[0]
        print(f"  id: {first.get('review_id')}")
        print(f"  rating: {first.get('rating')}")
        print(f"  title: {first.get('title')}")
        body = str(first.get('content', '')).replace("\n", " ")
        print(f"  content: {body[:240]}")
        print(f"  author: {first.get('author')}")
        print(f"  updated: {first.get('updated')}")
        print(f"  source: {first.get('source')}")
        print("\nLIVE COLLECTION OK")
        return 0

    print("\nLIVE COLLECTION FAILED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
