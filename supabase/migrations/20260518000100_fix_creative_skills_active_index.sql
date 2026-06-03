-- fix_creative_skills_active_index — corrective for the partial unique index
-- on marketing.creative_skills.
--
-- BUG: the original creative_skills_active_per_name_idx from migration
-- 20260517000600 was defined as:
--
--   CREATE UNIQUE INDEX creative_skills_active_per_name_idx
--       ON marketing.creative_skills (COALESCE(business_id::text, '__template__'), name)
--       WHERE retired_at IS NULL;
--
-- The intent: "at most one ACTIVE version per (business_id, name)." But the
-- predicate `WHERE retired_at IS NULL` covers BOTH active rows AND draft
-- rows (activated_at IS NULL, retired_at IS NULL). The refinement flow
-- (D-053) requires v1-active + v2-draft to coexist by the same name, and
-- the original predicate blocks that — duplicate-key violation on the v2
-- INSERT.
--
-- FIX: re-create the index with `WHERE retired_at IS NULL AND activated_at
-- IS NOT NULL`. Only the active rows compete for uniqueness; drafts are
-- exempt. This matches the design intent documented in the original
-- migration's commentary ("at most one ACTIVE version per...").
--
-- Caught by a live smoke test of marketing.activate_skill_v2 — INSERT of a
-- draft v2 alongside an active v1 collided on the index. The activation TX
-- itself was fine; the precondition was unreachable.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration; this is a NEW
-- migration that supersedes the prior index.

DROP INDEX IF EXISTS marketing.creative_skills_active_per_name_idx;

CREATE UNIQUE INDEX creative_skills_active_per_name_idx
    ON marketing.creative_skills (COALESCE(business_id::text, '__template__'), name)
    WHERE retired_at IS NULL AND activated_at IS NOT NULL;

COMMENT ON INDEX marketing.creative_skills_active_per_name_idx IS
'D-052 + D-053 corrective — partial unique enforcing "at most one ACTIVE version per (business_id, name)" at any time. Active = activated_at IS NOT NULL AND retired_at IS NULL. Drafts (activated_at IS NULL) are EXEMPT so the refinement flow can stage v_n+1 alongside the active v_n; on activation, the new index entry replaces the prior one (v_n gets retired_at set in the same TX). The original predicate from migration 20260517000600 was WHERE retired_at IS NULL which inadvertently blocked drafts.';
