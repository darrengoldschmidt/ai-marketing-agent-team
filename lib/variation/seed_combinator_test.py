#!/usr/bin/env python3
"""Smoke test for lib.variation.seed_combinator. Stdlib-only."""

from __future__ import annotations

import sys

from .seed_combinator import CombinatorError, expand_variations


def _seed(angle_id: str, lift: float = 0.30, **overrides) -> dict:
    base = {
        "angle_id": angle_id,
        "headline": f"Headline for {angle_id}",
        "hook_pattern": "before_after_proof",
        "meta_angle": "curiosity",
        "style_preset": "editorial_documentary",
        "variant_id": f"v_{angle_id}",
        "lift_score": lift,
    }
    base.update(overrides)
    return base


def _run() -> int:
    failed = 0
    total = 0

    # --- happy path: 2 seeds × 2 style_preset × 2 meta_angle = 8 candidates ---

    total += 1
    out = expand_variations(
        [_seed("a", lift=0.42), _seed("b", lift=0.30)],
        {
            "style_preset": ["editorial_documentary", "pov_native"],
            "meta_angle": ["curiosity", "stat_flash"],
        },
        n_target=20,
    )
    if len(out) != 8:
        failed += 1
        print(f"FAIL expected 8 candidates, got {len(out)}", file=sys.stderr)

    # Each candidate has the documented shape
    total += 1
    required_keys = {
        "angle_id", "headline", "hook_pattern", "meta_angle",
        "style_preset_proposed", "seed_variant_id", "seed_lift_score",
        "variation_axes", "reasoning",
    }
    missing = required_keys - set(out[0].keys())
    if missing:
        failed += 1
        print(f"FAIL candidate missing keys: {missing!r}", file=sys.stderr)

    # variation_axes carries the axis combo
    total += 1
    if out[0]["variation_axes"].get("style_preset") not in {"editorial_documentary", "pov_native"}:
        failed += 1
        print(f"FAIL variation_axes.style_preset: {out[0]['variation_axes']!r}", file=sys.stderr)

    # angle_id is unique per output
    total += 1
    ids = [c["angle_id"] for c in out]
    if len(set(ids)) != len(ids):
        failed += 1
        print(f"FAIL angle_ids not unique: {ids!r}", file=sys.stderr)

    # --- n_target cap with lift_score ranking ---

    total += 1
    out_capped = expand_variations(
        [_seed("hi", lift=0.5), _seed("lo", lift=0.1)],
        {"style_preset": ["editorial_documentary", "pov_native"]},
        n_target=2,
    )
    # Higher-lift seed's candidates should win the cap
    if len(out_capped) != 2:
        failed += 1
        print(f"FAIL n_target cap: got {len(out_capped)}", file=sys.stderr)
    if not all(c["seed_lift_score"] == 0.5 for c in out_capped):
        failed += 1
        print(f"FAIL high-lift cap selection: lifts={[c['seed_lift_score'] for c in out_capped]}", file=sys.stderr)

    # --- closed-enum validation (unknown style_preset value) ---

    total += 1
    raised = False
    try:
        expand_variations(
            [_seed("a")],
            {"style_preset": ["nonexistent_style"]},
        )
    except CombinatorError as e:
        raised = "nonexistent_style" in str(e) or "closed enum" in str(e)
    if not raised:
        failed += 1
        print("FAIL unknown style_preset did not raise", file=sys.stderr)

    # --- closed-enum validation (unknown meta_angle) ---

    total += 1
    raised = False
    try:
        expand_variations(
            [_seed("a")],
            {"meta_angle": ["delight"]},  # not in the 6-value enum
        )
    except CombinatorError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL unknown meta_angle did not raise", file=sys.stderr)

    # --- open axis (hook_pattern) accepts any non-empty string ---

    total += 1
    out_open = expand_variations(
        [_seed("a")],
        {"hook_pattern": ["fresh_custom_archetype"]},
    )
    if not out_open:
        failed += 1
        print("FAIL open-axis hook_pattern empty output", file=sys.stderr)

    # --- empty seeds raises ---

    total += 1
    raised = False
    try:
        expand_variations([], {"style_preset": ["editorial_documentary"]})
    except CombinatorError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty seed_winners did not raise", file=sys.stderr)

    # --- empty axes raises ---

    total += 1
    raised = False
    try:
        expand_variations([_seed("a")], {})
    except CombinatorError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty axes did not raise", file=sys.stderr)

    # --- n_target < 1 raises ---

    total += 1
    raised = False
    try:
        expand_variations(
            [_seed("a")],
            {"style_preset": ["editorial_documentary"]},
            n_target=0,
        )
    except CombinatorError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL n_target=0 did not raise", file=sys.stderr)

    # --- seed missing angle_id/seed_id/variant_id raises ---

    total += 1
    raised = False
    try:
        expand_variations(
            [{"headline": "no id", "lift_score": 0.5}],
            {"style_preset": ["editorial_documentary"]},
        )
    except CombinatorError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL seed missing identifier did not raise", file=sys.stderr)

    # --- reasoning carries provenance ---

    total += 1
    out_reason = expand_variations(
        [_seed("calm_direct", lift=0.42)],
        {"style_preset": ["editorial_documentary"]},
    )
    if "D-056" not in out_reason[0]["reasoning"] or "calm_direct" not in out_reason[0]["reasoning"]:
        failed += 1
        print(f"FAIL reasoning: {out_reason[0]['reasoning']!r}", file=sys.stderr)

    # --- deterministic_seed shuffle path doesn't crash on capped output ---

    total += 1
    out_det = expand_variations(
        [_seed("a", lift=0.5), _seed("b", lift=0.4), _seed("c", lift=0.3)],
        {"style_preset": ["editorial_documentary", "pov_native"]},
        n_target=4,
        deterministic_seed=42,
    )
    if len(out_det) != 4:
        failed += 1
        print(f"FAIL deterministic_seed shuffle length: {len(out_det)}", file=sys.stderr)
    # All from the top-2 lift seeds (a, b) since lift=0.3 c gets capped out
    seed_ids_picked = {c["seed_variant_id"] for c in out_det}
    if "v_c" in seed_ids_picked:
        failed += 1
        print(f"FAIL low-lift seed c slipped past cap: {seed_ids_picked!r}", file=sys.stderr)

    print(f"variation/seed_combinator tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
