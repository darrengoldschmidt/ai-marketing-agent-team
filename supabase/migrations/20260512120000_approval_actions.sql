-- approval_actions — proposed-or-executed action rows for the Approval/Execution
-- agent (#6). One row per action_type instance per campaign cycle. This is the
-- table that anchors the human approval gate (D-006 two-step) AND the
-- execution-layer guardrails (D-012, D-017 defense in depth) AND the decision
-- provenance contract (D-014). The Approval/Execution agent is the SOLE
-- writer/reader of this row from the side of Meta CLI invocation per D-004.
--
-- Lifecycle of one row:
--   1. Build approval card emitted             → status='pending', expires_at set
--      (1h for class='launch', 24h for class='build', 24h for class='edit_*')
--   2. Human clicks approve/reject in email    → status='approved' | 'rejected'
--                                              decided_at + decision_reason set
--   3a. status='approved' AND class='edit_increase' → wait for SECOND approval
--                                              secondary_decided_at set on second click
--   3b. CLI invocation runs (after approval)   → status='executed' on success
--                                              status='execution_failed' on CLI error
--                                              status='blocked_by_guardrail' on D-012 refusal
--                                              execution_result JSONB always populated post-call
--   4. status='expired' if no decision lands before expires_at (sweep job sets this)
--
-- Applied via Supabase MCP on 2026-05-12 session 8; recorded as version 20260512120000.
--
-- Decisions referenced:
--   D-004 single CLI chokepoint — only the Approval/Execution agent writes this row's
--     execution_result + flips status to 'executed' / 'execution_failed' /
--     'blocked_by_guardrail'.
--   D-006 two-step approval — build vs launch are separate rows; budget INCREASES
--     require approval_class='edit_increase' and a non-null secondary_decided_at
--     before execution proceeds.
--   D-012 execution-layer guardrails — re-checked at CLI invocation time; refusal
--     writes status='blocked_by_guardrail' with the failure recorded in
--     execution_result.failure_kind.
--   D-014 decision provenance — rule_id + rule_inputs_json + thresholds_snapshot_json
--     + playbook_versions_pinned_json on every row, captured at approval-card-emission
--     time so post-mortems are not guesswork.
--   D-016 event-triggered cadence — trigger_reason CHECK covers scheduled_* and
--     event_* values plus 'human_initiated'.
--   D-017 Ads Plumbing as Layer 0 — the latest ads_plumbing_reports row is re-read
--     at CLI time; refusal writes failure_kind='capi_not_green' (or similar).
--   D-021 telemetry keys — every row carries brief_id + variant_ids/hook_ids/
--     intent_filter_ids JSONB arrays + nullable matrix_test_id so cross-campaign
--     learning can join approval history to creative axes.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client identifiers in this migration.
--
--   Note: review_report_id is NULLABLE because EMERGENCY_PAUSE and
--     PULL_META_PERFORMANCE (and any future non-Review-bound action) do not
--     anchor to a Review row. meta_campaign_plan_id is similarly NULLABLE
--     because PULL_META_PERFORMANCE / ANALYTICS_SUMMARY actions do not anchor
--     to a single plan. The application enforces the tighter rules per
--     action_type — the schema only refuses incoherent combinations via the
--     status/decided_at coherence CHECK below.

CREATE TABLE marketing.approval_actions (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Nullable: actions like ANALYTICS_SUMMARY / PULL_META_PERFORMANCE may not
    -- anchor to a single Meta plan. Most other action_types should anchor here;
    -- enforcement of that is at the application layer per action_type.
    meta_campaign_plan_id UUID
        REFERENCES marketing.meta_campaign_plans(id) ON DELETE SET NULL,

    -- Nullable: EMERGENCY_PAUSE and analytics-cadence actions may not anchor to
    -- a Review row. Build/Launch/Edit-budget actions for new campaigns should
    -- carry a review_report_id; application enforces the tighter rule.
    -- Deferred FK semantics: marketing.review_reports exists as of session 7,
    -- so this is a real FK from day one (no later migration needed to close it).
    review_report_id UUID
        REFERENCES marketing.review_reports(id) ON DELETE SET NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Action specification
    -- ─────────────────────────────────────────────────────────────────────

    -- The action this row represents. Mirrors 7agentsPlan.md §6 action-type list.
    -- TEXT + CHECK (not enum) so the set evolves without a new migration — same
    -- precedent as creative_briefs.status / meta_campaign_plans.status.
    action_type TEXT NOT NULL
        CHECK (action_type IN (
            'CREATE_PAUSED_META_CAMPAIGN',
            'CREATE_META_AD_SET_DRAFT',
            'CREATE_META_AD_CREATIVE_DRAFT',
            'CREATE_META_AD_DRAFT',
            'EDIT_META_AD_DRAFT',
            'EDIT_META_AD_SET_BUDGET',
            'DUPLICATE_META_AD',
            'LAUNCH_META_CAMPAIGN',
            'PAUSE_META_CAMPAIGN',
            'PAUSE_META_AD',
            'EMERGENCY_PAUSE',
            'PULL_META_PERFORMANCE',
            'ANALYTICS_SUMMARY'
        )),

    -- The CLI invocation captured at approval-card-emission time so the email
    -- shows what is being approved (D-006 informed-consent). Approval/Execution
    -- re-mints the canonical command from action_type + payload at CLI time
    -- (defense in depth) — if the re-minted command does not match
    -- cli_command_preview, that is a contract bug and the agent refuses.
    -- NULL only for ANALYTICS_SUMMARY (no CLI) and other no-CLI action_types.
    cli_command_preview TEXT,

    -- Approval class drives D-006 single-vs-double routing AND email expiry.
    -- 'build'         = paused-resource creation (24h expiry)
    -- 'launch'        = LAUNCH_META_CAMPAIGN — flips status to ACTIVE (1h expiry)
    -- 'edit_decrease' = budget DECREASE / pause / EMERGENCY_PAUSE (single approval, 24h)
    -- 'edit_increase' = budget INCREASE (DOUBLE approval — operator clicks two
    --                   distinct approve links; second decision lands as
    --                   secondary_decided_at)
    approval_class TEXT NOT NULL
        CHECK (approval_class IN ('build', 'launch', 'edit_decrease', 'edit_increase')),

    -- Budget direction classification. Drives approval_class for budget actions
    -- and is informational for non-budget actions ('na' or 'hold').
    budget_direction TEXT NOT NULL
        CHECK (budget_direction IN ('increase', 'decrease', 'hold', 'na')),

    -- ─────────────────────────────────────────────────────────────────────
    -- D-014 decision provenance (mandatory)
    -- ─────────────────────────────────────────────────────────────────────

    -- The rule that produced this action (e.g., 'manual_build_request',
    -- 'analytics.cpa_above_floor', 'compliance_lint.medical_claim_block',
    -- 'event.meta_policy_diff'). NOT NULL because every row must trace back to
    -- a named rule per D-014 — without this, post-mortems are guesswork.
    rule_id TEXT NOT NULL,

    -- The inputs the rule consumed when it fired. JSONB shape is rule-specific;
    -- the contract is "every input the rule read, captured verbatim".
    rule_inputs_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Deep snapshot of the D-012 hard floors (daily_spend_cap / max_cpa /
    -- min_roas / naming_pattern_overrides) at decision time. NOTE: this is the
    -- snapshot Approval/Execution captured when EMITTING the card, NOT the
    -- upstream meta_campaign_plans.budget_guardrails (which is plan-time). The
    -- distinction matters: hard floors may have changed between plan-build and
    -- approval, and the snapshot here is the one the operator implicitly OK'd.
    thresholds_snapshot_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Which versions of which rule packs / playbooks were pinned when this was
    -- decided. Example: {"compliance_lint": "1.0.0", "naming_regex": "v1",
    -- "edit_lockout_thresholds": "v1"}. Drift detection: if a post-mortem
    -- replays the decision with current pack versions and gets a different
    -- verdict, the pinned versions explain why.
    playbook_versions_pinned_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- ─────────────────────────────────────────────────────────────────────
    -- D-016 trigger reason
    -- ─────────────────────────────────────────────────────────────────────

    -- Why this action was queued. CHECK covers the scheduled cadence + the
    -- three event-triggered values + 'human_initiated' for ops-initiated runs.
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
    -- Idempotency (Phase 4.7)
    -- ─────────────────────────────────────────────────────────────────────

    -- Idempotency key minted by Approval/Execution as
    --   sha256(business_id || action_type || canonical_payload || nonce)
    -- BEFORE first CLI invocation. UNIQUE WHERE NOT NULL prevents duplicate
    -- spend on a retry. NULL pre-mint (rows in 'pending' status may not yet
    -- have a key — minting can be deferred until just before invocation).
    idempotency_key TEXT,

    -- ─────────────────────────────────────────────────────────────────────
    -- Expiry + decision lifecycle
    -- ─────────────────────────────────────────────────────────────────────

    -- Hard expiry on the approval card. Launch class = 1h; build/edit = 24h
    -- (per Phase 5.3 email-pipeline spec). Set at row insert time by
    -- Approval/Execution; an expiry-sweep cron flips status='expired' on rows
    -- past expires_at with status='pending'.
    expires_at TIMESTAMPTZ NOT NULL,

    -- Set when the human approve/reject decision lands (primary). NULL while
    -- status='pending'.
    decided_at TIMESTAMPTZ,

    -- Free-form reason on rejection / guardrail-block. NULL otherwise.
    decision_reason TEXT,

    -- Set ONLY when approval_class='edit_increase' and the SECOND distinct
    -- approve click lands. NULL otherwise. Application enforces that
    -- secondary_decided_at IS NOT NULL is a precondition for status flipping
    -- from 'approved' to 'executed' on edit_increase rows.
    secondary_decided_at TIMESTAMPTZ,

    -- ─────────────────────────────────────────────────────────────────────
    -- Status
    -- ─────────────────────────────────────────────────────────────────────

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending',
            'approved',
            'rejected',
            'expired',
            'blocked_by_guardrail',
            'executed',
            'execution_failed'
        )),

    -- ─────────────────────────────────────────────────────────────────────
    -- D-021 telemetry keys
    -- ─────────────────────────────────────────────────────────────────────

    -- Nullable: not every action anchors to a creative_brief (e.g.,
    -- PULL_META_PERFORMANCE for a campaign that was launched against a brief
    -- since archived).
    brief_id UUID
        REFERENCES marketing.creative_briefs(id) ON DELETE SET NULL,

    -- D-021 telemetry arrays. JSONB (not TEXT[]/UUID[]) to match the JSON
    -- Schema contract surface for ApprovalCard / ApprovalDecision.
    variant_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    hook_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    intent_filter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Nullable: SET NULL on parent delete so approval history outlives a
    -- retired matrix definition (consistent with review_reports.matrix_test_id
    -- and creative_briefs.matrix_test_id).
    matrix_test_id UUID
        REFERENCES marketing.matrix_tests(id) ON DELETE SET NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Execution result (post-CLI)
    -- ─────────────────────────────────────────────────────────────────────

    -- Populated by Approval/Execution after the CLI call returns (or after the
    -- guardrail refusal). Shape mirrors ExecutionResult.schema.json:
    --   { cli_invocation_id, executed_at, dry_run, exit_code, stdout, stderr,
    --     meta_resource_ids, status: 'ok'|'failed'|'refused_by_guardrail',
    --     failure_kind: 'auth_error'|'network_error'|'api_error'|
    --                   'meta_validation_error'|'naming_regex_mismatch'|
    --                   'hard_floor_violation'|'edit_lockout'|
    --                   'capi_not_green'|'other'|null,
    --     notes: '' }
    execution_result JSONB,

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- ─────────────────────────────────────────────────────────────────────
    -- Coherence constraints
    -- ─────────────────────────────────────────────────────────────────────

    -- decided_at is NULL iff status='pending'. Other statuses imply a decision
    -- (or an expiry / guardrail block, which also count as terminal decisions).
    CONSTRAINT approval_actions_decided_at_coherent CHECK (
        (status = 'pending' AND decided_at IS NULL)
        OR
        (status <> 'pending' AND decided_at IS NOT NULL)
    ),

    -- secondary_decided_at is non-null only on edit_increase rows. (Application
    -- additionally enforces that secondary_decided_at >= decided_at and that
    -- the two timestamps come from distinct nonce values — DB cannot check the
    -- nonce identity, only that the timestamp shape is coherent.)
    CONSTRAINT approval_actions_secondary_only_on_edit_increase CHECK (
        secondary_decided_at IS NULL
        OR approval_class = 'edit_increase'
    ),

    -- decision_reason is populated on rejected / blocked_by_guardrail (not
    -- enforced as REQUIRED — operator may approve without a reason — but
    -- terminal-fail states should carry one; tighter rule enforced in app).
    CONSTRAINT approval_actions_execution_result_coherent CHECK (
        status NOT IN ('executed', 'execution_failed', 'blocked_by_guardrail')
        OR execution_result IS NOT NULL
    )
);

