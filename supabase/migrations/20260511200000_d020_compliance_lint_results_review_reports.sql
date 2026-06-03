-- compliance_lint_results — D-020 storage refinement. One row per (asset_id, rule_pack_version)
-- per D-020. Append-only — no updated_at column, no update trigger. Every row carries the
-- rule_pack_version that produced it so history replay survives rule-pack evolution. Lint may
-- target a produced_asset, an ad_concept, or hook-level corpus before either exists; nullable
-- FKs encode the three target levels.
-- review_reports — Review agent (#5) output. Two modes: pre_launch (judgment on
-- MetaCampaignPlan + compliance_lint_results pre-gate per D-015/D-020) and post_analytics
-- (judgment on PerformanceReport for live edits). Mode-shape invariant enforced by table-level
-- CHECK: pre_launch must point to a meta_campaign_plan; post_analytics must point to a
-- performance_report (FK deferred — see note below).
--
-- Applied via Supabase MCP on 2026-05-11 session 7; recorded as version 20260511200000.
--
-- Decisions referenced:
--   D-015 compliance lint runs as a pre-gate below the Review agent's judgment layer.
--   D-020 compliance_lint_results is a per-asset/concept table (not a JSONB column on
--     review_reports), with rule_pack_version per row to enable history replay when rule
--     packs evolve.
--   D-021 telemetry keys carried on review_reports so cross-campaign learning can join
--     Review verdicts to creative axes.
--   D-022 schema namespacing.
--   D-024 reproducibility.
--   Note: review_reports.performance_report_id has NO FK in this migration —
--     performance_reports table does not yet exist. A future migration will add the FK and
--     a CHECK invariant tying status to result transitions.

