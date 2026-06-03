"""
lib.prompt_blocks.ledger — D-051 write helper for marketing.prompt_blocks.

This module exposes ONE entry point:

    record_block(*, business_id, phrase_or_pattern, surface, severity='soft_warn',
                 is_regex=False, source_asset_id=None, source_execution_result_id=None,
                 notes=None, execute_sql) -> str

The caller (Producer / Approval-Execution / orchestrator) provides an
`execute_sql(sql: str) -> None` callable — typically a thin wrapper around
the Supabase MCP execute_sql tool. The helper builds the canonical UPSERT
SQL and invokes the callable. It does NOT manage credentials, transactions,
or retries.

The build / execute split lets unit tests stub `execute_sql` and assert on
the emitted SQL string without ever touching a database.

Constraints enforced at build time:
  - business_id non-empty
  - phrase_or_pattern non-empty (and ≤ 1000 chars after truncation)
  - surface ∈ {meta_review, replicate, fal, higgsfield, elevenlabs, ocr_overlay}
  - severity ∈ {hard_block, soft_warn}
  - notes truncated to ≤ 1000 chars
  - single quotes in phrase + notes are escaped (SQL injection defense)

The UPSERT semantics:
  - First occurrence: INSERT with occurrence_count=1, first_seen_at=now(),
    last_seen_at=now().
  - Re-occurrence on (business_id, phrase_or_pattern, surface): UPDATE
    occurrence_count = occurrence_count + 1, last_seen_at = now(), and
    notes = COALESCE(EXCLUDED.notes, prior_notes) so a new notes value only
    overwrites if the caller supplies one.

Stdlib-only.
"""

from __future__ import annotations

from typing import Callable


_VALID_SURFACES = {
    "meta_review",
    "replicate",
    "fal",
    "higgsfield",
    "elevenlabs",
    "ocr_overlay",
}

_VALID_SEVERITIES = {"hard_block", "soft_warn"}


def _sql_str(value: str | None) -> str:
    """Escape a string for SQL: NULL when None/empty, else 'escaped-value'."""
    if value is None or value == "":
        return "NULL"
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


def _sql_uuid(value: str | None) -> str:
    """UUID values are passed through (already strings); validated by DB."""
    return _sql_str(value)


def build_upsert_sql(
    *,
    business_id: str,
    phrase_or_pattern: str,
    surface: str,
    severity: str = "soft_warn",
    is_regex: bool = False,
    source_asset_id: str | None = None,
    source_execution_result_id: str | None = None,
    notes: str | None = None,
) -> str:
    """Build the canonical INSERT ... ON CONFLICT DO UPDATE statement for
    marketing.prompt_blocks. Returns the SQL string; does NOT execute.

    Raises ValueError on invalid surface, severity, or empty business_id /
    phrase_or_pattern.
    """
    if not business_id:
        raise ValueError("business_id must be non-empty")
    if not phrase_or_pattern:
        raise ValueError("phrase_or_pattern must be non-empty")
    if surface not in _VALID_SURFACES:
        raise ValueError(
            f"surface must be one of {sorted(_VALID_SURFACES)}, got {surface!r}"
        )
    if severity not in _VALID_SEVERITIES:
        raise ValueError(
            f"severity must be one of {sorted(_VALID_SEVERITIES)}, got {severity!r}"
        )

    # Truncate to keep the SQL string bounded. The DB has no length CHECK on
    # phrase_or_pattern or notes; this is a defense in depth against runaway
    # provider error strings.
    phrase_trunc = phrase_or_pattern[:1000]
    notes_trunc = notes[:1000] if notes else None

    return (
        "INSERT INTO marketing.prompt_blocks ("
        "business_id, phrase_or_pattern, is_regex, surface, severity, "
        "source_asset_id, source_execution_result_id, notes"
        ") VALUES ("
        f"{_sql_uuid(business_id)}, "
        f"{_sql_str(phrase_trunc)}, "
        f"{'true' if is_regex else 'false'}, "
        f"{_sql_str(surface)}, "
        f"{_sql_str(severity)}, "
        f"{_sql_uuid(source_asset_id)}, "
        f"{_sql_uuid(source_execution_result_id)}, "
        f"{_sql_str(notes_trunc)}"
        ") "
        "ON CONFLICT (business_id, phrase_or_pattern, surface) DO UPDATE SET "
        "occurrence_count = marketing.prompt_blocks.occurrence_count + 1, "
        "last_seen_at = now(), "
        "severity = EXCLUDED.severity, "
        "notes = COALESCE(EXCLUDED.notes, marketing.prompt_blocks.notes);"
    )


def record_block(
    *,
    business_id: str,
    phrase_or_pattern: str,
    surface: str,
    execute_sql: Callable[[str], object],
    severity: str = "soft_warn",
    is_regex: bool = False,
    source_asset_id: str | None = None,
    source_execution_result_id: str | None = None,
    notes: str | None = None,
) -> str:
    """Build the UPSERT SQL and invoke execute_sql with it.

    Returns the SQL string for audit / logging at the caller. The callable's
    return value is ignored (typical execute_sql wrappers around Supabase MCP
    return JSON, but this helper does not need it — the row state is the
    source of truth, not the wrapper's echo).
    """
    sql = build_upsert_sql(
        business_id=business_id,
        phrase_or_pattern=phrase_or_pattern,
        surface=surface,
        severity=severity,
        is_regex=is_regex,
        source_asset_id=source_asset_id,
        source_execution_result_id=source_execution_result_id,
        notes=notes,
    )
    execute_sql(sql)
    return sql
