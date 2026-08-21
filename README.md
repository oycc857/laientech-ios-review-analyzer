# LaienTech iOS Review Analyzer

A deliberately small, interview-friendly implementation of the **iOS App Review Analysis and Version Planning Assessment**.

It turns U.S. App Store reviews into a traceable product workflow:

`reviews -> cleaning -> dynamic AI analysis -> findings -> requirements/version plan -> test cases -> validation`

The app is implemented in **Streamlit** so the whole workflow is visible in one runnable UI.

## 1. What is implemented

- Input a valid App Store URL and extract its app ID.
- Collect **U.S. storefront** reviews with an Apple-hosted two-stage collector: legacy review RSS first, then the App Store web Media API if RSS returns an empty shell.
- Import evaluator-provided **CSV or JSON** review datasets.
- Normalize fields, remove empty/invalid rows, deduplicate by ID and normalized text.
- Use an LLM at runtime for **dynamic topic discovery and evidence-grounded analysis**.
- Show supporting review IDs, support counts, confidence, conflicting evidence and limitations.
- Generate PRD-style requirements and split them into V1/V2/V3 only when useful.
- Generate requirement-linked test cases.
- Deterministically validate review -> finding -> requirement -> test traceability.
- Remove unsupported references instead of inventing replacements.
- Show progress, intermediate data, errors, revisions and final deliverables in the UI.
- Provide a clearly labeled offline cached sample so reviewers can inspect the UI when network/model access is unavailable.

## 2. Quick start

Python 3.11+ is recommended.

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

macOS / Linux:

```bash
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and provide your OpenAI key:

```text
OPENAI_API_KEY=...
OPENAI_MODEL=gpt-5-mini
```

Run:

```bash
streamlit run app.py
```

Then open the local URL shown by Streamlit, usually `http://localhost:8501`.

## 3. Suggested demo

Primary example:

```text
https://apps.apple.com/us/app/workout-for-women-home-gym/id839285684
```

Example goal:

```text
Focus on subscription friction and workout usability. Prioritize issues with direct review evidence and keep V1 small.
```

Choose 2-3 pages first to keep the demo fast, then click **Start**.

Before starting the full UI, you can test only the Apple live collector from the project directory:

```bash
python diagnose_apple.py
```

A successful run ends with `LIVE COLLECTION OK` and prints one real review. This diagnostic does not call OpenAI.

If external network/model access is unavailable, select **Use bundled cached demo**. That mode always bypasses both Apple collection and OpenAI API calls, even if `.env` contains an API key or placeholder value. The UI explicitly labels that path as a cache and does **not** claim that the current run performed runtime AI analysis.

## 4. Review data collection

### Live path

The collector is fixed to the **U.S. storefront** and uses two Apple-hosted strategies.

**Stage A — legacy customer-review RSS JSON.** The app first tries a bounded set of historical Apple RSS URL shapes, for example:

```text
https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/json
```

Apple can now return an HTTP 200 response whose feed contains zero review entries even when the App Store page visibly has reviews. The app therefore treats an empty page 1 as a collector failure, not as proof that the app has zero reviews.

**Stage B — App Store web Media API fallback.** If all RSS variants return an empty page 1, the collector automatically switches to the JSON review endpoint used by the App Store web experience:

```text
https://amp-api.apps.apple.com/v1/catalog/us/apps/{app_id}/reviews
```

That endpoint requires Apple's temporary web Media API bearer token. The collector obtains the token from the percent-encoded `web-experience-app/config/environment` metadata embedded in an Apple-hosted App Store page, then requests review JSON with pagination. Review text is **not** scraped from visible review cards in page HTML.

The implementation:

- keeps the storefront fixed to `us`;
- caps the user-selected depth at 10 logical pages;
- records the exact Apple endpoint URL in each review's `source`;
- adds a short delay between live page requests;
- refreshes the Media API token once on 401/403;
- exposes RSS fallback, token/API failures, empty pages and other limitations in the UI;
- stops rather than fabricating reviews if all live strategies fail.

### Why this method

The assessment must work with arbitrary third-party App Store links, so the official App Store Connect Customer Reviews API is not generally usable: it requires App Store Connect authorization for apps owned by the authenticated developer. The web Media API fallback is an undocumented Apple internal endpoint and may change without notice, so the project treats it as a best-effort live source and keeps CSV/JSON import plus a clearly labeled cached demo as resilience paths.

### Limitations

- Both the legacy RSS feed and the App Store web Media API are not stable public contracts for competitor-review extraction.
- Review coverage is storefront-specific and may be limited.
- Apple can throttle or alter these endpoints.
- The web Media API token is temporary and is fetched at runtime.
- A live collection failure never triggers fabricated reviews or fabricated conclusions.