COMMENT ON TABLE marketing.approval_actions IS
'Approval/Execution agent (#6) action ledger. One row per proposed-or-executed action per D-006 two-step approval flow. The Approval/Execution agent is the SOLE writer of execution_result + the executed/execution_failed/blocked_by_guardrail status transitions per D-004 single-CLI-chokepoint rule. D-014 decision provenance (rule_id + rule_inputs_json + thresholds_snapshot_json + playbook_versions_pinned_json) is mandatory on every row so post-mortems can replay the decision exactly. D-016 trigger_reason CHECK covers scheduled + event + human-initiated values. D-021 telemetry keys (brief_id + variant_ids + hook_ids + intent_filter_ids + matrix_test_id) let cross-campaign learning join approval history to creative axes. Idempotency: idempotency_key UNIQUE WHERE NOT NULL prevents duplicate spend on retry; the agent mints the key as sha256(business_id || action_type || canonical_payload || nonce) before first CLI invocation. Expiry: expires_at is 1h for approval_class=launch, 24h for build/edit (Phase 5.3 email-pipeline spec). The expiry sweep job flips status=expired for pending rows past expires_at.';

COMMENT ON COLUMN marketing.approval_actions.action_type IS
'The action this row represents. Mirrors 7agentsPlan.md §6 action-type list. CREATE_PAUSED_META_CAMPAIGN / CREATE_META_AD_*/_DRAFT actions create paused resources (approval_class=build). LAUNCH_META_CAMPAIGN flips status to ACTIVE (approval_class=launch, 1h expiry). EDIT_META_AD_DRAFT / EDIT_META_AD_SET_BUDGET / DUPLICATE_META_AD / PAUSE_META_AD are edit actions (approval_class=edit_increase for budget increases, edit_decrease otherwise). EMERGENCY_PAUSE bypasses EDIT_LOCKOUT but only when triggered by compliance_lint or human approval (rule_id field names the origin). PULL_META_PERFORMANCE / ANALYTICS_SUMMARY are read-only/non-CLI actions.';

