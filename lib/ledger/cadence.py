"""
lib.ledger.cadence — D-056 always-on variation refresh cadence helpers.

When `mode=batch_produce` fires on the Monday cadence, the orchestrator must
pick the top-K `lifecycle_status='drafted'` creative_briefs that haven't yet
been rendered, and dispatch the Producer to render them. This module builds
the SQL the orchestrator runs via Supabase MCP — pure stdlib, no DB
connection of its own.

Public entries:

    build_drafted_pool_sql(business_id, limit, *, lifecycle_filter='drafted') -> str
        Returns the SELECT query that pulls drafted briefs ordered by
        Ideation composite score DESC. The orchestrator runs this via
        execute_sql, then iterates through the rows passing each to
        produce_variant.

    build_dedup_filter_sql(business_id, since_iso) -> str
        Returns the SELECT query that returns brief_ids already rendered
        in the lookback window (deduping subsequent variation_refresh
        cycles from re-picking the same briefs).

    pick_top_k_by_lift(rows, k) -> list[dict]
        Pure-Python helper for ranking a list of variant rows by lift_score
        DESC. Used by mode=variation_refresh to choose seeds from Analytics
        winners before calling seed_combinator.expand_variations.

The orchestrator owns the actual cadence loop (which timezone, which
business_ids, what n_target value); these helpers just shape SQL +
provide deterministic ranking primitives.
"""

from __future__ import annotations


class CadenceError(ValueError):
    pass


_VALID_LIFECYCLE_FILTERS = {
    "drafted",
    "approved",
    "launched",
    "paused",
    "killed",
    "winner",
    "blocked",
    "pending_build_approval",
}


def build_drafted_pool_sql(
    business_id: str,
    limit: int,
    *,
    lifecycle_filter: str = "drafted",
) -> str:
    """SQL that pulls the top-K drafted creative_briefs for this business.

    Joins through produced_assets to get the per-brief lifecycle state.
    Filters out briefs that already have at least one produced_asset in a
    non-drafted lifecycle (the brief is already in flight).

    Args:
      business_id: UUID string. Single-business — never blends across.
      limit: top-K cap. Must be >= 1.
      lifecycle_filter: which lifecycle value to filter for. Default 'drafted'
        (the canonical D-056 batch_produce input). Test paths may filter
        on 'approved' to validate the same shape.

    Returns:
      Parameterized-as-string SQL ready for execute_sql. Caller is
      responsible for the execute_sql wrapper (Supabase MCP).

    Raises:
      CadenceError on empty business_id, limit < 1, unknown lifecycle_filter.
    """
    if not business_id:
        raise CadenceError("business_id must be non-empty")
    if limit < 1:
        raise CadenceError(f"limit must be >= 1, got {limit!r}")
    if lifecycle_filter not in _VALID_LIFECYCLE_FILTERS:
        raise CadenceError(
            f"lifecycle_filter must be one of {sorted(_VALID_LIFECYCLE_FILTERS)}, "
            f"got {lifecycle_filter!r}"
        )

    safe_biz = business_id.replace("'", "''")
    safe_lifecycle = lifecycle_filter.replace("'", "''")
    safe_limit = int(limit)

    # NOTE: the SELECT joins to creative_briefs.payload JSONB for Ideation
    # composite score — but creative_briefs DOES NOT carry the composite
    # directly (the score lives on ideation_reports.payload.top_angles[].scores.composite).
    # For V1, the Ideation composite is resolved at orchestrator runtime when
    # building the pool — this SQL returns the brief candidates ranked by
    # `created_at DESC` (newest drafts first). Future enhancement: surface a
    # `composite_score_at_creation` column on creative_briefs to enable
    # in-SQL ranking; for now newest-first matches operator's expected behavior
    # (refresh-cadence drops 30 new options; pick the freshest).
    return (
        "SELECT cb.id AS brief_id, "
        "       cb.business_id, "
        "       cb.campaign_brief_id, "
        "       cb.creative_strategy, "
        "       cb.variant_plan, "
        "       cb.created_at, "
        "       cb.revision_round "
        "FROM marketing.creative_briefs cb "
        f"WHERE cb.business_id = '{safe_biz}'::uuid "
        "  AND cb.status = 'draft' "
        "  AND NOT EXISTS ("
        "      SELECT 1 FROM marketing.produced_assets pa "
        "      WHERE pa.brief_id = cb.id "
        f"        AND pa.lifecycle_status NOT IN ('{safe_lifecycle}') "
        "  ) "
        "ORDER BY cb.created_at DESC "
        f"LIMIT {safe_limit};"
    )


def build_dedup_filter_sql(business_id: str, since_iso: str) -> str:
    """SQL returning brief_ids already RENDERED in the lookback window.

    Used by mode=variation_refresh to skip briefs that already produced
    output recently (avoid stacking duplicate variations of the same seed
    week-after-week).

    Args:
      business_id: UUID string.
      since_iso: ISO-8601 timestamp string (e.g., '2026-05-10T00:00:00Z').
        Briefs with at least one produced_asset.created_at >= since_iso are
        excluded.

    Returns:
      SELECT that returns one column (brief_id UUID) for the orchestrator
      to NOT-IN against in its variation_refresh selection.

    Raises:
      CadenceError on empty inputs.
    """
    if not business_id:
        raise CadenceError("business_id must be non-empty")
    if not since_iso:
        raise CadenceError("since_iso must be non-empty")

    safe_biz = business_id.replace("'", "''")
    safe_since = since_iso.replace("'", "''")

    return (
        "SELECT DISTINCT pa.brief_id "
        "FROM marketing.produced_assets pa "
        f"WHERE pa.business_id = '{safe_biz}'::uuid "
        f"  AND pa.created_at >= '{safe_since}'::timestamptz;"
    )


def pick_top_k_by_lift(rows: list[dict], k: int) -> list[dict]:
    """Pure-Python helper: rank variants by lift_score DESC and return top K.

    Tiebreak: stable by original index (input order preserved on ties).

    Args:
      rows: list of dicts. Each must carry 'lift_score' (numeric). Rows with
        missing / non-numeric lift_score sort to the bottom.
      k: integer cap. k < 1 raises; k > len(rows) returns all rows ranked.

    Returns:
      List of dicts in lift_score DESC order, capped at k.

    Raises:
      CadenceError on k < 1.
    """
    if k < 1:
        raise CadenceError(f"k must be >= 1, got {k!r}")
    if not rows:
        return []

    def _key(pair: tuple[int, dict]) -> tuple[float, int]:
        idx, row = pair
        raw = row.get("lift_score")
        if isinstance(raw, (int, float)):
            return (-float(raw), idx)
        return (float("inf"), idx)  # missing → sorts last

    indexed = list(enumerate(rows))
    indexed.sort(key=_key)
    return [r for _, r in indexed[:k]]
