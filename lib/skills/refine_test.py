#!/usr/bin/env python3
"""
Smoke test for lib.skills.refine.

Stdlib-only. No DB calls — uses stub execute_sql.

Run:
    python -m lib.skills.refine_test
"""

from __future__ import annotations

import sys

from .refine import (
    REFINEMENT_SUBAGENT_CONTRACT,
    RefineError,
    apply_refinement_activation,
    prepare_refinement_input,
)


def _skill(version: int = 1, **overrides) -> dict:
    base = {
        "skill_id": "sssssssss-ssss-ssss-ssss-ssssssssssss",
        "name": "calm_direct_editorial_notebook",
        "version": version,
        "prompt_template": "Editorial documentary scene of leather notebook on walnut desk; natural side light.",
        "style_preset": "editorial_documentary",
        "backend": "flux2_pro",
        "aspect_ratio": "1:1",
        "business_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "description": "High-lift editorial-documentary notebook composition.",
        "reference_image_url": None,
    }
    base.update(overrides)
    return base


def _rev(
    revision_id: str = "rrrrrrrr-rrrr-rrrr-rrrr-rrrrrrrrrrrr",
    source: str = "operator_feedback",
    feedback_text: str | None = "The lighting feels too soft; try harsher.",
    skill_version_at_capture: int = 1,
    **overrides,
) -> dict:
    base = {
        "revision_id": revision_id,
        "source": source,
        "feedback_text": feedback_text,
        "original_prompt": None,
        "revised_prompt": None,
        "applied_to_asset_id": None,
        "applied_to_skill_version": None,
        "skill_version_at_capture": skill_version_at_capture,
        "created_at": "2026-05-17T14:00:00+00:00",
        "notes": None,
    }
    base.update(overrides)
    return base


