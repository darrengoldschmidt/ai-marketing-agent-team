"""
Vision-categorize helpers for the competitive-recon agent.

Per D-040, the actual vision call runs inside the Claude Code subagent
(`.claude/agents/competitive-recon.md`) via its native multimodal Read tool —
NOT via the Anthropic Messages API. The subagent invocation is subscription-
billed; no AGENT_ANTHROPIC_API_KEY needed.

What this module provides
-------------------------
- prompt_for_ad(ad, business_profile)
      Build the prompt the agent (or a test harness) sends to the vision pass
      for ONE ad. The prompt instructs the model to Read the screenshot at
      ad['screenshot_local_path'] and emit a single JSON object matching
      schemas/CompetitiveReconExtraction.schema.json.

- parse_extraction_response(text)
      Parse the model's reply, strip any pre-amble markdown, JSON-load, return
      the extraction dict. Raises VisionCategorizeError on parse failure.

- CostAccumulator(cap_usd)
      Mirror of lib/asset_gen/CostAccumulator. Charges BEFORE each call so
      cap-exceeded raises without spending. Under D-040 the per-call cost is
      typically $0.00 (subscription-billed), but the column persists for
      accounting symmetry with creative_attributes.

What this module does NOT do
----------------------------
- Make any model API call. The agent owns that surface.
- Open network sockets. Pure stdlib computation only.

Stdlib only (json + re + textwrap). No anthropic SDK install.
"""

from __future__ import annotations

import json
import re
import textwrap


class VisionCategorizeError(RuntimeError):
    pass


class CostCapHalt(VisionCategorizeError):
    """Raised when an extraction call would exceed the per-cycle cost cap."""


class CostAccumulator:
    """Tracks per-cycle USD spend across vision extraction calls.

    Mirrors lib/asset_gen/CostAccumulator. Charges BEFORE the call so a
    cap-exceeded condition raises without spending. Under D-040 the per-call
    cost is typically zero (subscription-billed); the accumulator still
    exists so a future API-fallback or batch-priced model surface can
    enforce a cap.
    """

    def __init__(self, cap_usd: float = 5.0):
        self.cap_usd = float(cap_usd)
        self.spent_usd = 0.0
        self.history: list[dict] = []

    def charge(self, amount_usd: float, *, label: str) -> None:
        projected = self.spent_usd + float(amount_usd)
        if projected > self.cap_usd:
            raise CostCapHalt(
                f"cost cap ${self.cap_usd:.2f} exceeded by {label} "
                f"(spent ${self.spent_usd:.4f}, this call ${amount_usd:.4f})"
            )
        self.spent_usd = projected
        self.history.append({"label": label, "amount_usd": float(amount_usd)})


# ──────────────────────────────────────────────────────────────────────────
# Closed enums — also encoded in schemas/CompetitiveReconExtraction.schema.json
# Duplicated here so the prompt can render them verbatim into the instructions.
# Single source of truth: keep the schema and this list in lockstep.
# ──────────────────────────────────────────────────────────────────────────

PRIMARY_VISUAL_STYLE_VALUES = [
    "editorial_documentary",
    "typographic_poster",
    "pov_native",
    "environmental_gritty",
    "framework_diagram",
]

OFFER_TYPE_VALUES = [
    "free_webinar",
    "free_training",
    "lead_magnet",
    "discount_offer",
    "trial_signup",
    "direct_purchase",
    "book_call",
    "newsletter_signup",
    "app_install",
    "brand_awareness",
    "unknown",
]

LONGEVITY_BUCKETS = ["under_30d", "30_to_90d", "90_to_365d", "over_365d", "unknown"]

# Canonical anti-pattern flag vocabulary. The agent prompt documents that the
# agent MAY surface additional tags; these are the well-known classes the
# aggregator recognizes by name. Free-form tags pass through.
KNOWN_ANTI_PATTERN_FLAGS = [
    "explicit_outcome_promise",
    "cherry_picked_testimonial",
    "athletic_only_imagery",
    "before_after_dramatic",
    "fear_based_framing",
    "scarcity_countdown_timer",
    "fake_authority_signaling",
    "guru_only_aesthetic",
    "logo_pixel_perfect_unrealistic",
    "stock_photo_template_look",
]


def compute_longevity_bucket(days: int | None) -> str:
    if days is None:
        return "unknown"
    if days < 30:
        return "under_30d"
    if days < 90:
        return "30_to_90d"
    if days < 365:
        return "90_to_365d"
    return "over_365d"


