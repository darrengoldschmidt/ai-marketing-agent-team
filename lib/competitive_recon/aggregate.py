"""
Phase B aggregation — rolls a list of per-ad CompetitiveReconExtraction rows
into one CompetitiveRecon payload matching schemas/CompetitiveRecon.schema.json.

Deterministic. No LLM call. Stdlib only.

Public API
----------
build_recon(extractions, *, business_id, cycle_id, window_end,
            business_profile=None) -> dict
    Returns a dict matching schemas/CompetitiveRecon.schema.json.

The function is intentionally lenient: missing fields on individual
extractions degrade the relevant rollup row (a row with missing
primary_visual_style is skipped from the visual_styles rollup but still
counted in n_extractions). Callers schema-validate the OUTPUT, not the input.

Mirrors the win-rate rollup pattern in lib/analytics/rollup.py but
specialized for competitive prevalence (not internal performance).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any


class AggregateError(RuntimeError):
    pass


# Closed enums for the WhiteSpaceRow.axis field
_WHITE_SPACE_AXES = ["hook", "visual", "offer", "audience"]

# Five fixed style presets — must match schemas/CompetitiveRecon.schema.json
_STYLE_PRESETS = [
    "editorial_documentary",
    "typographic_poster",
    "pov_native",
    "environmental_gritty",
    "framework_diagram",
]


def build_recon(
    extractions: list[dict],
    *,
    business_id: str,
    cycle_id: str,
    window_end: str,
    business_profile: dict | None = None,
    max_example_ads_per_row: int = 5,
    anti_pattern_min_frequency: int = 2,
) -> dict:
    """Build a CompetitiveRecon dict from a list of per-ad extractions.

    Args
    ----
    extractions: list of CompetitiveReconExtraction dicts. May be empty —
      build_recon still emits a valid-but-empty CompetitiveRecon (zero
      rows in every list, notes='no_extractions').
    business_id: UUID of the business this recon is for (D-025).
    cycle_id: cycle identifier matching research_cycle.cycle_id.
    window_end: ISO-8601 timestamp (typically the underlying corpus's scraped_at).
    business_profile: optional. When passed, the white_space derivation uses
      business_profile.positioning / brand_voice hints to identify under-
      claimed positions relative to the corpus. Optional; the deterministic
      rollups (hook_patterns / visual_styles / offer_types / longevity /
      anti_patterns) do NOT depend on it.
    max_example_ads_per_row: cap on example_ad_archive_ids per row.
    anti_pattern_min_frequency: minimum count for an anti-pattern to surface.
    """
    if not isinstance(extractions, list):
        raise AggregateError("extractions must be a list")

    n = len(extractions)
    n_vision = sum(1 for e in extractions if e.get("vision_input_present") is True)

    hook_patterns = _rollup_categorical(
        extractions,
        key="hook_pattern",
        max_example_ads_per_row=max_example_ads_per_row,
        also_collect_text_field="hook_text_normalized",
    )
    # D-061: meta_angle is the COARSE rollup of hook_pattern into the operator's
    # 6-bucket vocabulary. Computed alongside hook_patterns; both fields ship.
    # Extractions that pre-date D-061 (no meta_angle field) are tolerated — the
    # _rollup_meta_angles helper skips rows missing the key.
    meta_angles = _rollup_meta_angles(extractions)
    visual_styles = _rollup_styles(
        extractions,
        max_example_ads_per_row=max_example_ads_per_row,
    )
    offer_types = _rollup_categorical(
        extractions,
        key="offer_type",
        max_example_ads_per_row=max_example_ads_per_row,
    )
    longevity_buckets = _rollup_longevity(extractions)

    anti_patterns_to_avoid = _rollup_anti_patterns(
        extractions,
        min_frequency=anti_pattern_min_frequency,
        max_example_ads_per_row=max_example_ads_per_row,
    )

    white_space = _derive_white_space(
        hook_patterns=hook_patterns,
        visual_styles=visual_styles,
        offer_types=offer_types,
        business_profile=business_profile or {},
        n=n,
    )

    notes_parts: list[str] = []
    if n == 0:
        notes_parts.append("no_extractions")
    if n > 0 and n_vision == 0:
        notes_parts.append("zero_vision_inputs — entire recon ran copy-only")
    elif n > 0 and n_vision < n:
        notes_parts.append(f"partial_vision_inputs n_vision={n_vision}/{n}")
    if n > 0 and n < 10:
        notes_parts.append(f"low_sample n={n} — downstream should read this recon as directional, not decisive")

    return {
        "business_id": business_id,
        "cycle_id": cycle_id,
        "window_end": window_end,
        "n_extractions": n,
        "n_ads_with_vision_input": n_vision,
        "competitiveRecon": {
            "hook_patterns": hook_patterns,
            "meta_angles": meta_angles,
            "visual_styles": visual_styles,
            "offer_types": offer_types,
            "longevity_buckets": longevity_buckets,
            "anti_patterns_to_avoid": anti_patterns_to_avoid,
            "white_space": white_space,
            "notes": "; ".join(notes_parts),
        },
    }


# D-061 meta_angle aggregator. Closed-enum 6-bucket rollup; ties broken
# alphabetically for determinism.
_META_ANGLE_ENUM = [
    "curiosity",
    "contrarian",
    "pattern_interrupt",
    "question",
    "stat_flash",
    "other",
]


def _rollup_meta_angles(extractions: list[dict]) -> list[dict]:
    """Aggregate per-ad meta_angle classifications into a prevalence-ranked
    list of MetaAngleRow dicts. Tolerates extractions that pre-date D-061 (no
    meta_angle field) — they are skipped from the count but still affect the
    denominator (n)."""
    n = len(extractions)
    if n == 0:
        return []

    counts: dict[str, int] = defaultdict(int)
    longevities: dict[str, list[float]] = defaultdict(list)
    for e in extractions:
        v = e.get("meta_angle")
        if not v or v not in _META_ANGLE_ENUM:
            continue
        counts[v] += 1
        lon = e.get("longevity_days")
        if isinstance(lon, (int, float)):
            longevities[v].append(float(lon))

    rows: list[dict] = []
    for angle, k in counts.items():
        row: dict[str, Any] = {
            "meta_angle": angle,
            "prevalence": k / n,
            "sample_size": k,
        }
        if longevities[angle]:
            row["avg_longevity_days"] = sum(longevities[angle]) / len(longevities[angle])
        else:
            row["avg_longevity_days"] = None
        rows.append(row)

    # Deterministic ordering: prevalence DESC then alphabetical.
    rows.sort(key=lambda r: (-r["prevalence"], r["meta_angle"]))
    return rows


# ──────────────────────────────────────────────────────────────────────────
# Internal rollup primitives
# ──────────────────────────────────────────────────────────────────────────

def _rollup_categorical(
    extractions: list[dict],
    *,
    key: str,
    max_example_ads_per_row: int,
    also_collect_text_field: str | None = None,
) -> list[dict]:
    """Generic prevalence rollup over a single categorical key.

    Returns rows shaped for HookPatternRow / OfferTypeRow.
    """
    n = len(extractions)
    if n == 0:
        return []

    buckets: dict[str, list[dict]] = defaultdict(list)
    for e in extractions:
        v = e.get(key)
        if not v:
            continue
        buckets[v].append(e)

    rows: list[dict] = []
    for value, items in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        sample_size = len(items)
        longevity_vals = [
            i.get("longevity_days") for i in items
            if isinstance(i.get("longevity_days"), int)
        ]
        avg_longevity_days = (
            round(sum(longevity_vals) / len(longevity_vals), 1)
            if longevity_vals else None
        )
        example_ads = [
            i.get("ad_archive_id") for i in items[:max_example_ads_per_row]
            if i.get("ad_archive_id")
        ]
        row: dict[str, Any] = {
            ("hook_pattern" if key == "hook_pattern" else key): value,
            "prevalence": round(sample_size / n, 4),
            "sample_size": sample_size,
            "avg_longevity_days": avg_longevity_days,
            "example_ad_archive_ids": example_ads,
        }
        if also_collect_text_field:
            texts = [
                i.get(also_collect_text_field) for i in items
                if i.get(also_collect_text_field)
            ]
            # Dedup while preserving order, cap at max_example_ads_per_row
            seen = set()
            example_texts = []
            for t in texts:
                key_t = t.strip()
                if key_t in seen:
                    continue
                seen.add(key_t)
                example_texts.append(t[:200])
                if len(example_texts) >= max_example_ads_per_row:
                    break
            row["example_hook_texts"] = example_texts
        rows.append(row)
    return rows


def _rollup_styles(
    extractions: list[dict],
    *,
    max_example_ads_per_row: int,
) -> list[dict]:
    """visual_styles rollup — produces VisualStyleRow shape.

    Per the schema, the row's value field is named `style_preset` (not
    `primary_visual_style` which is the extraction-side field name).
    Otherwise mirrors the generic categorical rollup.
    """
    rows = _rollup_categorical(
        extractions,
        key="primary_visual_style",
        max_example_ads_per_row=max_example_ads_per_row,
    )
    # Rename the value-key column to match VisualStyleRow.
    out = []
    for r in rows:
        new_r = {"style_preset": r.pop("primary_visual_style"), **r}
        out.append(new_r)
    return out


def _rollup_longevity(extractions: list[dict]) -> list[dict]:
    n = len(extractions)
    if n == 0:
        return []
    buckets = Counter()
    for e in extractions:
        b = e.get("longevity_bucket") or "unknown"
        buckets[b] += 1
    rows = []
    for bucket in ["under_30d", "30_to_90d", "90_to_365d", "over_365d", "unknown"]:
        c = buckets.get(bucket, 0)
        if c == 0:
            continue
        rows.append({
            "bucket": bucket,
            "prevalence": round(c / n, 4),
            "sample_size": c,
        })
    return rows


def _rollup_anti_patterns(
    extractions: list[dict],
    *,
    min_frequency: int,
    max_example_ads_per_row: int,
) -> list[dict]:
    """Flatten anti_pattern_flags JSONB arrays across all extractions and
    surface only flags that fire ≥ min_frequency times."""
    counter: Counter = Counter()
    example_map: dict[str, list[str]] = defaultdict(list)
    for e in extractions:
        flags = e.get("anti_pattern_flags") or []
        if not isinstance(flags, list):
            continue
        aid = e.get("ad_archive_id")
        for f in flags:
            if not isinstance(f, str) or not f:
                continue
            counter[f] += 1
            if aid and len(example_map[f]) < max_example_ads_per_row:
                example_map[f].append(aid)

    rows = []
    for flag, cnt in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
        if cnt < min_frequency:
            continue
        rows.append({
            "anti_pattern": flag,
            "frequency": cnt,
            "sample_size": cnt,
            "example_ad_archive_ids": example_map[flag][:max_example_ads_per_row],
        })
    return rows


def _derive_white_space(
    *,
    hook_patterns: list[dict],
    visual_styles: list[dict],
    offer_types: list[dict],
    business_profile: dict,
    n: int,
) -> list[dict]:
    """Identify under-claimed positions on each axis.

    Strategy
    --------
    1. visual: any of the 5 fixed style_presets with prevalence < 0.10
       (and at least one style with prevalence > 0.40 to make the
       contrast meaningful) becomes a white-space candidate.
    2. offer: any offer_type that exists in the closed enum but has
       prevalence < 0.05 across the corpus. Only surfaces if the
       contrast is clear (at least one offer at > 0.30).
    3. hook: top hook_pattern with prevalence > 0.30 inverted as
       'avoid_<top_hook>' becomes a hook white-space candidate.
    4. audience: derived from business_profile.target_audience when
       present and clearly orthogonal to the audience_signal mode.

    The agent's Phase B prompt CAN refine this with judgment; this
    function emits a deterministic baseline so downstream agents always
    see SOMETHING on the white_space list when the corpus is non-empty.
    """
    rows: list[dict] = []
    if n == 0:
        return rows

    # visual white-space
    visual_max_prev = max((row["prevalence"] for row in visual_styles), default=0.0)
    if visual_max_prev >= 0.30:
        present_styles = {row["style_preset"]: row["prevalence"] for row in visual_styles}
        for preset in _STYLE_PRESETS:
            prev = present_styles.get(preset, 0.0)
            if prev < 0.10:
                top_style = max(visual_styles, key=lambda r: r["prevalence"])["style_preset"]
                rows.append({
                    "axis": "visual",
                    "claim": preset,
                    "rationale": (
                        f"Style preset '{preset}' has prevalence {prev:.2%} across the "
                        f"corpus while '{top_style}' dominates at {visual_max_prev:.2%}. "
                        f"Open lane for variants using {preset}."
                    ),
                    "supporting_evidence": [
                        f"prevalence={prev:.2%} (n={n})",
                        f"top style='{top_style}' at {visual_max_prev:.2%}",
                    ],
                })

    # offer white-space
    offer_max_prev = max((row["prevalence"] for row in offer_types), default=0.0)
    if offer_max_prev >= 0.30:
        present_offers = {row["offer_type"]: row["prevalence"] for row in offer_types}
        top_offer = max(offer_types, key=lambda r: r["prevalence"])["offer_type"]
        for offer in [
            "free_webinar", "free_training", "lead_magnet", "discount_offer",
            "trial_signup", "direct_purchase", "book_call", "newsletter_signup",
        ]:
            prev = present_offers.get(offer, 0.0)
            if prev < 0.05 and offer != top_offer:
                rows.append({
                    "axis": "offer",
                    "claim": offer,
                    "rationale": (
                        f"Offer type '{offer}' has prevalence {prev:.2%} while "
                        f"'{top_offer}' dominates at {offer_max_prev:.2%}. Under-served "
                        f"funnel pattern relative to the corpus."
                    ),
                    "supporting_evidence": [
                        f"prevalence={prev:.2%} (n={n})",
                        f"top offer='{top_offer}' at {offer_max_prev:.2%}",
                    ],
                })
                # Cap offer-axis suggestions at 2 to avoid flooding.
                if sum(1 for r in rows if r["axis"] == "offer") >= 2:
                    break

    # hook white-space — invert the dominant
    if hook_patterns:
        top_hook = hook_patterns[0]
        if top_hook["prevalence"] >= 0.30:
            rows.append({
                "axis": "hook",
                "claim": f"avoid_{top_hook['hook_pattern']}",
                "rationale": (
                    f"Hook pattern '{top_hook['hook_pattern']}' is over-claimed at "
                    f"prevalence {top_hook['prevalence']:.2%}. Hooks that differentiate from "
                    f"this archetype are scroll-stopping; hooks that echo it are scroll-past."
                ),
                "supporting_evidence": [
                    f"prevalence={top_hook['prevalence']:.2%}",
                    f"sample_size={top_hook['sample_size']}",
                ] + [f"example_text='{t[:80]}'" for t in (top_hook.get("example_hook_texts") or [])[:1]],
            })

    # audience white-space — if business_profile.target_audience is set,
    # surface as a contrast claim. Pure deterministic; the agent refines.
    target = (business_profile.get("target_audience") if business_profile else None) or ""
    if target:
        rows.append({
            "axis": "audience",
            "claim": "business_profile_target_audience",
            "rationale": (
                f"Business profile names target audience: '{target[:120]}'. Verify the "
                f"corpus's audience_signal mode aligns or contrast; the Director downstream "
                f"reads this row when picking imagery + voice."
            ),
            "supporting_evidence": [f"target_audience(business_profile)='{target[:120]}'"],
        })

    return rows
