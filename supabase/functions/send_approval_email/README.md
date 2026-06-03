# `send_approval_email` — Phase 5.3 Edge Function

Mints HMAC-signed approve/reject/edit URLs for one `ApprovalCard` and delivers
the rendered HTML email via Resend.

The orchestrator's Step 8a (`.claude/commands/run-pipeline.md`) calls this
function AFTER inserting the matching `marketing.approval_actions` row with
`status='pending'`. The function returns the signed URLs + the Resend message
id(s); the orchestrator records them in `approval_actions.notes` for audit.

## Endpoint

`POST /functions/v1/send_approval_email`

## Request body

```json
{
  "business_id": "<UUID>",
  "campaign_brief_id": "<UUID>",
  "approvalCard": { ...full ApprovalCard payload per schemas/ApprovalCard.schema.json... },
  "recipient_email": "<operator email — orchestrator pre-fetched from business_profiles.contact_email per D-025>",
  "campaign_name": "<surfaced in the subject line>",
  "from_email": "<optional override; defaults to DEFAULT_FROM_EMAIL env var>"
}
```

`recipient_email` is **mandatory**. This function refuses to invent one — per
D-025 the orchestrator owns the `marketing.business_profiles` pre-fetch.

## Response — success

```json
{
  "status": "ok",
  "resend_message_id": "<Resend's id>",
  "resend_message_id_secondary": "<populated only for edit_increase>",
  "approve_url": "<signed URL>",
  "reject_url": "<signed URL>",
  "edit_url": "<signed URL>",
  "approve_url_secondary": "<populated only for edit_increase>",
  "nonce": "<32-byte hex>",
  "nonce_secondary": "<populated only for edit_increase>",
  "hmac_signature": "<approve URL signature, for audit>",
  "expires_at": "<echoed from card>",
  "dual_emit": true
}
```

## Response — failure

```json
{ "status": "failed", "error_kind": "...", "notes": "..." }
```

`error_kind` is one of:

- `payload_validation` — malformed JSON or missing required field. HTTP 400.
- `missing_recipient_email` — `recipient_email` empty. HTTP 400.
- `resend_not_configured` — `RESEND_API_KEY` env var is empty. HTTP 502.
- `signing_secret_missing` — `EMAIL_SIGNING_SECRET` empty. HTTP 500.
- `resend_api_error` — Resend returned non-2xx or the fetch threw. HTTP 502.
- `internal_error` — unhandled exception. HTTP 500.

## Environment variables

| Var | Required | Purpose |
|-----|----------|---------|
| `EMAIL_SIGNING_SECRET` | yes | HMAC-SHA256 secret. Shared with `receive_approval_decision`. Sufficient entropy required (≥32 random bytes). |
| `RESEND_API_KEY` | yes | Resend account API key. Operator homework — wires up after Phase 0.19. |
| `RESEND_PUBLIC_APPROVAL_URL` | recommended | Public URL base for the `receive_approval_decision` Edge Function. e.g. `https://<project>.functions.supabase.co/receive_approval_decision`. When unset, URLs fall back to `https://example.invalid/decide` (smoke-test only). |
| `DEFAULT_FROM_EMAIL` | recommended | `From:` address. Defaults to `approvals@example.invalid`. Operator sets to `approvals@<operator-domain>` after DNS records (SPF/DKIM/DMARC) are in place. |

## Subject-line discipline

Per CLAUDE.md "House rules": **All Meta resources created PAUSED. Activation
requires explicit Launch Approval, separate from Build Approval.** Subject
lines reflect this distinction so an operator scanning their inbox at a glance
cannot confuse the two:

| `approval_class` | Subject prefix |
|------------------|----------------|
| `build` | `[APPROVAL] <action_type> for <campaign_name>` |
| `edit_decrease` | `[APPROVAL] <action_type> for <campaign_name>` |
| `edit_increase` | `[APPROVAL] <action_type> for <campaign_name>` (primary) / `[SECOND APPROVAL] ...` (secondary) |
| `launch` | `[LAUNCH APPROVAL] <campaign_name> — WILL SPEND MONEY` |

## D-006 double-approval dual emit

When `approvalCard.approval_class === 'edit_increase'`, this function emits
**two** emails for the same action with **distinct nonces** and distinct sigs.
The operator must click approve on BOTH before Phase C runs. The
`receive_approval_decision` Edge Function tracks the second click via
`approval_actions.secondary_decided_at`.

The response payload's `dual_emit: true` flag tells the orchestrator to
expect two Resend message ids and to log both.

## Hard rules

1. **D-004 — never invokes the Meta Ads CLI.** Only the Approval/Execution
   agent does.
2. **D-025 — never queries `marketing.business_profiles`.** Orchestrator
   pre-fetches and passes `recipient_email` in the input. Missing
   recipient = 400.
3. **Empty signing secret refuses with 500.** Defense in depth: the shared
   `signApprovalUrl` helper throws on empty secret, and this function catches
   that and surfaces `error_kind='signing_secret_missing'`.
4. **Empty Resend API key refuses with 502.** Returns
   `error_kind='resend_not_configured'`. The orchestrator surfaces this to the
   operator and halts (operator must wire Resend before re-running).
5. **Re-mints signed URLs.** The function ignores any `signed_*_url` /
   `nonce` / `hmac_signature` fields on the input `approvalCard` and mints
   fresh values here. The card's nonce field on the canonical schema is
   informational only — the URL nonces are what the verifier compares against
   the stored `approval_actions.nonce` column.

## Local smoke test

```bash
# Start the local Edge Function harness:
supabase functions serve --no-verify-jwt send_approval_email --env-file ./supabase/.env.local

# Sample request (placeholder Resend key + stub recipient):
curl -X POST http://localhost:54321/functions/v1/send_approval_email \
  -H 'Content-Type: application/json' \
  -d @supabase/functions/send_approval_email/sample_request.json
```

The smoke test deliberately uses a placeholder Resend key — with the real key
absent, the function should return `error_kind='resend_not_configured'`
cleanly. Wiring up the real Resend account is operator homework.

## Provenance

Lands 2026-05-12 (session 10) under PLAN.md Phase 5.3. Schema reference:
`schemas/ApprovalCard.schema.json`. Helper module: `../_shared/hmac.ts`.
Consumer: `.claude/commands/run-pipeline.md` Step 8a.
