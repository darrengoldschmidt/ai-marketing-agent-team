-- Bootstrap migration for the 7-agent Meta marketing system.
-- Creates the dedicated `marketing` schema (D-022) and the first table: business_profiles.
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511150923.
--
-- Decisions referenced:
--   D-012 hard-floor columns: daily_spend_cap, max_cpa, min_roas, naming_pattern_overrides.
--   D-017 separation: integration/tracking status lives on ads_plumbing_reports rows, not here.
--   D-022 schema namespacing: every object schema-qualified under `marketing`.
--   D-024 reproducibility: no client data appears in this migration; data enters via CLIENT_ONBOARDING.md Step 3.

CREATE SCHEMA IF NOT EXISTS marketing;

COMMENT ON SCHEMA marketing IS
'7-agent Meta marketing system (D-022). All system tables, enums, functions, and triggers live here. Drop with CASCADE for clean uninstall.';

-- Reusable trigger function for maintaining updated_at columns.
CREATE OR REPLACE FUNCTION marketing.set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $func$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$func$;

COMMENT ON FUNCTION marketing.set_updated_at() IS
'Reusable BEFORE UPDATE trigger function. Sets NEW.updated_at = now() on every row update.';

-- business_profiles: static per-client metadata + D-012 hard floors.
-- Per D-017, integration/tracking status fields live on ads_plumbing_reports rows, not here.
-- Per D-024, no client data is committed to source — rows inserted at onboarding time only.
CREATE TABLE marketing.business_profiles (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    -- Static metadata (populated at onboarding per CLIENT_ONBOARDING.md Step 3).
    legal_name TEXT NOT NULL,
    dba_name TEXT,
    primary_contact_email TEXT NOT NULL,
    industry TEXT,
    offer_summary TEXT NOT NULL,
    brand_voice JSONB NOT NULL DEFAULT '{}'::jsonb,
    forbidden_claims JSONB NOT NULL DEFAULT '[]'::jsonb,
    target_geographies JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- D-012 hard floors. Re-checked by Approval/Execution at CLI-invocation time;
    -- mismatch → refuse, log, alert (no retry).
    daily_spend_cap NUMERIC NOT NULL CHECK (daily_spend_cap >= 0),
    max_cpa NUMERIC CHECK (max_cpa IS NULL OR max_cpa >= 0),
    min_roas NUMERIC CHECK (min_roas IS NULL OR min_roas >= 0),

    -- D-012 naming pattern overrides. Defaults live in code; clients can override per-level.
    naming_pattern_overrides JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Lifecycle status of this business profile row itself (not of any campaign).
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.business_profiles IS
'One row per client business. D-012 hard floors live here. Integration/tracking status lives on ads_plumbing_reports per D-017. D-024: no client data is committed to source — rows inserted only via CLIENT_ONBOARDING.md Step 3.';

COMMENT ON COLUMN marketing.business_profiles.daily_spend_cap IS
'D-012 hard floor. Re-checked at CLI-invocation time. Mismatch → refuse, log, alert.';

COMMENT ON COLUMN marketing.business_profiles.max_cpa IS
'Optional D-012 hard floor. Approval/Execution refuses actions that would exceed this CPA.';

COMMENT ON COLUMN marketing.business_profiles.min_roas IS
'Optional D-012 hard floor. Approval/Execution refuses actions that would put ROAS below this floor.';

COMMENT ON COLUMN marketing.business_profiles.forbidden_claims IS
'Array of phrases/regex patterns this client refuses to use. Read by compliance_lint (D-015/D-020).';

COMMENT ON COLUMN marketing.business_profiles.naming_pattern_overrides IS
'Per-business overrides for naming regex enforced by Approval/Execution (D-012). Keys: campaign, ad_set, ad. Empty = use code defaults.';

-- Trigger: maintain updated_at on every UPDATE.
CREATE TRIGGER trg_marketing_business_profiles_set_updated_at
    BEFORE UPDATE ON marketing.business_profiles
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- Indexes.
CREATE INDEX idx_marketing_business_profiles_primary_contact_email
    ON marketing.business_profiles (primary_contact_email);

CREATE INDEX idx_marketing_business_profiles_status
    ON marketing.business_profiles (status);

-- Enable RLS. Service role bypasses RLS implicitly; per Phase 1.8 we'll add specific
-- policies once the auth/multi-tenancy strategy is finalized. With RLS enabled and no
-- policies, anon and authenticated roles have no access, which is correct for V1 (only
-- the backend service role talks to this table).
ALTER TABLE marketing.business_profiles ENABLE ROW LEVEL SECURITY;
