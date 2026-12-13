# Gemini Integration: Manuscript Wording Confirmation (Revision #81)

## Confirmed scope

`apps/forecasting/ml/insight_generator.py`'s own module docstring
states its role explicitly: it converts *already-computed* numeric
forecast/risk output into a readable recommendation. It does not
perform forecasting (that's Holt-Winters) or risk classification
(that's the rule-based classifier) -- both of those run independently
and populate the context dict *before* `generate_insight()` is ever
called. The Gemini call is the last, purely cosmetic/phrasing step in
the pipeline, not a decision-making one.

This is confirmed correct against the manuscript's description, with
one clarification worth stating explicitly in the manuscript itself
(see `docs/SanServeAll_FR03_Components.md`, Revision #29, for the full
four-component breakdown): FR-03/FR-04 should name Gemini specifically
as a natural-language phrasing layer over outputs from the other three
components, not as part of the forecasting or risk-scoring computation
itself.

## No code changes

Nothing here required a code change -- the implementation already
matches this description; only the manuscript's own wording needed
confirming. No source code changed.
