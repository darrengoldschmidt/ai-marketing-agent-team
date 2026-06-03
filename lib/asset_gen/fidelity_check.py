"""
fidelity_check — D-058 reference-image fidelity guardrail support module.

This module has TWO halves:

1. RESOLUTION (deterministic, pure Python).
   `resolve_reference_url(business_profile, product_sku)` looks up the
   operator-supplied reference URL from the JSONB slot map
   `business_profiles.brand_reference_assets`. SKU-specific slot first, falling
   back to `primary_product`, returning None when neither exists. Called by
   the Producer at variant-render time to bind the reference image.

2. VERDICT (subagent-only, NOT callable from pure Python).
   The post-render vision-LLM check runs as a Claude Code subagent dispatch
   per D-040 (subscription-billed; no Anthropic API call from the project's
   perspective). The orchestrator dispatches the subagent with a prompt that:
     (a) Reads the rendered asset via the Read tool.
     (b) Reads the reference image (also via Read).
     (c) Returns a structured verdict {result: passed|failed,
         reason: <one-sentence string>}.
   This module documents that contract (see VISION_VERDICT_CONTRACT below)
   and provides `apply_verdict(asset_id, verdict, reason, execute_sql)` which
   the orchestrator calls to UPDATE the produced_assets row with the result.
   The actual subagent invocation lives in the orchestrator (run-pipeline.md
   Step 9.1 — "vision_fidelity_check"), NOT here.

Why split? The vision call cannot originate from pure Python because the
Claude Code subagent surface is only available from inside an Agent tool
invocation. Pure Python sees no path to a model. Splitting the resolution
(deterministic, Python-callable) from the verdict (subagent-only,
orchestrator-callable) makes the contract clean and matches the
competitive-recon split (lib/competitive_recon/aggregate.py is Python; the
vision pass lives in the subagent's prompt).

Stdlib-only. No external dependencies.
"""

from __future__ import annotations

from typing import Callable


# ─────────────────────────────────────────────────────────────────────────────
# Half 1: deterministic resolution (Producer-callable)
# ─────────────────────────────────────────────────────────────────────────────


def resolve_reference_url(
    business_profile: dict,
    product_sku: str | None,
) -> str | None:
    """Resolve a reference image URL for a variant about to be rendered.

    Lookup order (D-058):
      1. business_profile['brand_reference_assets'][product_sku] if product_sku
         is non-empty and a slot of that name exists.
      2. business_profile['brand_reference_assets']['primary_product'] as
         fallback when SKU-specific slot is missing.
      3. None — the Producer renders text-to-image without binding a reference.

    Args:
      business_profile: dict shape matching marketing.business_profiles row.
        Must carry the brand_reference_assets JSONB slot map (added by the
        20260517000000 migration). Empty / missing map yields None.
      product_sku: optional string. CreativeBrief variants that target a
        specific SKU carry it on the variant; brand-level variants (logo,
        environment, typography) pass None.

    Returns:
      Bucket URL string or None.

    No side effects. Pure read.
    """
    assets = business_profile.get("brand_reference_assets") or {}
    if not isinstance(assets, dict):
        return None

    if product_sku:
        sku_url = assets.get(product_sku)
        if sku_url:
            return sku_url

    primary = assets.get("primary_product")
    if primary:
        return primary

    return None


# ─────────────────────────────────────────────────────────────────────────────
# Half 2: subagent contract + verdict application
# ─────────────────────────────────────────────────────────────────────────────


VISION_VERDICT_CONTRACT = """\
D-058 vision-fidelity verdict subagent contract.

The orchestrator dispatches a subagent (via the Agent tool) with this exact
prompt shape. The subagent uses the Read tool to load both images and returns
a single-line JSON verdict.

PROMPT TEMPLATE (substitute <RENDERED_PATH> and <REFERENCE_URL>):
    You are evaluating image-to-image fidelity for a paid advertising render.

    1. Use the Read tool to load the rendered output at <RENDERED_PATH>.
    2. Use the Read tool to load the operator-supplied reference at <REFERENCE_URL>.

    Decide whether the rendered output depicts the SAME PRODUCT/SUBJECT shown
    in the reference image. A pass requires:
      - The product/subject's silhouette, color, label text (if any), and key
        distinguishing features match the reference.
      - The composition may differ (the render is allowed to place the
        product in a new scene / lighting / angle).
      - Stylistic transformations (palette, mood, background) are NOT
        failure conditions.

    A fail is warranted when:
      - The product is replaced with a generic/different product.
      - Brand-critical label text is wrong or absent.
      - The subject is unrecognizable as the same item.

    Return EXACTLY one line of JSON, no commentary, no markdown:
      {"result": "passed", "reason": "<one short sentence>"}
      OR
      {"result": "failed", "reason": "<one short sentence>"}

OUTPUT PARSING:
    The orchestrator strips the line, parses the JSON, and calls
    `apply_verdict(asset_id, verdict['result'], verdict['reason'], execute_sql)`.
    A malformed response (not parseable as the above shape) is treated as
    'failed' with reason='vision_verdict_unparseable'.
"""


def apply_verdict(
    asset_id: str,
    verdict: str,
    reason: str,
    execute_sql: Callable[[str], object],
) -> None:
    """UPDATE marketing.produced_assets with the vision-verdict result.

    Called by the orchestrator AFTER the vision-check subagent has returned a
    verdict. Writes:
      - reference_fidelity_check = <verdict>
      - notes ← notes || '; fidelity_reason=<reason>'  (append; never replace)

    Idempotent on `asset_id` — re-calling with the same verdict overwrites
    the prior fidelity_check value but appends a fresh reason note. Callers
    SHOULD NOT re-call on the same asset_id more than the D-019 regeneration
    cap (3) — that's the orchestrator's responsibility, not this helper's.

    Args:
      asset_id: marketing.produced_assets row UUID.
      verdict: one of 'passed', 'failed'. (Producer writes 'pending' /
        'not_applicable' / NULL at Producer-call time; this helper is only
        invoked to land a vision-LLM verdict, so the input space is restricted.)
      reason: one short sentence the subagent returned. Surfaced in the
        produced_assets.notes column for audit.
      execute_sql: callable that takes a SQL string and executes it. The
        orchestrator passes a wrapper around the Supabase MCP tool. Tests
        pass a stub.

    Raises:
      ValueError on invalid verdict.
    """
    if verdict not in ("passed", "failed"):
        raise ValueError(
            f"verdict must be 'passed' or 'failed' (got {verdict!r}); "
            "Producer-side values 'pending' / 'not_applicable' / NULL are "
            "written at Producer-call time, not via this helper."
        )

    # Lightweight escape: reason is sanitized to avoid breaking the SQL
    # literal. We don't expect operator-controlled strings here (reason comes
    # from a model), but defense in depth is cheap.
    safe_reason = reason.replace("'", "''")[:500]
    safe_asset_id = asset_id.replace("'", "''")

    sql = (
        "UPDATE marketing.produced_assets "
        f"SET reference_fidelity_check = '{verdict}', "
        f"    notes = COALESCE(notes, '') || '; fidelity_reason={safe_reason}' "
        f"WHERE asset_id = '{safe_asset_id}';"
    )
    execute_sql(sql)
