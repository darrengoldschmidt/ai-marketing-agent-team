-- meta_campaign_plans — output of the Meta Campaign agent (#4).
-- One row per planned Meta campaign. Aggregates the campaign-level JSON Meta needs
-- (objective + special_ad_category + budget) plus the ad sets and ads as JSONB arrays.
-- Each ads[i] entry references an ad_concept (and via it, a brief + variant + hook +
-- intent filter + matrix coords — D-021 telemetry keys flow through). The Approval/
-- Execution agent (#6) reads this row to drive Meta Ads CLI invocations.
--
-- FK to creative_briefs.id via brief_id captures which creative direction this plan
-- was built from (the brief might have multiple plans over time — e.g., a re-plan
-- after budget shift). FK to campaign_briefs.id via campaign_brief_id is the upstream
-- strategic anchor.
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511190200.
--
-- Decisions referenced:
--   D-004 Meta Ads CLI as single chokepoint — only Approval/Execution agent (#6)
--     reads this row to invoke `meta ads ...`. Other agents read it as informational only.
--   D-006 Budget-direction approval — budget changes on a launched plan require single
--     vs double approval depending on direction; the plan row carries the budget snapshot
--     that approval-time guardrails (D-012) re-check.
--   D-011 CAPI dual-tracking as launch gate — the tracking block carries pixel_id +
--     capi_dataset_id + conversion_event; Approval/Execution re-checks ads_plumbing_reports.
--     launch_eligible at LAUNCH time before invoking the CLI.
--   D-012 Execution-layer guardrails — budget_guardrails captures the hard floors snapshot
--     in effect at plan-build time (daily_spend_cap, max_cpa, min_roas). Approval/Execution
--     re-checks against current business_profiles values before each CLI call.
--   D-019 Director/Producer split — brief_id FKs into creative_briefs (Director output).
--   D-021 telemetry keys — ads[] entries carry variant_id + hook_id + intent_filter_id +
--     matrix_coords so Analytics can join performance back to creative axes via meta_ad_id.
--   D-022 schema namespacing.
--   D-024 reproducibility.

CREATE TABLE marketing.meta_campaign_plans (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- brief_id captures which creative direction this Meta plan is packaged from.
    -- A given creative_brief may have multiple meta_campaign_plans over time (e.g.,
    -- a re-plan after budget direction change, or a re-plan for a different objective).
    brief_id UUID NOT NULL
        REFERENCES marketing.creative_briefs(id) ON DELETE CASCADE,

    -- Campaign-level JSON.
    -- Shape (Meta API surface — keys map to `meta ads campaign create` flags):
    --   { "objective": "OUTCOME_LEADS" | "OUTCOME_TRAFFIC" | ...,
    --     "name": "<naming-regex-conformant per D-012>",
    --     "special_ad_category": "NONE" | "HOUSING" | ... ,
    --     "budget_mode": "daily" | "lifetime",
    --     "daily_budget_cents": 500,
    --     "lifetime_budget_cents": null,
    --     "start_time": "ISO-8601",
    --     "end_time": "ISO-8601" | null,
    --     "bid_strategy": "LOWEST_COST_WITHOUT_CAP" | ... }
    campaign JSONB NOT NULL,

    -- One JSONB array of ad set specs. Each entry carries: name, optimization_event,
    -- targeting (audience spec), placements, schedule, budget (if ABO), bid amount,
    -- attribution_window. Approval/Execution maps these 1:1 to `meta ads ad-set create`.
    ad_sets JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- One JSONB array of ad specs. Each entry MUST carry the D-021 telemetry keys:
    --   { "ad_name": "<naming-regex-conformant>",
    --     "ad_concept_id": "<UUID into marketing.ad_concepts>",
    --     "variant_id": "<TEXT — matches ad_concepts.variant_id>",
    --     "hook_id": "<UUID into marketing.hook_libraries>",
    --     "intent_filter_id": "<UUID into marketing.intent_filters>",
    --     "matrix_coords": {} | null,
    --     "ad_set_index": 0,  -- which ad_sets[i] this ad belongs to
    --     "creative": { ... Meta creative ref or produced_assets URIs ... },
    --     "cta_type": "LEARN_MORE" | "SIGN_UP" | ... ,
    --     "tracking_specs": { ... } }
    -- Application-enforced: every ads[i] entry must validate against the AdSpec sub-schema.
    ads JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Tracking block — pixel + CAPI + conversion event for this plan. Approval/Execution
    -- re-reads ads_plumbing_reports.launch_eligible at LAUNCH time (D-017 defense in depth);
    -- this block is the plan-time snapshot of which assets the campaign is wired to.
    -- Shape:
    --   { "pixel_id": "...", "capi_dataset_id": "...", "conversion_event": "Lead",
    --     "attribution_setting": "7d_click_1d_view" | ... }
    tracking JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- D-012 + D-014 provenance: snapshot of business_profiles hard floors at plan-build time.
    -- Approval/Execution re-checks against CURRENT business_profiles values before each CLI
    -- invocation — the snapshot here is for audit (what limits were assumed when the agent
    -- built the plan) and for the D-014 thresholds_snapshot_json field on approval_actions.
    -- Shape: { "daily_spend_cap": 25.00, "max_cpa": 30.00, "min_roas": 1.2,
    --          "naming_pattern_overrides": {} }
    budget_guardrails JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Lifecycle status. TEXT + CHECK matches the creative_briefs.status precedent.
    -- 'planned' = agent produced; 'approved' = build approval granted; 'building' =
    -- Approval/Execution is creating paused resources; 'built' = paused resources exist;
    -- 'launched' = ACTIVE on Meta; 'paused' = paused after launch; 'archived' = retired.
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'approved', 'rejected', 'building', 'built', 'launched', 'paused', 'archived')),

    -- Idempotency key per D-010 / Phase 4.7 — dedupes across re-runs at our layer (Meta
    -- CLI may or may not enforce). NULL until Approval/Execution mints it before CLI call.
    idempotency_key TEXT,

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.meta_campaign_plans IS
'Output of the Meta Campaign agent (#4). One row per planned Meta campaign. Aggregates campaign + ad_sets + ads + tracking + budget_guardrails into a single plan the Approval/Execution agent (#6) reads to invoke the Meta Ads CLI. Each ads[i] entry carries the full D-021 telemetry key set (variant_id, hook_id, intent_filter_id, matrix_coords) so Analytics can join performance back to creative axes via meta_ad_id. budget_guardrails captures the D-012 hard-floor snapshot at plan-build time for D-014 approval provenance.';

COMMENT ON COLUMN marketing.meta_campaign_plans.brief_id IS
'FK into marketing.creative_briefs. The Director-phase creative direction this plan is packaged from. Multiple meta_campaign_plans may exist per creative_brief over time (e.g., re-plan after budget shift) — application code chooses the latest by status + created_at.';

COMMENT ON COLUMN marketing.meta_campaign_plans.campaign IS
'Campaign-level Meta spec. Keys map 1:1 to `meta ads campaign create` flags (objective, name, special_ad_category, budget_mode, daily_budget_cents, lifetime_budget_cents, start_time, end_time, bid_strategy). The `name` field MUST conform to the D-012 naming regex (validated by Approval/Execution before CLI invocation; mismatch is a programming error, not auto-rename territory).';

COMMENT ON COLUMN marketing.meta_campaign_plans.ad_sets IS
'JSONB array of ad-set specs. Each entry maps 1:1 to `meta ads ad-set create` flags: name (D-012 regex), optimization_event, targeting, placements, schedule, budget (if ABO), bid amount, attribution_window. Approval/Execution iterates ad_sets[] and creates one ad set per entry.';

COMMENT ON COLUMN marketing.meta_campaign_plans.ads IS
'JSONB array of ad specs. Each entry MUST carry: ad_name (D-012 regex), ad_concept_id (FK into marketing.ad_concepts), variant_id, hook_id, intent_filter_id, matrix_coords (when matrix testing enabled), ad_set_index (which ad_sets[i] this ad belongs to), creative (Meta creative ref or produced_assets URIs), cta_type, tracking_specs. The telemetry keys flow forward to Meta via tracking_specs and back to Analytics via the meta_ad_id stored in performance_reports (D-021).';

COMMENT ON COLUMN marketing.meta_campaign_plans.tracking IS
'Pixel + CAPI + conversion event for this plan. Snapshot at plan-build time. Approval/Execution re-reads marketing.ads_plumbing_reports.launch_eligible at LAUNCH time (D-017 defense in depth) — this block is the plan-time wire-up record, NOT a substitute for the runtime plumbing check.';

COMMENT ON COLUMN marketing.meta_campaign_plans.budget_guardrails IS
'D-012 hard-floor snapshot at plan-build time. Fields: daily_spend_cap, max_cpa, min_roas, naming_pattern_overrides. Approval/Execution re-checks against CURRENT marketing.business_profiles values before each CLI invocation (the snapshot itself is for D-014 approval-action provenance, not for enforcement).';

COMMENT ON COLUMN marketing.meta_campaign_plans.idempotency_key IS
'Phase 4.7 dedupe key, minted by Approval/Execution before invoking the CLI. UNIQUE index enforces no two CLI calls for the same plan + intent. NULL until first execution attempt.';

CREATE TRIGGER trg_marketing_meta_campaign_plans_set_updated_at
    BEFORE UPDATE ON marketing.meta_campaign_plans
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_meta_campaign_plans_business
    ON marketing.meta_campaign_plans (business_id);

CREATE INDEX idx_marketing_meta_campaign_plans_campaign_brief
    ON marketing.meta_campaign_plans (campaign_brief_id);

CREATE INDEX idx_marketing_meta_campaign_plans_brief
    ON marketing.meta_campaign_plans (brief_id);

CREATE INDEX idx_marketing_meta_campaign_plans_status
    ON marketing.meta_campaign_plans (status);

CREATE INDEX idx_marketing_meta_campaign_plans_business_status
    ON marketing.meta_campaign_plans (business_id, status);

-- Idempotency key uniqueness: a non-null key is unique across the table. Multiple NULL
-- values are permitted (Postgres default for UNIQUE) — plans only get a key once
-- Approval/Execution mints one before its first CLI invocation.
CREATE UNIQUE INDEX uq_marketing_meta_campaign_plans_idempotency_key
    ON marketing.meta_campaign_plans (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

ALTER TABLE marketing.meta_campaign_plans ENABLE ROW LEVEL SECURITY;
