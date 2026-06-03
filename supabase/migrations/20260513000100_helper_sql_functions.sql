-- helper_sql_functions — Phase 1.9 helper functions under the `marketing`
-- schema. Three SECURITY DEFINER functions that centralize the
-- approval-action lifecycle writes and the asset-to-performance linkage
-- so Edge Functions calling via RPC do not need direct table-level
-- UPDATE/INSERT grants on marketing.approval_actions / creative_attributes
-- / produced_assets.
--
-- Functions added:
--   1. marketing.record_approval_decision(...) RETURNS marketing.approval_actions
--      Called by supabase/functions/receive_approval_decision/index.ts on
--      every operator approve/reject click. Atomic UPDATE of the approval
--      row. Refuses terminal-status rows; refuses secondary_decided_at on
--      non-edit_increase rows.
--
--   2. marketing.mark_action_executed(...) RETURNS marketing.approval_actions
--      Called by the orchestrator Phase C (currently Step 8c in
--      .claude/commands/run-pipeline.md). Maps execution_result.status to
--      the terminal status (executed / execution_failed / blocked_by_guardrail).
--      Idempotency-key collision check refuses if another approval row
--      already carries the same key, surfacing the prior action_id in the
--      error message so the caller does not need a second query.
--
--   3. marketing.link_asset_to_performance(...) RETURNS TABLE(linked, already_linked)
--      Called by the Analytics agent's Phase A pass when mapping
--      marketing.produced_assets rows to Meta-side ad IDs. Inserts a stub
--      marketing.creative_attributes row (status='fresh',
--      model_used='pending_extraction') so a later vision-LLM pass can
--      UPDATE it in place. Idempotent: if a (asset_id, ad_id) pair already
--      exists, returns (linked=FALSE, already_linked=TRUE) without
--      inserting a duplicate.
--
-- Public RPC surface:
--   - receive_approval_decision Edge Function    → record_approval_decision
--   - orchestrator Step 8c (Approval/Execution)  → mark_action_executed
--   - Analytics agent Phase A (orchestrator)     → link_asset_to_performance
--
-- The orchestrator may still UPDATE tables directly for now; the RPC
-- surface is only MANDATORY for the Edge Functions (which run with the
-- service-role JWT and benefit from the function grant pattern). Future
-- sessions may migrate the orchestrator writes through these RPCs too.
--
-- Applied via Supabase MCP on 2026-05-12 session 11; recorded as version 20260513000100.
--
-- Decisions referenced:
--   D-004 single CLI chokepoint — mark_action_executed is the centralized
--     write surface for the executed / execution_failed / blocked_by_guardrail
--     transitions; only the orchestrator (acting as Approval/Execution) calls it.
--   D-006 two-step approval — record_approval_decision honors approval_class
--     by refusing secondary_decided_at on non-edit_increase rows; the V1
--     edit-click path (decision='edit') leaves status untouched per D-029.
--   D-008 creative learning loop — link_asset_to_performance writes the
--     creative_attributes seed row that the vision-LLM extraction pass
--     overwrites in place.
--   D-011 advisor lint 0011 (search_path_mutable) — every function pins
--     SET search_path = marketing, pg_temp per the precedent landed in
--     20260511150944_harden_set_updated_at_search_path.sql.
--   D-022 schema namespacing — every reference is schema-qualified.
--   D-024 reproducibility — no function reads marketing.business_profiles
--     for client-specific data; business_id is always sourced from the row
--     being updated.
--   D-029 V1 edit-click deferred to Phase 5.5 — record_approval_decision
--     accepts decision='edit' but does NOT flip status (only updates
--     decided_at + decision_reason).
--
-- Security model:
--   SECURITY DEFINER is chosen across all three functions so the
--   service-role Edge Function client only needs EXECUTE on the function,
--   not table-level UPDATE on marketing.approval_actions /
--   creative_attributes / produced_assets. The functions enforce all
--   invariants the table CHECKs would (terminal-status refusal,
--   secondary_decided_at coherence, idempotency-key uniqueness) PLUS
--   higher-level invariants the CHECKs cannot express (re-terminal
--   transition refusal, prior-action_id surfacing on idempotency
--   collisions). Every invariant violation raises EXCEPTION with a
--   unique prefix (action_not_found, terminal_status_refused,
--   secondary_decided_at_not_allowed, invalid_decision,
--   invalid_target_status, invalid_execution_status,
--   idempotency_key_collision, asset_not_found,
--   performance_report_not_found, invalid_execution_result_payload,
--   invalid_ad_id) so calling agents can map errors to ExecutionResult
--   failure_kind / decision-flow error_kind values without parsing
--   sqlstate.

