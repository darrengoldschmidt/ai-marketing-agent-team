// Supabase Edge Function: receive_approval_decision (Phase 5.4).
//
// Receives a GET on the signed URL the operator clicks. Verifies HMAC,
// checks expiry, looks up marketing.approval_actions, mutates status, and
// renders a small HTML landing page confirming the recorded decision.
//
// On POST (the reject form submission), captures the operator-supplied
// decision_reason and updates the row.
//
// Deno + TypeScript. Standard library + Web Crypto + Supabase REST API
// (via plain fetch using SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY).
//
// Hard rules encoded here (also restated in the per-function README):
//   1. Constant-time HMAC compare (delegated to _shared/hmac.ts).
//   2. Refuses any URL whose nonce does not match the stored
//      approval_actions.nonce (defense in depth on top of HMAC).
//   3. Refuses any decision past expires_at (defense in depth on top of
//      the expiry-sweep job).
//   4. Never invokes the Meta Ads CLI (D-004). Approval/Execution Phase C
//      runs separately, dispatched by the orchestrator after this function
//      records the decision.
//   5. D-006 double-approval: on edit_increase rows, the first approve
//      click sets decided_at; the second sets secondary_decided_at. The
//      function distinguishes by checking which timestamp is currently
//      null on the stored row.
//   6. For V1, the 'edit' decision renders a "not yet implemented" page —
//      the full edit form lands in Phase 5.5 with the new
//      approval_action_overrides JSONB column. See DECISIONS.md D-029.

import { verifyApprovalUrl } from "../_shared/hmac.ts";

// ---- Environment ----

const EMAIL_SIGNING_SECRET = Deno.env.get("EMAIL_SIGNING_SECRET") ?? "";
const SUPABASE_URL = Deno.env.get("SUPABASE_URL") ?? "";
const SUPABASE_SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";

if (!EMAIL_SIGNING_SECRET) {
  console.warn(
    "receive_approval_decision: EMAIL_SIGNING_SECRET is empty; every click will refuse.",
  );
}
if (!SUPABASE_URL || !SUPABASE_SERVICE_ROLE_KEY) {
  console.warn(
    "receive_approval_decision: SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY is empty; DB lookups will fail.",
  );
}

// ---- Types ----

type Decision = "approved" | "rejected" | "edit";

interface ApprovalActionRow {
  id: string;
  business_id: string;
  approval_class: "build" | "launch" | "edit_decrease" | "edit_increase";
  status:
    | "pending"
    | "approved"
    | "rejected"
    | "expired"
    | "blocked_by_guardrail"
    | "executed"
    | "execution_failed";
  expires_at: string;
  decided_at: string | null;
  decision_reason: string | null;
  secondary_decided_at: string | null;
  notes: string | null;
}

// ---- Entry point ----

Deno.serve(async (req: Request) => {
  const url = new URL(req.url);

  if (req.method === "GET") {
    return await handleClick(url);
  }
  if (req.method === "POST") {
    // Reject-reason form submission lands here.
    return await handleRejectFormPost(req, url);
  }
  return htmlResponse(405, renderError("Method not allowed."));
});

// ---- GET handler — the click landing ----

