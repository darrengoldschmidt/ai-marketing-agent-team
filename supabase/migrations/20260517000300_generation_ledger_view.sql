-- generation_ledger_view — D-054 operator-facing generation ledger.
-- Creates marketing.generation_ledger_v: one row per produced_asset with the
-- core fields joined from creative_briefs + campaign_briefs so the operator
-- can read "every generation this business has produced" without writing
-- JOINs by hand. Also adds the optional ledger_sheet_id column on
-- business_profiles for the future GWS-CLI Sheets mirror.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why a VIEW (not a materialized view, not a table)
-- ─────────────────────────────────────────────────────────────────────────────
-- - Materialized view would force REFRESH discipline + add stale-data risk.
--   The ledger is read by operators on demand; produced_assets is the source
--   of truth and we want zero staleness.
-- - A real table would force the application layer to keep both in sync.
--   That doubles write paths for every Producer/Approval/Analytics flip.
-- - A plain VIEW computes on demand. JOIN cardinality is low (a busy V1
--   business produces ~50-200 assets/cycle; the ledger reads back fewer than
--   that per session). Cost is negligible.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- What's NOT in V1 (deliberate scope)
-- ─────────────────────────────────────────────────────────────────────────────
-- - per-asset spend / CTR / conversions from performance_reports. The
--   per_ad_metrics JSONB on performance_reports stores metrics keyed by
--   ad_id, not by asset_id. Joining requires unpacking the JSONB with a
--   LATERAL pass + matching against creative_attributes (asset_id ↔ ad_id).
--   That's a Phase 5b+ refinement once real-CLI execution lands and
--   creative_attributes rows actually exist for live ads.
-- - approval_actions join. approval_actions reference campaign_brief_id and
--   meta_campaign_plan_id, not produced_assets directly. lifecycle_status
--   on produced_assets already encodes the approval outcome (approved /
--   launched / paused / killed / blocked); the ledger reads that column
--   instead of re-deriving it from JOINs.
-- - Skill provenance (skill_id from D-052 winner-promotion). Lands when
--   marketing.creative_skills migrates (PLAN 8.23).
-- - generation_cost_usd from D-064. Lands when the column migrates (PLAN 8.22).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-054 — this migration (view + business_profiles.ledger_sheet_id).
--   D-021 — telemetry keys (variant_id, hook_id, intent_filter_id,
--           matrix_coords) carried through every row for axis-based rollups.
--   D-022 — schema namespacing.
--   D-024 — reproducibility (no client identifiers in view DDL).

-- ─────────────────────────────────────────────────────────────────────────────
-- Part 1: ledger_sheet_id on business_profiles (optional GWS-CLI mirror)
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE marketing.business_profiles
    ADD COLUMN ledger_sheet_id TEXT NULL;

COMMENT ON COLUMN marketing.business_profiles.ledger_sheet_id IS
'D-054 — optional Google Sheet ID for mirroring marketing.generation_ledger_v rows via the GWS CLI. When NULL, no mirror is maintained — operators read the markdown export at artifacts/<business_id>/ledger.md (produced by scripts/export_ledger.py) and/or query the view directly. When set, the helper lib/ledger/sheets_mirror.py (future) pushes rows on a cadence. The DB view is source of truth; Sheets is a read-mirror.';

-- ─────────────────────────────────────────────────────────────────────────────
-- Part 2: marketing.generation_ledger_v VIEW
-- ─────────────────────────────────────────────────────────────────────────────
-- One row per produced_asset; LEFT JOINs to creative_briefs + campaign_briefs
-- so the operator sees the lineage in one query. The view materializes nothing
-- — it's a plain SELECT compiled on access.

CREATE OR REPLACE VIEW marketing.generation_ledger_v AS
SELECT
    pa.id                          AS asset_id,
    pa.business_id                 AS business_id,
    pa.campaign_brief_id           AS campaign_brief_id,
    cb_camp.campaign_name          AS campaign_name,
    pa.brief_id                    AS brief_id,
    cb_brief.creative_strategy     AS creative_strategy,
    cb_brief.matrix_test_id        AS matrix_test_id,
    pa.variant_id                  AS variant_id,
    pa.hook_id                     AS hook_id,
    pa.intent_filter_id            AS intent_filter_id,
    pa.matrix_coords               AS matrix_coords,
    pa.asset_type                  AS asset_type,
    pa.aspect_ratio                AS aspect_ratio,
    pa.backend                     AS backend,
    LEFT(pa.prompt, 200)           AS prompt_truncated,
    pa.uri                         AS storage_uri,
    pa.lifecycle_status            AS lifecycle_status,
    pa.reference_image_url         AS reference_image_url,
    pa.reference_fidelity_check    AS reference_fidelity_check,
    pa.brand_check_passed          AS brand_check_passed,
    pa.nsfw_check_passed           AS nsfw_check_passed,
    pa.regeneration_count          AS regeneration_count,
    pa.created_at                  AS created_at,
    pa.updated_at                  AS updated_at
FROM marketing.produced_assets pa
LEFT JOIN marketing.creative_briefs cb_brief
       ON cb_brief.id = pa.brief_id
LEFT JOIN marketing.campaign_briefs cb_camp
       ON cb_camp.id = pa.campaign_brief_id;

COMMENT ON VIEW marketing.generation_ledger_v IS
'D-054 — operator-facing generation ledger. One row per marketing.produced_assets row, LEFT-JOINed to creative_briefs (creative_strategy + matrix_test_id) and campaign_briefs (campaign_name) so the operator reads the lineage in one query. Source of truth is produced_assets; this view is computed on access (no materialization, zero staleness). scripts/export_ledger.py reads this view to produce a markdown ledger at artifacts/<business_id>/ledger.md. V1 deliberately omits per-asset performance metrics (the per_ad_metrics JSONB on performance_reports requires LATERAL unpacking against creative_attributes for asset_id ↔ ad_id mapping — Phase 5b+) and approval_actions joins (lifecycle_status already encodes the approval outcome). Future additions: skill_id (D-052), generation_cost_usd (D-064).';
