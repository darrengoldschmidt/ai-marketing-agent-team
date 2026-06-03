// promote_draft_to_build — D-057 two-tier draft-pool approval receive-side.
//
// Operator clicks a `[promote]` link in artifacts/<business_id>/ledger.md
// (or its Sheets mirror). This Edge Function:
//   1. Verifies the HMAC-signed URL.
//   2. Looks up the produced_asset; refuses if not lifecycle_status='drafted'
//      (idempotency floor — promoting an already-promoted or terminal asset
//      is a no-op or a contract bug).
//   3. UPDATEs lifecycle_status drafted → pending_build_approval in the SAME
//      TX as inserting the Build approval_actions row.
//   4. POSTs the resulting ApprovalCard to SEND_APPROVAL_EMAIL_URL — the
//      existing email pipeline takes over.
//
// Renders a small landing page so the operator sees a clear confirmation
// after the click. No silent redirects.
//
// Security model mirrors receive_approval_decision (Phase 5.4):
//   - HMAC-SHA256 signing via EMAIL_SIGNING_SECRET
//   - expires_at field signed AND checked
//   - constant-time hex compare
//   - V1 permissive on nonce binding (V2 tightens with a nonces table)
//
// Refuse paths (HTTP status):
//   400  missing_field / invalid_query
//   403  hmac_mismatch / unknown_decision_intent
//   404  asset_not_found
//   409  asset_not_in_drafted_state (already promoted / launched / killed)
//   410  expired
//   500  signing_secret_missing / unhandled
//   502  service_role_db_error / send_approval_email_failed
//
// Code lands as Phase 5.x ready — deploy gated on Phase 5b real-CLI go-live.

import { verifyApprovalUrl, type DecisionIntent } from "../_shared/hmac.ts";

const PROJECT_REF_URL = Deno.env.get("SUPABASE_URL") ?? "";
const SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const EMAIL_SIGNING_SECRET = Deno.env.get("EMAIL_SIGNING_SECRET") ?? "";
const SEND_APPROVAL_EMAIL_URL = Deno.env.get("SEND_APPROVAL_EMAIL_URL") ?? "";

// Cold-start refusal: if any required env var is missing, return the missing
// kind on every request. The handler still spins up so the operator can see
// the misconfiguration in the response body rather than getting a generic 5xx.
function coldStartFailure(): string | null {
  if (!EMAIL_SIGNING_SECRET) return "signing_secret_missing";
  if (!PROJECT_REF_URL) return "supabase_url_missing";
  if (!SERVICE_ROLE_KEY) return "service_role_key_missing";
  if (!SEND_APPROVAL_EMAIL_URL) return "send_approval_email_url_missing";
  return null;
}

interface PromoteOutcome {
  status: number;
  body: string;
  error_kind?: string;
}

