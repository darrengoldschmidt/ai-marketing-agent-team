-- fk_covering_indexes — corrective migration for D-052 + D-053 FK lints.
-- Adds covering indexes for two FK columns the Supabase performance advisor
-- flagged after the 20260517000600 + 20260517000700 migrations landed:
--
--   1. marketing.produced_assets.skill_id — I created a partial index
--      `produced_assets_skill_id_idx (business_id, skill_id) WHERE skill_id IS NOT NULL`
--      which supports the "wins-by-skill on this business" rollup pattern,
--      but DOES NOT support the FK lookup pattern `WHERE skill_id = X`
--      (postgres needs skill_id as the LEADING column for that).
--
--   2. marketing.skill_revisions.applied_to_asset_id — no index at all.
--      Used to find all revisions triggered by a specific asset. Rare lookup
--      but the advisor's INFO-level recommendation is to cover every FK so
--      DELETE CASCADE doesn't seq-scan the child table.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.

CREATE INDEX produced_assets_skill_id_only_idx
    ON marketing.produced_assets (skill_id)
    WHERE skill_id IS NOT NULL;

CREATE INDEX skill_revisions_applied_to_asset_id_idx
    ON marketing.skill_revisions (applied_to_asset_id)
    WHERE applied_to_asset_id IS NOT NULL;

COMMENT ON INDEX marketing.produced_assets_skill_id_only_idx IS
'D-052 corrective — covering index for the produced_assets.skill_id FK. Partial WHERE skill_id IS NOT NULL keeps the index small (most rows have skill_id=NULL). The existing produced_assets_skill_id_idx (business_id, skill_id) handles the wins-by-skill-on-business rollup; this one handles the FK lookup pattern WHERE skill_id = X (e.g., on creative_skills DELETE CASCADE).';

COMMENT ON INDEX marketing.skill_revisions_applied_to_asset_id_idx IS
'D-053 corrective — covering index for the skill_revisions.applied_to_asset_id FK. Partial WHERE applied_to_asset_id IS NOT NULL (analytics_signal rows have NULL). Supports the rare "find all revisions triggered by this asset" lookup AND prevents seq-scan on produced_assets DELETE CASCADE.';
