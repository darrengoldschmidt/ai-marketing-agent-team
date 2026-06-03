-- campaign_briefs (D-018 prerequisite, Head of Marketing output target).
-- The output artifact of the Head of Marketing agent (#1). Most other tables in this
-- system FK back to a campaign_briefs row: research_and_positioning, hook_libraries,
-- intent_filters, creative_briefs, produced_assets, ad_concepts, meta_campaign_plans,
-- review_reports, approval_actions, performance_reports.
--
-- This migration also picks up the deferred FK from migration 20260511152058_ads_plumbing_reports:
-- ads_plumbing_reports.campaign_brief_id was created as a nullable UUID without an FK
-- because marketing.campaign_briefs did not exist yet. The constraint is added at the
-- end of this migration with ON DELETE SET NULL — deleting a campaign_brief should not
-- wipe the plumbing history (it remains useful audit data for the business).
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511153011.
--
-- Decisions referenced:
--   D-017 Layer 0 readiness — picks up the deferred ads_plumbing_reports.campaign_brief_id FK.
--   D-018 D-018 restructure — research_and_positioning, hook_libraries, intent_filters will all FK to this table.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client data committed; rows inserted at runtime by the Head of Marketing agent.

CREATE TABLE marketing.campaign_briefs (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    -- Required FK to the business this campaign is for.
    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- Identity + goal.
    campaign_name TEXT NOT NULL,
    campaign_goal TEXT NOT NULL,
    primary_objective TEXT,
    funnel_type TEXT,
    offer_to_promote TEXT,

    -- Audience summary (the agent's first-pass take; deeper excavation lives in research_and_positioning).
    target_audience_summary TEXT,
    main_pain_point TEXT,
    main_desire TEXT,

    -- Angles.
    primary_angle TEXT,
    secondary_angles JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Recommendations from the strategy agent.
    recommended_meta_objective TEXT,
    recommended_budget_range TEXT,
    recommended_test_duration TEXT,

    -- Plans + risks + handoff.
    success_metrics JSONB NOT NULL DEFAULT '[]'::jsonb,
    required_assets JSONB NOT NULL DEFAULT '[]'::jsonb,
    known_risks JSONB NOT NULL DEFAULT '[]'::jsonb,
    missing_information JSONB NOT NULL DEFAULT '[]'::jsonb,
    next_agents_to_run JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Lifecycle status. CHECK-constraint style matches business_profiles.status precedent;
    -- no enum introduced for lifecycle states (TEXT + CHECK is the established pattern).
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'rejected', 'active', 'archived')),
    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.campaign_briefs IS
'Output artifact of the Head of Marketing agent (#1). Most downstream tables FK back to this row. D-018: research_and_positioning, hook_libraries, intent_filters all reference campaign_brief_id. D-024: no client data committed; rows inserted at runtime.';

COMMENT ON COLUMN marketing.campaign_briefs.business_id IS
'FK to marketing.business_profiles. ON DELETE CASCADE — removing a business removes its campaign briefs.';

COMMENT ON COLUMN marketing.campaign_briefs.status IS
'Lifecycle of this brief: draft (agent just produced it) → approved (human accepted) or rejected → active (associated campaign is running) → archived. TEXT + CHECK matches business_profiles.status precedent; no new enum.';

COMMENT ON COLUMN marketing.campaign_briefs.next_agents_to_run IS
'Ordered list of agent names the Head of Marketing recommends invoking next (e.g. Research and Positioning, Creative and Copy, Meta Campaign). Read by the orchestrator.';

COMMENT ON COLUMN marketing.campaign_briefs.recommended_budget_range IS
'Free-text range like "$5 to $15 per day". The hard floor lives on business_profiles.daily_spend_cap (D-012); this is the agent recommendation, not the enforced cap.';

-- updated_at trigger reuses marketing.set_updated_at() from migration 20260511150923
-- (hardened in 20260511150944).
CREATE TRIGGER trg_marketing_campaign_briefs_set_updated_at
    BEFORE UPDATE ON marketing.campaign_briefs
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- Indexes.
CREATE INDEX idx_marketing_campaign_briefs_business
    ON marketing.campaign_briefs (business_id);

CREATE INDEX idx_marketing_campaign_briefs_status
    ON marketing.campaign_briefs (status);

-- Composite for "active briefs for this business" lookups (orchestrator hot path).
CREATE INDEX idx_marketing_campaign_briefs_business_status
    ON marketing.campaign_briefs (business_id, status);

-- RLS enabled, policies deferred to Phase 1.8.
ALTER TABLE marketing.campaign_briefs ENABLE ROW LEVEL SECURITY;

-- Deferred FK pickup from migration 20260511152058_ads_plumbing_reports.
-- ON DELETE SET NULL: deleting a campaign_brief should not lose the plumbing history;
-- the plumbing rows remain useful audit data for the business.
ALTER TABLE marketing.ads_plumbing_reports
    ADD CONSTRAINT ads_plumbing_reports_campaign_brief_id_fkey
    FOREIGN KEY (campaign_brief_id)
    REFERENCES marketing.campaign_briefs(id)
    ON DELETE SET NULL;
