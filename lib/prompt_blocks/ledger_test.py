#!/usr/bin/env python3
"""
Smoke test for lib.prompt_blocks.ledger.build_upsert_sql + record_block.

Stdlib-only. No DB calls — uses a stub execute_sql.

Run:
    python -m lib.prompt_blocks.ledger_test
"""

from __future__ import annotations

import sys

from .ledger import build_upsert_sql, record_block


def _run() -> int:
    failed = 0
    total = 0

    # --- build_upsert_sql shape ---

    total += 1
    sql = build_upsert_sql(
        business_id="11111111-1111-1111-1111-111111111111",
        phrase_or_pattern="are you tired of",
        surface="meta_review",
    )
    expected_substrings = [
        "INSERT INTO marketing.prompt_blocks",
        "'11111111-1111-1111-1111-111111111111'",
        "'are you tired of'",
        "'meta_review'",
        "'soft_warn'",  # default
        "false",  # is_regex default
        "ON CONFLICT (business_id, phrase_or_pattern, surface) DO UPDATE SET",
        "occurrence_count = marketing.prompt_blocks.occurrence_count + 1",
        "last_seen_at = now()",
        "COALESCE(EXCLUDED.notes, marketing.prompt_blocks.notes)",
    ]
    for sub in expected_substrings:
        if sub not in sql:
            failed += 1
            print(f"FAIL build_upsert_sql missing substring {sub!r}: {sql!r}", file=sys.stderr)
            break

    # --- regex + hard_block + notes + sources ---

    total += 1
    sql_rich = build_upsert_sql(
        business_id="22222222-2222-2222-2222-222222222222",
        phrase_or_pattern=r"\d+\s*lbs\s*in\s*\d+\s*days",
        surface="replicate",
        severity="hard_block",
        is_regex=True,
        source_asset_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        source_execution_result_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        notes="Replicate refunded credits — weight-loss claim",
    )
    expected_rich = [
        "'hard_block'",
        "true",  # is_regex
        "'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'",
        "'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'",
        "Replicate refunded credits",
        r"\d+\s*lbs",
    ]
    for sub in expected_rich:
        if sub not in sql_rich:
            failed += 1
            print(f"FAIL rich SQL missing substring {sub!r}: {sql_rich!r}", file=sys.stderr)
            break

    # --- quote escaping (single-quote in phrase + notes) ---

    total += 1
    sql_quote = build_upsert_sql(
        business_id="33333333-3333-3333-3333-333333333333",
        phrase_or_pattern="don't say this",
        surface="meta_review",
        notes="meta said it's a personal-attribute claim",
    )
    if "don''t say this" not in sql_quote:
        failed += 1
        print(f"FAIL phrase single-quote not escaped: {sql_quote!r}", file=sys.stderr)
    if "it''s a personal-attribute claim" not in sql_quote:
        failed += 1
        print(f"FAIL notes single-quote not escaped: {sql_quote!r}", file=sys.stderr)

    # --- truncation: very long phrase / notes capped ---

    total += 1
    long_phrase = "a" * 2000
    long_notes = "n" * 2000
    sql_long = build_upsert_sql(
        business_id="44444444-4444-4444-4444-444444444444",
        phrase_or_pattern=long_phrase,
        surface="meta_review",
        notes=long_notes,
    )
    if "a" * 1500 in sql_long:
        failed += 1
        print(f"FAIL phrase not truncated to 1000 chars: len(sql)={len(sql_long)}", file=sys.stderr)
    if "n" * 1500 in sql_long:
        failed += 1
        print(f"FAIL notes not truncated to 1000 chars: len(sql)={len(sql_long)}", file=sys.stderr)

    # --- ValueError on invalid surface ---

    total += 1
    raised = False
    try:
        build_upsert_sql(
            business_id="x",
            phrase_or_pattern="y",
            surface="not_a_real_surface",
        )
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL invalid surface should raise ValueError", file=sys.stderr)

    # --- ValueError on invalid severity ---

    total += 1
    raised = False
    try:
        build_upsert_sql(
            business_id="x",
            phrase_or_pattern="y",
            surface="meta_review",
            severity="whatever",
        )
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL invalid severity should raise ValueError", file=sys.stderr)

    # --- ValueError on empty phrase or business_id ---

    total += 1
    raised = False
    try:
        build_upsert_sql(business_id="", phrase_or_pattern="y", surface="meta_review")
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty business_id should raise", file=sys.stderr)
    total += 1
    raised = False
    try:
        build_upsert_sql(business_id="x", phrase_or_pattern="", surface="meta_review")
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL empty phrase should raise", file=sys.stderr)

    # --- record_block runs execute_sql ---

    total += 1
    captured: list[str] = []

    def _stub(sql: str) -> None:
        captured.append(sql)

    returned_sql = record_block(
        business_id="55555555-5555-5555-5555-555555555555",
        phrase_or_pattern="cure",
        surface="meta_review",
        execute_sql=_stub,
        severity="hard_block",
    )
    if len(captured) != 1:
        failed += 1
        print(f"FAIL record_block did not call execute_sql once: {len(captured)}", file=sys.stderr)
    if captured[0] != returned_sql:
        failed += 1
        print("FAIL returned SQL does not match executed SQL", file=sys.stderr)
    if "'cure'" not in captured[0]:
        failed += 1
        print(f"FAIL phrase not in executed SQL: {captured[0]!r}", file=sys.stderr)

    print(f"prompt_blocks/ledger tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
