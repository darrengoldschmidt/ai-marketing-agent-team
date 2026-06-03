-- lifecycle_status_pending_build_approval — D-057 two-tier draft-pool approval.
-- ALTERs the marketing.produced_assets.lifecycle_status CHECK constraint to add
-- an 8th value: 'pending_build_approval'. This is the new lifecycle state for
-- assets that the operator has PROMOTED from the draft pool but that have not
-- yet been APPROVED via the Build email click. It sits between 'drafted' and
-- 'approved' to make the two-tier approval semantics explicit.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why a new enum value (not derived from approval_actions JOIN)
-- ─────────────────────────────────────────────────────────────────────────────
-- The operator's mental model is "I promoted this draft to the approval
-- queue" — that's a state change on the ASSET. Deriving it from the existence
-- of a pending approval_actions row would work for ad-hoc queries but breaks
-- the D-056 cadence dedup pattern: the always-on variation_refresh + the
-- batch_produce job both ask "what's in the draft pool RIGHT NOW?" as a
-- single-column lookup. Adding a JOIN to approval_actions makes that query
-- race against concurrent writes.
--
-- An explicit `pending_build_approval` state keeps the dedup query simple:
--   WHERE lifecycle_status = 'drafted'
-- skips both drafts-already-promoted AND drafts-already-launched/killed/etc.
-- Same single-column filter, no JOINs.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Updated transition map (D-055 + D-057 combined)
-- ─────────────────────────────────────────────────────────────────────────────
--   drafted                  → pending_build_approval | blocked
--   pending_build_approval   → approved | drafted (rejected back to pool) | blocked
--   approved                 → launched | blocked
--   launched                 → paused | killed | winner
--   paused                   → launched | killed
--   winner                   → paused | killed  (regime-shift demotion)
--   killed                   → (terminal)
--   blocked                  → (terminal modulo operator override)
--
-- The new transitions:
--   drafted → pending_build_approval: operator clicked a promote-to-build
--     HMAC-signed link in the ledger.md export OR the Sheets mirror. The
--     receive-side Edge Function (future) flips the column AND creates the
--     Build approval_actions row in the same TX, then dispatches the
--     existing send_approval_email Edge Function.
--   pending_build_approval → approved: operator clicked APPROVE on the
--     Build email. The existing receive_approval_decision Edge Function
--     flips the column as part of its existing UPDATE.
--   pending_build_approval → drafted: operator clicked REJECT on the Build
--     email. The asset returns to the pool for potential later promotion;
--     the rejection reason lands on the approval_actions row.
--   pending_build_approval → blocked: D-012 guardrail refusal at CLI time
--     OR compliance lint cap reached (same as drafted → blocked).
--
-- The D-006 two-step human approval guarantee is preserved end-to-end:
-- nothing reaches Meta without operator click. The promote-to-build click
-- is NOT the approval — it's the trigger that fires the Build approval
-- email. The Build approval click is what flips to 'approved'.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- CHECK constraint replacement (DROP + ADD)
-- ─────────────────────────────────────────────────────────────────────────────
-- Postgres does not support ALTER ... ADD CONSTRAINT with the same name in
-- one statement. We DROP the existing constraint by its auto-generated name
-- (produced_assets_lifecycle_status_check) and ADD the new one with the
-- updated value list.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-057 — this migration (the new lifecycle value).
--   D-055 — lifecycle_status enum (the table this extends).
--   D-006 — two-step human approval (preserved end-to-end).
--   D-056 — variation refresh cadence (dedup query reads this column).
--   D-022 — schema namespacing.
--   D-024 — reproducibility.

ALTER TABLE marketing.produced_assets
    DROP CONSTRAINT produced_assets_lifecycle_status_check;

ALTER TABLE marketing.produced_assets
    ADD CONSTRAINT produced_assets_lifecycle_status_check
    CHECK (lifecycle_status IN (
        'drafted',
        'pending_build_approval',
        'approved',
        'launched',
        'paused',
        'killed',
        'winner',
        'blocked'
    ));

COMMENT ON COLUMN marketing.produced_assets.lifecycle_status IS
'D-055 + D-057 — explicit asset lifecycle state. Defaults to ''drafted'' on Producer INSERT. Single-column state machine. Transitions: drafted→pending_build_approval|blocked, pending_build_approval→approved|drafted|blocked (D-057 promote/reject), approved→launched|blocked, launched→paused|killed|winner, paused→launched|killed, winner→paused|killed (regime-shift demotion), killed (terminal), blocked (terminal modulo operator override). Producer writes ''drafted''; the promote_draft_to_build Edge Function (Phase 5.x) writes ''pending_build_approval''; Approval/Execution writes ''approved''/''launched''/''paused''/''killed''/''blocked''; Analytics writes ''winner'' + ''killed''. The D-006 two-step approval guarantee is preserved end-to-end — promote-link click is the TRIGGER for the Build approval email, not the approval itself.';
