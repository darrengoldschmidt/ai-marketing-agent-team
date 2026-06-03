-- ads_plumbing_reports (D-017) — Layer 0 technical readiness gate.
-- Append-only history of plumbing checks for a given business.
-- Approval/Execution reads the latest row at LAUNCH time (defense in depth, D-012).
-- The operator re-runs the check whenever underlying infrastructure changes; each run produces a new row.
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511152058.
--
-- Decisions referenced:
--   D-012 deterministic guardrails — execution layer re-reads launch_eligible at CLI-invocation time.
--   D-017 Layer 0 readiness gate — buildEligible + launchEligible flags + handoff.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client data; all rows inserted at runtime.

CREATE TYPE marketing.plumbing_overall_status AS ENUM (
    'ready',
    'ready_with_warnings',
    'not_ready'
);

COMMENT ON TYPE marketing.plumbing_overall_status IS
'Overall plumbing-report status per D-017. Maps to AdsPlumbingReport.overallStatus in 7agentsPlan.md.';

CREATE TABLE marketing.ads_plumbing_reports (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    -- Required FK to the business this report covers.
    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- Nullable: many plumbing checks (token, payment method, domain verification)
    -- are business-wide rather than campaign-specific. When non-null, points to the
    -- campaign_briefs row this check was run for. FK constraint will be added by
    -- the migration that creates marketing.campaign_briefs.
    campaign_brief_id UUID,

    overall_status marketing.plumbing_overall_status NOT NULL,
    build_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    launch_eligible BOOLEAN NOT NULL DEFAULT FALSE,

    -- Issue lists; structure enforced by the agent's JSON schema at write time.
    blocking_issues JSONB NOT NULL DEFAULT '[]'::jsonb,
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Readiness blocks — each is a structured object per 7agentsPlan.md AdsPlumbingReport output.
    verified_assets JSONB NOT NULL DEFAULT '{}'::jsonb,
    tracking_readiness JSONB NOT NULL DEFAULT '{}'::jsonb,
    permission_readiness JSONB NOT NULL DEFAULT '{}'::jsonb,
    landing_page_readiness JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Fix lists surfaced to the operator.
    required_fixes_before_launch JSONB NOT NULL DEFAULT '[]'::jsonb,
    recommended_fixes_before_build JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Handoff flags read by downstream agents.
    -- Shape: { canProceedToResearch, canProceedToCampaignBuild, canProceedToLaunch, reasoning }.
    handoff JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Internal consistency: refuse incoherent rows at the storage layer.
    -- launch_eligible=true MUST imply build_eligible=true and overall_status != 'not_ready'.
    CONSTRAINT chk_plumbing_launch_implies_build
        CHECK (NOT launch_eligible OR build_eligible),
    CONSTRAINT chk_plumbing_launch_requires_non_not_ready
        CHECK (NOT launch_eligible OR overall_status <> 'not_ready'),

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.ads_plumbing_reports IS
'D-017 Layer 0 technical readiness gate. One row per plumbing check run; append-only history. Approval/Execution re-reads the latest row at LAUNCH time (D-012 defense in depth).';

COMMENT ON COLUMN marketing.ads_plumbing_reports.campaign_brief_id IS
'Nullable. Business-wide checks (token, payment method) leave this null. FK constraint added when marketing.campaign_briefs is created.';

COMMENT ON COLUMN marketing.ads_plumbing_reports.launch_eligible IS
'D-017 gate. Approval/Execution refuses LAUNCH actions when this is false on the latest report for the business (D-012).';

COMMENT ON COLUMN marketing.ads_plumbing_reports.build_eligible IS
'D-017 gate. Approval/Execution refuses BUILD actions (paused-state campaign create) when this is false.';

COMMENT ON COLUMN marketing.ads_plumbing_reports.handoff IS
'Object: { canProceedToResearch, canProceedToCampaignBuild, canProceedToLaunch, reasoning }. Read by downstream agents to decide whether to proceed.';

-- updated_at trigger reuses marketing.set_updated_at() from migration 20260511150923.
CREATE TRIGGER trg_marketing_ads_plumbing_reports_set_updated_at
    BEFORE UPDATE ON marketing.ads_plumbing_reports
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- Hot read path: Approval/Execution looks up the latest report per business at every LAUNCH attempt.
CREATE INDEX idx_marketing_ads_plumbing_reports_business_created_at_desc
    ON marketing.ads_plumbing_reports (business_id, created_at DESC);

-- Sparse index for campaign-scoped reports.
CREATE INDEX idx_marketing_ads_plumbing_reports_campaign_brief
    ON marketing.ads_plumbing_reports (campaign_brief_id)
    WHERE campaign_brief_id IS NOT NULL;

-- RLS enabled, policies deferred to Phase 1.8.
ALTER TABLE marketing.ads_plumbing_reports ENABLE ROW LEVEL SECURITY;
