#!/usr/bin/env python3
"""Smoke test for lib.ledger.cadence. Stdlib-only."""

from __future__ import annotations

import sys

from .cadence import (
    CadenceError,
    build_dedup_filter_sql,
    build_drafted_pool_sql,
    pick_top_k_by_lift,
)


def _run() -> int:
    failed = 0
    total = 0

    # --- build_drafted_pool_sql shape ---

    total += 1
    sql = build_drafted_pool_sql("11111111-1111-1111-1111-111111111111", 30)
    expected = [
        "SELECT cb.id AS brief_id",
        "FROM marketing.creative_briefs cb",
        "'11111111-1111-1111-1111-111111111111'::uuid",
        "cb.status = 'draft'",
        "NOT EXISTS",
        "marketing.produced_assets pa",
        "pa.lifecycle_status NOT IN ('drafted')",
        "ORDER BY cb.created_at DESC",
        "LIMIT 30",
    ]
    for sub in expected:
        if sub not in sql:
            failed += 1
            print(f"FAIL missing substring {sub!r}: {sql!r}", file=sys.stderr)
            break

    # --- custom lifecycle_filter ---

    total += 1
    sql_approved = build_drafted_pool_sql(
        "22222222-2222-2222-2222-222222222222", 5,
        lifecycle_filter="approved",
    )
    if "pa.lifecycle_status NOT IN ('approved')" not in sql_approved:
        failed += 1
        print(f"FAIL custom lifecycle_filter: {sql_approved!r}", file=sys.stderr)

    # --- unknown lifecycle_filter raises ---

    total += 1
    raised = False
    try:
        build_drafted_pool_sql("x", 5, lifecycle_filter="nope")
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL unknown lifecycle_filter did not raise", file=sys.stderr)

    # --- pending_build_approval is recognized (D-057 forward-compat) ---

    total += 1
    sql_pba = build_drafted_pool_sql("x" * 36, 5, lifecycle_filter="pending_build_approval")
    if "'pending_build_approval'" not in sql_pba:
        failed += 1
        print(f"FAIL pending_build_approval: {sql_pba!r}", file=sys.stderr)

    # --- empty business_id raises ---

    total += 1
    raised = False
    try:
        build_drafted_pool_sql("", 5)
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty business_id did not raise", file=sys.stderr)

    # --- limit < 1 raises ---

    total += 1
    raised = False
    try:
        build_drafted_pool_sql("x", 0)
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL limit=0 did not raise", file=sys.stderr)

    # --- single-quote escaping in business_id ---

    total += 1
    sql_quote = build_drafted_pool_sql("33333333-'-3333-3333-333333333333", 1)
    if "'33333333-''-3333-3333-333333333333'" not in sql_quote:
        failed += 1
        print(f"FAIL single-quote escape: {sql_quote!r}", file=sys.stderr)

    # --- build_dedup_filter_sql shape ---

    total += 1
    sql_d = build_dedup_filter_sql(
        "44444444-4444-4444-4444-444444444444",
        "2026-05-10T00:00:00Z",
    )
    if "SELECT DISTINCT pa.brief_id" not in sql_d:
        failed += 1
        print(f"FAIL dedup SQL shape: {sql_d!r}", file=sys.stderr)
    if "'2026-05-10T00:00:00Z'::timestamptz" not in sql_d:
        failed += 1
        print(f"FAIL dedup timestamp cast: {sql_d!r}", file=sys.stderr)

    # --- dedup empty inputs raise ---

    total += 1
    raised = False
    try:
        build_dedup_filter_sql("", "2026-05-10T00:00:00Z")
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL dedup empty business_id did not raise", file=sys.stderr)

    total += 1
    raised = False
    try:
        build_dedup_filter_sql("x", "")
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL dedup empty since_iso did not raise", file=sys.stderr)

    # --- pick_top_k_by_lift basic ranking ---

    total += 1
    rows = [
        {"variant_id": "a", "lift_score": 0.1},
        {"variant_id": "b", "lift_score": 0.5},
        {"variant_id": "c", "lift_score": 0.3},
        {"variant_id": "d", "lift_score": 0.2},
    ]
    top2 = pick_top_k_by_lift(rows, 2)
    if [r["variant_id"] for r in top2] != ["b", "c"]:
        failed += 1
        print(f"FAIL pick_top_k order: {[r['variant_id'] for r in top2]}", file=sys.stderr)

    # --- pick_top_k stable on ties ---

    total += 1
    tied = [
        {"variant_id": "x", "lift_score": 0.3},
        {"variant_id": "y", "lift_score": 0.3},
        {"variant_id": "z", "lift_score": 0.3},
    ]
    top = pick_top_k_by_lift(tied, 2)
    if [r["variant_id"] for r in top] != ["x", "y"]:
        failed += 1
        print(f"FAIL tiebreak stable order: {top!r}", file=sys.stderr)

    # --- pick_top_k missing lift_score sorts to bottom ---

    total += 1
    mixed = [
        {"variant_id": "miss", "lift_score": None},
        {"variant_id": "have", "lift_score": 0.1},
    ]
    top_mixed = pick_top_k_by_lift(mixed, 2)
    if top_mixed[0]["variant_id"] != "have":
        failed += 1
        print(f"FAIL missing lift should sort last: {top_mixed!r}", file=sys.stderr)

    # --- pick_top_k k > len returns all ranked ---

    total += 1
    short = pick_top_k_by_lift([{"lift_score": 0.5}], k=10)
    if len(short) != 1:
        failed += 1
        print(f"FAIL k > len short: {len(short)}", file=sys.stderr)

    # --- pick_top_k empty list returns empty ---

    total += 1
    if pick_top_k_by_lift([], 5) != []:
        failed += 1
        print("FAIL empty rows returned non-empty", file=sys.stderr)

    # --- pick_top_k k < 1 raises ---

    total += 1
    raised = False
    try:
        pick_top_k_by_lift([{"lift_score": 0.1}], 0)
    except CadenceError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL k=0 did not raise", file=sys.stderr)

    print(f"ledger/cadence tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