def _run() -> int:
    failed = 0
    total = 0

    # --- prepare_refinement_input happy path ---

    total += 1
    payload = prepare_refinement_input(_skill(version=1), [_rev()])
    if payload["version_n_plus_1"] != 2:
        failed += 1
        print(f"FAIL version_n_plus_1 expected 2, got {payload['version_n_plus_1']!r}", file=sys.stderr)
    if payload["current"]["version"] != 1:
        failed += 1
        print(f"FAIL current.version: {payload['current']['version']!r}", file=sys.stderr)
    if len(payload["pending_signals"]) != 1:
        failed += 1
        print(f"FAIL pending_signals length: {len(payload['pending_signals'])}", file=sys.stderr)
    if "instructions_anchor" not in payload:
        failed += 1
        print("FAIL instructions_anchor missing", file=sys.stderr)

    # --- multiple signals collected, trimmed to relevant keys ---

    total += 1
    revs = [
        _rev(revision_id="r-1", source="operator_edit", original_prompt="orig", revised_prompt="rev"),
        _rev(revision_id="r-2", source="operator_feedback"),
        _rev(revision_id="r-3", source="analytics_signal", feedback_text='{"metric":"ctr","value":0.04}'),
    ]
    payload2 = prepare_refinement_input(_skill(version=3), revs)
    if payload2["version_n_plus_1"] != 4:
        failed += 1
        print(f"FAIL n+1 expected 4, got {payload2['version_n_plus_1']!r}", file=sys.stderr)
    ids = [r["revision_id"] for r in payload2["pending_signals"]]
    if ids != ["r-1", "r-2", "r-3"]:
        failed += 1
        print(f"FAIL revision id order: {ids!r}", file=sys.stderr)
    # Each trimmed entry has exactly the documented keys
    expected_keys = {
        "revision_id", "source", "feedback_text",
        "original_prompt", "revised_prompt", "applied_to_asset_id",
        "skill_version_at_capture", "created_at",
    }
    if set(payload2["pending_signals"][0].keys()) != expected_keys:
        failed += 1
        print(f"FAIL trimmed signal keys: {set(payload2['pending_signals'][0].keys())!r}", file=sys.stderr)

    # --- empty unprocessed_revisions raises ---

    total += 1
    raised = False
    try:
        prepare_refinement_input(_skill(), [])
    except RefineError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty unprocessed_revisions did not raise", file=sys.stderr)

    # --- malformed current_skill raises (missing prompt_template) ---

    total += 1
    raised = False
    try:
        bad = _skill()
        bad["prompt_template"] = ""
        prepare_refinement_input(bad, [_rev()])
    except RefineError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL missing prompt_template did not raise", file=sys.stderr)

    # --- version < 1 raises ---

    total += 1
    raised = False
    try:
        prepare_refinement_input(_skill(version=0), [_rev()])
    except RefineError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL version=0 did not raise", file=sys.stderr)

    # --- apply_refinement_activation RPC shape (post-2026-05-18 refactor) ---

    total += 1
    captured: list[str] = []

    def _stub(sql: str) -> None:
        captured.append(sql)

    returned = apply_refinement_activation(
        new_version_skill_id="new-skill-uuid",
        prior_version_skill_id="prior-skill-uuid",
        addressed_revision_ids=["r-1", "r-2"],
        new_version=2,
        execute_sql=_stub,
    )
    if len(captured) != 1 or captured[0] != returned:
        failed += 1
        print("FAIL execute_sql not called exactly once with the returned SQL", file=sys.stderr)
    sql_text = captured[0]
    expected_substrings = [
        "marketing.activate_skill_v2(",
        "'new-skill-uuid'::uuid",
        "'prior-skill-uuid'::uuid",
        "addressed_revision_ids count (for audit): 2",
    ]
    for sub in expected_substrings:
        if sub not in sql_text:
            failed += 1
            print(f"FAIL activation SQL missing substring {sub!r}: {sql_text!r}", file=sys.stderr)
            break

    # --- activation with empty revision list does NOT include count > 0 ---

    total += 1
    captured.clear()
    apply_refinement_activation(
        new_version_skill_id="x",
        prior_version_skill_id="y",
        addressed_revision_ids=[],
        new_version=2,
        execute_sql=_stub,
    )
    # RPC always called; just the audit-count comment reflects 0.
    if "for audit): 0" not in captured[0]:
        failed += 1
        print(f"FAIL empty revision_ids audit count not 0: {captured[0]!r}", file=sys.stderr)
    if "marketing.activate_skill_v2(" not in captured[0]:
        failed += 1
        print(f"FAIL RPC call missing: {captured[0]!r}", file=sys.stderr)

    # --- activation rejects version <= 1 ---

    total += 1
    raised = False
    try:
        apply_refinement_activation(
            new_version_skill_id="x",
            prior_version_skill_id="y",
            addressed_revision_ids=["r-1"],
            new_version=1,
            execute_sql=_stub,
        )
    except RefineError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL new_version=1 did not raise", file=sys.stderr)

    # --- activation rejects empty IDs ---

    total += 1
    raised = False
    try:
        apply_refinement_activation(
            new_version_skill_id="",
            prior_version_skill_id="y",
            addressed_revision_ids=["r-1"],
            new_version=2,
            execute_sql=_stub,
        )
    except RefineError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty new_version_skill_id did not raise", file=sys.stderr)

    # --- single-quote escaping in skill IDs (revision_ids no longer in SQL) ---

    total += 1
    captured.clear()
    apply_refinement_activation(
        new_version_skill_id="ne'w",
        prior_version_skill_id="pr'ior",
        addressed_revision_ids=["r'1"],
        new_version=2,
        execute_sql=_stub,
    )
    if "'ne''w'::uuid" not in captured[0]:
        failed += 1
        print(f"FAIL single-quote not escaped in new_version_skill_id: {captured[0]!r}", file=sys.stderr)
    if "'pr''ior'::uuid" not in captured[0]:
        failed += 1
        print(f"FAIL single-quote not escaped in prior_version_skill_id: {captured[0]!r}", file=sys.stderr)

    # --- contract anchor present ---

    total += 1
    if "D-053 skill-refinement subagent contract" not in REFINEMENT_SUBAGENT_CONTRACT:
        failed += 1
        print("FAIL contract anchor missing identifying text", file=sys.stderr)

    print(f"skills/refine tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
