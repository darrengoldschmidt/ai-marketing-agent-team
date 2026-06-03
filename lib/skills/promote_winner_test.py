#!/usr/bin/env python3
"""
Smoke test for lib.skills.promote_winner.build_draft_skill_row.

Stdlib-only. No DB calls.

Run:
    python -m lib.skills.promote_winner_test
"""

from __future__ import annotations

import sys

from .promote_winner import (
    PromoteError,
    _parse_style_preset_from_notes,
    build_draft_skill_row,
)


def _make_asset(
    *,
    asset_id: str = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    variant_id: str = "v02_skill_not_mood_notebook",
    prompt: str = "Editorial documentary scene of leather notebook on walnut desk; natural side light; object-only.",
    backend: str = "flux2_pro",
    aspect_ratio: str = "1:1",
    style_preset: str = "editorial_documentary",
    reference_image_url=None,
    notes: str | None = None,
) -> dict:
    asset = {
        "asset_id": asset_id,
        "variant_id": variant_id,
        "prompt": prompt,
        "backend": backend,
        "aspect_ratio": aspect_ratio,
        "style_preset": style_preset,
        "reference_image_url": reference_image_url,
    }
    if notes is not None:
        asset["notes"] = notes
    return asset


def _run() -> int:
    failed = 0
    total = 0

    biz = "11111111-1111-1111-1111-111111111111"

    # --- happy path: winner clears threshold, valid asset, draft row built ---

    total += 1
    row = build_draft_skill_row(
        _make_asset(),
        name="calm_direct_editorial_notebook",
        business_id=biz,
        lift_score=0.42,
        sample_size=15,
        description="High-lift editorial-documentary notebook composition.",
    )
    expected_fields = [
        "business_id", "name", "description", "style_preset", "prompt_template",
        "backend", "aspect_ratio", "reference_image_url",
        "derived_from_asset_id", "derived_from_variant_id",
        "lift_score", "sample_size",
    ]
    for f in expected_fields:
        if f not in row:
            failed += 1
            print(f"FAIL happy-path missing field {f!r}", file=sys.stderr)
    if row["business_id"] != biz:
        failed += 1
        print(f"FAIL business_id wrong: {row['business_id']!r}", file=sys.stderr)
    if row["name"] != "calm_direct_editorial_notebook":
        failed += 1
        print(f"FAIL name wrong: {row['name']!r}", file=sys.stderr)
    if row["style_preset"] != "editorial_documentary":
        failed += 1
        print(f"FAIL style_preset wrong: {row['style_preset']!r}", file=sys.stderr)
    if row["lift_score"] != 0.42 or row["sample_size"] != 15:
        failed += 1
        print(f"FAIL lift_score/sample_size: {row['lift_score']!r} {row['sample_size']!r}", file=sys.stderr)
    # activated_at MUST NOT be in the returned dict (draft state — DB DEFAULT NULL)
    if "activated_at" in row:
        failed += 1
        print(f"FAIL draft row set activated_at (must be left NULL): {row.get('activated_at')!r}", file=sys.stderr)

    # --- reference_image_url passes through when present (D-058) ---

    total += 1
    ref_url = "https://bucket/biz/product/widget.png"
    row_ref = build_draft_skill_row(
        _make_asset(reference_image_url=ref_url),
        name="widget_hero_with_ref",
        business_id=biz,
        lift_score=0.30,
        sample_size=5,
    )
    if row_ref["reference_image_url"] != ref_url:
        failed += 1
        print(f"FAIL reference_image_url not threaded: {row_ref['reference_image_url']!r}", file=sys.stderr)

    # --- lift_threshold default 0.20 — lift below → PromoteError ---

    total += 1
    raised = False
    try:
        build_draft_skill_row(
            _make_asset(),
            name="below_threshold",
            business_id=biz,
            lift_score=0.10,
            sample_size=15,
        )
    except PromoteError as e:
        raised = "threshold" in str(e)
    if not raised:
        failed += 1
        print("FAIL lift below threshold did not raise PromoteError", file=sys.stderr)

    # --- custom threshold override ---

    total += 1
    row_custom = build_draft_skill_row(
        _make_asset(),
        name="custom_thresh",
        business_id=biz,
        lift_score=0.15,
        sample_size=5,
        lift_threshold=0.10,
    )
    if row_custom["lift_score"] != 0.15:
        failed += 1
        print("FAIL custom threshold did not allow 0.15 lift", file=sys.stderr)

    # --- sample_size below D-008 floor → PromoteError ---

    total += 1
    raised = False
    try:
        build_draft_skill_row(
            _make_asset(),
            name="sample_too_small",
            business_id=biz,
            lift_score=0.50,
            sample_size=2,
        )
    except PromoteError as e:
        raised = "D-008" in str(e) or "sample_size" in str(e)
    if not raised:
        failed += 1
        print("FAIL sample_size below 3 did not raise", file=sys.stderr)

    # --- missing prompt → PromoteError ---

    total += 1
    raised = False
    try:
        bad = _make_asset()
        bad["prompt"] = ""
        build_draft_skill_row(
            bad, name="x", business_id=biz, lift_score=0.30, sample_size=5
        )
    except PromoteError as e:
        raised = "prompt" in str(e)
    if not raised:
        failed += 1
        print("FAIL empty prompt did not raise", file=sys.stderr)

    # --- invalid aspect_ratio → PromoteError ---

    total += 1
    raised = False
    try:
        build_draft_skill_row(
            _make_asset(aspect_ratio="3:2"),
            name="x",
            business_id=biz,
            lift_score=0.30,
            sample_size=5,
        )
    except PromoteError as e:
        raised = "aspect_ratio" in str(e)
    if not raised:
        failed += 1
        print("FAIL invalid aspect_ratio did not raise", file=sys.stderr)

    # --- empty business_id raises ---

    total += 1
    raised = False
    try:
        build_draft_skill_row(
            _make_asset(),
            name="x",
            business_id="",
            lift_score=0.30,
            sample_size=5,
        )
    except PromoteError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty business_id did not raise", file=sys.stderr)

    # --- style_preset_override wins when asset row lacks it ---

    total += 1
    legacy_asset = _make_asset()
    legacy_asset["style_preset"] = None
    legacy_asset["notes"] = "no style preset here"
    row_override = build_draft_skill_row(
        legacy_asset,
        name="override_path",
        business_id=biz,
        lift_score=0.30,
        sample_size=5,
        style_preset_override="environmental_gritty",
    )
    if row_override["style_preset"] != "environmental_gritty":
        failed += 1
        print(f"FAIL style_preset_override not honored: {row_override['style_preset']!r}", file=sys.stderr)

    # --- style_preset parsed from notes when top-level absent ---

    total += 1
    legacy_asset2 = _make_asset()
    legacy_asset2["style_preset"] = None
    legacy_asset2["notes"] = "replicate_prediction_id=abc; cost_usd=0.04; style_preset=pov_native; trailing=x"
    row_notes = build_draft_skill_row(
        legacy_asset2,
        name="notes_path",
        business_id=biz,
        lift_score=0.30,
        sample_size=5,
    )
    if row_notes["style_preset"] != "pov_native":
        failed += 1
        print(f"FAIL style_preset from notes: {row_notes['style_preset']!r}", file=sys.stderr)

    # --- _parse_style_preset_from_notes helper edge cases ---

    total += 1
    if _parse_style_preset_from_notes("style_preset=typographic_poster;") != "typographic_poster":
        failed += 1
        print("FAIL _parse leading delim", file=sys.stderr)
    if _parse_style_preset_from_notes("style_preset=pov_native") != "pov_native":
        failed += 1
        print("FAIL _parse trailing eof", file=sys.stderr)
    if _parse_style_preset_from_notes("no preset here") is not None:
        failed += 1
        print("FAIL _parse miss should return None", file=sys.stderr)
    if _parse_style_preset_from_notes(None) is not None:
        failed += 1
        print("FAIL _parse None input should return None", file=sys.stderr)

    # --- derived_from_asset_id propagates the source asset id ---

    total += 1
    src = "deadbeef-cafe-cafe-cafe-cafecafecafe"
    row_src = build_draft_skill_row(
        _make_asset(asset_id=src),
        name="trace",
        business_id=biz,
        lift_score=0.30,
        sample_size=5,
    )
    if row_src["derived_from_asset_id"] != src:
        failed += 1
        print(f"FAIL derived_from_asset_id: {row_src['derived_from_asset_id']!r}", file=sys.stderr)

    print(f"skills/promote_winner tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