COMMENT ON COLUMN marketing.approval_actions.approval_class IS
'D-006 approval-class routing. build = paused-resource creation (24h expiry, single approval). launch = LAUNCH_META_CAMPAIGN (1h expiry, single approval — gated additionally by ads_plumbing_reports.launchEligible at CLI time per D-017). edit_decrease = budget decrease / pause / EMERGENCY_PAUSE (single approval, 24h expiry). edit_increase = budget INCREASE — requires DOUBLE approval (operator clicks two distinct approve links; secondary_decided_at lands on second click). The application refuses CLI invocation on edit_increase rows where secondary_decided_at IS NULL.';

COMMENT ON COLUMN marketing.approval_actions.budget_direction IS
'Direction of the proposed action. increase = budget up (drives approval_class=edit_increase). decrease = budget down (drives approval_class=edit_decrease). hold = budget unchanged on a non-budget edit. na = action does not affect budget (e.g., PULL_META_PERFORMANCE).';

COMMENT ON COLUMN marketing.approval_actions.rule_id IS
'D-014 provenance. The rule that produced this action — e.g., manual_build_request, analytics.cpa_above_floor, compliance_lint.medical_claim_block, event.meta_policy_diff. NOT NULL: every row traces back to a named rule. Post-mortems read this to know which rule fired.';

