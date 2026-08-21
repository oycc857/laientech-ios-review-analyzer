# Runtime AI Prompt Notes

The submitted application must perform semantic analysis **at runtime**, not merely use AI during coding. The actual runtime instruction is kept in `core/ai_analysis.py` as `SYSTEM_INSTRUCTIONS` so reviewers can inspect exactly what the model receives.

## Semantic responsibilities

The model is responsible for:

- discovering topics dynamically from the supplied reviews;
- consolidating concrete user problems;
- distinguishing support from conflicting evidence;
- assigning confidence/uncertainty;
- proposing evidence-grounded requirements;
- splitting requirements into small versions;
- producing requirement-linked test cases.

No workout-app-specific issue list, keyword mapping or requirement template is supplied.

## Core instruction shape

The runtime prompt instructs the model to:

1. use only the supplied reviews and deterministic statistics;
2. cite valid review IDs for every finding and requirement;
3. make `support_count` equal the unique supporting IDs;
4. keep conflicting reviews separate;
5. avoid treating a single preference as a high-confidence product fact;
6. mark weak evidence as uncertain;
7. only create requirements that solve problems visible in the cited reviews;
8. link each test case to its requirement and source reviews;
9. keep version planning small;
10. return JSON only.

## Runtime user payload

The model receives:

```json
{
  "analysis_goal": "<user entered goal>",
  "deterministic_stats": {
    "raw_count": 0,
    "clean_count": 0,
    "average_rating": 0,
    "low_rating_count": 0,
    "version_count": 0
  },
  "review_sample_policy": {
    "total_clean_reviews": 0,
    "reviews_sent_to_model": 0,
    "sampling_note": "..."
  },
  "reviews": [
    {
      "review_id": "...",
      "rating": 1,
      "title": "...",
      "content": "...",
      "version": "...",
      "updated": "..."
    }
  ]
}
```

## Output contract

The JSON output contains:

- `scope`
- `topics`
- `findings`
- `requirements`
- `version_plan`
- `test_cases`
- `limitations`

The exact field contract is also stored in `core/ai_analysis.py` as `ANALYSIS_SCHEMA_DESCRIPTION`.

## Post-model validation

The model is not trusted as the final authority. `core/validation.py` checks all referenced review IDs and requirement links. Broken references are removed and revisions are surfaced in the UI instead of being silently repaired with invented evidence.
