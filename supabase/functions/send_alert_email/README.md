# `send_alert_email` — Phase 5.7 Edge Function

Out-of-band `[ALERT]`-channel email delivery. The orchestrator
(`.claude/commands/run-pipeline.md`) calls this whenever the pipeline halts on
an unrecoverable failure mode (Resend not configured, CLI auth error,
deterministic guardrail refusal, compliance lint fail, revision cap reached,
idempotency collision, cost cap halt). The original halt is what the operator
sees in their terminal; this alert is the out-of-band page that wakes them up
at 3am when the pipeline halts overnight.

## Endpoint

`POST /functions/v1/send_alert_email`

Non-POST methods return HTTP 405 with `error_kind='payload_validation'`.

## Why this is a separate function (NOT just a flag on `send_approval_email`)

Alerts and approvals are different shapes:

| Property | `send_approval_email` | `send_alert_email` |
|----------|------------------------|---------------------|
| HMAC signing | Yes — three signed decision URLs per email | **No** — alerts are informational, nothing to authenticate |
| Decision URLs | Approve / Reject / Edit buttons | **No buttons** — read-only |
| Expiry | Hard expiry (1h launch / 24h others) baked into HMAC | **No expiry** — alerts don't expire |
| Subject prefix | `[APPROVAL]` / `[LAUNCH APPROVAL]` / `[SECOND APPROVAL]` | `[ALERT][<kind>]` |
| Triggered by | Approval/Execution agent emitting a card | Orchestrator halt-site dispatch (closed enum) |
| Triggers DB writes | Pre-write to `approval_actions` happens upstream in the orchestrator | None — pure delivery, no DB side effects |
| Best-effort | No — Resend failure halts the orchestrator | **Yes** — Resend failure does not cascade into a second halt |

The two functions share `RESEND_API_KEY` and `DEFAULT_FROM_EMAIL` so the
operator's Resend account, From: domain, and DNS / SPF / DKIM / DMARC setup
apply once across both channels.

## Hard rules

1. **POST-only.** Non-POST returns 405.
2. **D-004 — never invokes the Meta Ads CLI.** Only Approval/Execution does,
   even for read-only paths.
3. **D-025 — never queries `marketing.business_profiles`.** Orchestrator
   pre-fetches and passes `recipient_email` in the input. Missing
   recipient = 400 with `error_kind='missing_recipient_email'`.
4. **No DB reads. Pure delivery.** `business_id` is informational only
   (logged + rendered into the email body).
5. **No HMAC signing.** Alerts have no actionable URLs; there is nothing to
   authenticate. This function deliberately does NOT import
   `_shared/hmac.ts`.
6. **Empty `RESEND_API_KEY` refuses with 502** and
   `error_kind='resend_not_configured'`. The orchestrator's best-effort
   dispatch (`|| true`) swallows this so the original halt is what the
   operator sees in their terminal — but a deterministic refusal is what
   makes that swallowing safe.

## Request body

```json
{
  "business_id": "<UUID>",
  "recipient_email": "<operator email — pre-fetched per D-025>",
  "alert_kind": "guardrail_refusal",
  "summary": "<one-line human summary; surfaced into subject + heading>",
  "context": { "free": "form", "JSON": "rendered as <pre>" },
  "action_id": "<optional UUID; surfaced in subject + body when present>",
  "related_url": "<optional URL; e.g. Supabase dashboard link>",
  "from_email": "<optional override; defaults to DEFAULT_FROM_EMAIL>"
}
```

`recipient_email` is **mandatory**. This function refuses to invent one — per
D-025 the orchestrator owns the `marketing.business_profiles` pre-fetch.

## `alert_kind` enum (closed in V1)

The V1 enum is closed — additions require a future migration that updates both
this function and the orchestrator. The closed enum is part of the contract;
a typo will produce `unknown_alert_kind` rather than a silently-malformed alert.

| `alert_kind` | Orchestrator halt site | What it means |
|--------------|------------------------|----------------|
| `auth_error` | Step 8c `executionResult.failure_kind='auth_error'` (CLI exit code 3 per Phase 5b spec) | The Meta system user token has expired or been revoked. Token refresh happens out-of-band (Business Manager), never in code. |
| `cost_cap_halt` | Phase 3.9 daily provider cost cap exceeded | The aggregate model/API cost across the day's runs has crossed the configured cap. The pipeline pauses until the operator decides whether to raise the cap. |
| `guardrail_refusal` | Step 8c `executionResult.status='blocked_by_guardrail'` (any `failure_kind` in `{naming_regex_mismatch, hard_floor_violation, capi_not_green, edit_lockout}`) | A deterministic D-012 guardrail re-checked at CLI time and refused — a value flipped between card emission and execution. |
| `compliance_lint_fail` | Step 7a — any inserted `compliance_lint_results` row has `passed=false` | Compliance lint pre-gate caught a forbidden claim / banned phrase / category-specific risk before Review ran. |
| `email_pipeline_failure` | Step 8a `send_approval_email` returned `error_kind='resend_not_configured'` (also covers `signing_secret_missing`) | The approval email channel is not provisioned. The pipeline cannot deliver approval cards. (NOTE: the `missing_recipient_email` halt is an EXCEPTION — see below.) |
| `revision_cap_reached` | Step 7b / 8b — the creative revision loop hit the 3-round cap (Phase 5.6) | The agent cannot revise its way to compliance / approval; operator must intervene. |
| `idempotency_collision` | Step 8c — UPDATE refused by `idx_marketing_approval_actions_idempotency_key` (Phase 4.7 dedupe) | A previously executed action serves the same request; the orchestrator points the operator at the prior `action_id`. |

