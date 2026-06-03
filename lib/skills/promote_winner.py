"""
lib.skills.promote_winner — D-052 winner→skill promotion helper.

Public entry:
    build_draft_skill_row(winning_asset, *, name, business_id, lift_score,
                          sample_size, lift_threshold=0.20, description=None)
        -> dict

Deterministic. Pure-stdlib. No LLM call (the reverse-engineering at V1 is
literal extraction: copy the winning asset's prompt verbatim as the
prompt_template; backend / style_preset / aspect_ratio / reference_image_url
are inherited from the asset row).

The Sonnet-driven *refinement* of an active skill (turning operator edits
into a v+1 prompt_template) is D-053 territory and lives in
lib/skills/refine.py — that one IS LLM-driven and runs as an orchestrator
subagent dispatch per D-040.

Constraints enforced at build time:
  - winning_asset must carry prompt, backend, aspect_ratio, asset_id, variant_id
  - lift_score >= lift_threshold (default 0.20 — the D-008 "winner" floor)
  - sample_size >= 3 (D-008 statistical floor; matches the DB CHECK)
  - name non-empty, snake_case-friendly
  - business_id non-empty (template-level skills are explicitly opted into
    via a separate `build_template_skill_row` future helper; the promotion
    path always creates a PER-BUSINESS draft)

The returned dict matches the marketing.creative_skills row shape with:
  - skill_id NOT set (DB DEFAULTs gen_random_uuid())
  - version = 1
  - usage_count = 0
  - activated_at = NULL (DRAFT — operator approves via email Edge Function
    extension in a future phase before the Director can load it)
  - retired_at = NULL
  - created_at = NOT set (DB DEFAULTs now())

The caller (orchestrator's `mode=skill_promotion` step) INSERTs this dict
as the new row. The actual INSERT lives outside this module — same pattern
as fidelity_check.apply_verdict / prompt_blocks.record_block. Operator
approval flow then sets activated_at via a separate UPDATE when the email
click lands.
"""

from __future__ import annotations


class PromoteError(ValueError):
    pass


_VALID_STYLE_PRESETS = {
    "editorial_documentary",
    "typographic_poster",
    "pov_native",
    "environmental_gritty",
    "framework_diagram",
    "hypermotion",
}

_VALID_ASPECT_RATIOS = {"1:1", "4:5", "9:16", "16:9"}


