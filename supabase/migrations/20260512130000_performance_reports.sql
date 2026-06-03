-- performance_reports — Analytics agent (#7) input row. One row per
-- insights-pull-cycle per campaign. The Approval/Execution agent (#6) is the
-- SOLE writer of this row per D-004 (PULL_META_PERFORMANCE action_type writes
-- the row). The Analytics agent reads it, never writes. Closes the deferred FK
-- on marketing.review_reports.performance_report_id that landed in session 7.
--
-- Applied via Supabase MCP on 2026-05-12 session 9; recorded as version 20260512130000.
--
-- Decisions referenced:
--   D-004 single CLI chokepoint — the PULL_META_PERFORMANCE action that
--     produced this row was invoked by the Approval/Execution agent (#6).
--     Analytics reads the row; Approval/Execution writes it. Anchored via
--     action_id FK.
--   D-008 creative learning loop — Analytics consumes performance_reports +
--     produced_assets and produces creative_learning (the historicalWinners
--     surface for the Creative agent's next run).
--   D-016 event-triggered cadence — trigger_reason CHECK matches the
--     approval_actions enum (scheduled_* + event_* + human_initiated). A row
--     with trigger_reason='event_catastrophic_outcome' is the input the
--     Analytics agent reads when a CUSUM regime shift or catastrophic-outcome
--     trigger fires (D-016).
--   D-021 telemetry keys — every performance row carries brief_id +
--     variant_ids / hook_ids / intent_filter_ids JSONB arrays + matrix_test_id
--     so Analytics can slice cross-campaign learning by axis without grepping
--     raw insights JSON.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client identifiers in this migration.

CREATE TABLE marketing.performance_reports (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Nullable: a long-running campaign may outlive its meta_campaign_plan row
    -- if the plan is archived; performance history outlives the plan.
    meta_campaign_plan_id UUID
        REFERENCES marketing.meta_campaign_plans(id) ON DELETE SET NULL,

    -- Nullable: brief-level performance roll-ups may not anchor to a single
    -- creative_brief (a campaign re-brief mints a new brief mid-flight); the
    -- per-ad rows in per_ad_metrics carry their own brief_id telemetry key.
    brief_id UUID
        REFERENCES marketing.creative_briefs(id) ON DELETE SET NULL,

    -- D-004 anchor: the PULL_META_PERFORMANCE approval_actions row that
    -- produced this performance_reports row. Nullable for historical-import
    -- rows that pre-date the action ledger. SET NULL on parent delete so
    -- performance history outlives the action row.
    action_id UUID
        REFERENCES marketing.approval_actions(id) ON DELETE SET NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Insights window
    -- ─────────────────────────────────────────────────────────────────────

    -- When the orchestrator + Approval/Execution finished the CLI pull. NOT
    -- the same as window_end — pulled_at is wall-clock at the system; window_end
    -- is the right edge of the Meta data window the CLI requested.
    pulled_at TIMESTAMPTZ NOT NULL,

    -- The Meta data window the pull covered. Nullable to support date_preset
    -- shorthands (e.g., 'last_7d') where the CLI computes the window — the
    -- agent still populates these from the resolved window in the CLI output.
    window_start TIMESTAMPTZ,
    window_end TIMESTAMPTZ,

    -- Meta `--date-preset` shorthand, e.g., 'today', 'yesterday', 'last_3d',
    -- 'last_7d', 'last_14d', 'last_28d', 'last_30d', 'last_90d', 'this_month',
    -- 'last_month', 'lifetime', 'maximum'. Nullable when window_start/_end were
    -- explicit instead. TEXT (not enum) — Meta's preset set evolves.
    date_preset TEXT,

    -- ─────────────────────────────────────────────────────────────────────
    -- D-016 trigger reason (mirrors approval_actions enum exactly)
    -- ─────────────────────────────────────────────────────────────────────

    trigger_reason TEXT NOT NULL
        CHECK (trigger_reason IN (
            'human_initiated',
            'scheduled_daily',
            'scheduled_weekly',
            'event_meta_policy_diff',
            'event_cpm_regime_shift',
            'event_catastrophic_outcome'
        )),

    -- ─────────────────────────────────────────────────────────────────────
    -- Raw + per-axis insights blobs
    -- ─────────────────────────────────────────────────────────────────────

    -- The verbatim JSON the Meta Ads CLI emitted on `meta ads insights get
    -- --output json`. Persisted as-is so we can replay analysis if the
    -- attribution model changes or a parsing bug is found. Approval/Execution
    -- writes this verbatim; Analytics never mutates it.
    raw_insights_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Array of {ad_id, business_id, campaign_brief_id, brief_id, variant_id,
    -- hook_id, intent_filter_id, matrix_coords, spend, impressions, clicks,
    -- conversions, cpa, ctr, cpm, roas, ...} per the Analytics rollup contract.
    -- D-021: every entry carries the full telemetry key set.
    per_ad_metrics JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Array of {ad_set_id, ...same metric shape...} per the Analytics rollup
    -- contract. Used for the Placement and Audience reports.
    per_adset_metrics JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Object {spend, impressions, ctr, cpm, conversions, cpa, roas} aggregated
    -- to the campaign level. Used for the Summary report.
    per_campaign_metrics JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- ─────────────────────────────────────────────────────────────────────
    -- D-021 telemetry keys
    -- ─────────────────────────────────────────────────────────────────────

    -- variant_ids / hook_ids / intent_filter_ids: arrays of TEXT / UUID values
    -- representing the creative axes this pull covers. JSONB (not TEXT[]/UUID[])
    -- to match the JSON Schema contract surface for PerformanceReport.
    variant_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    hook_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    intent_filter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Nullable: SET NULL on parent delete so performance history outlives a
    -- retired matrix definition (consistent with the precedent set by
    -- review_reports.matrix_test_id and approval_actions.matrix_test_id).
    matrix_test_id UUID
        REFERENCES marketing.matrix_tests(id) ON DELETE SET NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Lifecycle
    -- ─────────────────────────────────────────────────────────────────────

    -- 'fresh' = just pulled, Analytics has not yet consumed it.
    -- 'processed' = Analytics has consumed it and produced AnalyticsReport(s).
    -- 'archived' = older than the working window; kept for replay.
    -- TEXT + CHECK (not enum) — matches the status-precedent across this schema.
    status TEXT NOT NULL DEFAULT 'fresh'
        CHECK (status IN ('fresh', 'processed', 'archived')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.performance_reports IS
'Analytics agent (#7) input row. One row per insights-pull-cycle per campaign. The Approval/Execution agent (#6) writes the row via the PULL_META_PERFORMANCE action (D-004 single CLI chokepoint); the Analytics agent reads it and produces AnalyticsReport(s) downstream. raw_insights_json is the verbatim CLI output so analysis can be replayed if the attribution model evolves. per_ad_metrics / per_adset_metrics / per_campaign_metrics are the structured shapes Analytics consumes — every per_ad_metrics[i] entry carries the full D-021 telemetry key set so cross-campaign learning (D-008) can slice by axis. trigger_reason CHECK matches the approval_actions enum so out-of-cycle event-triggered pulls (D-016) carry the right value. status moves fresh → processed → archived as Analytics consumes the row.';

COMMENT ON COLUMN marketing.performance_reports.action_id IS
'D-004 anchor: the marketing.approval_actions row of action_type=PULL_META_PERFORMANCE that produced this performance_reports row. Lets post-mortems join performance history to the exact approval/execution that fetched it. SET NULL on parent delete so performance history outlives the action ledger row.';

COMMENT ON COLUMN marketing.performance_reports.raw_insights_json IS
'Verbatim JSON the Meta Ads CLI emitted on `meta ads insights get --output json`. Stored as-is for replay traceability — if Meta changes the attribution model or a parsing bug surfaces, the raw JSON lets us re-derive per_ad_metrics deterministically. Approval/Execution writes; Analytics never mutates.';

COMMENT ON COLUMN marketing.performance_reports.per_ad_metrics IS
'Array of per-ad metric rows. Each entry carries the full D-021 telemetry key set (variant_id, hook_id, intent_filter_id, matrix_coords) joined from the upstream meta_campaign_plan.ads[] + the CLI insights output. Analytics axis rollups read this column without grepping raw_insights_json.';

COMMENT ON COLUMN marketing.performance_reports.trigger_reason IS
'D-016 trigger cadence. human_initiated = operator-initiated. scheduled_daily | scheduled_weekly = cron cadence. event_meta_policy_diff | event_cpm_regime_shift | event_catastrophic_outcome = the three event triggers. CHECK constraint MUST match marketing.approval_actions.trigger_reason exactly — the same value flows through Approval/Execution into this row when the PULL_META_PERFORMANCE action fires.';

COMMENT ON COLUMN marketing.performance_reports.status IS
'Lifecycle: fresh (just pulled, Analytics has not yet consumed it) → processed (Analytics has produced AnalyticsReport(s) from this row) → archived (older than the working window; kept for replay). TEXT + CHECK matches the status-precedent across this schema.';

CREATE TRIGGER trg_marketing_performance_reports_set_updated_at
    BEFORE UPDATE ON marketing.performance_reports
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

-- Operator dashboard + recent-history pulls.
CREATE INDEX idx_marketing_performance_reports_business_pulled
    ON marketing.performance_reports (business_id, pulled_at DESC);

-- Re-fetch all performance rows for a given plan.
CREATE INDEX idx_marketing_performance_reports_meta_campaign_plan
    ON marketing.performance_reports (meta_campaign_plan_id)
    WHERE meta_campaign_plan_id IS NOT NULL;

-- D-021 axis rollup support — Analytics queries "all performance rows for this brief".
CREATE INDEX idx_marketing_performance_reports_brief
    ON marketing.performance_reports (brief_id)
    WHERE brief_id IS NOT NULL;

-- Status filter (Analytics finds rows to process via WHERE status='fresh').
CREATE INDEX idx_marketing_performance_reports_status
    ON marketing.performance_reports (status);

-- Trigger-reason filter (post-mortem: "every event-triggered pull this month").
CREATE INDEX idx_marketing_performance_reports_trigger_reason
    ON marketing.performance_reports (trigger_reason);

-- Anchored-to-action lookup (e.g., "which performance row did this PULL action produce?").
CREATE INDEX idx_marketing_performance_reports_action
    ON marketing.performance_reports (action_id)
    WHERE action_id IS NOT NULL;

ALTER TABLE marketing.performance_reports ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- Close the deferred FK on marketing.review_reports.performance_report_id
-- ─────────────────────────────────────────────────────────────────────────────
-- The session-7 migration (20260511200000) left review_reports.performance_report_id
-- as a bare UUID without a FK because marketing.performance_reports did not yet
-- exist. Now that the table is live, add the FK + ON DELETE CASCADE per the
-- session-7 migration header note. Existing rows (if any) with NULL pass; rows
-- pointing at non-existent UUIDs would fail — but there are no such rows at this
-- point in the build (Analytics has not yet produced any post_analytics reviews).

ALTER TABLE marketing.review_reports
    ADD CONSTRAINT review_reports_performance_report_id_fkey
    FOREIGN KEY (performance_report_id)
    REFERENCES marketing.performance_reports(id)
    ON DELETE CASCADE;
