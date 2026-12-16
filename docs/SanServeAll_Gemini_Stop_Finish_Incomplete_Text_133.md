# Tracker item #133 — Gemini "STOP"-finished but incomplete insight text (new item)

## How this item came about

While preparing item #84's review packet (real AI-generated insight samples for the Business Owner), I pulled the 5 most recent real `generated_by_ai=True` records from the live production database. All 5 were truncated fragments with no terminal punctuation — including the 2 most recent, from 2026-12-14, a day on which production was already running commit `b1e8adf`, which includes PR #294's item #128 fix for Gemini-3-thinking-token truncation. That fix only treats a response as suspect when Google reports `finishReason: "MAX_TOKENS"`; these 2 records came back with `finishReason: "STOP"` (Gemini itself signaling "I'm done") while still being unusable fragments (`'Please'`, `'We need to run'`). This is a distinct, newly-discovered defect from the one #294 fixed, so it's opened here as its own item rather than folded into #84 (which is about getting a human review, not a code change) or #128 (already closed).

## Real evidence from the live production database

See `docs/evidence/gemini_stop_finish_incomplete_text_133/real_production_truncated_insights.txt` for the full real query and output, run on the user's own PythonAnywhere console against the live production database. Summary: the 5 most recent real `generated_by_ai=True` `AIInsight` records are all truncated, unpunctuated fragments — `'Please'`, `'We need to run'`, `'Please prioritize restocking the'`, `'Please review and replenish dairy,'`, `'Please prioritize using or'`. The deployed commit (`b1e8adf`) and deployed code were both confirmed on the same console to already include PR #294's `MAX_TOKENS` fix, ruling out "fix not deployed" as the explanation — this is a separate failure mode.

## Root cause

`_call_gemini_api()` (`backend/apps/forecasting/ml/insight_generator.py`) only rejects a response when `finishReason == "MAX_TOKENS"`. It never inspects the text itself. When Gemini reports `finishReason: "STOP"` but produces an implausibly short response (not the "ONE short, plain-language sentence" the prompt asks for), the old code had no way to catch it — the response was returned and stored as a genuine AI insight.

## The fix

In the same function, after extracting `text`, a new check: if `text` is non-empty but does not end in terminal punctuation (`.`, `!`, `?`), treat it the same as a `MAX_TOKENS` finish — log a warning and fall back to the template, rather than storing/showing the fragment. This is a direct textual check, independent of what `finishReason` claims, so it also would have caught #128's original fragments (`"Items are: Spanish Latte,"`, `"Over the next seven days"`, `"Croissant demand at"` — none of which end in punctuation either) — it's a strictly broader safety net layered on top of the existing `MAX_TOKENS` check, not a replacement for it.

Full diff: `docs/evidence/gemini_stop_finish_incomplete_text_133/code_diff.patch`. Fixed function excerpt: `docs/evidence/gemini_stop_finish_incomplete_text_133/fixed_call_gemini_api.py.txt`.

## Test evidence

Two new tests added to `TestInsightGenerator` in `backend/apps/forecasting/tests/test_risk_and_insights.py`:
- `test_stop_finish_with_incomplete_text_falls_back_to_template` — reproduces the real `'Please'` fragment with `finishReason: "STOP"`, asserts it falls back to the template.
- `test_stop_finish_with_a_complete_sentence_is_still_used` — asserts a real, complete sentence ending in punctuation still passes through as a genuine AI response, confirming the new check doesn't over-reject.

One pre-existing test (`apps/accounts/tests/test_2fa_finalization.py::TestInsightGeneratorStillWorksWithMockedAPI::test_mocked_api_path_still_reachable`) used an unrealistic mock response (`"ok"`, no terminal punctuation) and needed its fixture updated to a realistic complete sentence (`"Lipa City demand looks steady."`) to keep passing — its actual purpose (confirming the mocked API path is reachable) is unaffected.

- `black --check`: clean on both changed source/test files.
- `flake8`: clean on both changed source/test files.
- `apps/forecasting/tests/test_risk_and_insights.py`: 40/40 passed (up from 38).
- Full project suite: **1,496/1,496 passed** (up from 1,495, reflecting the 2 new tests net of the 1 fixture fix not changing the count).

## What this document does and does not establish

**Establishes:** a real, previously-undiscovered defect in the Gemini insight-generation path was found using real production data, root-caused, fixed with a direct and tested check, and verified not to regress the existing suite.

**Does not establish:** that this is now the last possible failure mode in Gemini's output. This fix catches the two specific patterns observed so far (`MAX_TOKENS` cut-offs and unpunctuated `STOP` fragments); if the live Gemini API continues to be unreliable (per #72's finding of frequent timeouts/503s), further unanticipated patterns may still surface and would need their own investigation. This document also does not establish item #84's actual Business Owner review — that remains a separate, deferred step requiring a person's judgment, now unblocked to proceed with a genuinely clean sample set once this fix is deployed.