def build_draft_skill_row(
    winning_asset: dict,
    *,
    name: str,
    business_id: str,
    lift_score: float,
    sample_size: int,
    lift_threshold: float = 0.20,
    description: str | None = None,
    style_preset_override: str | None = None,
) -> dict:
    """Build a draft creative_skills row from a winning produced_assets row.

    Args:
      winning_asset: dict matching marketing.produced_assets row shape (the
        actual DB row, not the ProducedAssets schema export). Required keys:
          - asset_id OR id (the row PK)
          - variant_id
          - prompt
          - backend
          - aspect_ratio
        Optional keys read when present:
          - reference_image_url (D-058)
          - style_preset (D-042 — pulled from notes JSONB or top-level)
      name: short snake_case identifier for the skill (e.g.,
        "hypermotion_premium_launch", "calm_direct_portrait").
      business_id: the per-business owner of the skill (D-052 default path).
      lift_score: the variant's lift score from Analytics. Must clear
        lift_threshold or PromoteError raises.
      sample_size: number of impressions/conversions/lift observations behind
        the score. Must be >= 3 (D-008 floor) or PromoteError raises.
      lift_threshold: minimum lift_score to qualify for promotion. Default
        0.20 — the operator-configurable floor in the orchestrator step.
      description: optional human-readable description for the draft. Surfaced
        in the operator approval email.
      style_preset_override: when the winning asset's style_preset cannot be
        determined (legacy rows pre-D-042), the orchestrator passes this
        explicitly. PromoteError if neither the asset row nor the override
        provides a valid preset.

    Returns:
      dict matching marketing.creative_skills row shape (skill_id / created_at
      omitted — DB DEFAULTs them; activated_at NULL — draft state).

    Raises:
      PromoteError on threshold violation, sample-size floor, missing required
      asset fields, or invalid style_preset / aspect_ratio.
    """
    # Threshold and sample-size floors — D-008 statistical discipline.
    if lift_score < lift_threshold:
        raise PromoteError(
            f"lift_score {lift_score!r} below threshold {lift_threshold!r} — "
            "promotion refused. D-052 hard rule: only confirmed winners get "
            "promoted into the skills library."
        )
    if sample_size < 3:
        raise PromoteError(
            f"sample_size {sample_size!r} below D-008 floor of 3 — promotion "
            "refused. A lift score on <3 samples is noise."
        )

    if not name or not isinstance(name, str):
        raise PromoteError("name must be a non-empty string")
    if not business_id or not isinstance(business_id, str):
        raise PromoteError("business_id must be a non-empty string")

    asset_id = winning_asset.get("asset_id") or winning_asset.get("id")
    if not asset_id:
        raise PromoteError("winning_asset must carry asset_id or id")
    variant_id = winning_asset.get("variant_id")
    if not variant_id:
        raise PromoteError("winning_asset must carry variant_id")
    prompt = winning_asset.get("prompt")
    if not prompt or not isinstance(prompt, str):
        raise PromoteError("winning_asset must carry non-empty prompt")
    backend = winning_asset.get("backend")
    if not backend:
        raise PromoteError("winning_asset must carry backend")
    aspect_ratio = winning_asset.get("aspect_ratio")
    if aspect_ratio not in _VALID_ASPECT_RATIOS:
        raise PromoteError(
            f"winning_asset.aspect_ratio {aspect_ratio!r} not in "
            f"{sorted(_VALID_ASPECT_RATIOS)}"
        )

    # style_preset resolution: prefer override → top-level field → parse from
    # notes (legacy Producer wrote "style_preset=X" into notes for pre-D-042
    # rows). PromoteError when none of the three yield a valid value.
    style_preset = (
        style_preset_override
        or winning_asset.get("style_preset")
        or _parse_style_preset_from_notes(winning_asset.get("notes"))
    )
    if style_preset not in _VALID_STYLE_PRESETS:
        raise PromoteError(
            f"style_preset could not be resolved or is invalid (got "
            f"{style_preset!r}). Caller must pass style_preset_override, OR "
            "the winning_asset row must carry style_preset in a known field."
        )

    reference_image_url = winning_asset.get("reference_image_url")  # D-058 — None ok

    return {
        "business_id": business_id,
        "name": name,
        "description": description,
        "style_preset": style_preset,
        "prompt_template": prompt,
        "backend": backend,
        "aspect_ratio": aspect_ratio,
        "reference_image_url": reference_image_url,
        "derived_from_asset_id": str(asset_id),
        "derived_from_variant_id": variant_id,
        "lift_score": float(lift_score),
        "sample_size": int(sample_size),
        # version, usage_count, retired_at default in DB
        # activated_at left NULL → draft
        # skill_id, created_at default in DB
    }


def _parse_style_preset_from_notes(notes) -> str | None:
    """Extract `style_preset=<value>` from the Producer's free-form notes
    string. Returns None when no match or notes is not a string.

    The Producer's notes shape (pre-D-042 + current):
      "replicate_prediction_id=...; replicate_url=...; local_path=...;
       cost_usd=0.04; style_preset=editorial_documentary; ..."
    """
    if not isinstance(notes, str):
        return None
    needle = "style_preset="
    idx = notes.find(needle)
    if idx < 0:
        return None
    start = idx + len(needle)
    end = notes.find(";", start)
    value = notes[start:end].strip() if end >= 0 else notes[start:].strip()
    return value or None