### Exception: `missing_recipient_email` does NOT dispatch an alert

If `send_approval_email` returned `error_kind='missing_recipient_email'`, the
`businessProfile.contact_email` was empty — meaning **we have no address to
alert to**. The orchestrator skips the alert dispatch at that specific halt
site and surfaces the halt in the terminal only. Document this exception in
the orchestrator patch.

## Subject-line shape

```
[ALERT][<alert_kind>] <normalized one-line summary>[ (<action_id>)]
```

- `<normalized one-line summary>` comes from `summary`, stripped of newlines /
  tabs, with internal whitespace collapsed and truncated to ~80 chars (with a
  trailing ellipsis when truncated).
- `action_id`, if provided, is appended in parentheses.

Examples:

- `[ALERT][guardrail_refusal] LAUNCH refused — CAPI not green (a8e1...UUID)`
- `[ALERT][email_pipeline_failure] Resend API key missing on Edge Function deployment`
- `[ALERT][auth_error] Meta CLI exit 3 — system user token expired`

## Response — success

```json
{
  "status": "ok",
  "resend_message_id": "<Resend's id>",
  "alert_kind": "<echoed from input>",
  "subject": "<the final subject line that went out>"
}
```

## Response — failure

```json
{ "status": "failed", "error_kind": "...", "notes": "..." }
```

| `error_kind` | HTTP status | Trigger |
|--------------|-------------|---------|
| `payload_validation` | 400 | Malformed JSON, missing required top-level field, non-POST method, invalid `summary` / `context` shape. |
| `missing_recipient_email` | 400 | `recipient_email` empty. The orchestrator must pre-fetch per D-025 — this function refuses to invent one. |
| `unknown_alert_kind` | 400 | `alert_kind` not in the V1 closed enum. |
| `resend_not_configured` | 502 | `RESEND_API_KEY` env var is empty. Operator must wire Resend before the alert channel works. |
| `resend_api_error` | 502 | Resend returned non-2xx, or the `fetch` threw. |
| `internal_error` | 500 | Unhandled exception. |

## Environment variables

| Var | Required | Purpose |
|-----|----------|---------|
| `RESEND_API_KEY` | yes | Resend account API key. Shared with `send_approval_email`. Operator homework — wires up after Phase 0.19. |
| `DEFAULT_FROM_EMAIL` | recommended | `From:` address. Defaults to `approvals@example.invalid`. Same env var as `send_approval_email` so alerts come from the same domain and DNS/SPF/DKIM/DMARC pass once across both channels. |

Note: this function **deliberately does NOT read `EMAIL_SIGNING_SECRET`**.
Alerts have no signed URLs.

## Best-effort dispatch — the architectural call

The orchestrator's halt-site curl uses `|| true` so a failure to deliver this
alert does NOT cascade into a fresh halt. This is a deliberate design choice:

- **Avoid feedback loops.** If the alert channel itself is broken (Resend
  down, DNS misconfigured), surfacing that as a second halt would create
  an alert-about-the-alert-channel loop with no human-actionable signal.
- **The original halt is the ground truth.** The operator sees the original
  halt in their terminal regardless of whether the alert was delivered.
  The alert is the out-of-band page — useful when the operator is not
  watching the terminal, but not load-bearing.
- **Deterministic refusal makes the swallowing safe.** This function returns
  structured `error_kind` values for every failure mode; the orchestrator
  can log the failure cleanly without surfacing it as a new halt.

## Smoke-test curl

```bash
curl -fsS -X POST "$SEND_ALERT_EMAIL_URL" \
  -H 'Content-Type: application/json' \
  -d '{
    "business_id": "00000000-0000-0000-0000-000000000000",
    "recipient_email": "you@example.com",
    "alert_kind": "guardrail_refusal",
    "summary": "Smoke test from session 11",
    "context": {"reason": "test"}
  }'
```

Without `RESEND_API_KEY` configured, the function returns
`error_kind='resend_not_configured'` deterministically — that is itself a
valid smoke-test signal (the validation logic upstream passed; only the
delivery step refused).

Real Resend delivery requires `RESEND_API_KEY` plus DNS setup for the From:
domain (CLIENT_ONBOARDING.md §0.19 — operator homework).

## Provenance

Lands 2026-05-12 (session 11) under PLAN.md Phase 5.7. No persisted schema
(alerts are not stored; the orchestrator's halt log is the audit trail).
Consumer: `.claude/commands/run-pipeline.md` — multiple halt sites in Steps
7a, 8a, 8c, and the Halt-conditions section.
