"""
Natural-language insight generation (Row 11.2): converts numeric
forecast/risk output into readable recommendations, per Table 3-2's
FR-04. Uses the raw HTTP API via `requests` rather than Google's SDK --
one fewer dependency, and this only needs a single simple
request/response, not the SDK's full feature surface.

Uses the Gemini API rather than Claude/OpenAI as FR-04 originally
specified -- a confirmed deviation (discussed and approved with the
project owner before switching, same as the ARIMA -> Holt-Winters swap
in apps.forecasting.ml.forecast_model), made for the group's own
financial reasons: a capstone project with no maintenance budget
shouldn't carry an ongoing paid API dependency for a handful of one-
sentence calls per night. Gemini's free tier (via Google AI Studio --
no credit card, no expiration) comfortably covers this system's actual
usage (see generate_insights_for_all_branches), nowhere near the free
tier's rate limits. Only aggregated, non-identifying data is ever sent
(branch names, product names, computed risk levels -- never raw
transactions or PII, matching the Responsible Use of AI data-
minimization commitment already made elsewhere), which keeps the free
tier's "prompts may be used to improve Google's products" caveat
low-risk for this specific use case.

Falls back to a plain, clearly-labeled template message when no API key
is configured or the API call fails -- the Decision Support System must
degrade gracefully rather than break the whole insight-generation step
just because a third-party API is unavailable (Phase 3 "Responsible Use
of AI": DSS output supports a human decision, it doesn't have to always
come from a live model call to be useful).
"""

import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# Gemini's model lineup moves fast -- if this specific model is ever
# retired, Google's deprecations page (ai.google.dev/gemini-api/docs/
# deprecations) is the place to check for its replacement. Flash (not
# Pro) deliberately chosen: free-tier eligible, and this task (one plain
# sentence from a short structured summary) doesn't need a larger model.
#
# Switched from gemini-2.5-flash (Oct 2026): confirmed via a live
# staging run that it now returns 404 Not Found on generateContent for
# this project's API key, even though models.list still advertises it.
# Per Google's own changelog, the 2.5 series is access-restricted (not
# deprecated) to keys that actively used it before this project's key
# was created -- new keys get this exact 404. Google's changelog
# recommends gemini-3.8-flash (GA since September 2026) for new
# projects, so that's what's used here now.
GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
)
REQUEST_TIMEOUT_SECONDS = 15

# Item #128 (Dean's Dec 12 letter): a live validation run against this exact
# model found every real response truncated to 4-6 words ("Items are:
# Spanish Latte,", "Croissant demand at"). Cause, confirmed against Google's
# own Gemini 3 developer docs and forum: Gemini 3's "thinking" tokens are
# spent out of the SAME maxOutputTokens budget as the visible answer, and
# thinkingLevel defaults to "high" when not set explicitly -- so the old
# 150-token budget (sized for gemini-2.5-flash, which had no such thinking
# step) was silently consumed by invisible reasoning before the model ever
# wrote the actual sentence. The budget below is raised with real headroom,
# and _call_gemini_api treats a MAX_TOKENS finish as a failure (falls back
# to the template) rather than ever showing a cut-off sentence to a branch
# owner.
#
# thinkingLevel update (2026-12-17): production started getting a hard
# `400 INVALID_ARGUMENT: "Thinking level MINIMAL is not supported for this
# model"` on every call starting 2026-12-15 -- confirmed live against the
# real Gemini API with this project's own key (see
# docs/SanServeAll_Gemini_Thinking_Level_Rejection_134.md for the full
# request/response evidence). Google silently dropped "MINIMAL" as a valid
# value for this model at some point after item #128 was fixed. Re-tested
# "LOW", "MEDIUM", and "HIGH" live: all three return 200 with a real,
# complete sentence. "LOW" is used below as the closest replacement to the
# original cost-conscious intent (least thinking-token spend of the three
# confirmed-working values).
MAX_OUTPUT_TOKENS = 500