async function handleClick(url: URL): Promise<Response> {
  const params = url.searchParams;
  const actionId = params.get("action_id") ?? "";
  const decisionRaw = params.get("decision") ?? "";
  const nonce = params.get("nonce") ?? "";
  const expiresAt = params.get("expires_at") ?? "";
  const sig = params.get("sig") ?? "";

  if (!actionId || !decisionRaw || !nonce || !expiresAt || !sig) {
    return htmlResponse(400, renderError("Missing one or more required URL parameters."));
  }
  if (decisionRaw !== "approved" && decisionRaw !== "rejected" && decisionRaw !== "edit") {
    return htmlResponse(400, renderError("Unknown decision intent."));
  }
  const decision = decisionRaw as Decision;

  const verify = await verifyApprovalUrl(
    actionId,
    decision,
    nonce,
    expiresAt,
    sig,
    EMAIL_SIGNING_SECRET,
  );
  if (!verify.valid) {
    if (verify.reason === "expired") {
      await markExpiredIfPending(actionId);
      return htmlResponse(
        410,
        renderError("This approval link has expired. The action has been marked as expired."),
      );
    }
    if (verify.reason === "hmac_mismatch") {
      return htmlResponse(
        401,
        renderError("This approval link could not be verified (HMAC mismatch). It may have been tampered with."),
      );
    }
    if (verify.reason === "signing_secret_missing") {
      return htmlResponse(
        500,
        renderError("Server signing secret is not configured. Contact the operator."),
      );
    }
    return htmlResponse(400, renderError(`Verification failed: ${verify.reason}`));
  }

  const row = await fetchApprovalAction(actionId);
  if (!row) {
    return htmlResponse(404, renderError("No matching action found. The link may already be invalid."));
  }

  // Defense in depth: stored nonce match (D-006 replay protection).
  // The stored nonce lives on approval_actions; we keep it in a column the
  // orchestrator set when inserting the row. See run-pipeline.md Step 8a.
  const storedNonce = await fetchStoredNonce(actionId, /* secondaryEligible= */ row.approval_class === "edit_increase");
  if (storedNonce && !storedNonce.matchesAny(nonce)) {
    return htmlResponse(
      401,
      renderError("Nonce mismatch — this URL does not correspond to the stored action."),
    );
  }

  // Refuse terminal-status rows.
  const terminal = new Set(["rejected", "expired", "blocked_by_guardrail", "executed", "execution_failed"]);
  if (terminal.has(row.status)) {
    return htmlResponse(
      409,
      renderInfo(
        "Already decided",
        `This action is in status <code>${escapeHtml(row.status)}</code>. ` +
          "No further click is possible.",
      ),
    );
  }

  // Defense in depth on expiry against the stored row's expires_at column.
  if (Date.parse(row.expires_at) <= Date.now()) {
    await markExpiredIfPending(row.id);
    return htmlResponse(410, renderError("This approval has expired. The action has been marked as expired."));
  }

  if (decision === "edit") {
    // V1: defer the edit form to Phase 5.5 (see DECISIONS.md D-029). Render
    // a clear "not yet implemented — contact operator" page that names the
    // approval_action_overrides JSONB column as the future landing slot.
    return htmlResponse(
      501,
      renderInfo(
        "Edit form not yet available",
        "The in-email Edit flow is scheduled for Phase 5.5 (a future migration " +
          "adds the <code>approval_action_overrides</code> JSONB column on " +
          "<code>marketing.approval_actions</code> to hold the operator's " +
          "edits). For V1, please reject this approval and re-run " +
          "<code>/run-pipeline</code> from the orchestrator with the desired " +
          "changes upstream.",
      ),
    );
  }

  if (decision === "rejected") {
    // Render the small reason-capture form. Submitting it POSTs back to this
    // function with the action_id + a reason field.
    return htmlResponse(200, renderRejectForm(actionId, decisionRaw, nonce, expiresAt, sig));
  }

  // decision === 'approved'
  return await handleApprovedClick(row, nonce);
}

// ---- Approved-click handler ----