## 5. Import format

CSV and JSON are supported. Common aliases are normalized automatically.

Recommended fields:

| Field | Required | Meaning |
|---|---|---|
| `review_id` | recommended | stable review identifier |
| `rating` | recommended | 1-5 |
| `title` | optional | review title |
| `content` | yes | review text |
| `author` | optional | reviewer nickname |
| `version` | optional | app version |
| `updated` | optional | review date |
| `country` | optional | storefront/territory |
| `source` | optional | provenance |

If `review_id` is missing, the cleaner creates a deterministic local ID from the row content so downstream traceability still works. It is visibly prefixed with `local-`.

Supported JSON shapes:

```json
[
  {"review_id":"r1","rating":2,"content":"..."}
]
```

or:

```json
{"reviews":[{"review_id":"r1","rating":2,"content":"..."}]}
```

## 6. AI design

### Model-driven task

`core/ai_analysis.py` uses the **OpenAI Responses API** for semantic work:

- dynamic topic discovery;
- issue consolidation;
- evidence-grounded findings;
- requirements;
- version planning;
- test case generation.

The semantic taxonomy is **not hard-coded for the example workout app**.

### Deterministic tasks

Rules are used where reproducibility matters more than semantic reasoning:

- URL/app-ID parsing;
- collection and pagination;
- field normalization;
- rating validation;
- deduplication;
- deterministic review sampling when the dataset is too large for one model call;
- traceability validation;
- removal of unsupported IDs.

This separation keeps model conclusions distinguishable from deterministic statistics.

### Model configuration

- Provider: OpenAI
- API: Responses API
- Model: configured with `OPENAI_MODEL`, default `gpt-5-mini`
- Secrets: environment only, never committed
- Sampling: all cleaned reviews when <= 80; otherwise deterministic spread, except explicit low-rating goals prioritize low ratings

The UI records provider/model/run metadata with each result.

## 7. Hallucination and failure controls

The main analysis prompt tells the model to use only supplied reviews and statistics.

Every major finding must include:

- source review IDs;
- support count;
- confidence;
- conflicting review IDs when material;
- uncertainty.

After the model returns JSON, `core/validation.py` verifies references against the cleaned dataset. Invalid IDs are removed. Unsupported findings are removed. Unsupported requirements are removed unless they were explicitly marked as assumptions. Test cases with broken requirement links are removed or inherit only the already validated evidence of their requirement.

The revision log is displayed in the UI.

If the model call or JSON parse fails, the run stops and shows the error; it does not silently fall back to invented semantic output.

## 8. Offline sample

`sample_data/cached_us_reviews.csv` contains a very small cached subset of U.S. App Store review excerpts for the example app. It exists only to make the UI reviewable offline.

`sample_output/cached_analysis.json` is a cached demonstration result tied only to that sample. Both the README and UI state that the sample is **not representative enough for release decisions** and does not replace live/imported processing.

## 9. Project structure

```text
.
├── app.py
├── core
│   ├── ai_analysis.py
│   ├── reviews.py
│   └── validation.py
├── sample_data
│   └── cached_us_reviews.csv
├── sample_output
│   └── cached_analysis.json
├── tests
│   └── test_core.py
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## 10. Tests

```bash
pytest -q
```

The included tests cover app-ID parsing, deduplication/local IDs, and traceability cleanup.

## 11. GitHub submission

This folder is initialized with a local Git history containing multiple implementation commits so the development process is visible.

Create an empty GitHub repository, then from this folder run:

```bash
git remote add origin https://github.com/YOUR_NAME/YOUR_REPO.git
git branch -M main
git push -u origin main
```

Submit that GitHub repository URL.

## 12. Vibe-coding process note

A reasonable implementation sequence for discussion in the interview is:

1. translate the assessment into a thin end-to-end workflow;
2. implement deterministic collection/cleaning first;
3. add one model-driven semantic boundary with a strict evidence prompt;
4. add traceability validation after the model;
5. expose every intermediate artifact in Streamlit;
6. add upload/cached-data failure paths;
7. add tests and README.

This keeps the project easy to explain and avoids unnecessary architecture for a skills assessment.

### Live collection fallback note (2026)

Apple's legacy customer-review RSS can return an empty 200 response for some apps/IPs. The collector therefore tries JSON RSS, XML RSS, and then the structured review request used by the App Store web application. If the HTML no longer exposes the short-lived Media API token, the project uses Playwright with an installed Microsoft Edge/Chrome browser to observe Apple's own structured `/reviews` request and reuse its authorization. It does **not** parse visible review-card text from the DOM.

On Windows, Edge is normally already installed; `pip install -r requirements.txt` installs the Playwright Python driver.