_PROMPT_TEMPLATE = textwrap.dedent(
    """\
    You are running one ad through the competitive-recon vision-extraction
    pass (Session B of the research-driven agent upgrade — see DECISIONS.md
    D-040). Read the ad's screenshot via your built-in Read tool, examine
    the primary_text + page_name + matched_query, and emit a single JSON
    object matching schemas/CompetitiveReconExtraction.schema.json.

    BUSINESS UNDER RECON (for context — DO NOT confuse with the advertiser
    you are extracting attributes from):
      business_id:    {business_id}
      positioning:    {positioning}
      voice:          {voice}

    AD TO EXTRACT FROM:
      ad_archive_id:           {ad_archive_id}
      page_name:               {page_name}
      matched_query:           {matched_query}
      first_seen:              {first_seen}
      computed_longevity_days: {longevity_days}
      computed_longevity_bucket: {longevity_bucket}
      format:                  {format}
      primary_text:            {primary_text!r}

      screenshot_local_path:   {screenshot_local_path}
      vision_input_present:    {vision_input_present}

      {vision_directive}

    OUTPUT — emit ONLY a single JSON object. No prose. No markdown fence.
    Required fields (the schema validator will refuse anything missing):

      business_id:               (verbatim from above)
      cycle_id:                  {cycle_id}
      ad_archive_id:             (verbatim from above)
      page_name:                 (verbatim from above)
      matched_query:             (verbatim from above)
      extracted_at:              (ISO-8601 timestamp now)
      model_used:                "claude-sonnet-4-6"
      extraction_attempt_count:  1
      extraction_cost_usd:       0.0
      screenshot_local_path:     (verbatim from above; null if none)
      vision_input_present:      (verbatim from above)

      hook_pattern:              short_tag (e.g., "leader_culture_workshop",
                                  "free_training_funnel", "discount_offer",
                                  "before_after_transformation",
                                  "identity_callout_athlete"). Concise, snake_case.

      hook_text_normalized:      ≤200 char paraphrase of the actual hook copy
                                  (null acceptable if no clear hook)

      primary_visual_style:      ONE of {primary_visual_style_values}.
                                  Decision tree:
                                  - editorial_documentary: natural-light
                                    photography, restrained, magazine-feel
                                  - typographic_poster: bold text overlay on
                                    solid/simple background, text-dominant
                                  - pov_native: iPhone/POV aesthetic, native-feel
                                  - environmental_gritty: high-contrast, real,
                                    unposed, workshop/street/kitchen
                                  - framework_diagram: clean diagrammatic
                                    sketch/whiteboard, named framework visual

      secondary_visual_styles:   array of 0-3 free-form additive tags
                                  (e.g., "founder_talking_head",
                                  "text_overlay_bold", "checklist_in_image",
                                  "before_after_split")

      offer_type:                ONE of {offer_type_values}.
                                  Pick "unknown" only when the offer is
                                  genuinely ambiguous, not when you didn't
                                  bother reading.

      longevity_days:            (verbatim integer from above, or null)
      longevity_bucket:          (verbatim from above)

      audience_signal:           short free-form tag, who this ad is targeting
                                  (e.g., "athletic_coaches",
                                  "high_performers_male", "parents_of_athletes",
                                  "corporate_leaders"). null acceptable.

      anti_pattern_flags:        array of 0-N tags. Anti-patterns are
                                  patterns this ad uses that are anti-patterns
                                  FOR THE BUSINESS UNDER RECON given its
                                  positioning + voice. Known classes:
                                  {known_anti_pattern_flags}.
                                  You may surface additional tags; keep them
                                  snake_case + short.

      differentiation_notes:     one-sentence prose: what this ad's positioning
                                  is, and where the white-space is relative to
                                  the business under recon. null acceptable.

      extraction_notes:          free-form (e.g., "no_local_screenshot_available
                                  — copy-only extraction", "unusual_format")

    Examples that would be invalid:
      - emitting both 'unknown' offer_type AND clear discount copy ("50% off")
      - leaving hook_pattern null when there is clear hook copy
      - using a primary_visual_style outside the closed enum (the schema refuses)
      - leaving extracted_at as a placeholder (use a real timestamp)

    Return ONLY the JSON. No leading prose. No code fence.
    """
)