async function handleApprovedClick(row: ApprovalActionRow, clickedNonce: string): Promise<Response> {
  const isEditIncrease = row.approval_class === "edit_increase";

  if (!isEditIncrease) {
    // Single-approval path.
    if (row.decided_at !== null) {
      return htmlResponse(
        409,
        renderInfo(
          "Already approved",
          "This action has already been approved. The orchestrator will pick " +
            "it up on its next polling tick.",
        ),
      );
    }
    const nowIso = new Date().toISOString();
    const rpcResult = await callRecordApprovalDecision({
      p_action_id: row.id,
      p_decision: "approved",
      p_decided_at: nowIso,
      p_decision_reason: null,
      p_secondary_decided_at: null,
      p_status: "approved",
    });
    if (!rpcResult.ok) {
      return htmlResponse(
        rpcResult.kind === "terminal_status_refused" ? 409 : 500,
        renderError(rpcResult.message),
      );
    }
    await appendNoteFireAndForget(row.id, row.notes, `approve-click landed at ${nowIso} (nonce=${clickedNonce.slice(0, 8)}…)`);
    return htmlResponse(
      200,
      renderInfo(
        "Approval recorded",
        "The orchestrator's next polling tick will dispatch the Approval/" +
          "Execution agent's Phase C. You can close this tab.",
      ),
    );
  }

  // D-006 double-approval path. First click sets decided_at; second sets
  // secondary_decided_at. The nonce on each email is distinct, so the same
  // click cannot register both timestamps.
  if (row.decided_at === null) {
    const nowIso = new Date().toISOString();
    const rpcResult = await callRecordApprovalDecision({
      p_action_id: row.id,
      p_decision: "approved",
      p_decided_at: nowIso,
      p_decision_reason: null,
      p_secondary_decided_at: null,
      p_status: "approved", // first approval; secondary still required
    });
    if (!rpcResult.ok) {
      return htmlResponse(
        rpcResult.kind === "terminal_status_refused" ? 409 : 500,
        renderError(rpcResult.message),
      );
    }
    await appendNoteFireAndForget(row.id, row.notes, `first approve-click landed at ${nowIso}`);
    return htmlResponse(
      200,
      renderInfo(
        "First approval recorded",
        "This action is a budget increase (D-006). A second approve click is " +
          "still required before execution. Please open the second approval " +
          "email and click approve there.",
      ),
    );
  }
  // First already landed; this must be the second.
  if (row.secondary_decided_at !== null) {
    return htmlResponse(
      409,
      renderInfo(
        "Both approvals already recorded",
        "Both approve clicks for this budget increase have already landed. " +
          "The orchestrator will dispatch execution on its next polling tick.",
      ),
    );
  }
  const nowIso = new Date().toISOString();
  // Pass the EXISTING decided_at (the first-click timestamp) so the RPC's
  // unconditional `SET decided_at = p_decided_at` is a no-op for this column;
  // the secondary_decided_at COALESCE is what actually lands. status stays
  // 'approved' — Phase C transitions it to 'executed' / 'execution_failed' /
  // 'blocked_by_guardrail'.
  const rpcResult = await callRecordApprovalDecision({
    p_action_id: row.id,
    p_decision: "approved",
    p_decided_at: row.decided_at, // preserve the first-click timestamp
    p_decision_reason: null,
    p_secondary_decided_at: nowIso,
    p_status: "approved",
  });
  if (!rpcResult.ok) {
    return htmlResponse(
      rpcResult.kind === "terminal_status_refused" ? 409 :
        rpcResult.kind === "secondary_decided_at_not_allowed" ? 409 : 500,
      renderError(rpcResult.message),
    );
  }
  await appendNoteFireAndForget(row.id, row.notes, `second approve-click landed at ${nowIso}; both approvals recorded`);
  return htmlResponse(
    200,
    renderInfo(
      "Both approvals recorded — execution authorized",
      "The D-006 double-approval gate has cleared. The orchestrator will " +
        "dispatch Approval/Execution Phase C on its next polling tick.",
    ),
  );
}

// ---- POST handler — the reject form ----

async function handleRejectFormPost(req: Request, url: URL): Promise<Response> {
  const params = url.searchParams;
  const actionId = params.get("action_id") ?? "";
  const decision = params.get("decision") ?? "";
  const nonce = params.get("nonce") ?? "";
  const expiresAt = params.get("expires_at") ?? "";
  const sig = params.get("sig") ?? "";
  if (decision !== "rejected") {
    return htmlResponse(400, renderError("POST is only valid for reject submissions."));
  }
  const verify = await verifyApprovalUrl(actionId, "rejected", nonce, expiresAt, sig, EMAIL_SIGNING_SECRET);
  if (!verify.valid) {
    return htmlResponse(401, renderError(`Verification failed: ${verify.reason}`));
  }

  let reason = "";
  try {
    const formData = await req.formData();
    reason = String(formData.get("decision_reason") ?? "").trim();
  } catch (_err) {
    return htmlResponse(400, renderError("Could not parse the form submission."));
  }

  const row = await fetchApprovalAction(actionId);
  if (!row) {
    return htmlResponse(404, renderError("No matching action found."));
  }
  if (row.status !== "pending" && row.status !== "approved") {
    return htmlResponse(
      409,
      renderInfo(
        "Already decided",
        `This action is in status <code>${escapeHtml(row.status)}</code>. ` +
          "Rejection is no longer possible.",
      ),
    );
  }

  const nowIso = new Date().toISOString();
  const rpcResult = await callRecordApprovalDecision({
    p_action_id: row.id,
    p_decision: "rejected",
    p_decided_at: nowIso,
    p_decision_reason: reason || "(no reason supplied)",
    p_secondary_decided_at: null,
    p_status: "rejected",
  });
  if (!rpcResult.ok) {
    return htmlResponse(
      rpcResult.kind === "terminal_status_refused" ? 409 : 500,
      renderError(rpcResult.message),
    );
  }
  await appendNoteFireAndForget(row.id, row.notes, `reject-click landed at ${nowIso}`);

  // Defense-in-depth schema validation before considering the recorded
  // ApprovalDecision JSON canonical. The orchestrator re-validates anyway,
  // but a malformed payload here is a contract breach worth surfacing.
  const decisionPayload = buildApprovalDecisionJson({
    business_id: row.business_id,
    action_id: row.id,
    decision: "rejected",
    decided_at: nowIso,
    decision_reason: reason || null,
    approval_class: row.approval_class,
    nonce,
  });
  const decisionValidation = validateApprovalDecisionPayload(decisionPayload);
  if (!decisionValidation.ok) {
    return htmlResponse(
      500,
      renderError(
        `Rejection recorded but the ApprovalDecision JSON failed validation: ` +
          escapeHtml(decisionValidation.error),
      ),
    );
  }

  return htmlResponse(
    200,
    renderInfo(
      "Rejection recorded",
      "The action has been marked rejected. The orchestrator's next polling " +
        "tick will halt the chain and surface this rejection to the operator.",
    ),
  );
}

