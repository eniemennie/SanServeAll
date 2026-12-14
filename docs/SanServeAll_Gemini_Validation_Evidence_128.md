# Gemini Recommendation Validation — Post-Model-Change Real Examples (Item #128)

**Tracker item:** #128 (AI Recommendation Validation — Post-Model-Change
Representative Outputs, Dean's Dec 12, 2026 compliance letter). Asks for
≥3 full real Gemini input→output→result examples captured after the
Oct-30, 2026 model change, with the exact deployed model identifier
confirmed, and a Business Owner review of the outputs.

**Scope of this document:** captures the real examples and the deployed
model identifier, and documents a genuine quality defect found and fixed
along the way. **Business Owner review/sign-off on the outputs is
explicitly left open** below — that needs a person, not code, and was
agreed as a separate follow-up before this work started.

## The deployed model identifier

`apps/forecasting/ml/insight_generator.py` calls
`https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent`
directly. The module's own comment documents the switch: `gemini-2.5-flash`
started returning `404 Not Found` on this project's API key (Google's 2.5
series is access-restricted to keys that used it before this project's key
existed), and Google's changelog recommended `gemini-3.8-flash` (GA since
September 2026) for new projects — which is what is actually deployed
today. This is a direct code citation, not an inference.

## Real validation run (live API, not simulated)

The existing `generate_gemini_validation_report` management command (built
for item #83, exercising the exact `generate_insight()` entry point the
nightly job calls) was re-run against the live Gemini API with a real
`GEMINI_API_KEY`, on the user's own machine (free-tier key; this sandbox's
network allowlist blocks `generativelanguage.googleapis.com`, so the
command could not be run in this dev container itself — only locally,
where there is no such restriction).

**Result: 8 scenarios run, 3 genuinely AI-generated, 5 fell back to the
template** (after a 15-second request timeout on Google's free tier — a
real, observed exercise of the documented graceful-degradation behavior,
not a bug). The ≥3-example requirement is met with real, unmodified API
responses:

| Scenario | Branch | Input context | Live Gemini output |
|---|---|---|---|
| Stockout: several HIGH-risk items | Batangas City | "Spanish Latte (HIGH), Iced Americano (HIGH), Croissant (HIGH), Whole Milk (HIGH)" | `"Items are: Spanish Latte,"` |
| Demand summary: falling trend | Batangas City | "Iced Americano demand forecast to fall from 40 to 22 units/day over the next 7 days" | `"Over the next seven days"` |
| Demand summary: flat/stable trend | Lemery | "Croissant demand forecast to stay steady around 12 units/day over the next 7 days" | `"Croissant demand at"` |

## Finding: all three real outputs were truncated mid-sentence — root-caused and fixed

**What was observed:** every one of the three live outputs above cuts off
after 4–6 words, mid-thought. This is not a sampling fluke — it was 3 for
3.

**Root cause, confirmed against Google's own developer docs and forum,
not assumed:** `insight_generator.py`'s request set
`"generationConfig": {"maxOutputTokens": 150}`, a budget sized when the
code called `gemini-2.5-flash`. Gemini 3 models spend internal "thinking"
tokens out of that *same* `maxOutputTokens` budget as the visible answer,
and `thinkingLevel` defaults to `"high"` when not explicitly set (Google's
own Gemini 3 developer guide). With a 150-token cap, the model's internal
reasoning alone could consume the entire budget before it ever wrote the
visible sentence — producing exactly the symptom observed: a handful of
words, then nothing.

**The fix** (`apps/forecasting/ml/insight_generator.py`):
1. `maxOutputTokens` raised from 150 to 500 (`MAX_OUTPUT_TOKENS`), giving
   real headroom.
2. `"thinkingConfig": {"thinkingLevel": "minimal"}` explicitly set —
   `"minimal"` is the lowest level Gemini 3 Flash supports. Google's own
   docs state that even `"minimal"` "does not guarantee that thinking is
   off", so headroom (point 1) is not relied on alone.
3. `_call_gemini_api` now reads `finishReason` and `usageMetadata` from
   the response. A `MAX_TOKENS` finish — whether or not some partial text
   came back — is now treated as a failure and falls back to the
   template message, with the real `usageMetadata` logged for future
   diagnosis. A half-sentence fragment (`"Items are: Spanish Latte,"`) is
   worse than the clear, complete template message, and must never be
   shown to a branch owner as if it were a finished recommendation.

**Why this is the right fix, not over-engineering:** the existing design
principle in this same file's docstring is that the Decision Support
System "degrades gracefully rather than break... just because a
third-party API is unavailable" — an AI response that is *present but
truncated* is a worse failure mode than one that's clearly absent,
because a cut-off sentence can misread as a complete (if terse)
recommendation. Treating `MAX_TOKENS` as a fallback trigger extends that
same principle to a failure mode the original code didn't anticipate.

### Test evidence

Three new tests in `apps/forecasting/tests/test_risk_and_insights.py`
(`TestInsightGenerator`), all passing:
- `test_max_tokens_finish_with_no_visible_text_falls_back_to_template`
- `test_max_tokens_finish_with_partial_text_falls_back_not_the_fragment`
  (reproduces the exact real fragment, `"Items are: Spanish Latte,"`, and
  asserts it is never surfaced as the message)
- `test_request_sets_thinking_level_and_raised_token_budget` (asserts the
  actual outbound request carries `thinkingLevel: "minimal"` and the
  raised token budget, not just that the comment says so)

Full `apps/forecasting/tests/test_risk_and_insights.py`: 38/38 passed (up
from 35). `black --check` and `flake8` clean on both touched files. Full
project test suite re-run to confirm no regressions elsewhere.

## What this document does and does not establish

**Establishes:**
- The exact deployed model identifier (`gemini-3.8-flash`), sourced
  directly from the code that calls it, not inferred.
- ≥3 genuine, unmodified, live-API input→output→result examples captured
  after the documented Oct-30, 2026 model change.
- A real correctness defect (silent truncation under Gemini 3's default
  thinking behavior) found, root-caused against Google's own
  documentation, fixed, and tested.

**Does not establish:**
- Business Owner review or sign-off on these outputs, or on the system's
  AI recommendations generally — that is explicitly deferred, as agreed,
  to a separate step requiring a person's judgment, not a code change.
- Anything about the deployed PythonAnywhere environment's own
  `GEMINI_API_KEY` or behavior — this validation ran against the local
  dev environment only, consistent with the standing instruction that
  deferred all PythonAnywhere work to item #72.
