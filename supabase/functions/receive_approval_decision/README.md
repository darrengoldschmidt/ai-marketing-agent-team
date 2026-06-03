# `receive_approval_decision` — Phase 5.4 Edge Function

Verifies the HMAC-signed URL the operator clicks, looks up the matching
`marketing.approval_actions` row, and records the decision (approved /
rejected / edit). Renders a small HTML landing page confirming what was
written.

The orchestrator's Step 8b polling loop (`.claude/commands/run-pipeline.md`)
picks up the row's status transition and dispatches Approval/Execution
Phase C automatically — no operator re-invocation needed.

## Endpoints

| Method | Purpose |
|--------|---------|
| `GET` | The operator's click. Verifies the URL and updates the row (for approve) or renders the reject-reason form (for reject) or renders the "Edit not yet implemented" page (for edit per D-029). |
| `POST` | The reject-reason form submission. Captures `decision_reason` and flips status to `rejected`. |

URL shape:

```
<RESEND_PUBLIC_APPROVAL_URL>?action_id=<UUID>&decision=<intent>&nonce=<hex>&expires_at=<ISO8601>&sig=<hex>
```

Decision intents: `approved`, `rejected`, `edit`.

## Verification gates (in order)

1. **All five URL params present.** Missing → 400.
2. **Decision intent recognised.** Unknown → 400.
3. **HMAC verifies** via `verifyApprovalUrl` (constant-time compare, covers
   `action_id || decision || nonce || expires_at`). Mismatch → 401.
4. **Not expired.** `now < expires_at`. Past → 410 and flip the row to
   `status='expired'` if still `pending`/`approved`.
5. **Row exists.** No match → 404.
6. **Stored nonce matches** (defense-in-depth replay protection — for V1 the
   match is permissive because nonces are signed; a future migration will
   add a dedicated `nonce` column on `approval_actions` and tighten this).
7. **Row is not in a terminal status.** `executed` / `rejected` / `expired`
   / `blocked_by_guardrail` / `execution_failed` → 409 "already decided."

## D-006 double-approval routing

For `approval_class='edit_increase'`:

- First approve click → set `decided_at`, status stays `approved`, render
  "first approval recorded; second click still required."
- Second approve click (distinct nonce + sig from the second email) →
  set `secondary_decided_at`, status stays `approved`, render "both
  approvals recorded; execution authorized."
- The orchestrator polling loop checks `secondary_decided_at IS NOT NULL`
  AND `approval_class='edit_increase'` before dispatching Phase C.

For all other approval classes, a single approve click sets `decided_at`
and `status='approved'`.

## D-029 — Edit flow deferred for V1

Clicking the `edit` URL renders a "not yet implemented — contact operator"
page. The full edit form (rendering a pre-filled subset of the upstream
plan, capturing the edit, writing to a new `approval_action_overrides`
JSONB column) is scheduled for Phase 5.5. See DECISIONS.md D-029.

## Environment variables

| Var | Required | Purpose |
|-----|----------|---------|
| `EMAIL_SIGNING_SECRET` | yes | HMAC secret. MUST match the value used by `send_approval_email`. |
| `SUPABASE_URL` | yes | Project URL. Used to call PostgREST. |
| `SUPABASE_SERVICE_ROLE_KEY` | yes | Service-role key. Used to call the `record_approval_decision` RPC + the notes-column PATCH (informational write). The function does NOT need direct table-level UPDATE grants per D-030 — `EXECUTE` on `marketing.record_approval_decision` is sufficient for the decision-landing path. |

## Write path (D-030 RPC routing)

Decision-landing writes (approve / reject) route through the
`marketing.record_approval_decision` RPC, not a direct table PATCH. The RPC
enforces the lifecycle invariants in one place (terminal-status refusal,
decision-enum + status-enum validation, edit_increase secondary_decided_at
allowed-class guard) and `RAISE EXCEPTION`s with a unique message prefix per
error kind. The Edge Function parses the prefix and maps to a structured
RpcKind enum (`terminal_status_refused` → HTTP 409, others → 500). Per D-030,
the Edge Function client only needs `EXECUTE` on the function — no
table-level `UPDATE` grant on `marketing.approval_actions`.

Two paths remain as direct PATCHes (deliberate exceptions):

1. **`appendNoteFireAndForget`** — the audit `notes` append. Informational
   only; not part of the decision-landing contract; fire-and-forget so a
   failure does not break the user-visible "approval recorded" landing.
2. **`markExpiredIfPending`** — defensive expiry flip when a click lands
   past `expires_at`. The RPC requires a decision enum value; expiry is not
   a decision, so it stays as a conditional PATCH (filter
   `status=in.(pending,approved)`).

Both remaining direct PATCHes will move to the RPC pattern when a future
migration adds dedicated functions (`mark_action_expired`, `append_action_note`).

## Hard rules

1. **Constant-time HMAC compare** — delegated to `_shared/hmac.ts`.
2. **Never invokes the Meta Ads CLI** (D-004). Approval/Execution Phase C
   runs separately, dispatched by the orchestrator after the row's status
   transition is observed.
3. **Validates the recorded ApprovalDecision JSON** against the schema
   shape inline before flipping the row. A malformed payload returns 500
   with `decision_schema_mismatch` semantics. The orchestrator runs the
   authoritative `python -m lib.orchestrator.validate` against
   `schemas/ApprovalDecision.schema.json` as the canonical gate; this
   inline check is defense in depth.
4. **Refuses POST for any decision other than `rejected`.** The approve and
   edit flows are pure GET clicks. Only rejection captures a reason via a
   second round-trip.
5. **Never queries `marketing.business_profiles`** (D-025). The row's
   `business_id` is the only business reference this function needs.

## Local smoke test

```bash
supabase functions serve receive_approval_decision \
  --no-verify-jwt \
  --env-file ./supabase/.env.local

# Approve click — using a URL minted by send_approval_email's smoke test:
curl -i 'http://localhost:54321/functions/v1/receive_approval_decision?action_id=...&decision=approved&nonce=...&expires_at=...&sig=...'
```

A 200 with the "Approval recorded" landing page is the happy path. Smoke-
test the four failure paths:

- Tamper with `sig` → 401.
- Set `expires_at` to a past ISO timestamp + re-sign → 410.
- Use a fake `action_id` (no matching row) → 404.
- Submit `decision=edit` → 501 with the "not yet implemented" page.

## Provenance

Lands 2026-05-12 (session 10) under PLAN.md Phase 5.4. Schema reference:
`schemas/ApprovalDecision.schema.json`. Helper module: `../_shared/hmac.ts`.
Consumer: `.claude/commands/run-pipeline.md` Step 8b polling loop.
