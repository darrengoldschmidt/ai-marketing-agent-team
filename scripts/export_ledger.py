#!/usr/bin/env python3
"""
export_ledger — D-054 generation ledger markdown exporter.

Reads rows from marketing.generation_ledger_v (one row per produced_asset
with creative_brief + campaign_brief lineage) and writes a sortable markdown
ledger to artifacts/<business_id>/ledger.md.

The script is decoupled from Supabase auth — the caller provides the rows as
JSON (either on stdin or via --json-file). The orchestrator typically queries
the view via the Supabase MCP and pipes the result here. Operators can also
run a raw psql query and pipe its JSON output.

This separation keeps the exporter stdlib-only and easy to test against
fixtures. Auth + query lives where credentials already do (the orchestrator
runtime).

Usage:
    # From orchestrator/agent context (preferred):
    # 1. Run Supabase MCP execute_sql:
    #    SELECT * FROM marketing.generation_ledger_v
    #     WHERE business_id = '<business_id>' ORDER BY created_at DESC
    # 2. Pipe the JSON array to this script:
    cat ledger_rows.json | python scripts/export_ledger.py \\
        --business-id 6f1fcfe7-6eba-4151-8bb5-56c10f8676ce

    # Equivalent file form:
    python scripts/export_ledger.py \\
        --business-id 6f1fcfe7-6eba-4151-8bb5-56c10f8676ce \\
        --json-file ledger_rows.json \\
        --out artifacts/6f1fcfe7.../ledger.md

The output is human-readable markdown — sortable in any editor or markdown
viewer, mirrorable to Google Sheets via the GWS CLI when
business_profiles.ledger_sheet_id is set, AND machine-parseable enough that
a future Phase 8.14b can re-ingest it for dedup queries without re-querying
the DB.

Stdlib-only. No external dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Iterable


_COLUMNS = [
    ("asset_id", 12, "Asset"),
    ("created_at", 10, "Date"),
    ("lifecycle_status", 18, "Status"),
    ("campaign_name", 22, "Campaign"),
    ("variant_id", 14, "Variant"),
    ("asset_type", 10, "Type"),
    ("aspect_ratio", 6, "AR"),
    ("backend", 14, "Backend"),
    ("reference_fidelity_check", 14, "Fidelity"),
    ("regeneration_count", 4, "Re#"),
    ("promote_action", 24, "Promote"),
]


# D-057: promote-link URL pattern. Operator clicks this on a drafted-row to
# trigger the promote_draft_to_build Edge Function (Phase 5.x deployment).
# The actual URL is HMAC-signed at link-generation time when the Edge
# Function + signing secret are wired up; for V1 the exporter renders a
# placeholder convention that documents the pattern so operators know what
# to expect once the function lands.
_PROMOTE_URL_PATTERN = (
    "https://<project-ref>.functions.supabase.co/promote_draft_to_build"
    "?asset_id={asset_id}&nonce=<hmac>&exp=<expiry>"
)


def _trunc(value: object, width: int) -> str:
    """Truncate a stringified value to the column width, escaping pipes for markdown."""
    s = "" if value is None else str(value)
    s = s.replace("|", "\\|").replace("\n", " ")
    if len(s) > width:
        s = s[: max(0, width - 1)] + "…"
    return s


def _format_date(iso_ts: object) -> str:
    """Format an ISO timestamp as YYYY-MM-DD; pass through if not parseable."""
    if not isinstance(iso_ts, str) or len(iso_ts) < 10:
        return _trunc(iso_ts, 10)
    return iso_ts[:10]


def render_markdown(business_id: str, rows: list[dict]) -> str:
    """Build the ledger markdown body. Pure function — no I/O."""
    header_cells = [name for _, _, name in _COLUMNS]
    sep_cells = ["-" * max(3, w) for _, w, _ in _COLUMNS]
    out: list[str] = []

    out.append(f"# Generation ledger — `{business_id}`")
    out.append("")
    out.append(
        f"`{len(rows)} assets` rendered to date. "
        "Read top-down for newest-first. "
        "Lifecycle status enum: drafted / approved / launched / paused / killed / winner / blocked (D-055). "
        "Fidelity check enum: NULL = no reference / pending / passed / failed / not_applicable (D-058)."
    )
    out.append("")
    out.append("| " + " | ".join(header_cells) + " |")
    out.append("|" + "|".join(sep_cells) + "|")

    if not rows:
        out.append("| " + " | ".join("(empty)" for _ in _COLUMNS) + " |")
        out.append("")
        out.append("_No produced_assets rows found for this business. "
                   "Run the Producer (or `/run-pipeline`) to generate the first assets._")
        return "\n".join(out) + "\n"

    for row in rows:
        if isinstance(row.get("created_at"), str):
            # truncate to date for display
            display_date = row.get("created_at", "")[:10]
        else:
            display_date = ""
        # D-057 promote action: render markdown link for drafted rows; '—' for
        # rows past the draft tier (already promoted / launched / etc).
        if row.get("lifecycle_status") == "drafted" and row.get("asset_id"):
            promote_url = _PROMOTE_URL_PATTERN.format(asset_id=row["asset_id"])
            promote_cell = f"[promote]({promote_url})"
        else:
            promote_cell = "—"
        cells = []
        for col_key, width, _ in _COLUMNS:
            if col_key == "created_at":
                cells.append(_trunc(display_date, width))
            elif col_key == "promote_action":
                # D-057: promote-link must NOT be truncated — truncating a
                # markdown link breaks its anchor + drops the embedded
                # asset_id query param. Render full or fall back to the
                # em-dash for non-drafted rows.
                cells.append(promote_cell.replace("|", "\\|").replace("\n", " "))
            else:
                cells.append(_trunc(row.get(col_key), width))
        out.append("| " + " | ".join(cells) + " |")

    # Summary block
    out.append("")
    out.append("## Status counts")
    out.append("")
    counts: dict[str, int] = {}
    for row in rows:
        s = str(row.get("lifecycle_status") or "unknown")
        counts[s] = counts.get(s, 0) + 1
    for status in sorted(counts.keys()):
        out.append(f"- `{status}`: {counts[status]}")
    out.append("")

    # Fidelity summary
    fidelity_counts: dict[str, int] = {}
    for row in rows:
        f = row.get("reference_fidelity_check")
        key = f if f else "null_no_reference"
        fidelity_counts[key] = fidelity_counts.get(key, 0) + 1
    out.append("## Reference-fidelity counts")
    out.append("")
    for key in sorted(fidelity_counts.keys()):
        out.append(f"- `{key}`: {fidelity_counts[key]}")
    out.append("")

    out.append(
        "_Source: `marketing.generation_ledger_v` (D-054). "
        "Generate or refresh with `scripts/export_ledger.py`. "
        "Mirror to a Google Sheet by setting `business_profiles.ledger_sheet_id`._"
    )
    out.append("")
    out.append(
        "_D-057 promote-link convention: clicking `[promote]` on a `drafted` row "
        "triggers the `promote_draft_to_build` Edge Function — flips "
        "`lifecycle_status='pending_build_approval'` and dispatches the existing "
        "Build approval email. The Build approval click is what flips to "
        "`approved` (D-006 two-step guarantee preserved). Promote-link URLs are "
        "HMAC-signed once the Edge Function lands (Phase 5.x); the pattern shown "
        "above documents the convention._"
    )
    return "\n".join(out) + "\n"


def _read_json(json_file: str | None) -> list[dict]:
    """Load the rows from --json-file or stdin. Accepts either a top-level
    JSON array, or a top-level object with a 'rows' key (the orchestrator
    pattern when wrapping MCP output)."""
    if json_file:
        with open(json_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
    else:
        raw = sys.stdin.read()
        if not raw.strip():
            return []
        payload = json.loads(raw)

    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        rows = payload.get("rows")
        if isinstance(rows, list):
            return rows
        # Supabase MCP can return {"result": "[...string with JSON inside boundaries...]"}.
        # We don't unwrap that here — the caller is expected to pre-extract.
    raise ValueError(
        "expected top-level JSON array or {'rows': [...]}; got "
        f"{type(payload).__name__}"
    )


def _filter_to_business(rows: Iterable[dict], business_id: str) -> list[dict]:
    return [r for r in rows if str(r.get("business_id")) == business_id]


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="export_ledger",
        description="Write a markdown generation ledger from marketing.generation_ledger_v rows.",
    )
    parser.add_argument("--business-id", required=True,
                        help="UUID of marketing.business_profiles row to filter by.")
    parser.add_argument("--json-file", default=None,
                        help="Path to JSON file with rows (otherwise reads stdin).")
    parser.add_argument("--out", default=None,
                        help="Output markdown path. Default: artifacts/<business_id>/ledger.md.")
    args = parser.parse_args()

    try:
        rows = _read_json(args.json_file)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"export_ledger: input parse error: {e}", file=sys.stderr)
        return 2

    rows = _filter_to_business(rows, args.business_id)
    # Newest-first sort by created_at (string ISO sorts lexicographically right).
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)

    out_path = args.out or os.path.join("artifacts", args.business_id, "ledger.md")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    body = render_markdown(args.business_id, rows)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(body)

    print(f"wrote {out_path} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