-- ─────────────────────────────────────────────────────────────────────────────
-- Function 1: marketing.record_approval_decision
-- ─────────────────────────────────────────────────────────────────────────────
-- Called by receive_approval_decision Edge Function on approve/reject click.
-- Centralizing here gives a single audit surface AND removes the need to grant
-- table-level UPDATE to the service role.

CREATE OR REPLACE FUNCTION marketing.record_approval_decision(
    p_action_id UUID,
    p_decision TEXT,
    p_decided_at TIMESTAMPTZ,
    p_decision_reason TEXT,
    p_secondary_decided_at TIMESTAMPTZ,
    p_status TEXT
)
RETURNS marketing.approval_actions
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = marketing, pg_temp
AS $func$
DECLARE
    v_current_status TEXT;
    v_approval_class TEXT;
    v_updated_row marketing.approval_actions%ROWTYPE;
BEGIN
    -- 1. Validate p_decision.
    IF p_decision IS NULL OR p_decision NOT IN ('approved', 'rejected', 'edit') THEN
        RAISE EXCEPTION 'invalid_decision: %', p_decision;
    END IF;

    -- 2. Validate p_status.
    --    Note: edit decisions do NOT flip status in V1 per D-029, but the
    --    orchestrator still passes a value (typically 'approved' as a
    --    placeholder). We require it to be a valid status value here and
    --    enforce the no-flip behavior in step 5.
    IF p_status IS NULL OR p_status NOT IN ('approved', 'rejected') THEN
        RAISE EXCEPTION 'invalid_target_status: %', p_status;
    END IF;

    -- 3. SELECT FOR UPDATE the row. Raise action_not_found if missing.
    SELECT status, approval_class
        INTO v_current_status, v_approval_class
        FROM marketing.approval_actions
        WHERE id = p_action_id
        FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'action_not_found: %', p_action_id;
    END IF;

    -- 4. Refuse on terminal-status rows.
    IF v_current_status IN (
        'rejected', 'expired', 'blocked_by_guardrail', 'executed', 'execution_failed'
    ) THEN
        RAISE EXCEPTION
            'terminal_status_refused: action_id=% current_status=%',
            p_action_id, v_current_status;
    END IF;

    -- 5a. secondary_decided_at gate: only allowed on edit_increase rows.
    IF p_secondary_decided_at IS NOT NULL AND v_approval_class <> 'edit_increase' THEN
        RAISE EXCEPTION
            'secondary_decided_at_not_allowed: approval_class=%',
            v_approval_class;
    END IF;

    -- 5b. UPDATE the row. status flip is skipped for decision='edit' per D-029.
    --     decision_reason is only updated when non-null (preserve prior reason if caller omits).
    --     secondary_decided_at is only updated when non-null (preserve prior on partial update).
    UPDATE marketing.approval_actions
        SET decided_at = p_decided_at,
            decision_reason = COALESCE(p_decision_reason, decision_reason),
            secondary_decided_at = COALESCE(p_secondary_decided_at, secondary_decided_at),
            status = CASE
                WHEN p_decision = 'edit' THEN status
                ELSE p_status
            END,
            updated_at = now()
        WHERE id = p_action_id
        RETURNING * INTO v_updated_row;

    RETURN v_updated_row;
END;
$func$;

COMMENT ON FUNCTION marketing.record_approval_decision(uuid, text, timestamptz, text, timestamptz, text) IS
'Atomic UPDATE of a marketing.approval_actions row on operator approve/reject click. SECURITY DEFINER so the service-role Edge Function client only needs EXECUTE on the function, not table-level UPDATE. Refuses terminal-status rows (raises terminal_status_refused). Refuses secondary_decided_at on non-edit_increase rows (raises secondary_decided_at_not_allowed). V1 edit decisions per D-029 update decided_at + decision_reason only, leaving status untouched. Returns the updated row.';

-- ─────────────────────────────────────────────────────────────────────────────
-- Function 2: marketing.mark_action_executed
-- ─────────────────────────────────────────────────────────────────────────────
-- Phase C completion write. Centralizes the CASE WHEN status-mapping that is
-- currently inline in the orchestrator Step 8c. Maps execution_result.status
-- to the terminal status enum and atomically applies the update with an
-- idempotency-key collision check that surfaces the prior action_id on conflict.

CREATE OR REPLACE FUNCTION marketing.mark_action_executed(
    p_action_id UUID,
    p_execution_result JSONB,
    p_idempotency_key TEXT
)
RETURNS marketing.approval_actions
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = marketing, pg_temp
AS $func$
DECLARE
    v_current_status TEXT;
    v_current_idem_key TEXT;
    v_execution_status TEXT;
    v_target_status TEXT;
    v_existing_id UUID;
    v_updated_row marketing.approval_actions%ROWTYPE;