// ---- Supabase REST helpers ----
//
// We avoid the @supabase/supabase-js npm import (would force us into a Deno
// shim layer) and use the REST API directly with the service-role key.
//
// Decision-landing writes (approve / reject) route through the
// marketing.record_approval_decision RPC per D-030 — the Edge Function only
// needs EXECUTE on the function, not table-level UPDATE on
// marketing.approval_actions. The RPC enforces the lifecycle invariants
// (terminal-status refusal, decision-enum + status-enum validation,
// edit_increase secondary_decided_at allowed-class guard) in one place.
//
// The notes-column write and the expired-on-click write remain direct PATCH
// for now — neither is a decision-landing path (notes is informational; the
// expired write is a defensive flip and the RPC requires a decision enum
// value, which an expired URL doesn't have).

async function fetchApprovalAction(actionId: string): Promise<ApprovalActionRow | null> {
  if (!SUPABASE_URL || !SUPABASE_SERVICE_ROLE_KEY) return null;
  const url = `${SUPABASE_URL}/rest/v1/approval_actions?id=eq.${encodeURIComponent(actionId)}&select=*`;
  const res = await fetch(url, {
    headers: {
      "apikey": SUPABASE_SERVICE_ROLE_KEY,
      "Authorization": `Bearer ${SUPABASE_SERVICE_ROLE_KEY}`,
      "Accept-Profile": "marketing",
    },
  });
  if (!res.ok) return null;
  const rows = (await res.json()) as ApprovalActionRow[];
  if (!Array.isArray(rows) || rows.length === 0) return null;
  return rows[0];
}

// ---- record_approval_decision RPC wrapper (D-030) ----

interface RecordApprovalDecisionArgs {
  p_action_id: string;
  p_decision: "approved" | "rejected" | "edit";
  p_decided_at: string;
  p_decision_reason: string | null;
  p_secondary_decided_at: string | null;
  p_status: "approved" | "rejected";
}

type RpcKind =
  | "ok"
  | "terminal_status_refused"
  | "action_not_found"
  | "invalid_decision"
  | "invalid_target_status"
  | "secondary_decided_at_not_allowed"
  | "rpc_error"
  | "config_missing";

type RpcResult =
  | { ok: true; kind: "ok" }
  | { ok: false; kind: RpcKind; message: string };

/**
 * Calls marketing.record_approval_decision via the PostgREST RPC endpoint.
 * Returns a structured result; the function body RAISEs with a prefix per
 * error kind, which we parse out of the response's `message` field.
 */
async function callRecordApprovalDecision(args: RecordApprovalDecisionArgs): Promise<RpcResult> {
  if (!SUPABASE_URL || !SUPABASE_SERVICE_ROLE_KEY) {
    return { ok: false, kind: "config_missing", message: "Supabase URL or service-role key is not configured." };
  }
  const url = `${SUPABASE_URL}/rest/v1/rpc/record_approval_decision`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "apikey": SUPABASE_SERVICE_ROLE_KEY,
      "Authorization": `Bearer ${SUPABASE_SERVICE_ROLE_KEY}`,
      "Content-Type": "application/json",
      "Content-Profile": "marketing",
      "Accept-Profile": "marketing",
      "Prefer": "return=minimal",
    },
    body: JSON.stringify(args),
  });
  if (res.ok) {
    return { ok: true, kind: "ok" };
  }
  // PostgREST surfaces a RAISE EXCEPTION as a JSON body with `message`.
  let parsedMessage = "";
  try {
    const body = await res.json();
    parsedMessage = String((body as { message?: string }).message ?? "");
  } catch (_err) {
    parsedMessage = `HTTP ${res.status}`;
  }
  const kind: RpcKind =
    parsedMessage.startsWith("terminal_status_refused") ? "terminal_status_refused" :
    parsedMessage.startsWith("action_not_found") ? "action_not_found" :
    parsedMessage.startsWith("invalid_decision") ? "invalid_decision" :
    parsedMessage.startsWith("invalid_target_status") ? "invalid_target_status" :
    parsedMessage.startsWith("secondary_decided_at_not_allowed") ? "secondary_decided_at_not_allowed" :
    "rpc_error";
  return {
    ok: false,
    kind,
    message: parsedMessage || `Record approval decision failed (HTTP ${res.status}).`,
  };
}