-- ─────────────────────────────────────────────────────────────────────────────
-- compliance_lint_results (D-020 — append-only, per (target, rule_pack_version))
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.compliance_lint_results (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Nullable: hook-level lint can run before a creative_brief exists (D-018 hook QA
    -- pass runs in Phase 2 before the Director assembles a creative_brief).
    brief_id UUID
        REFERENCES marketing.creative_briefs(id) ON DELETE CASCADE,

    -- Nullable: hook-level lint has no variant. Set when lint targets a concept/asset.
    variant_id TEXT,

    -- Nullable: concept-level lint that runs before Phase 3 Producer can write rows
    -- without an asset. FK into produced_assets when the lint targets a specific rendered
    -- asset (D-020 per-asset granularity).
    asset_id UUID
        REFERENCES marketing.produced_assets(id) ON DELETE CASCADE,

    -- Nullable: lint can target an ad_concept independently of any single asset (e.g.,
    -- lint the copy block on the concept before assets are rendered).
    concept_id UUID
        REFERENCES marketing.ad_concepts(id) ON DELETE CASCADE,

    -- Boolean pass verdict. D-020 invariant (enforced in JSON Schema + executor, not here):
    -- passed=false IMPLIES failed_rules contains at least one entry with severity='block'.
    passed BOOLEAN NOT NULL,

    -- The rule pack version that produced this row. D-020 hard rule: rule packs evolve,
    -- and the per-row version pin lets history replay reconstruct what passed/failed at
    -- the time the executor ran.
    rule_pack_version TEXT NOT NULL,

    -- Array of {rule_id, pack_id, matched_text, severity, suggested_fix} per the
    -- lib/compliance_lint/lint.py executor output shape. JSONB (not a child table)
    -- because the array is read as a whole by Review (#5) and never queried by element.
    failed_rules JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Non-blocking warnings (severity != 'block'). Same shape as failed_rules entries.
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- sha256 hex digest of the corpus the executor saw. Every row has a corpus (the
    -- executor always joins copy + asset_text into a single string before linting), so
    -- this is NOT NULL. Enables replay traceability: re-running the same rule pack
    -- against the same corpus must produce the same verdict.
    lint_input_text_hash TEXT NOT NULL,

    notes TEXT,

    -- No updated_at: this table is append-only. A re-lint mints a new row (with a new
    -- rule_pack_version or a new lint_input_text_hash), it does NOT overwrite the prior.
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.compliance_lint_results IS
'D-020 storage refinement. One row per (target, rule_pack_version) per lint execution. APPEND-ONLY: no updated_at column, no update trigger — a re-lint mints a new row, never overwrites. Target is one of {asset, concept, hook-level corpus} encoded via nullable asset_id / concept_id / variant_id columns. rule_pack_version is per-row so history replay survives rule-pack evolution. The D-020 invariant `passed=false ⇒ failed_rules has a severity=block entry` is enforced in JSON Schema (CompliancLintResult.schema.json) and the executor, not at the storage layer — Postgres CHECK on JSONB array contents would be brittle.';

COMMENT ON COLUMN marketing.compliance_lint_results.brief_id IS
'Nullable FK into marketing.creative_briefs. NULL when lint runs at hook level (before the Director assembles a creative_brief in Phase 2). Set when lint targets a concept or asset under a specific brief.';

COMMENT ON COLUMN marketing.compliance_lint_results.variant_id IS
'Nullable TEXT variant identifier (matches marketing.ad_concepts.variant_id / marketing.produced_assets.variant_id). NULL when lint runs at hook level. Application-enforced to match an existing variant when non-null.';

COMMENT ON COLUMN marketing.compliance_lint_results.asset_id IS
'Nullable FK into marketing.produced_assets. NULL for concept-level lint that runs before Phase 3 Producer renders assets, and for hook-level lint. Set when lint targets a specific rendered asset (D-020 per-asset granularity).';

COMMENT ON COLUMN marketing.compliance_lint_results.concept_id IS
'Nullable FK into marketing.ad_concepts. Set when lint targets the concept''s copy block before (or independently of) any single rendered asset. May be set together with asset_id when lint targets an asset whose parent concept is also tracked.';

COMMENT ON COLUMN marketing.compliance_lint_results.rule_pack_version IS
'D-020 per-row version pin. The rule pack identifier (e.g., "us_general_v3", "fda_supplement_v1.2") in effect when the executor ran. Enables history replay: re-running a prior verdict requires the same pack version + corpus hash.';

COMMENT ON COLUMN marketing.compliance_lint_results.failed_rules IS
'Array of {rule_id, pack_id, matched_text, severity, suggested_fix} per lib/compliance_lint/lint.py executor output shape. D-020 invariant (enforced in JSON Schema + executor): passed=false IMPLIES this array contains at least one entry with severity=block.';

COMMENT ON COLUMN marketing.compliance_lint_results.lint_input_text_hash IS
'sha256 hex digest of the corpus the executor saw (copy + asset_text joined into one string). NOT NULL: every row has a corpus. Enables replay traceability — same rule pack + same hash must produce the same verdict.';

-- Review agent reads "all lint results for this brief" — composite index supports it.
CREATE INDEX idx_marketing_compliance_lint_results_brief_variant
    ON marketing.compliance_lint_results (campaign_brief_id, variant_id);

CREATE INDEX idx_marketing_compliance_lint_results_business_created
    ON marketing.compliance_lint_results (business_id, created_at DESC);

-- Partial indexes on the nullable target columns: rows where the column is NULL never
-- appear in those query patterns, so the partial index is both smaller and faster.
CREATE INDEX idx_marketing_compliance_lint_results_asset
    ON marketing.compliance_lint_results (asset_id)
    WHERE asset_id IS NOT NULL;

CREATE INDEX idx_marketing_compliance_lint_results_concept
    ON marketing.compliance_lint_results (concept_id)
    WHERE concept_id IS NOT NULL;

CREATE INDEX idx_marketing_compliance_lint_results_brief
    ON marketing.compliance_lint_results (brief_id)
    WHERE brief_id IS NOT NULL;

ALTER TABLE marketing.compliance_lint_results ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- review_reports (Review agent #5 output; two modes via table-level CHECK)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.review_reports (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Mode: pre_launch judges MetaCampaignPlan + compliance_lint_results pre-gate before
    -- the human approval prompt; post_analytics judges PerformanceReport for live edits.
    -- TEXT + CHECK (not enum) — matches the existing status-precedent across this schema
    -- and lets the set evolve without a new migration.
    mode TEXT NOT NULL
        CHECK (mode IN ('pre_launch', 'post_analytics')),

    -- Nullable: required when mode='pre_launch'. Table-level CHECK below enforces the
    -- mode-shape invariant in full.
    meta_campaign_plan_id UUID
        REFERENCES marketing.meta_campaign_plans(id) ON DELETE CASCADE,

    -- Deferred FK: performance_reports table does not exist yet. A future migration will
    -- add the FK (and a CHECK invariant tying status to result transitions) — see file
    -- header note. Required when mode='post_analytics' (enforced by table-level CHECK).
    performance_report_id UUID,

    -- Array of UUIDs into marketing.compliance_lint_results. Postgres cannot FK array
    -- elements, so the application enforces existence. Stored as JSONB (not UUID[]) so
    -- it matches the JSON Schema contract for ReviewReport.compliance_lint_result_ids
    -- byte-for-byte.
    compliance_lint_result_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Final verdict. TEXT + CHECK (not enum) — three values aligned with the Review agent
    -- contract in 7agentsPlan.md.
    result TEXT NOT NULL
        CHECK (result IN ('approved', 'rejected', 'needs_revision')),

    -- Array of structured findings per Review agent contract. Each entry:
    --   { "severity": "blocker" | "warning" | "suggestion",
    --     "concern": "<prose>",
    --     "recommended_action": "<prose>",
    --     "affects": { "variant_ids": [...], "asset_ids": [...] } }
    findings JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Review agent's prose rationale. NOT NULL because every report needs one — a
    -- rationale-free report is a programming error in the Review pipeline.
    rationale TEXT NOT NULL,

    -- Lifecycle: draft (Review just produced it) → final (approved for handoff to
    -- Approval/Execution or to the Analytics loop) → superseded (a later re-review for
    -- the same campaign_brief replaced this row). TEXT + CHECK matches the schema
    -- precedent set by creative_briefs.status and meta_campaign_plans.status.
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'final', 'superseded')),

    -- D-021 telemetry keys (mirrors produced_assets shape so Analytics can join Review
    -- verdicts to creative axes).
    brief_id UUID
        REFERENCES marketing.creative_briefs(id) ON DELETE CASCADE,

    -- variant_ids: array of TEXT variant ids the report covers. JSONB (not TEXT[]) to
    -- match the JSON Schema contract surface.
    variant_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- hook_ids / intent_filter_ids: arrays of UUIDs. JSONB for same reason as variant_ids.
    -- Application-enforced existence (Postgres cannot FK array elements).
    hook_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    intent_filter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Nullable: most reports are non-matrix. SET NULL on parent delete so Review history
    -- outlives a retired matrix definition (consistent with creative_briefs.matrix_test_id).
    matrix_test_id UUID
        REFERENCES marketing.matrix_tests(id) ON DELETE SET NULL,

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Mode-shape invariant: pre_launch must point to a meta_campaign_plan and not a
    -- performance_report; post_analytics must point to a performance_report and not a
    -- meta_campaign_plan. The two modes are mutually exclusive on these two pointers.
    CONSTRAINT review_reports_mode_target_shape CHECK (
        (mode = 'pre_launch' AND meta_campaign_plan_id IS NOT NULL AND performance_report_id IS NULL)
        OR
        (mode = 'post_analytics' AND meta_campaign_plan_id IS NULL AND performance_report_id IS NOT NULL)
    )
);