BEGIN
    -- 1. Validate execution_result shape: must be a JSONB object carrying a status key.
    IF p_execution_result IS NULL
        OR jsonb_typeof(p_execution_result) <> 'object'
        OR NOT (p_execution_result ? 'status') THEN
        RAISE EXCEPTION
            'invalid_execution_result_payload: must be a JSONB object with a "status" key';
    END IF;

    v_execution_status := p_execution_result ->> 'status';

    -- 2. Map execution_result.status → approval_actions.status.
    v_target_status := CASE v_execution_status
        WHEN 'ok' THEN 'executed'
        WHEN 'failed' THEN 'execution_failed'
        WHEN 'refused_by_guardrail' THEN 'blocked_by_guardrail'
        ELSE NULL
    END;
    IF v_target_status IS NULL THEN
        RAISE EXCEPTION 'invalid_execution_status: %', v_execution_status;
    END IF;

    -- 3. SELECT FOR UPDATE.
    SELECT status, idempotency_key
        INTO v_current_status, v_current_idem_key
        FROM marketing.approval_actions
        WHERE id = p_action_id
        FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'action_not_found: %', p_action_id;
    END IF;

    -- 4. Refuse re-terminal transitions (defense in depth above the table CHECK,
    --    which only requires execution_result NOT NULL on terminal rows — it
    --    does NOT prevent flipping between terminal statuses).
    IF v_current_status IN (
        'executed', 'execution_failed', 'blocked_by_guardrail', 'expired', 'rejected'
    ) THEN
        RAISE EXCEPTION
            'terminal_status_refused: action_id=% current_status=%',
            p_action_id, v_current_status;
    END IF;

    -- 5. Idempotency collision check. Look for any OTHER approval_actions row
    --    carrying the same idempotency_key. Refuses with the prior action_id
    --    surfaced so the caller does not need a second query.
    IF p_idempotency_key IS NOT NULL THEN
        SELECT id
            INTO v_existing_id
            FROM marketing.approval_actions
            WHERE idempotency_key = p_idempotency_key
              AND id <> p_action_id
            LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION
                'idempotency_key_collision: prior action_id=%',
                v_existing_id;
        END IF;
    END IF;

    -- 6. UPDATE. idempotency_key is only written when currently NULL — never
    --    overwrite a previously minted key (the application mints once before
    --    the first CLI invocation; a retry passes the same key).
    UPDATE marketing.approval_actions
        SET execution_result = p_execution_result,
            idempotency_key = COALESCE(idempotency_key, p_idempotency_key),
            status = v_target_status,
            updated_at = now()
        WHERE id = p_action_id
        RETURNING * INTO v_updated_row;

    RETURN v_updated_row;
END;
$func$;

COMMENT ON FUNCTION marketing.mark_action_executed(uuid, jsonb, text) IS
'Phase C completion write for marketing.approval_actions. SECURITY DEFINER so the orchestrator''s service-role client does not need table-level UPDATE. Maps execution_result.status to the terminal status enum (ok → executed, failed → execution_failed, refused_by_guardrail → blocked_by_guardrail; anything else raises invalid_execution_status). Refuses re-terminal transitions (raises terminal_status_refused; defense in depth above the table CHECK which only requires execution_result NOT NULL on terminal rows). Idempotency-key collision check refuses with the prior action_id surfaced in the error message. Never overwrites a previously minted idempotency_key. Returns the updated row.';

-- ─────────────────────────────────────────────────────────────────────────────
-- Function 3: marketing.link_asset_to_performance
-- ─────────────────────────────────────────────────────────────────────────────
-- Helper for the Analytics agent's Phase A pass when mapping
-- marketing.produced_assets rows to Meta-side ad IDs. Inserts a stub row into
-- marketing.creative_attributes (status='fresh', model_used='pending_extraction')
-- so a later vision-LLM extraction pass can UPDATE the row in place with the
-- real attributes_json payload.
--
-- Idempotency: there is no UNIQUE constraint on (asset_id, ad_id) in
-- marketing.creative_attributes (the column set evolves; the table is
-- attribute-extraction-centric, not link-centric). This function handles
-- dedupe in SQL with a SELECT-then-INSERT pattern under a transactional
-- scope that the caller controls.

CREATE OR REPLACE FUNCTION marketing.link_asset_to_performance(
    p_asset_id UUID,
    p_performance_report_id UUID,
    p_ad_id TEXT
)
RETURNS TABLE(linked BOOLEAN, already_linked BOOLEAN)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = marketing, pg_temp
AS $func$
DECLARE
    v_asset RECORD;
    v_existing_attribute_id UUID;
