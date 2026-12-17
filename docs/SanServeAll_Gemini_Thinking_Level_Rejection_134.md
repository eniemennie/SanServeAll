# Tracker item #134 — Gemini API rejected `thinkingLevel="minimal"` starting 2026-12-15 (new item)

## How this item came about

While investigating item #84 (Gemini Recommendation Usefulness — Business Owner review), a direct query of the real production database (via the user's own PythonAnywhere console) found that **zero** `AIInsight` records in the entire production history have ever been a complete, properly-punctuated real AI sentence. Earlier `generated_by_ai=True` records were the item #133 fragments (`"Please"`, `"We need to run"`); since the #133 fix was deployed, every single nightly run has fallen back to the template for all three branches.

## Real evidence

The user's PythonAnywhere Scheduled Task log for `run_nightly_insight_generation` (pulled directly from the Tasks tab, covering 2026-12-13 through 2026-12-16) shows the failure mode changing over time:

- **2026-12-13:** read timeouts, then `503 Service Unavailable` — transient, consistent with the already-documented #72 finding of intermittent Gemini unreliability.
- **2026-12-14:** one `503`, but 2 of 3 branch calls succeeded (`"Insight generation job completed: 3 insights, 2 from live AI call"`).
- **2026-12-15 and 2026-12-16:** every single call (all 3 branches, both nights) failed with **`400 Client Error: Bad Request`** — a categorically different failure mode from a `503` or a timeout. A `400` means Google is rejecting the request itself, not merely being unavailable.

A live, direct call to the real Gemini API (`generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent`), using the project's own real `GEMINI_API_KEY` from the production `.env`, reproduced the exact same request shape the deployed code sends, and returned:

```json
{
  "error": {
    "code": 400,
    "message": "Thinking level MINIMAL is not supported for this model. Please retry with other thinking level.",
    "status": "INVALID_ARGUMENT"
  }
}
```

This is a direct, named rejection of the `thinkingLevel: "minimal"` value by Google — not a transient outage, not a code bug on this project's side in the sense of faulty logic, but an upstream API contract change. The deployed code's own comment (written for item #128) stated `"minimal" is the lowest level Flash supports` — that was accurate when #128 was fixed, but Google silently narrowed what this model accepts sometime between item #128's fix and 2026-12-15.

## Confirming the fix, live

Re-tested the same request shape against the real API with `thinkingLevel` set to `"LOW"`, `"MEDIUM"`, and `"HIGH"`:

- `LOW` → `200`, real complete sentence: *"Hello, I hope you have a wonderful day!"*
- `MEDIUM` → `200`, real complete sentence: *"Hello, it is wonderful to meet you!"*
- `HIGH` → `200`, real complete sentence: *"Hello, it is nice to meet you!"*

All three are accepted by Google's API and return a complete, properly-punctuated response. `LOW` was chosen for the fix as the closest replacement to the original cost-conscious ("minimal" thinking-token spend) intent of items #128/#133.

## The fix

`backend/apps/forecasting/ml/insight_generator.py::_call_gemini_api` — changed `"thinkingConfig": {"thinkingLevel": "minimal"}` to `"thinkingConfig": {"thinkingLevel": "LOW"}`. Updated the adjacent module-level comment (originally written for #128) to record this finding and the date, following the same pattern as the #128/#133 comments already in that file.

## Test evidence

`apps/forecasting/tests/test_risk_and_insights.py::TestGenerateInsight::test_request_sets_thinking_level_and_raised_token_budget` previously asserted the literal sent config was `{"thinkingLevel": "minimal"}`. Updated to assert `{"thinkingLevel": "LOW"}`, with its docstring updated to explain why. No other test referenced the literal value.

## What this document does and does not establish

**Establishes:** a real, previously-undiscovered defect (an upstream API contract change silently breaking a previously-correct configuration value) was found using real production task logs and a real production API key, root-caused with the API's own error message, and the fix was verified live against the real API before being applied in code — not guessed.

**Does not establish:** that `LOW` will remain accepted indefinitely, or that this is the last time Google changes this model's accepted parameter values. If Gemini output reliability issues resurface after this fix is deployed, that would need its own fresh investigation rather than being assumed to be the same root cause as #72, #128, #133, or this item. This document also does not establish item #84's actual Business Owner review — that remains a separate, deferred step requiring a person's judgment, now meaningfully more likely to have genuine complete samples to review once this fix is deployed to production (deployment itself falls under item #72's already-noted PythonAnywhere sync process).