COMMENT ON TABLE marketing.review_reports IS
'Review agent (#5) output. One row per Review invocation. Two modes: pre_launch (judgment on MetaCampaignPlan + compliance_lint_results pre-gate per D-015/D-020 before the human approval prompt) and post_analytics (judgment on PerformanceReport for live edits). Mode-shape invariant enforced by the review_reports_mode_target_shape CHECK: pre_launch carries meta_campaign_plan_id and not performance_report_id; post_analytics carries performance_report_id and not meta_campaign_plan_id. D-021 telemetry keys (brief_id, variant_ids, hook_ids, intent_filter_ids, matrix_test_id) let Analytics join Review verdicts to creative axes for cross-campaign learning.';

COMMENT ON COLUMN marketing.review_reports.mode IS
'pre_launch | post_analytics. pre_launch reports gate the Approval/Execution (#6) human-approval prompt by judging the MetaCampaignPlan + compliance_lint_results corpus. post_analytics reports run after the campaign is live, judging a PerformanceReport for proposed live edits (budget shifts, pause decisions).';

COMMENT ON COLUMN marketing.review_reports.meta_campaign_plan_id IS
'FK into marketing.meta_campaign_plans. Required when mode=pre_launch (enforced by review_reports_mode_target_shape CHECK); NULL when mode=post_analytics.';