def prompt_for_ad(
    ad: dict,
    *,
    business_id: str,
    cycle_id: str,
    business_positioning: str = "(not provided)",
    business_voice: str = "(not provided)",
) -> str:
    """Build the per-ad vision-extraction prompt.

    Caller (the agent or test harness) sends this string to the vision pass.
    `ad` is one AdsLibraryEntry dict from the corpus.
    """
    longevity_days = ad.get("longevity_days")
    if longevity_days is None and ad.get("first_seen"):
        longevity_days = _compute_longevity_days(ad["first_seen"])
    longevity_bucket = compute_longevity_bucket(longevity_days)

    local_path = ad.get("screenshot_local_path")
    vision_input_present = bool(local_path)
    vision_directive = (
        f"Read the image at {local_path.replace('file://', '')!r} via your Read tool BEFORE writing the JSON. "
        "Examine the actual visual: subject framing, color palette, typography, presence/absence of "
        "text overlay, founder-on-camera, before/after, etc."
        if vision_input_present
        else "No local screenshot available — fall back to copy-only extraction. "
             "Reason about primary_visual_style from primary_text + format + page_name signals only. "
             "Set extraction_notes='no_local_screenshot_available — copy-only extraction'."
    )

    return _PROMPT_TEMPLATE.format(
        business_id=business_id,
        cycle_id=cycle_id,
        positioning=business_positioning,
        voice=business_voice,
        ad_archive_id=ad.get("ad_archive_id"),
        page_name=ad.get("page_name"),
        matched_query=ad.get("matched_query"),
        first_seen=ad.get("first_seen") or "(unknown)",
        longevity_days=longevity_days if longevity_days is not None else "null",
        longevity_bucket=longevity_bucket,
        format=ad.get("format") or "unknown",
        primary_text=(ad.get("primary_text") or "")[:2000],
        screenshot_local_path=local_path or "null",
        vision_input_present=str(vision_input_present).lower(),
        vision_directive=vision_directive,
        primary_visual_style_values=json.dumps(PRIMARY_VISUAL_STYLE_VALUES),
        offer_type_values=json.dumps(OFFER_TYPE_VALUES),
        known_anti_pattern_flags=json.dumps(KNOWN_ANTI_PATTERN_FLAGS),
    )


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _compute_longevity_days(first_seen: str, today_iso: str | None = None) -> int | None:
    """Compute longevity from first_seen strings like 'Sep 14, 2024'.

    Returns None on parse failure. Pure stdlib; no datetime-parsing libs.
    """
    if not first_seen:
        return None
    m = re.match(r"\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})", first_seen)
    if not m:
        return None
    mon = _MONTHS.get(m.group(1)[:3].lower())
    if mon is None:
        return None
    day = int(m.group(2))
    year = int(m.group(3))

    from datetime import date
    try:
        first = date(year, mon, day)
    except ValueError:
        return None
    if today_iso:
        try:
            yr, mo, da = [int(x) for x in today_iso.split("-")[:3]]
            today = date(yr, mo, da)
        except Exception:
            today = date.today()
    else:
        today = date.today()
    delta = (today - first).days
    return delta if delta >= 0 else None


def parse_extraction_response(text: str) -> dict:
    """Parse a model reply containing a CompetitiveReconExtraction JSON.

    Strips ``` fences if present, finds the first balanced { ... }, json.loads.
    Raises VisionCategorizeError with a short diagnostic on failure. Does
    NOT schema-validate — that's the caller's job (validate.py).
    """
    if not text or not isinstance(text, str):
        raise VisionCategorizeError("empty response")

    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_nl = cleaned.find("\n")
        if first_nl == -1:
            raise VisionCategorizeError("opening code fence without newline")
        cleaned = cleaned[first_nl + 1:]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[: -3]

    cleaned = cleaned.strip()
    start = cleaned.find("{")
    if start == -1:
        raise VisionCategorizeError(f"no JSON object found in response (first 200: {cleaned[:200]!r})")

    depth = 0
    end = -1
    in_str = False
    esc = False
    for i, ch in enumerate(cleaned[start:], start=start):
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end == -1:
        raise VisionCategorizeError("unbalanced braces in response")

    blob = cleaned[start:end]
    try:
        return json.loads(blob)
    except json.JSONDecodeError as e:
        raise VisionCategorizeError(f"json.loads failed: {e}; first 200: {blob[:200]!r}")
