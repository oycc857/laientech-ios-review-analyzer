from __future__ import annotations

import json
import os
import re
from typing import Any



ANALYSIS_SCHEMA_DESCRIPTION = """
Return ONE JSON object with this exact top-level structure:
{
  "analysis_mode": "llm",
  "scope": {"goal": str, "review_count_used": int, "scope_notes": [str]},
  "topics": [
    {"topic_id": "TOP-001", "name": str, "summary": str, "source_review_ids": [str],
     "support_count": int, "confidence": "high|medium|low", "conflicting_review_ids": [str],
     "conflict_summary": str}
  ],
  "findings": [
    {"finding_id": "F-001", "title": str, "problem": str, "source_review_ids": [str],
     "support_count": int, "confidence": "high|medium|low", "conflicting_review_ids": [str],
     "uncertainty": str}
  ],
  "requirements": [
    {"requirement_id": "REQ-001", "title": str, "user_problem": str, "description": str,
     "priority": "P0|P1|P2", "target_version": "V1|V2|V3", "source_review_ids": [str],
     "acceptance_criteria": [str], "assumption": false}
  ],
  "version_plan": [
    {"version": "V1", "objective": str, "requirement_ids": [str], "rationale": str}
  ],
  "test_cases": [
    {"test_id": "TC-001", "requirement_id": "REQ-001", "title": str, "preconditions": [str],
     "steps": [str], "expected_result": str, "source_review_ids": [str]}
  ],
  "limitations": [str]
}
"""

SYSTEM_INSTRUCTIONS = f"""
You are an evidence-grounded product analyst. Analyze App Store reviews without using any app-specific
predefined issue taxonomy. Discover topics dynamically from the supplied reviews and the user's stated goal.

Rules:
1. Use ONLY the supplied reviews and deterministic statistics as evidence.
2. Every finding and requirement must cite valid source_review_ids from the supplied data.
3. support_count must equal the number of unique cited supporting review IDs.
4. Separate conflicting evidence from supporting evidence.
5. Do not turn one isolated preference into a high-confidence product fact.
6. If evidence is weak, say so in uncertainty/limitations and use low confidence.
7. Requirements must solve a problem visible in the cited reviews. Do not invent features because they sound useful.
8. Test cases must link to a requirement and carry source review IDs so the chain review -> finding -> requirement -> test is inspectable.
9. Split into multiple versions only when there are enough requirements to justify it. Keep the plan small and realistic.
10. Return JSON only. No markdown fences and no commentary outside JSON.

{ANALYSIS_SCHEMA_DESCRIPTION}
"""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


def choose_reviews_for_model(reviews: list[dict[str, Any]], goal: str, max_reviews: int = 80) -> list[dict[str, Any]]:
    if len(reviews) <= max_reviews:
        return reviews
    goal_lower = (goal or "").lower()
    low_rating_focus = any(token in goal_lower for token in ["low rating", "1-star", "2-star", "低分", "差评"])
    if low_rating_focus:
        ordered = sorted(reviews, key=lambda r: (999 if r.get("rating") is None else float(r.get("rating"))))
        return ordered[:max_reviews]
    # Deterministic spread across the dataset to avoid silently analyzing only the newest first N reviews.
    step = len(reviews) / max_reviews
    return [reviews[min(int(i * step), len(reviews) - 1)] for i in range(max_reviews)]


def has_usable_openai_key(api_key: str | None = None) -> bool:
    """Return False for empty/common placeholder values used in sample .env files."""
    key = (api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")).strip()
    if not key:
        return False
    lowered = key.lower()
    placeholders = {
        "replace_me", "your_api_key", "your-openai-api-key", "changeme",
        "sk-replace-me", "sk-your-key-here",
    }
    if lowered in placeholders:
        return False
    if lowered.startswith(("replace_", "your_")):
        return False
    return True


def run_model_analysis(
    reviews: list[dict[str, Any]],
    goal: str,
    deterministic_stats: dict[str, Any],
    model: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not has_usable_openai_key(api_key):
        raise RuntimeError(
            "OPENAI_API_KEY is missing or still set to a placeholder. "
            "Either enable 'Use bundled cached demo' for offline testing, or put a real API key in .env."
        )

    selected = choose_reviews_for_model(reviews, goal)
    trimmed = []
    for review in selected:
        trimmed.append({
            "review_id": str(review.get("review_id", "")),
            "rating": review.get("rating"),
            "title": str(review.get("title", ""))[:200],
            "content": str(review.get("content", ""))[:1200],
            "version": str(review.get("version", ""))[:80],
            "updated": str(review.get("updated", ""))[:80],
        })

    configured_model = model or os.getenv("OPENAI_MODEL", "gpt-5-mini")
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError(
            "The 'openai' package is not installed. Run: pip install -r requirements.txt"
        ) from exc
    client = OpenAI(api_key=api_key)
    user_payload = {
        "analysis_goal": goal or "Identify the most actionable product problems and plan a small evidence-backed update.",
        "deterministic_stats": deterministic_stats,
        "review_sample_policy": {
            "total_clean_reviews": len(reviews),
            "reviews_sent_to_model": len(trimmed),
            "sampling_note": "All reviews are used when <=80; otherwise a deterministic spread is used unless the goal explicitly focuses on low ratings.",
        },
        "reviews": trimmed,
    }

    response = client.responses.create(
        model=configured_model,
        instructions=SYSTEM_INSTRUCTIONS,
        input=json.dumps(user_payload, ensure_ascii=False),
        max_output_tokens=7000,
    )
    result = _extract_json(response.output_text)
    metadata = {
        "provider": "OpenAI",
        "model": configured_model,
        "api": "Responses API",
        "temperature": "provider/model default",
        "review_count_sent": len(trimmed),
        "failure_handling": "JSON parse failure or API failure is surfaced to the UI; cached demo remains separately labeled.",
        "hallucination_controls": [
            "source IDs must come from supplied reviews",
            "unsupported trace links are removed or flagged by deterministic validation",
            "model receives deterministic statistics separately from semantic tasks",
        ],
    }
    return result, metadata
