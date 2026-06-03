-- activate_skill_v2_rpc — D-053 atomic activation function.
-- CREATEs marketing.activate_skill_v2(p_new_skill_id, p_prior_skill_id) — a
-- SECURITY DEFINER plpgsql function that wraps the three writes of the skill
-- refinement activation transaction in a SINGLE atomic TX, eliminating the
-- V1 partial-failure caveat documented in receive_skill_v2_decision/index.ts.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- The transaction (single ATOMIC scope inside the function body)
-- ─────────────────────────────────────────────────────────────────────────────
-- A plpgsql function executes inside an implicit transaction; every RAISE
-- EXCEPTION rolls back the entire body. So:
--
--   1. Validate inputs (both rows exist; new is draft; prior is active;
--      version chain coherent). RAISE EXCEPTION on any violation; rolls back.
--   2. UPDATE creative_skills SET activated_at = now() WHERE skill_id = NEW
--      AND activated_at IS NULL AND retired_at IS NULL.
--      Zero rows updated → RAISE EXCEPTION 'new_already_active' (race-safe);
--      rolls back.
--   3. UPDATE creative_skills SET retired_at = now() WHERE skill_id = PRIOR
--      AND retired_at IS NULL.
--      Zero rows updated is tolerated (concurrent retire is fine) — the
--      audit timestamps still capture truth.
--   4. UPDATE skill_revisions SET applied_to_skill_version = NEW.version
--      WHERE skill_id = PRIOR AND applied_to_skill_version IS NULL
--      AND skill_version_at_capture <= prior.version.
--      Row count returned for audit. Zero rows is fine (no pending signals).
--
-- The function RETURNS a single-row TABLE with the three outcome fields so
-- the caller can verify what happened. Failure mode is exceptions, not
-- error rows.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why service-role-only EXECUTE (D-030)
-- ─────────────────────────────────────────────────────────────────────────────
-- The function mutates two tables in marketing. RLS-policy-equivalent
-- protection is service-role-only EXECUTE on the function itself — anon and
-- authenticated roles cannot call it. The Edge Function calls it via the
-- service role key (same channel as receive_approval_decision's direct
-- PATCHes). Matches the helper-SQL-function pattern from D-030 (Phase 1.9).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why SECURITY DEFINER (not INVOKER)
-- ─────────────────────────────────────────────────────────────────────────────
-- The Edge Function calls via the service role which already has BYPASSRLS,
-- so SECURITY INVOKER would also work. But to match the established pattern
-- (record_approval_decision / mark_action_executed / link_asset_to_performance
-- per migration 20260513000100) we use SECURITY DEFINER + `SET search_path
-- = marketing, pg_temp` (advisor lint 0011 compliance) + explicit `REVOKE
-- ALL ... FROM PUBLIC` + `GRANT EXECUTE ... TO service_role` to be safe.
--
-- Decisions referenced:
--   D-030 service-role-only SECURITY DEFINER RPCs (the precedent).
--   D-052 creative_skills versioning + activated_at semantics.
--   D-053 skill self-improvement loop (this is the activation TX it documents).
--   D-022 schema namespacing (function under marketing).
--   D-024 reproducibility (no client identifiers).

