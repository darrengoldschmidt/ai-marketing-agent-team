-- produced_assets_lifecycle_status — D-055 asset lifecycle status enum.
-- ALTERs marketing.produced_assets to add a single TEXT column with a CHECK
-- enum that explicitly tracks every asset's state across the create →
-- approve → launch → live → terminate lifecycle.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why explicit status (not derived JOIN-based status)
-- ─────────────────────────────────────────────────────────────────────────────
-- Status could be derived: a produced_assets row JOINed to approval_actions
-- and execution_results yields "launched yes/no", and JOINed to
-- performance_reports + creative_learning yields "winner yes/no". That works
-- for one-off operator queries.
--
-- It fails for the always-on-factory cadence (D-056). The Sunday
-- variation-refresh job needs to ask, fast and atomically, "what's the
-- pool of drafts that haven't been touched yet?" Without a single-column
-- status, the dedup query becomes a multi-table outer-JOIN-with-NOT-EXISTS
-- pattern that races against concurrent writes from Approval/Execution.
--
-- Single-column status puts dedup behind one indexed lookup. The trade-off
-- is the application layer must keep the column in sync with the JOIN-derived
-- truth — that's what the Approval/Execution + Analytics hard rules in the
-- agent prompts encode (see .claude/agents/approval-and-execution.md and
-- .claude/agents/analytics-and-growth.md after this migration lands).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Enum semantics
-- ─────────────────────────────────────────────────────────────────────────────
--   'drafted'   → Producer rendered the asset; it lives in marketing_creative_assets
--                 but no approval has been requested yet. The default state on
--                 INSERT. The Sunday variation-refresh job (D-056, future) fills
--                 the draft pool; the operator promotes drafts to the approval
--                 pipeline via D-057's two-tier approval surface.
--   'approved'  → Operator clicked approve on the Build email but the asset has
--                 not been launched yet. Set by the Approval/Execution agent
--                 when a Build approval lands and Launch is still pending.
--   'launched'  → Asset is live on Meta (ACTIVE). Set by Approval/Execution
--                 when a LAUNCH-class approval is executed via the Meta Ads CLI.
--   'paused'    → Asset was live, now PAUSED. Set by Approval/Execution on
--                 PAUSE actions (operator-initiated OR Analytics-recommended
--                 PAUSE_META_AD that the operator approved).
--   'killed'    → Asset is terminally retired. Set by Analytics on
--                 catastrophic-outcome trigger (D-016) AFTER operator approval
--                 to kill, OR by Approval/Execution on an explicit KILL action.
--                 Distinguished from 'paused' because 'killed' implies the asset
--                 will never be unpaused; 'paused' may resume.
--   'winner'    → Asset cleared the D-052 lift threshold (lift_score > threshold
--                 AND sample_size >= 3). Set by Analytics during the
--                 creative_learning_rollup pass. Eligible for skill promotion
--                 (D-052). NOT mutually exclusive with 'launched' or 'paused' in
--                 SPIRIT — but the column has one value at a time. Treatment:
--                 once an asset is flagged 'winner', that state pins until a
--                 subsequent regime shift demotes it back (D-016 detector
--                 surfaces the demotion candidate; Analytics writes 'paused' /
--                 'killed' as appropriate AND records the prior 'winner' state
--                 in the creative_learning audit trail).
--   'blocked'   → The asset was refused by a deterministic guardrail BEFORE
--                 launch — compliance lint fail not corrected within revision
--                 cap, reference fidelity failed at regeneration_count=3,
--                 NSFW filter fail, brand check fail. Set by Producer
--                 (regeneration cap) OR by Review/Compliance (lint cap) OR by
--                 Approval/Execution (D-012 guardrail refusal at CLI time).
--                 Terminal — a 'blocked' asset cannot be promoted to 'approved'
--                 without operator intervention (manual UPDATE in the audit
--                 trail).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Transition rules (encoded as comments; enforced at application layer)
-- ─────────────────────────────────────────────────────────────────────────────
--   drafted   → approved | blocked
--   approved  → launched | blocked
--   launched  → paused | killed | winner
--   paused    → launched | killed
--   winner    → paused | killed  (regime-shift demotion)
--   killed    → (terminal)
--   blocked   → (terminal modulo operator intervention)
--
-- Enforcement lives at the application layer (agent hard rules + orchestrator
-- step checks) rather than via a trigger because the transitions span multiple
-- agents and the DB doesn't see which agent is writing. The CHECK constraint
-- gates the value set; the agents gate the transitions.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-055 — this migration.
--   D-019 — Director/Producer split; the Producer writes 'drafted' at INSERT
--           time, never anything else.
--   D-021 — telemetry keys (none new; D-055 reuses existing variant_id /
--           hook_id / etc. for cross-axis rollups).
--   D-022 — schema namespacing.
--   D-024 — reproducibility.
--   D-052 — winner promotion threshold; transitions to 'winner' read this.
--   D-056 — always-on variation refresh cadence; dedup query reads this column.
--   D-057 — two-tier approval; draft pool keyed on lifecycle_status='drafted'.

ALTER TABLE marketing.produced_assets
    ADD COLUMN lifecycle_status TEXT NOT NULL DEFAULT 'drafted'
        CHECK (lifecycle_status IN (
            'drafted',
            'approved',
            'launched',
            'paused',
            'killed',
            'winner',
            'blocked'
        ));

CREATE INDEX produced_assets_lifecycle_status_idx
    ON marketing.produced_assets (business_id, lifecycle_status);

COMMENT ON COLUMN marketing.produced_assets.lifecycle_status IS
'D-055 — explicit asset lifecycle status. Single-column state machine that the always-on variation-refresh cadence (D-056) reads as the dedup key + the two-tier approval surface (D-057) keys on. Defaults to ''drafted'' on INSERT. Transitions: drafted→approved|blocked, approved→launched|blocked, launched→paused|killed|winner, paused→launched|killed, winner→paused|killed (regime-shift demotion), killed (terminal), blocked (terminal modulo operator override). The CHECK constraint gates the value set; the agent hard rules (in approval-and-execution.md + analytics-and-growth.md + creative-and-copy.md) gate the transitions. Producer writes ''drafted''; Approval/Execution writes ''approved''/''launched''/''paused''/''killed''/''blocked''; Analytics writes ''winner'' + ''killed'' (on catastrophic-outcome trigger). The (business_id, lifecycle_status) index supports the D-056 dedup pattern "WHERE business_id=$1 AND lifecycle_status=''drafted''".';
