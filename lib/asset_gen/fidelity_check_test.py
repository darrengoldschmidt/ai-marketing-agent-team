"""
Smoke test for lib.asset_gen.fidelity_check.

Stdlib-only, no network. Exercises:
  - resolve_reference_url: SKU hit, primary_product fallback, miss, malformed.
  - apply_verdict: success SQL shape, invalid-verdict ValueError, quote escaping.

Run:
    python -m lib.asset_gen.fidelity_check_test
"""

from __future__ import annotations

import sys

from .fidelity_check import apply_verdict, resolve_reference_url


def _run() -> int:
    failed = 0
    total = 0

    # ─────────────────────────────────────────────────────────────────────────
    # resolve_reference_url
    # ─────────────────────────────────────────────────────────────────────────

    bp = {
        "brand_reference_assets": {
            "primary_product": "https://bucket/biz-1/product/primary.png",
            "sku_blazer": "https://bucket/biz-1/product/blazer.png",
            "logo": "https://bucket/biz-1/logo/v1.png",
        }
    }

    # SKU hit returns SKU URL, not primary
    total += 1
    got = resolve_reference_url(bp, "sku_blazer")
    if got != "https://bucket/biz-1/product/blazer.png":
        failed += 1
        print(f"FAIL resolve_reference_url SKU hit: {got!r}", file=sys.stderr)

    # SKU miss falls back to primary_product
    total += 1
    got = resolve_reference_url(bp, "sku_does_not_exist")
    if got != "https://bucket/biz-1/product/primary.png":
        failed += 1
        print(f"FAIL resolve_reference_url SKU miss fallback: {got!r}", file=sys.stderr)

    # No product_sku → primary_product
    total += 1
    got = resolve_reference_url(bp, None)
    if got != "https://bucket/biz-1/product/primary.png":
        failed += 1
        print(f"FAIL resolve_reference_url None SKU: {got!r}", file=sys.stderr)

    # Empty map + None SKU → None
    total += 1
    got = resolve_reference_url({"brand_reference_assets": {}}, None)
    if got is not None:
        failed += 1
        print(f"FAIL resolve_reference_url empty map: {got!r}", file=sys.stderr)

    # Map missing entirely → None (does NOT crash)
    total += 1
    got = resolve_reference_url({}, "sku_x")
    if got is not None:
        failed += 1
        print(f"FAIL resolve_reference_url missing map: {got!r}", file=sys.stderr)

    # Malformed map (string instead of dict) → None (graceful)
    total += 1
    got = resolve_reference_url({"brand_reference_assets": "garbage"}, "sku_x")
    if got is not None:
        failed += 1
        print(f"FAIL resolve_reference_url malformed map: {got!r}", file=sys.stderr)

    # No primary_product slot + SKU miss → None
    total += 1
    got = resolve_reference_url(
        {"brand_reference_assets": {"logo": "https://bucket/logo.png"}},
        "sku_x",
    )
    if got is not None:
        failed += 1
        print(f"FAIL resolve_reference_url no primary + SKU miss: {got!r}", file=sys.stderr)

    # Empty SKU string treated as no SKU → falls back to primary
    total += 1
    got = resolve_reference_url(bp, "")
    if got != "https://bucket/biz-1/product/primary.png":
        failed += 1
        print(f"FAIL resolve_reference_url empty SKU: {got!r}", file=sys.stderr)

    # ─────────────────────────────────────────────────────────────────────────
    # apply_verdict
    # ─────────────────────────────────────────────────────────────────────────

    captured: list[str] = []

    def _stub_sql(sql: str) -> None:
        captured.append(sql)

    # 'passed' verdict — SQL shape
    total += 1
    captured.clear()
    apply_verdict("asset-123", "passed", "product matches reference", _stub_sql)
    if len(captured) != 1 or "reference_fidelity_check = 'passed'" not in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict passed SQL: {captured!r}", file=sys.stderr)
    if "asset-123" not in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict missing asset_id: {captured[0]!r}", file=sys.stderr)
    if "fidelity_reason=product matches reference" not in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict missing reason annotation: {captured[0]!r}", file=sys.stderr)

    # 'failed' verdict — SQL shape
    total += 1
    captured.clear()
    apply_verdict("asset-456", "failed", "label text wrong", _stub_sql)
    if "reference_fidelity_check = 'failed'" not in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict failed SQL: {captured!r}", file=sys.stderr)

    # Invalid verdict raises ValueError
    total += 1
    raised = False
    try:
        apply_verdict("asset-789", "maybe", "iffy", _stub_sql)
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL apply_verdict did not reject invalid verdict 'maybe'", file=sys.stderr)

    # 'pending' is a Producer-time value, not a verdict — reject it.
    total += 1
    raised = False
    try:
        apply_verdict("asset-789", "pending", "...", _stub_sql)
    except ValueError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL apply_verdict should reject 'pending' (Producer-only)", file=sys.stderr)

    # Quote escaping on reason — single quotes in the reason get doubled.
    total += 1
    captured.clear()
    apply_verdict("asset-999", "failed", "it's the wrong product", _stub_sql)
    if "it''s the wrong product" not in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict did not escape single quote: {captured[0]!r}", file=sys.stderr)

    # Reason truncation at 500 chars
    total += 1
    captured.clear()
    long_reason = "x" * 1000
    apply_verdict("asset-aaa", "failed", long_reason, _stub_sql)
    # The escaped reason should appear once; total reason fragment ≤ 500 chars.
    # We can't easily count after escaping, but we can check that the SQL doesn't
    # carry 1000 'x' in a row.
    if "x" * 600 in captured[0]:
        failed += 1
        print(f"FAIL apply_verdict did not truncate long reason: len(sql)={len(captured[0])}", file=sys.stderr)

    print(f"fidelity_check tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(_run())