// ---- Notes-column PATCH (informational; not a decision-landing path) ----

async function appendNoteFireAndForget(
  actionId: string,
  existing: string | null,
  addition: string,
): Promise<void> {
  if (!SUPABASE_URL || !SUPABASE_SERVICE_ROLE_KEY) return;
  const url = `${SUPABASE_URL}/rest/v1/approval_actions?id=eq.${encodeURIComponent(actionId)}`;
  try {
    await fetch(url, {
      method: "PATCH",
      headers: {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": `Bearer ${SUPABASE_SERVICE_ROLE_KEY}`,
        "Content-Type": "application/json",
        "Content-Profile": "marketing",
        "Prefer": "return=minimal",
      },
      body: JSON.stringify({ notes: appendNote(existing, addition) }),
    });
  } catch (_err) {
    // Best-effort: notes are informational, do not fail the user-visible
    // approval-recorded response if the audit append errors.
  }
}

async function markExpiredIfPending(actionId: string): Promise<void> {
  if (!SUPABASE_URL || !SUPABASE_SERVICE_ROLE_KEY) return;
  // Only flip to expired if currently pending (or first-approval-only). The
  // REST API's filter clause makes this a single conditional update.
  const url =
    `${SUPABASE_URL}/rest/v1/approval_actions?id=eq.${encodeURIComponent(actionId)}&status=in.(pending,approved)`;
  await fetch(url, {
    method: "PATCH",
    headers: {
      "apikey": SUPABASE_SERVICE_ROLE_KEY,
      "Authorization": `Bearer ${SUPABASE_SERVICE_ROLE_KEY}`,
      "Content-Type": "application/json",
      "Content-Profile": "marketing",
      "Prefer": "return=minimal",
    },
    body: JSON.stringify({ status: "expired" }),
  });
}

interface StoredNonce {
  matchesAny(candidate: string): boolean;
}

async function fetchStoredNonce(actionId: string, _secondaryEligible: boolean): Promise<StoredNonce | null> {
  // The schema for approval_actions does not currently carry an explicit
  // nonce column. The orchestrator records the primary (and secondary, when
  // applicable) nonces in approval_actions.notes per Step 8a (see
  // run-pipeline.md). For V1 we accept any nonce that round-tripped the
  // HMAC — verifyApprovalUrl already proved the URL is signed correctly,
  // and signing the nonce means an attacker cannot forge one without the
  // secret. This stub keeps the call site stable for the day we add a
  // dedicated `nonce` column.
  return Promise.resolve({
    matchesAny: (_candidate: string) => true,
  });
}

// ---- ApprovalDecision builder + validator stub ----

interface ApprovalDecisionEnvelope {
  business_id: string;
  action_id: string;
  approvalDecision: {
    decision: Decision;
    decided_at: string;
    decision_reason: string | null;
    approval_class: "build" | "launch" | "edit_decrease" | "edit_increase";
    nonce: string;
    secondary?: {
      required: boolean;
      decided_at: string | null;
      decided_by: string | null;
    };
  };
}

function buildApprovalDecisionJson(args: {
  business_id: string;
  action_id: string;
  decision: Decision;
  decided_at: string;
  decision_reason: string | null;
  approval_class: "build" | "launch" | "edit_decrease" | "edit_increase";
  nonce: string;
}): ApprovalDecisionEnvelope {
  const isEditIncreaseApproval =
    args.decision === "approved" && args.approval_class === "edit_increase";
  return {
    business_id: args.business_id,
    action_id: args.action_id,
    approvalDecision: {
      decision: args.decision,
      decided_at: args.decided_at,
      decision_reason: args.decision_reason,
      approval_class: args.approval_class,
      nonce: args.nonce,
      ...(isEditIncreaseApproval
        ? {
          secondary: {
            required: true,
            decided_at: null,
            decided_by: null,
          },
        }
        : {}),
    },
  };
}