COMMENT ON COLUMN marketing.review_reports.performance_report_id IS
'DEFERRED FK: the marketing.performance_reports table does not yet exist in the schema. A future migration (planned: D-021 performance_reports landing) will add `REFERENCES marketing.performance_reports(id) ON DELETE CASCADE` and a status-transition CHECK invariant. Required when mode=post_analytics (enforced by review_reports_mode_target_shape CHECK); NULL when mode=pre_launch.';

COMMENT ON COLUMN marketing.review_reports.compliance_lint_result_ids IS
'JSONB array of UUIDs into marketing.compliance_lint_results — the lint pre-gate rows this Review verdict consumed. Application-enforced existence (Postgres arrays cannot FK). Stored as JSONB (not UUID[]) to match the JSON Schema contract for ReviewReport byte-for-byte.';

COMMENT ON COLUMN marketing.review_reports.result IS
'approved | rejected | needs_revision. approved unblocks Approval/Execution (#6); rejected halts the pipeline; needs_revision routes back to the Creative agent (#3) for re-work.';

COMMENT ON COLUMN marketing.review_reports.findings IS
'Array of structured findings per Review agent contract. Each entry: {severity: blocker|warning|suggestion, concern, recommended_action, affects: {variant_ids: [], asset_ids: []}}. severity=blocker on any finding requires result IN (rejected, needs_revision) — application-enforced.';

COMMENT ON COLUMN marketing.review_reports.rationale IS
'Review agent prose rationale. NOT NULL: every report needs one. A rationale-free row indicates a Review-pipeline programming error.';

COMMENT ON COLUMN marketing.review_reports.status IS
'Lifecycle: draft (Review just produced it) → final (approved for handoff to Approval/Execution or the Analytics loop) → superseded (a later re-review for the same campaign_brief replaced this row). TEXT + CHECK matches the creative_briefs.status and meta_campaign_plans.status precedent.';

COMMENT ON COLUMN marketing.review_reports.variant_ids IS
'D-021 telemetry key. JSONB array of TEXT variant ids this report covers (matches marketing.ad_concepts.variant_id / marketing.produced_assets.variant_id). JSONB (not TEXT[]) to match the JSON Schema contract surface.';

COMMENT ON COLUMN marketing.review_reports.hook_ids IS
'D-021 telemetry key. JSONB array of UUIDs into marketing.hook_libraries that the variants covered by this report use. Application-enforced existence.';

COMMENT ON COLUMN marketing.review_reports.intent_filter_ids IS
'D-021 telemetry key. JSONB array of UUIDs into marketing.intent_filters that the variants covered by this report use. Application-enforced existence.';

COMMENT ON COLUMN marketing.review_reports.matrix_test_id IS
'D-021 telemetry key. Nullable FK into marketing.matrix_tests; SET NULL on parent delete so Review history outlives a retired matrix definition (consistent with marketing.creative_briefs.matrix_test_id).';

CREATE TRIGGER trg_marketing_review_reports_set_updated_at
    BEFORE UPDATE ON marketing.review_reports
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_review_reports_business_created
    ON marketing.review_reports (business_id, created_at DESC);

CREATE INDEX idx_marketing_review_reports_campaign_brief
    ON marketing.review_reports (campaign_brief_id);

CREATE INDEX idx_marketing_review_reports_meta_campaign_plan
    ON marketing.review_reports (meta_campaign_plan_id)
    WHERE meta_campaign_plan_id IS NOT NULL;

CREATE INDEX idx_marketing_review_reports_brief
    ON marketing.review_reports (brief_id)
    WHERE brief_id IS NOT NULL;

CREATE INDEX idx_marketing_review_reports_status
    ON marketing.review_reports (status);

CREATE INDEX idx_marketing_review_reports_mode_result
    ON marketing.review_reports (mode, result);

ALTER TABLE marketing.review_reports ENABLE ROW LEVEL SECURITY;
