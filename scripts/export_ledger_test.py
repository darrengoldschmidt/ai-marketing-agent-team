#!/usr/bin/env python3
"""
Smoke test for scripts/export_ledger.render_markdown.

Stdlib-only, no network. Exercises the pure renderer + the JSON loader
fallbacks (array form, {'rows':[...]} form, malformed input).

Run:
    python scripts/export_ledger_test.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

# Make the script importable as a module.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import export_ledger  # noqa: E402


def _run() -> int:
    failed = 0
    total = 0

    biz = "11111111-1111-1111-1111-111111111111"

    sample_rows = [
        {
            "asset_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "business_id": biz,
            "campaign_brief_id": "cb-1",
            "campaign_name": "Acme launch — Q1",
            "brief_id": "br-1",
            "variant_id": "v01_calm_editorial",
            "hook_id": "h-1",
            "intent_filter_id": "if-1",
            "matrix_coords": None,
            "asset_type": "image",
            "aspect_ratio": "1:1",
            "backend": "flux2_pro",
            "prompt_truncated": "A calm desk with notebook…",
            "storage_uri": "file:///tmp/x.png",
            "lifecycle_status": "drafted",
            "reference_image_url": None,
            "reference_fidelity_check": None,
            "brand_check_passed": None,
            "nsfw_check_passed": None,
            "regeneration_count": 0,
            "created_at": "2026-05-17T12:34:56+00:00",
            "updated_at": "2026-05-17T12:34:56+00:00",
        },
        {
            "asset_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "business_id": biz,
            "campaign_brief_id": "cb-1",
            "campaign_name": "Acme launch — Q1",
            "brief_id": "br-1",
            "variant_id": "v02_product_hero",
            "hook_id": "h-2",
            "intent_filter_id": "if-1",
            "matrix_coords": None,
            "asset_type": "image",
            "aspect_ratio": "9:16",
            "backend": "seedream_4_5",
            "prompt_truncated": "Product shot of the widget…",
            "storage_uri": "file:///tmp/y.png",
            "lifecycle_status": "winner",
            "reference_image_url": "https://bucket/biz/product/widget.png",
            "reference_fidelity_check": "passed",
            "brand_check_passed": True,
            "nsfw_check_passed": True,
            "regeneration_count": 1,
            "created_at": "2026-05-18T09:00:00+00:00",
            "updated_at": "2026-05-19T09:00:00+00:00",
        },
    ]

    # --- render_markdown shape ---

    total += 1
    md = export_ledger.render_markdown(biz, sample_rows)
    if biz not in md:
        failed += 1
        print(f"FAIL business_id not in markdown header: {md[:200]!r}", file=sys.stderr)

    # Header row
    total += 1
    if "| Asset | Date | Status |" not in md:
        failed += 1
        print(f"FAIL header row missing or malformed: {md.splitlines()[:6]!r}", file=sys.stderr)

    # Status counts block
    total += 1
    if "Status counts" not in md or "`drafted`: 1" not in md or "`winner`: 1" not in md:
        failed += 1
        print(f"FAIL status counts block: {md!r}", file=sys.stderr)

    # Fidelity counts block
    total += 1
    if "Reference-fidelity counts" not in md or "`passed`: 1" not in md or "`null_no_reference`: 1" not in md:
        failed += 1
        print(f"FAIL fidelity counts block: {md!r}", file=sys.stderr)

    # Dates truncated to YYYY-MM-DD
    total += 1
    if "2026-05-17 |" not in md or "2026-05-18 |" not in md:
        failed += 1
        print(f"FAIL date truncation: {md!r}", file=sys.stderr)

    # Variant ID present in truncated form in data rows.
    total += 1
    if "v01_calm_edit" not in md or "v02_product_h" not in md:
        failed += 1
        print(f"FAIL variant rows missing: {md!r}", file=sys.stderr)

    # --- empty rows path ---

    total += 1
    md_empty = export_ledger.render_markdown(biz, [])
    if "0 assets" not in md_empty or "(empty)" not in md_empty:
        failed += 1
        print(f"FAIL empty path: {md_empty!r}", file=sys.stderr)

    # --- _read_json from file (array form) ---

    total += 1
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(sample_rows, tf)
        path_array = tf.name
    try:
        loaded = export_ledger._read_json(path_array)
        if len(loaded) != 2:
            failed += 1
            print(f"FAIL _read_json array form: len={len(loaded)}", file=sys.stderr)
    finally:
        os.unlink(path_array)

    # --- _read_json from file ({rows: [...]} form) ---

    total += 1
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({"rows": sample_rows, "extras": "ignored"}, tf)
        path_obj = tf.name
    try:
        loaded = export_ledger._read_json(path_obj)
        if len(loaded) != 2:
            failed += 1
            print(f"FAIL _read_json {{rows:[]}} form: len={len(loaded)}", file=sys.stderr)
    finally:
        os.unlink(path_obj)

    # --- _read_json malformed top level ---

    total += 1
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump("just a string", tf)
        path_bad = tf.name
    try:
        raised = False
        try:
            export_ledger._read_json(path_bad)
        except ValueError:
            raised = True
        if not raised:
            failed += 1
            print("FAIL _read_json did not reject string-top-level", file=sys.stderr)
    finally:
        os.unlink(path_bad)

    # --- pipe-escape in field values ---

    total += 1
    md_pipe = export_ledger.render_markdown(biz, [{
        "asset_id": "x",
        "business_id": biz,
        "variant_id": "name | with | pipes",
        "created_at": "2026-05-17T00:00:00",
        "lifecycle_status": "drafted",
        "campaign_name": "C",
        "asset_type": "image",
        "aspect_ratio": "1:1",
        "backend": "b",
        "reference_fidelity_check": None,
        "regeneration_count": 0,
    }])
    if "\\|" not in md_pipe:
        failed += 1
        print(f"FAIL pipe-escape: {md_pipe!r}", file=sys.stderr)

    # --- business_id filter ---

    total += 1
    mixed_rows = sample_rows + [{"business_id": "other-biz", "asset_id": "z", "created_at": "2026-01-01"}]
    filtered = export_ledger._filter_to_business(mixed_rows, biz)
    if len(filtered) != 2:
        failed += 1
        print(f"FAIL _filter_to_business: {len(filtered)} (expected 2)", file=sys.stderr)

    # --- D-057 promote-link rendered on drafted rows, '—' on others ---

    total += 1
    md_promote = export_ledger.render_markdown(biz, sample_rows)
    # sample_rows[0] is drafted → must have a promote link with asset_id
    if "[promote](" not in md_promote:
        failed += 1
        print(f"FAIL drafted row missing promote link: {md_promote!r}", file=sys.stderr)
    # The asset_id should be embedded in the URL
    if "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" not in md_promote:
        failed += 1
        print(f"FAIL drafted asset_id not embedded in promote URL", file=sys.stderr)
    # sample_rows[1] is winner → MUST NOT have a promote link (gets em-dash)
    if "[promote](" in md_promote.split("v02_product")[-1]:
        failed += 1
        print(f"FAIL winner row got a promote link (should be '—')", file=sys.stderr)
    # The D-057 convention paragraph at the bottom
    if "D-057 promote-link convention" not in md_promote:
        failed += 1
        print("FAIL D-057 convention paragraph missing", file=sys.stderr)

    # --- D-057 promote URL pattern is documented ---

    total += 1
    if "promote_draft_to_build" not in md_promote:
        failed += 1
        print("FAIL promote URL pattern not in markdown", file=sys.stderr)

    print(f"export_ledger tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