CREATE OR REPLACE FUNCTION marketing.activate_skill_v2(
    p_new_skill_id UUID,
    p_prior_skill_id UUID
)
RETURNS TABLE(
    activated_skill_id UUID,
    retired_skill_id UUID,
    revisions_closed_count INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = marketing, pg_temp
AS $$
DECLARE
    v_new_row   marketing.creative_skills%ROWTYPE;
    v_prior_row marketing.creative_skills%ROWTYPE;
    v_revisions_closed INTEGER;
BEGIN
    -- ───────────────────────────────────────────────────────────────────────
    -- Validate inputs
    -- ───────────────────────────────────────────────────────────────────────
    IF p_new_skill_id IS NULL OR p_prior_skill_id IS NULL THEN
        RAISE EXCEPTION 'null_skill_id: both p_new_skill_id and p_prior_skill_id must be non-null';
    END IF;
    IF p_new_skill_id = p_prior_skill_id THEN
        RAISE EXCEPTION 'same_skill_id: p_new_skill_id and p_prior_skill_id must differ';
    END IF;

    SELECT * INTO v_new_row FROM marketing.creative_skills WHERE skill_id = p_new_skill_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'new_not_found: skill_id=%', p_new_skill_id;
    END IF;

    SELECT * INTO v_prior_row FROM marketing.creative_skills WHERE skill_id = p_prior_skill_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'prior_not_found: skill_id=%', p_prior_skill_id;
    END IF;

    IF v_new_row.activated_at IS NOT NULL THEN
        RAISE EXCEPTION 'new_already_active: activated_at=%', v_new_row.activated_at;
    END IF;
    IF v_new_row.retired_at IS NOT NULL THEN
        RAISE EXCEPTION 'new_retired: retired_at=%', v_new_row.retired_at;
    END IF;
    IF v_prior_row.activated_at IS NULL THEN
        RAISE EXCEPTION 'prior_not_active: prior activated_at IS NULL';
    END IF;
    IF v_prior_row.retired_at IS NOT NULL THEN
        RAISE EXCEPTION 'prior_retired: retired_at=%', v_prior_row.retired_at;
    END IF;

    -- Version chain + identity coherence:
    IF v_new_row.version <> v_prior_row.version + 1 THEN
        RAISE EXCEPTION
            'version_chain_invalid: new.version=% prior.version=% (expected new = prior + 1)',
            v_new_row.version, v_prior_row.version;
    END IF;
    IF v_new_row.name <> v_prior_row.name THEN
        RAISE EXCEPTION
            'name_mismatch: new.name=% prior.name=% (refinement must preserve skill identity)',
            v_new_row.name, v_prior_row.name;
    END IF;
    IF (v_new_row.business_id IS DISTINCT FROM v_prior_row.business_id) THEN
        RAISE EXCEPTION
            'business_id_mismatch: refinement cannot cross business scope';
    END IF;

    -- ───────────────────────────────────────────────────────────────────────
    -- Step 1: activate new. Race-safe predicate.
    -- ───────────────────────────────────────────────────────────────────────
    UPDATE marketing.creative_skills
       SET activated_at = now()
     WHERE skill_id = p_new_skill_id
       AND activated_at IS NULL
       AND retired_at IS NULL;

    IF NOT FOUND THEN
        -- Another concurrent caller raced us. Roll back implicitly via RAISE.
        RAISE EXCEPTION
            'new_already_active: race — another approve click landed first';
    END IF;

    -- ───────────────────────────────────────────────────────────────────────
    -- Step 2: retire prior. Race-safe predicate (empty result tolerated).
    -- ───────────────────────────────────────────────────────────────────────
    UPDATE marketing.creative_skills
       SET retired_at = now()
     WHERE skill_id = p_prior_skill_id
       AND retired_at IS NULL;
    -- No FOUND check here — a concurrent retire is fine. Audit timestamps
    -- still capture the truth (whichever caller landed the retire first).

    -- ───────────────────────────────────────────────────────────────────────
    -- Step 3: close addressed revisions. Returns count for the caller.
    -- ───────────────────────────────────────────────────────────────────────
    WITH closed AS (
        UPDATE marketing.skill_revisions
           SET applied_to_skill_version = v_new_row.version
         WHERE skill_id = p_prior_skill_id
           AND applied_to_skill_version IS NULL
           AND skill_version_at_capture <= v_prior_row.version
        RETURNING revision_id
    )
    SELECT COUNT(*)::INTEGER INTO v_revisions_closed FROM closed;

    -- ───────────────────────────────────────────────────────────────────────
    -- Return single-row outcome.
    -- ───────────────────────────────────────────────────────────────────────
    activated_skill_id := p_new_skill_id;
    retired_skill_id := p_prior_skill_id;
    revisions_closed_count := v_revisions_closed;
    RETURN NEXT;
END;
$$;

-- Service-role-only EXECUTE per D-030.
REVOKE ALL ON FUNCTION marketing.activate_skill_v2(UUID, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION marketing.activate_skill_v2(UUID, UUID) FROM anon;
REVOKE ALL ON FUNCTION marketing.activate_skill_v2(UUID, UUID) FROM authenticated;
GRANT EXECUTE ON FUNCTION marketing.activate_skill_v2(UUID, UUID) TO service_role;

COMMENT ON FUNCTION marketing.activate_skill_v2(UUID, UUID) IS
'D-053 + D-030 — atomic skill refinement activation. Wraps the three writes (activate new + retire prior + close addressed revisions) in a single TX so partial failure cannot leave intermediate state. Replaces the V1 sequential-PostgREST-PATCHes path in receive_skill_v2_decision/index.ts. Validates inputs upfront (RAISE EXCEPTION on null IDs, same IDs, missing rows, new not draft, prior not active, version chain != N→N+1, name mismatch, business_id mismatch) AND race-safety (RAISE EXCEPTION new_already_active when step 1 UPDATE returns zero rows — implicit rollback). Returns single-row TABLE(activated_skill_id, retired_skill_id, revisions_closed_count) so the caller verifies outcome. Service-role-only EXECUTE per D-030. Matches the existing record_approval_decision / mark_action_executed / link_asset_to_performance helper pattern from Phase 1.9.';