COMMENT ON COLUMN marketing.approval_actions.thresholds_snapshot_json IS
'D-014 provenance. Deep snapshot of D-012 hard floors (daily_spend_cap / max_cpa / min_roas / naming_pattern_overrides) at approval-card-emission time. Distinct from upstream meta_campaign_plans.budget_guardrails (which is plan-time, possibly older). The snapshot here is the one the operator implicitly OKd by clicking approve. CLI-time guardrails re-read CURRENT business_profiles values — if they differ from this snapshot, the agent refuses (snapshot/current divergence surfaced in execution_result.notes).';

COMMENT ON COLUMN marketing.approval_actions.playbook_versions_pinned_json IS
'D-014 provenance. Which versions of which rule packs / playbooks were pinned at decision time. Example: {"compliance_lint":"1.0.0","naming_regex":"v1","edit_lockout_thresholds":"v1"}. Lets post-mortems detect "we shipped a new compliance pack the next day and a replay would now block this" — the pinned versions explain the verdict drift.';

COMMENT ON COLUMN marketing.approval_actions.trigger_reason IS
'D-016 trigger cadence. human_initiated = operator-initiated. scheduled_* = cron cadence. event_* = the three event triggers (Meta policy diff, CPM regime shift, catastrophic outcome). The catastrophic-outcome trigger does NOT auto-pause; it flags for human review.';

