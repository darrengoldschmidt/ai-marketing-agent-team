-- fix_link_asset_to_performance_insert — corrects an INSERT column/value
-- mismatch in the initial 20260513000100_helper_sql_functions migration.
--
-- The original function listed 15 target columns
--   (business_id, asset_id, ad_id, brief_id, variant_id, hook_id,
--    intent_filter_id, matrix_coords, matrix_test_id, attributes_json,
--    extracted_at, model_used, extraction_cost_usd,
--    extraction_attempt_count, status)
-- but supplied only 14 VALUES — the extraction_attempt_count value (1, to
-- satisfy CHECK 1..3) was omitted. Postgres caught it at first call with
-- 42601: INSERT has more target columns than expressions.
--
-- This migration re-creates the function with the corrected INSERT.
-- Everything else (function signature, RAISE messages, grant) is unchanged,
-- so no consumer needs to update.
--
-- Append-only discipline (CLAUDE.md): the original migration is left intact
-- as the historical record; this migration is the corrective replacement
-- applied via CREATE OR REPLACE.
--
-- Applied via Supabase MCP on 2026-05-12 session 11; the supabase MCP
-- assigned DB-recorded version 20260512114106. File version is
-- 20260513000300 (bumped from 20260513000200 to avoid filename collision
-- with a parallel track's 20260513000200_creative_briefs_revision_round.sql).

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
    IF p_asset_id IS NULL THEN
        RAISE EXCEPTION 'asset_not_found: NULL asset_id';
    END IF;
    IF p_performance_report_id IS NULL THEN
        RAISE EXCEPTION 'performance_report_not_found: NULL performance_report_id';
    END IF;
    IF p_ad_id IS NULL OR length(p_ad_id) = 0 THEN
        RAISE EXCEPTION 'invalid_ad_id: must be non-empty';
    END IF;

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

    PERFORM 1
        FROM marketing.performance_reports
        WHERE id = p_performance_report_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'performance_report_not_found: %', p_performance_report_id;
    END IF;

    SELECT id
        INTO v_existing_attribute_id
        FROM marketing.creative_attributes
        WHERE asset_id = p_asset_id
          AND ad_id = p_ad_id
        LIMIT 1;

    IF FOUND THEN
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

    -- 15 target columns / 15 VALUES — fix for the v1 migration's off-by-one.
    -- extraction_attempt_count must be 1..3 per the CHECK constraint on
    -- marketing.creative_attributes; the v1 stub-row uses 1 (first attempt;
    -- a future vision-LLM extraction UPDATE may increment).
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
        1,
        'fresh'
    );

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