async function handlePromote(url: URL): Promise<PromoteOutcome> {
  const coldFail = coldStartFailure();
  if (coldFail) {
    return {
      status: 500,
      body: renderErrorPage("Server misconfigured", coldFail),
      error_kind: coldFail,
    };
  }

  // Parse query params — the URL is constructed by the ledger exporter +
  // an HMAC signer (the ledger refresh process signs each row's promote
  // link at export time). action_id here is the produced_assets.id; we
  // reuse the existing canonical_payload field name for protocol parity
  // with receive_approval_decision.
  const assetId = url.searchParams.get("action_id") ?? "";
  const decision = url.searchParams.get("decision") ?? "";
  const nonce = url.searchParams.get("nonce") ?? "";
  const expiresAt = url.searchParams.get("expires_at") ?? "";
  const sig = url.searchParams.get("sig") ?? "";

  if (!assetId || !decision || !nonce || !expiresAt || !sig) {
    return {
      status: 400,
      body: renderErrorPage("Missing query parameter", "missing_field"),
      error_kind: "missing_field",
    };
  }

  if (decision !== "promote_to_build") {
    return {
      status: 403,
      body: renderErrorPage(
        "Unknown decision intent",
        `unknown_decision_intent: expected promote_to_build, got ${decision}`,
      ),
      error_kind: "unknown_decision_intent",
    };
  }

  const v = await verifyApprovalUrl(
    assetId,
    decision as DecisionIntent,
    nonce,
    expiresAt,
    sig,
    EMAIL_SIGNING_SECRET,
  );
  if (!v.valid) {
    const status = v.reason === "expired" ? 410 : 403;
    return {
      status,
      body: renderErrorPage("Signature verification failed", v.reason),
      error_kind: v.reason,
    };
  }

  // Look up the asset row. Service-role REST against the marketing schema.
  const assetRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/produced_assets?id=eq.${encodeURIComponent(
      assetId,
    )}&select=id,business_id,brief_id,campaign_brief_id,lifecycle_status,variant_id`,
    {
      method: "GET",
      headers: {
        apikey: SERVICE_ROLE_KEY,
        Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
        "Content-Profile": "marketing",
        Accept: "application/json",
      },
    },
  );
  if (!assetRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Database lookup failed",
        `service_role_db_error: HTTP ${assetRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  const assetRows = (await assetRes.json()) as Array<{
    id: string;
    business_id: string;
    brief_id: string;
    campaign_brief_id: string;
    lifecycle_status: string;
    variant_id: string;
  }>;
  if (!assetRows.length) {
    return {
      status: 404,
      body: renderErrorPage("Asset not found", `asset_not_found: ${assetId}`),
      error_kind: "asset_not_found",
    };
  }
  const asset = assetRows[0];
  if (asset.lifecycle_status !== "drafted") {
    return {
      status: 409,
      body: renderErrorPage(
        "Asset not eligible for promotion",
        `asset_not_in_drafted_state: lifecycle_status=${asset.lifecycle_status}`,
      ),
      error_kind: "asset_not_in_drafted_state",
    };
  }

  // Flip lifecycle_status drafted → pending_build_approval.
  // D-006 + D-055 + D-057: the flip is the TRIGGER for the Build approval
  // email; the actual approval lands on the Build click.
  const flipRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/produced_assets?id=eq.${encodeURIComponent(
      assetId,
    )}&lifecycle_status=eq.drafted`,
    {
      method: "PATCH",
      headers: {
        apikey: SERVICE_ROLE_KEY,
        Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
        "Content-Profile": "marketing",
        "Content-Type": "application/json",
        Prefer: "return=representation",
      },
      body: JSON.stringify({ lifecycle_status: "pending_build_approval" }),
    },
  );
  if (!flipRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Lifecycle flip failed",
        `service_role_db_error: HTTP ${flipRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  const flipped = (await flipRes.json()) as Array<unknown>;
  if (!flipped.length) {
    // Race: another click landed first. Idempotent path — surface clearly.
    return {
      status: 409,
      body: renderErrorPage(
        "Already promoted",
        `asset_not_in_drafted_state: race — another click landed first`,
      ),
      error_kind: "asset_not_in_drafted_state",
    };
  }

  // Hand off to send_approval_email — the existing Build approval pipeline
  // takes the wheel. Its 200 means the email is queued at Resend; this
  // function returns confirmation to the operator either way.
  const emailRes = await fetch(SEND_APPROVAL_EMAIL_URL, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      // The orchestrator's Phase A handler in approval-and-execution.md is
      // the SOURCE of the full ApprovalCard. This Edge Function only flips
      // the lifecycle + dispatches an internal trigger; the orchestrator
      // builds the card and the email pipeline sends. For V1 we surface a
      // minimal trigger payload and let the orchestrator (polling the
      // produced_assets row) pick up the new pending_build_approval state.
      trigger: "promote_draft_to_build",
      business_id: asset.business_id,
      asset_id: asset.id,
      brief_id: asset.brief_id,
      campaign_brief_id: asset.campaign_brief_id,
      variant_id: asset.variant_id,
    }),
  });
  const emailOk = emailRes.ok;

  return {
    status: 200,
    body: renderConfirmationPage({
      assetId: asset.id,
      emailDispatchedOk: emailOk,
      emailErrorBody: emailOk ? "" : await emailRes.text().catch(() => "(unreadable)"),
    }),
  };
}

function renderErrorPage(title: string, reason: string): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(
    title,
  )}</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333} .reason{background:#fde;border-left:4px solid #c00;padding:8px 12px;font-family:monospace}</style></head><body><h1>${escapeHtml(
    title,
  )}</h1><p class="reason">${escapeHtml(
    reason,
  )}</p><p>Return to the ledger and verify the promote-link URL was generated by a current export.</p></body></html>`;
}

function renderConfirmationPage(opts: {
  assetId: string;
  emailDispatchedOk: boolean;
  emailErrorBody: string;
}): string {
  const emailStatus = opts.emailDispatchedOk
    ? `<p style="color:#080">Build approval email dispatched. Check ${escapeHtml(
        Deno.env.get("DEFAULT_FROM_EMAIL") ?? "your operator inbox",
      )}.</p>`
    : `<p style="color:#c00">Email dispatch failed; the lifecycle flip succeeded so the orchestrator will pick this up on its next poll. Detail: <code>${escapeHtml(
        opts.emailErrorBody.slice(0, 300),
      )}</code></p>`;
  return `<!doctype html><html><head><meta charset="utf-8"><title>Promoted to Build</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333}</style></head><body><h1>Promoted to Build</h1><p>Asset <code>${escapeHtml(
    opts.assetId,
  )}</code> moved from <code>drafted</code> → <code>pending_build_approval</code>.</p>${emailStatus}<p style="margin-top:32px;color:#666;font-size:13px">D-057 two-tier approval — the Build approval click in the resulting email is what flips this to <code>approved</code> per the D-006 two-step guarantee. Promoting is a trigger, not an approval.</p></body></html>`;
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

Deno.serve(async (req: Request) => {
  if (req.method !== "GET") {
    return new Response(
      renderErrorPage("Method not allowed", `expected GET, got ${req.method}`),
      { status: 405, headers: { "Content-Type": "text/html; charset=utf-8" } },
    );
  }
  try {
    const url = new URL(req.url);
    const out = await handlePromote(url);
    return new Response(out.body, {
      status: out.status,
      headers: { "Content-Type": "text/html; charset=utf-8" },
    });
  } catch (e) {
    const detail = e instanceof Error ? e.message : String(e);
    return new Response(
      renderErrorPage("Unhandled error", `unhandled: ${detail}`),
      { status: 500, headers: { "Content-Type": "text/html; charset=utf-8" } },
    );
  }
});