COMMENT ON COLUMN marketing.approval_actions.idempotency_key IS
'Phase 4.7 idempotency. sha256(business_id || action_type || canonical_payload || nonce) minted by Approval/Execution before first CLI invocation. UNIQUE WHERE NOT NULL refuses duplicate spend on retry. NULL pre-mint (rows in pending status may not yet have a key).';

COMMENT ON COLUMN marketing.approval_actions.expires_at IS
'Hard expiry on the approval card. 1h for approval_class=launch (real spend gate); 24h for approval_class in (build, edit_decrease, edit_increase). Phase 5.3 email pipeline. Expiry-sweep job flips status=expired for pending rows past expires_at.';

COMMENT ON COLUMN marketing.approval_actions.secondary_decided_at IS
'D-006 double-approval landing for edit_increase rows. Set when the operator clicks the SECOND distinct approve link. Application enforces that CLI invocation refuses if secondary_decided_at IS NULL on an edit_increase row. The CHECK constraint approval_actions_secondary_only_on_edit_increase prevents non-edit_increase rows from carrying a secondary timestamp.';

COMMENT ON COLUMN marketing.approval_actions.status IS
'Lifecycle. pending → (approved | rejected | expired | blocked_by_guardrail) → (executed | execution_failed) for the CLI path. blocked_by_guardrail is a D-012 refusal at CLI time (naming regex mismatch, hard floor violation, capi_not_green for launch, edit_lockout). Terminal statuses (executed/execution_failed/blocked_by_guardrail) require execution_result NOT NULL (enforced by approval_actions_execution_result_coherent CHECK).';

COMMENT ON COLUMN marketing.approval_actions.execution_result IS
'Mirrors schemas/ExecutionResult.schema.json: { cli_invocation_id, executed_at, dry_run, exit_code, stdout, stderr, meta_resource_ids, status, failure_kind, notes }. Phase 4 thin slice is dry_run=true (no shell process spawned, command captured); Phase 5b switches to dry_run=false against the Meta test ad account. Populated by Approval/Execution after the CLI returns (or after the guardrail refusal).';

-- ─────────────────────────────────────────────────────────────────────────────
-- Trigger
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TRIGGER trg_marketing_approval_actions_set_updated_at
    BEFORE UPDATE ON marketing.approval_actions
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

-- Operator dashboard + recent-history pulls.
CREATE INDEX idx_marketing_approval_actions_business_created
    ON marketing.approval_actions (business_id, created_at DESC);

-- Status-only queries (e.g., "pending approval cards across all businesses").
CREATE INDEX idx_marketing_approval_actions_status
    ON marketing.approval_actions (status);

-- Expiry sweep job: SELECT id FROM ... WHERE status='pending' AND expires_at < now()
CREATE INDEX idx_marketing_approval_actions_status_expires
    ON marketing.approval_actions (status, expires_at);

-- Re-fetch all actions for a given plan (e.g., "this plan's build + launch + edit history").
CREATE INDEX idx_marketing_approval_actions_meta_campaign_plan
    ON marketing.approval_actions (meta_campaign_plan_id)
    WHERE meta_campaign_plan_id IS NOT NULL;

-- Idempotency uniqueness — refuses duplicate sha256(action_payload) on retry.
CREATE UNIQUE INDEX idx_marketing_approval_actions_idempotency_key
    ON marketing.approval_actions (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- D-021 axis-rollup support (Analytics queries "approval history for this brief").
CREATE INDEX idx_marketing_approval_actions_brief
    ON marketing.approval_actions (brief_id)
    WHERE brief_id IS NOT NULL;

-- Review-anchored queries (e.g., "every action approved against this Review verdict").
CREATE INDEX idx_marketing_approval_actions_review_report
    ON marketing.approval_actions (review_report_id)
    WHERE review_report_id IS NOT NULL;

ALTER TABLE marketing.approval_actions ENABLE ROW LEVEL SECURITY;
