-- creative_briefs_revision_round — Phase 5.6 Review→Creative revision-loop storage.
-- ALTERs marketing.creative_briefs to add two columns that anchor the bounded
-- revision loop between the Review agent (#5) / operator-email rejection path and
-- the Creative agent (#3): revision_round (0..3 capped) and revision_history
-- (append-only JSONB array of prior-round feedback entries).
--
-- Applied via Supabase MCP on 2026-05-12 session 11; recorded as version
-- 20260513000200. Append-only migration: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why two layers of enforcement (defense in depth)
-- ─────────────────────────────────────────────────────────────────────────────
-- The 3-round cap is enforced at TWO layers:
--
--   1. STORAGE: the CHECK constraint on revision_round (0..3) on this column.
--      If the orchestrator ever forgets to halt at the cap, the DB refuses the
--      INSERT — the pipeline cannot silently exceed the cap by accumulating a
--      4th row.
--
--   2. ORCHESTRATOR: .claude/commands/run-pipeline.md Step 7b + Step 8b read
--      the upstream creative_briefs.revision_round BEFORE dispatching the
--      Creative agent for a fresh take. If the prior round is already 3, the
--      orchestrator HALTS and surfaces "revision cap reached at 3 rounds;
--      operator decides next" with the cumulative revision_history.
--
-- The storage CHECK is the last line of defense; the orchestrator check is the
-- friendly surface. Both must agree on the cap value (3). If a future operator
-- override above the cap is wanted, it requires a NEW migration adding a
-- revision_round_reset_reason TEXT column (and corresponding orchestrator
-- branch) — for session 11 the cap is hard.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Semantics of revision_history (append-only)
-- ─────────────────────────────────────────────────────────────────────────────
-- revision_history is an append-only list. Each entry shape:
--
--   {
--     "round": <integer — the round number this revision was triggered FROM;
--               so revision N's history entry has round = N-1>,
--     "source": "review_rejection" | "email_rejection",
--     "findings": [<array of structured items — Review's findings shape OR a
--                   synthesized single-item array for email_rejection>],
--     "decision_reason": "<operator's free-form reason — only on email_rejection;
--                         null/empty on review_rejection>",
--     "recorded_at": "<TIMESTAMPTZ string>"
--   }
--
-- Round N never edits round N-1's entry. The orchestrator appends a new entry
-- to the list and inserts a NEW creative_briefs row with revision_round = N
-- and the updated revision_history. The prior row's status flips to
-- 'superseded'.
--
-- revision_round resets to 0 only on a FRESH creative_briefs row (a new brief
-- spawned from a new CampaignBrief cycle, not a revision). The orchestrator
-- NEVER decrements revision_round.
--
-- Operator-originated rejections (via the email reject form on the
-- Approval/Execution path) count as one round — the same 3-round cap applies.
-- This is the user's explicit call: rejection is rejection regardless of the
-- channel that surfaced it.
--
-- Decisions referenced:
--   D-019 — Director-phase creative output lives in marketing.creative_briefs;
--     this migration extends the Director-phase row, not the Producer-phase one.
--   D-022 — schema namespacing; every reference under marketing schema.
--   D-024 — reproducibility; no client data committed.
--   D-027 — schema validation at the orchestrator; storage CHECK is defense in
--     depth for the cap that the orchestrator already enforces.

ALTER TABLE marketing.creative_briefs
    ADD COLUMN revision_round INTEGER NOT NULL DEFAULT 0
        CHECK (revision_round >= 0 AND revision_round <= 3),
    ADD COLUMN revision_history JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE marketing.creative_briefs
    ADD CONSTRAINT creative_briefs_revision_history_is_array
        CHECK (jsonb_typeof(revision_history) = 'array');

COMMENT ON COLUMN marketing.creative_briefs.revision_round IS
'Phase 5.6 revision-loop counter. 0 on a fresh brief (new CampaignBrief cycle); increments by 1 on each revision the orchestrator inserts in response to Review needs_revision/rejected or operator email rejection. Hard-capped at 3 by this CHECK + the orchestrator''s pre-dispatch check in .claude/commands/run-pipeline.md Step 7b and Step 8b. The orchestrator NEVER decrements; a 4th round requires a new CampaignBrief cycle OR a future operator-override migration. The CHECK is defense in depth: the orchestrator surfaces the cap as a friendly halt, the DB refuses the INSERT if the orchestrator misses.';

COMMENT ON COLUMN marketing.creative_briefs.revision_history IS
'Phase 5.6 revision-loop append-only history. JSONB array of entries: {round: <int — the round N-1 whose feedback drove this revision>, source: ''review_rejection''|''email_rejection'', findings: [...], decision_reason: <string|null — only set on email_rejection>, recorded_at: <TIMESTAMPTZ string>}. The CHECK constraint creative_briefs_revision_history_is_array enforces JSONB-array shape at the column level. Round N never edits round N-1''s entry — the orchestrator appends and inserts a new creative_briefs row; the prior row''s status flips to ''superseded''. The Creative agent reads this on dispatch and must address every prior finding (contract breach if it ignores them — surfaced in the agent''s notes field per the agent prompt).';
