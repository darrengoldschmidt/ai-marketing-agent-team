# `supabase/functions/_shared/` — shared Edge Function primitives

Modules used by more than one Edge Function. Kept here so the two Edge
Functions in this directory tree (`send_approval_email` and
`receive_approval_decision`) sign / verify URLs against the same canonical
form — drift between sender and verifier would produce silent HMAC
mismatches that look like attacks.

Deno + TypeScript. Standard library only — no npm imports.

## Files

| File | Purpose |
|------|---------|
| `hmac.ts` | HMAC-SHA256 primitives. `signApprovalUrl`, `verifyApprovalUrl`, `mintNonce`, `canonicalPayload`. |
| `hmac_test.ts` | Smoke test for `hmac.ts`. Six cases (clean round-trip / tampered sig / tampered action_id / tampered decision / expired / empty secret). |

## Canonical signing payload

```
canonicalPayload = action_id || "|" || decision || "|" || nonce || "|" || expires_at
hmac_signature   = HMAC-SHA256(canonicalPayload, EMAIL_SIGNING_SECRET) hex-encoded lowercase
```

The `|` separator prevents two field values from concatenating into a third
by accident (e.g., `action_id="abc", decision="def"` cannot collide with
`action_id="ab", decision="cdef"`).

## Hard rules encoded in this module

1. **Empty signing secret refuses.** `signApprovalUrl` throws; `verifyApprovalUrl`
   returns `{valid: false, reason: "signing_secret_missing"}`. The Edge Function
   wrapper around either must read `EMAIL_SIGNING_SECRET` from env at cold start
   and refuse to serve traffic when missing — this is defense in depth.
2. **Constant-time signature compare.** Manual XOR loop over the hex strings.
   Deno does not currently expose `crypto.timingSafeEqual` on the Edge runtime;
   when it does, replace the body of `constantTimeEqualHex` without changing
   call sites.
3. **HMAC covers every URL field.** action_id, decision, nonce, and expires_at
   are all part of the signed payload. An attacker who tampers with any of
   them gets a `hmac_mismatch` failure.
4. **Expiry is checked here.** `verifyApprovalUrl` returns
   `{valid: false, reason: "expired"}` when `now >= expires_at`. The receiving
   Edge Function does an extra defense-in-depth check against the stored row's
   `expires_at` column — but this module is the first gate.
5. **Decision intent enum-locked.** Only `'approved' | 'rejected' | 'edit'`.
   The TypeScript signature on `signApprovalUrl` and the runtime check in
   `verifyApprovalUrl` both enforce this.

## Running the smoke test

```bash
# From the project root:
deno test supabase/functions/_shared/hmac_test.ts
```

Expected output: 7 passing (6 named cases + 1 bonus assertion on the
canonical-payload shape).

The operator can install Deno via `winget install DenoLand.Deno` on Windows,
`brew install deno` on macOS, or `curl -fsSL https://deno.land/install.sh | sh`
elsewhere — see the Supabase Edge Functions docs for the supported runtime
version. The test does not need network access or the Supabase CLI; it runs
locally against the Web Crypto API that ships in modern Deno.

## What this module never does

- Never reads from the database. The signing/verifying primitives are pure.
  All DB lookups happen in the Edge Function wrappers (`send_approval_email`
  reads nothing; `receive_approval_decision` reads `marketing.approval_actions`
  via the service-role key from env).
- Never invokes the Meta Ads CLI (D-004 still applies — only the
  Approval/Execution agent has that authorization).
- Never queries `marketing.business_profiles` for the recipient email. Per
  D-025 the orchestrator pre-fetches the business row and hands it to the
  email function in the input payload — these primitives do not even see
  the recipient.

## Provenance

Lands 2026-05-12 (session 10) under Phase 5.3–5.4 (the email approval
pipeline). The canonical signing shape is documented in
`schemas/ApprovalCard.schema.json` (the `hmac_signature` field description)
and `.claude/agents/approval-and-execution.md` (Phase A "card emission"
section). Any future change to the payload shape lands here AND in those two
documents in the same commit — schema drift between sender and verifier is
the failure mode this module exists to prevent.