BEGIN
    -- 1. Validate inputs.
    IF p_asset_id IS NULL THEN
        RAISE EXCEPTION 'asset_not_found: NULL asset_id';
    END IF;
    IF p_performance_report_id IS NULL THEN
        RAISE EXCEPTION 'performance_report_not_found: NULL performance_report_id';
    END IF;
    IF p_ad_id IS NULL OR length(p_ad_id) = 0 THEN
        RAISE EXCEPTION 'invalid_ad_id: must be non-empty';
    END IF;

    -- 2. Confirm asset exists and pull its telemetry keys for the
    --    creative_attributes stub row.
    SELECT id,
           business_id,
           campaign_brief_id,
           brief_id,
           variant_id,
           hook_id,
           intent_filter_id,
           matrix_coords
        INTO v_asset
        FROM marketing.produced_assets
        WHERE id = p_asset_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'asset_not_found: %', p_asset_id;
    END IF;

    -- 3. Confirm performance_report exists.
    PERFORM 1
        FROM marketing.performance_reports
        WHERE id = p_performance_report_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'performance_report_not_found: %', p_performance_report_id;
    END IF;

    -- 4. Idempotency check — already-linked (asset_id, ad_id) pair.
    SELECT id
        INTO v_existing_attribute_id
        FROM marketing.creative_attributes
        WHERE asset_id = p_asset_id
          AND ad_id = p_ad_id
        LIMIT 1;

    IF FOUND THEN
        -- Already linked; do not insert a duplicate. Still annotate
        -- produced_assets.notes (the notes write is itself idempotent —
        -- a re-write with the same keys is a no-op).
        UPDATE marketing.produced_assets
            SET notes = COALESCE(notes, '{}'::jsonb)
                        || jsonb_build_object(
                            'ad_id', p_ad_id,
                            'performance_report_id', p_performance_report_id
                        ),
                updated_at = now()
            WHERE id = p_asset_id;

        linked := FALSE;
        already_linked := TRUE;
        RETURN NEXT;
        RETURN;
    END IF;

    -- 5. INSERT the creative_attributes stub row.
    INSERT INTO marketing.creative_attributes (
        business_id,
        asset_id,
        ad_id,
        brief_id,
        variant_id,
        hook_id,
        intent_filter_id,
        matrix_coords,
        matrix_test_id,
        attributes_json,
        extracted_at,
        model_used,
        extraction_cost_usd,
        extraction_attempt_count,
        status
    )
    VALUES (
        v_asset.business_id,
        p_asset_id,
        p_ad_id,
        v_asset.brief_id,
        v_asset.variant_id,
        v_asset.hook_id,
        v_asset.intent_filter_id,
        v_asset.matrix_coords,
        NULL,
        '{}'::jsonb,
        now(),
        'pending_extraction',
        0,
        'fresh'
    );

    -- 6. Annotate produced_assets.notes (JSONB column on produced_assets per
    --    20260511161020_d019_creative_briefs_produced_assets_matrix_tests.sql).
    UPDATE marketing.produced_assets
        SET notes = COALESCE(notes, '{}'::jsonb)
                    || jsonb_build_object(
                        'ad_id', p_ad_id,
                        'performance_report_id', p_performance_report_id
                    ),
            updated_at = now()
        WHERE id = p_asset_id;

    linked := TRUE;
    already_linked := FALSE;
    RETURN NEXT;
END;
$func$;

COMMENT ON FUNCTION marketing.link_asset_to_performance(uuid, uuid, text) IS
'Analytics agent Phase A helper — maps a marketing.produced_assets row to a Meta-side ad_id by inserting a stub marketing.creative_attributes row (status=fresh, model_used=pending_extraction) that a later vision-LLM extraction pass UPDATEs in place. Idempotent: a repeat call with the same (asset_id, ad_id) pair returns (linked=FALSE, already_linked=TRUE) without inserting a duplicate. Annotates produced_assets.notes with {ad_id, performance_report_id} so the linkage is visible without joining through creative_attributes (the table is attribute-centric, not link-centric; a future migration may add a dedicated ad_id column on produced_assets). SECURITY DEFINER so the service-role caller does not need table-level INSERT on creative_attributes or UPDATE on produced_assets.';

-- ─────────────────────────────────────────────────────────────────────────────
-- Grants — service_role gets EXECUTE on each function. Table-level
-- INSERT/UPDATE on the underlying tables is NOT granted; SECURITY DEFINER
-- runs the function body with the owner's privileges instead.
-- ─────────────────────────────────────────────────────────────────────────────

GRANT EXECUTE ON FUNCTION marketing.record_approval_decision(uuid, text, timestamptz, text, timestamptz, text) TO service_role;
GRANT EXECUTE ON FUNCTION marketing.mark_action_executed(uuid, jsonb, text) TO service_role;
GRANT EXECUTE ON FUNCTION marketing.link_asset_to_performance(uuid, uuid, text) TO service_role;
