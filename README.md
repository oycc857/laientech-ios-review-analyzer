# LaienTech iOS Review Analyzer

A deliberately small, interview-friendly implementation of the **iOS App Review Analysis and Version Planning Assessment**.

It turns U.S. App Store reviews into a traceable product workflow:

`reviews -> cleaning -> dynamic AI analysis -> findings -> requirements/version plan -> test cases -> validation`

The app is implemented in **Streamlit** so the whole workflow is visible in one runnable UI.

## 1. What is implemented

- Input a valid App Store URL and extract its app ID.
- Collect **U.S. storefront** reviews from Apple's public customer-reviews RSS JSON feed.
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

If external network/model access is unavailable, select **Use bundled cached demo**. That mode always bypasses both Apple collection and OpenAI API calls, even if `.env` contains an API key or placeholder value. The UI explicitly labels that path as a cache and does **not** claim that the current run performed runtime AI analysis.

## 4. Review data collection

### Live path

The collector keeps the storefront fixed to `us` and tries a small, bounded set of Apple-hosted customer-review RSS URL shapes. The primary route is:

```text
https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/page={page}/json
```

If Apple returns an empty feed for that shape, the collector automatically tries compatible historical path orders such as:

```text
https://itunes.apple.com/us/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json
```

The implementation:

- caps pages at 10;
- tries only Apple-hosted RSS route variants, not visible review-card HTML;
- sleeps briefly between successful pages;
- records the exact successful source feed URL on every review;
- surfaces fallback usage, request failures and schema failures to the UI;
- stops instead of fabricating reviews if all live routes are unavailable.

### Why this method

For a public assessment using an arbitrary App Store URL, the RSS customer-review feed is simple and requires no App Store Connect ownership credentials. It is also limited and should be treated as an **undocumented/public feed rather than a stable official contract**.

Apple's official App Store Connect Customer Reviews API is better for owned apps and supports territory/rating filtering, but it requires authorized App Store Connect API access.

### Limitations

- The public RSS feed may be unavailable, incomplete or change behavior.
- It generally exposes only a limited recent page depth.
- Review coverage is storefront-specific.
- A live failure never triggers fabricated reviews or fabricated conclusions.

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