def _build_prompt(insight_type, context):
    if insight_type == "STOCKOUT_WARNING":
        return (
            "You are a business analyst summarizing inventory risk for a small "
            "cafe's owner. Write ONE short, plain-language sentence (no bullet "
            "points, no markdown) warning about the following at-risk items. "
            "Be direct and actionable, not alarmist.\n\n"
            f"Branch: {context['branch_name']}\n"
            f"At-risk items: {context['at_risk_items']}"
        )
    if insight_type == "DEMAND_SUMMARY":
        return (
            "You are a business analyst summarizing a 7-day demand forecast "
            "for a small cafe's owner. Write ONE short, plain-language sentence "
            "(no bullet points, no markdown) highlighting the key trend.\n\n"
            f"Branch: {context['branch_name']}\n"
            f"Forecast summary: {context['forecast_summary']}"
        )
    raise ValueError(f"Unknown insight_type: {insight_type}")


def _call_gemini_api(prompt):
    api_key = getattr(settings, "GEMINI_API_KEY", None)
    if not api_key:
        return None

    try:
        response = requests.post(
            GEMINI_API_URL,
            headers={
                "x-goog-api-key": api_key,
                "content-type": "application/json",
            },
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "maxOutputTokens": MAX_OUTPUT_TOKENS,
                    "thinkingConfig": {"thinkingLevel": "LOW"},
                },
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        candidate = data["candidates"][0]
        finish_reason = candidate.get("finishReason")
        parts = candidate.get("content", {}).get("parts", [])
        text = parts[0]["text"].strip() if parts else ""

        if finish_reason == "MAX_TOKENS":
            # Even with thinkingLevel="LOW" and real headroom, Google's
            # own docs don't guarantee thinking tokens stay under the cap --
            # a MAX_TOKENS finish means the budget ran out before (or right
            # as) the model finished its sentence, so `text` here, even if
            # non-empty, may be a cut-off fragment. Never show a fragment to
            # a branch owner as if it were a complete recommendation.
            logger.warning(
                "Gemini response hit MAX_TOKENS (usageMetadata=%s); "
                "falling back to template message instead of a possibly "
                "truncated fragment: %r",
                data.get("usageMetadata"),
                text,
            )
            return None

        if text and not text.endswith((".", "!", "?")):
            # Item #133: a real production run on 2026-12-14 found Gemini
            # finishing with finishReason="STOP" (Google itself reporting
            # the response is complete) while the text was still an
            # unusable fragment -- "Please", "We need to run". finishReason
            # alone isn't a reliable signal that a response is actually a
            # finished sentence, so this checks the text itself: the prompt
            # always asks for ONE short sentence, so a response lacking
            # terminal punctuation is treated the same as a MAX_TOKENS cut-
            # off -- never shown to a branch owner as a complete answer.
            logger.warning(
                "Gemini response finished (finishReason=%s) without "
                "terminal punctuation, suggesting an incomplete sentence; "
                "falling back to template message instead: %r",
                finish_reason,
                text,
            )
            return None

        return text or None
    except Exception:
        logger.exception("Gemini API call failed; falling back to template message.")
        return None


def _template_fallback(insight_type, context):
    """A plain, rule-based sentence used when the AI API isn't available.
    Deliberately un-fancy -- it exists so the feature still produces
    SOMETHING useful, not to imitate what the AI would have said."""
    if insight_type == "STOCKOUT_WARNING":
        return (
            f"{context['branch_name']}: the following items are at risk of "
            f"running out soon -- {context['at_risk_items']}. Consider "
            "restocking soon."
        )
    if insight_type == "DEMAND_SUMMARY":
        return f"{context['branch_name']} 7-day forecast: {context['forecast_summary']}."
    raise ValueError(f"Unknown insight_type: {insight_type}")


def generate_insight(insight_type, context, force_template=False):
    """Returns (message: str, generated_by_ai: bool). Never raises --
    any failure in the AI call path falls back to the template, since a
    broken third-party API should never take down the whole insight
    generation step.

    `force_template=True` (set via SystemConfiguration.ai_insights_enabled,
    Row 12.2) skips the API call entirely regardless of whether a key is
    configured -- a genuine kill switch for the AI provider, not just a
    "try it and fall back" path."""
    prompt = _build_prompt(insight_type, context)
    ai_message = None if force_template else _call_gemini_api(prompt)

    if ai_message:
        return ai_message, True
    return _template_fallback(insight_type, context), False
