-- skill_revisions — D-053 skill self-improvement append-only audit + refinement source.
-- CREATEs marketing.skill_revisions: every operator edit / feedback / Analytics
-- signal against a skill-generated variant lands as a row here. The weekly
-- mode=skill_refinement orchestrator pass reads accumulated rows per skill,
-- proposes a version + 1 prompt_template via a Sonnet subagent dispatch, and
-- routes the proposal through the operator approval pipeline before the new
-- version activates.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- What gets recorded here (vs what gets edited elsewhere)
-- ─────────────────────────────────────────────────────────────────────────────
-- skill_revisions is APPEND-ONLY revision audit. It captures the SIGNALS that
-- drive a future skill refinement — it does NOT carry the resulting new
-- prompt_template. The new template lives on a fresh marketing.creative_skills
-- row with version + 1 (see D-052 migration's append-only-versioned posture).
--
-- Three signal sources (`source` enum):
--   - 'operator_edit'      — the operator clicked EDIT on an approval email
--                             for a variant whose produced_assets.skill_id was
--                             set, supplied a stylistic redirect, and that
--                             redirect was bound to the skill (not just the
--                             variant). The orchestrator decides which redirects
--                             to apply to the SKILL vs only the variant — the
--                             default is variant-only; bind-to-skill is opt-in
--                             via a per-approval-email checkbox (future Phase
--                             5.x).
--   - 'operator_feedback'  — the operator typed free-form `skill_feedback` text
--                             on the approval surface (a dedicated field that
--                             only renders when the asset row carries a
--                             skill_id). This is the lighter-weight signal
--                             channel: "I love the framing but the headline
--                             reads flat" — no immediate variant action, just
--                             feedback queued for the next refinement pass.
--   - 'analytics_signal'   — a programmatic signal from Analytics (#7) reading
--                             post-launch metrics. E.g., a skill consistently
--                             produces variants with high CTR but low CVR —
--                             the refinement pass should consider tightening
--                             the prompt's CTA framing. Carries structured
--                             signal data in feedback_text (JSON-as-text).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Refinement cadence + activation flow
-- ─────────────────────────────────────────────────────────────────────────────
-- mode=skill_refinement runs weekly (Sunday night per the D-056 cadence
-- pattern). For each skill with >= 1 unprocessed revision row, the
-- orchestrator dispatches a Sonnet subagent (per D-040, subscription-billed,
-- not Anthropic API) that:
--   1. Reads the current active skill row (version N, prompt_template).
--   2. Reads all unprocessed skill_revisions rows (by created_at ASC).
--   3. Proposes a version N+1 prompt_template that addresses every revision
--      coherently.
--   4. Returns a draft (proposed) row matching marketing.creative_skills shape
--      with version=N+1, activated_at=NULL, derived_from references preserved.
-- The orchestrator INSERTs the draft, then routes through the existing
-- send_approval_email Edge Function (extends, doesn't replace, the Build/
-- Launch two-step). On operator approval, the new row's activated_at is set
-- AND the prior version's retired_at is set in the same transaction. On
-- rejection, the proposed draft DELETEs (or stays for audit at operator
-- preference) and the prior version remains active.
--
-- D-053 NEVER auto-applies refinements — the operator click is the bright
-- line between "agent proposes" and "active skill state changes." Same
-- discipline as D-006 two-step approval at the campaign level.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Marking processed (no UPDATE-in-place)
-- ─────────────────────────────────────────────────────────────────────────────
-- This table is append-only, so we don't UPDATE a "processed" boolean. The
-- orchestrator tracks which revisions have been folded into which version
-- via revision_round + applied_to_skill_version columns (see schema below).
-- When the refinement pass runs, it filters rows by applied_to_skill_version
-- IS NULL OR < latest_active_version — that's the "unprocessed" pool. When
-- the new version activates, the rows that drove it get applied_to_skill_version
-- set to the new version in the same transaction.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-053 — this migration.
--   D-052 — creative_skills (the table this audits).
--   D-006 — two-step approval; skill activation routes through the existing
--           email pipeline (operator click is the bright line).
--   D-019 — Director/Producer split; refinement is a Director-side concept.
--   D-022 — schema namespacing.
--   D-024 — reproducibility (no client identifiers in DDL).
--   D-040 — Sonnet via subagent dispatch, not Anthropic API.
--   D-056 — variation refresh cadence; skill_refinement runs in the same
--           scheduled Sunday-night window.

CREATE TABLE marketing.skill_revisions (
    revision_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    skill_id                 UUID NOT NULL REFERENCES marketing.creative_skills(skill_id) ON DELETE CASCADE,
    source                   TEXT NOT NULL CHECK (source IN (
        'operator_edit',
        'operator_feedback',
        'analytics_signal'
    )),
    revision_round           INTEGER NOT NULL DEFAULT 0 CHECK (revision_round >= 0),
    -- The active skill version at the time this revision was recorded.
    -- The refinement pass compares against current active to detect drift.
    skill_version_at_capture INTEGER NOT NULL CHECK (skill_version_at_capture >= 1),
    -- The skill version this revision was ultimately folded into. NULL while
    -- unprocessed; set to the new version on activation (in the same TX as
    -- the new creative_skills row's activated_at).
    applied_to_skill_version INTEGER NULL CHECK (applied_to_skill_version IS NULL OR applied_to_skill_version >= 1),
    -- Reference to the produced_asset that triggered this revision (when
    -- source is operator_edit / operator_feedback). NULL for analytics_signal.
    applied_to_asset_id      UUID NULL REFERENCES marketing.produced_assets(id) ON DELETE SET NULL,
    original_prompt          TEXT NULL,
    revised_prompt           TEXT NULL,
    feedback_text            TEXT NULL,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    notes                    TEXT NULL
);

CREATE INDEX skill_revisions_unprocessed_idx
    ON marketing.skill_revisions (skill_id, created_at)
    WHERE applied_to_skill_version IS NULL;

CREATE INDEX skill_revisions_by_source_idx
    ON marketing.skill_revisions (skill_id, source);

COMMENT ON TABLE marketing.skill_revisions IS
'D-053 — append-only audit of every operator-edit / operator-feedback / analytics-signal against a skill-generated variant. Weekly mode=skill_refinement reads unprocessed rows (applied_to_skill_version IS NULL) per skill and dispatches a Sonnet subagent to propose a version + 1 prompt_template; operator approval via send_approval_email Edge Function activates the new version + closes out the source revisions in the same transaction. Three source values cover the signal channels: operator_edit (email EDIT bound to skill), operator_feedback (free-form skill_feedback field on approval surface), analytics_signal (programmatic from Analytics post-launch metrics). NEVER auto-applies refinements — operator click is the bright line.';

COMMENT ON COLUMN marketing.skill_revisions.applied_to_skill_version IS
'D-053 — NULL = unprocessed (the next mode=skill_refinement pass will consider this row); non-null = folded into the named version. Set in the same TX as the new creative_skills row''s activated_at. The unprocessed_idx partial index keys this for fast pool lookup.';

COMMENT ON COLUMN marketing.skill_revisions.feedback_text IS
'D-053 — free-form operator text (source=operator_feedback) OR a JSON-as-text payload (source=analytics_signal — shape carries metric_name / metric_value / observation_window). The refinement subagent reads this verbatim. NULL when source=operator_edit (the edit''s structured findings live in revised_prompt + original_prompt instead).';