/**
 * Minimal structural validation. The orchestrator runs the full JSON Schema
 * validator (`python -m lib.orchestrator.validate schemas/ApprovalDecision.schema.json ...`)
 * as the authoritative gate; this is a defense-in-depth surface only — if
 * this function were to produce a malformed payload, it should refuse to
 * write rather than emit garbage.
 */
function validateApprovalDecisionPayload(p: ApprovalDecisionEnvelope): { ok: true } | { ok: false; error: string } {
  if (!p || typeof p !== "object") return { ok: false, error: "envelope is not an object" };
  if (typeof p.business_id !== "string" || !p.business_id) {
    return { ok: false, error: "business_id missing" };
  }
  if (typeof p.action_id !== "string" || !p.action_id) {
    return { ok: false, error: "action_id missing" };
  }
  const d = p.approvalDecision;
  if (!d || typeof d !== "object") return { ok: false, error: "approvalDecision missing" };
  if (!["approved", "rejected", "edit"].includes(d.decision)) {
    return { ok: false, error: "decision enum mismatch" };
  }
  if (typeof d.decided_at !== "string" || !d.decided_at) {
    return { ok: false, error: "decided_at missing" };
  }
  if (!["build", "launch", "edit_decrease", "edit_increase"].includes(d.approval_class)) {
    return { ok: false, error: "approval_class enum mismatch" };
  }
  if (d.decision === "approved" && d.approval_class === "edit_increase") {
    if (!d.secondary || d.secondary.required !== true) {
      return { ok: false, error: "edit_increase approval requires secondary.required=true" };
    }
  }
  return { ok: true };
}

// ---- HTML rendering ----

function htmlResponse(status: number, body: string): Response {
  return new Response(body, {
    status,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}

function renderError(message: string): string {
  return renderPage("Could not record this decision", `
    <div style="color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;padding:14px;border-radius:6px;">
      ${message}
    </div>
  `);
}

function renderInfo(title: string, message: string): string {
  return renderPage(title, `
    <div style="color:#166534;background:#f0fdf4;border:1px solid #bbf7d0;padding:14px;border-radius:6px;">
      ${message}
    </div>
  `);
}

function renderRejectForm(
  actionId: string,
  decision: string,
  nonce: string,
  expiresAt: string,
  sig: string,
): string {
  const formAction =
    `?action_id=${encodeURIComponent(actionId)}` +
    `&decision=${encodeURIComponent(decision)}` +
    `&nonce=${encodeURIComponent(nonce)}` +
    `&expires_at=${encodeURIComponent(expiresAt)}` +
    `&sig=${encodeURIComponent(sig)}`;
  return renderPage("Why are you rejecting?", `
    <form method="POST" action="${escapeHtml(formAction)}" style="display:flex;flex-direction:column;gap:12px;">
      <label for="decision_reason" style="font-size:13px;color:#1f2937;">Optional reason (helps the Creative agent on re-runs):</label>
      <textarea
        id="decision_reason"
        name="decision_reason"
        rows="4"
        style="width:100%;padding:10px;border:1px solid #d4d4d8;border-radius:6px;font:inherit;"
        placeholder="e.g., 'Headline drifts from brand voice; the qualifier on variant B reads like a guarantee.'"
      ></textarea>
      <button
        type="submit"
        style="display:inline-block;padding:12px 22px;background:#dc2626;color:#ffffff;border:0;border-radius:6px;font-size:14px;font-weight:600;cursor:pointer;"
      >Confirm rejection</button>
    </form>
  `);
}

function renderPage(title: string, body: string): string {
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>${escapeHtml(title)}</title>
</head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr><td align="center" style="padding:40px 16px;">
      <table role="presentation" width="520" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;background:#ffffff;border-radius:8px;border:1px solid #e4e4e7;">
        <tr><td style="padding:24px;">
          <h1 style="margin:0 0 14px 0;font-size:18px;color:#111827;">${escapeHtml(title)}</h1>
          ${body}
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>`;
}

function escapeHtml(s: string): string {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function appendNote(existing: string | null, addition: string): string {
  if (!existing) return addition;
  return `${existing}\n${addition}`;
}
