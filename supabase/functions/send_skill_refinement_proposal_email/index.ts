// send_skill_refinement_proposal_email — D-053 "Skill v2 proposed" send-side.
//
// The orchestrator's mode=skill_refinement Sunday-night cadence picks up
// unprocessed skill_revisions per skill, dispatches the Sonnet subagent via
// the lib/skills/refine.py REFINEMENT_SUBAGENT_CONTRACT, INSERTs the
// proposed v+1 creative_skills row (activated_at=NULL), and calls this
// function to email the operator a side-by-side diff for approval.
//
// On approve click → orchestrator runs lib/skills/refine.apply_refinement_activation
// (multi-statement TX: new version activated_at = now(), prior version
// retired_at = now(), addressed skill_revisions.applied_to_skill_version = N+1
// — all in one BEGIN..COMMIT).
// On reject click → proposed draft stays as draft for audit (or operator-side
// DELETE); prior version remains active; addressed revisions remain
// unprocessed (will surface in the next refinement cycle).
//
// Code lands as Phase 5.x ready — deploy gated on Phase 5b real-CLI go-live.
// The receive_skill_v2_decision endpoint is the next ticket (not in this slice).

import {
  mintNonce,
  signApprovalUrl,
  type DecisionIntent,
} from "../_shared/hmac.ts";

const PROJECT_REF_URL = Deno.env.get("SUPABASE_URL") ?? "";
const SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const EMAIL_SIGNING_SECRET = Deno.env.get("EMAIL_SIGNING_SECRET") ?? "";
const RESEND_API_KEY = Deno.env.get("RESEND_API_KEY") ?? "";
const DEFAULT_FROM_EMAIL = Deno.env.get("DEFAULT_FROM_EMAIL") ??
  "approvals@example.invalid";
const RECEIVE_SKILL_V2_URL = Deno.env.get("RECEIVE_SKILL_V2_URL") ?? "";

// 7-day expiry like activation. Operators may want time to think about a
// refinement before approving.
const EXPIRY_MS = 7 * 24 * 60 * 60 * 1000;

interface InputPayload {
  business_id: string;
  prior_skill_id: string;
  new_skill_id: string;
  addressed_revision_ids: string[];
  change_rationale: string;
  recipient_email: string;
  from_email?: string;
}

interface SendOutcome {
  status: number;
  body: Record<string, unknown>;
  error_kind?: string;
}

async function handleSend(payload: InputPayload): Promise<SendOutcome> {
  if (!RESEND_API_KEY) {
    return { status: 502, body: { error_kind: "resend_not_configured" } };
  }
  if (!EMAIL_SIGNING_SECRET) {
    return { status: 500, body: { error_kind: "signing_secret_missing" } };
  }
  if (!PROJECT_REF_URL || !SERVICE_ROLE_KEY) {
    return { status: 500, body: { error_kind: "supabase_config_missing" } };
  }
  if (!RECEIVE_SKILL_V2_URL) {
    return { status: 500, body: { error_kind: "receive_url_missing" } };
  }

  if (!payload?.prior_skill_id || !payload?.new_skill_id) {
    return { status: 400, body: { error_kind: "missing_skill_ids" } };
  }
  if (!payload?.recipient_email) {
    return { status: 400, body: { error_kind: "missing_recipient_email" } };
  }
  if (!Array.isArray(payload.addressed_revision_ids)) {
    return { status: 400, body: { error_kind: "addressed_revision_ids_must_be_array" } };
  }

  // Fetch both versions for the side-by-side diff
  const [priorRes, newRes] = await Promise.all([
    fetchSkill(payload.prior_skill_id),
    fetchSkill(payload.new_skill_id),
  ]);
  if (!priorRes.ok || !newRes.ok) {
    return {
      status: 502,
      body: { error_kind: "service_role_db_error" },
    };
  }
  const priorRows = (await priorRes.json()) as Array<Skill>;
  const newRows = (await newRes.json()) as Array<Skill>;
  if (!priorRows.length || !newRows.length) {
    return { status: 404, body: { error_kind: "skill_not_found" } };
  }
  const prior = priorRows[0];
  const newVer = newRows[0];

  // Sanity checks: prior must be active (activated_at set, retired_at null);
  // new must be a draft (activated_at null) AND at version = prior.version + 1.
  if (!prior.activated_at || prior.retired_at) {
    return {
      status: 409,
      body: {
        error_kind: "prior_not_active",
        prior_activated_at: prior.activated_at,
        prior_retired_at: prior.retired_at,
      },
    };
  }
  if (newVer.activated_at) {
    return {
      status: 409,
      body: { error_kind: "new_already_active", activated_at: newVer.activated_at },
    };
  }
  if (newVer.version !== prior.version + 1) {
    return {
      status: 409,
      body: {
        error_kind: "version_mismatch",
        prior_version: prior.version,
        new_version: newVer.version,
      },
    };
  }

  // Mint signed URLs
  const nonce = mintNonce();
  const expiresAt = new Date(Date.now() + EXPIRY_MS).toISOString();
  const approve = await signApprovalUrl(
    newVer.skill_id,
    "approve_skill_v2" satisfies DecisionIntent,
    nonce,
    expiresAt,
    EMAIL_SIGNING_SECRET,
  );
  const reject = await signApprovalUrl(
    newVer.skill_id,
    "reject_skill_v2" satisfies DecisionIntent,
    nonce,
    expiresAt,
    EMAIL_SIGNING_SECRET,
  );
  const approveUrl = `${RECEIVE_SKILL_V2_URL}?${approve.urlQueryString}`;
  const rejectUrl = `${RECEIVE_SKILL_V2_URL}?${reject.urlQueryString}`;

  // Send via Resend
  const subject = `[SKILL v${newVer.version} PROPOSED] "${prior.name}"`;
  const html = renderEmail({
    prior,
    newVer,
    addressedCount: payload.addressed_revision_ids.length,
    changeRationale: payload.change_rationale ?? "",
    approveUrl,
    rejectUrl,
    expiresAt,
  });
  const resendRes = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${RESEND_API_KEY}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      from: payload.from_email ?? DEFAULT_FROM_EMAIL,
      to: [payload.recipient_email],
      subject,
      html,
    }),
  });
  if (!resendRes.ok) {
    const bodyText = await resendRes.text().catch(() => "(unreadable)");
    return {
      status: 502,
      body: {
        error_kind: "resend_api_error",
        detail: `HTTP ${resendRes.status}: ${bodyText.slice(0, 300)}`,
      },
    };
  }
  const resendBody = (await resendRes.json()) as { id?: string };
  return {
    status: 200,
    body: {
      ok: true,
      resend_message_id: resendBody.id ?? null,
      new_skill_id: newVer.skill_id,
      prior_skill_id: prior.skill_id,
      nonce,
      expires_at: expiresAt,
    },
  };
}

interface Skill {
  skill_id: string;
  name: string;
  version: number;
  prompt_template: string;
  style_preset: string;
  backend: string;
  activated_at: string | null;
  retired_at: string | null;
}

function fetchSkill(skill_id: string): Promise<Response> {
  return fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      skill_id,
    )}&select=skill_id,name,version,prompt_template,style_preset,backend,activated_at,retired_at`,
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
}

function renderEmail(opts: {
  prior: Skill;
  newVer: Skill;
  addressedCount: number;
  changeRationale: string;
  approveUrl: string;
  rejectUrl: string;
  expiresAt: string;
}): string {
  const { prior, newVer, addressedCount, changeRationale, approveUrl, rejectUrl, expiresAt } = opts;
  const priorPrompt = escapeHtml(truncate(prior.prompt_template, 500));
  const newPrompt = escapeHtml(truncate(newVer.prompt_template, 500));
  const rationale = changeRationale
    ? `<p style="margin:8px 0;color:#444"><b>Why:</b> ${escapeHtml(changeRationale)}</p>`
    : "";

  return `<!doctype html><html><body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:720px;margin:24px auto;padding:0 16px;color:#333">
  <h2 style="margin:0 0 8px 0">[SKILL v${newVer.version} PROPOSED]</h2>
  <p style="margin:0;color:#666;font-size:13px">D-053 skill self-improvement — accumulated operator feedback drove a proposed prompt refinement for "<code>${escapeHtml(prior.name)}</code>". Approve to activate v${newVer.version} + retire v${prior.version} + mark ${addressedCount} addressed signals as folded in (all in one transaction).</p>
  ${rationale}
  <table style="border-collapse:collapse;width:100%;margin:24px 0;font-size:14px">
    <tr><td style="padding:6px 0;color:#666;width:140px">Skill</td><td><code style="background:#f5f5f5;padding:2px 6px;border-radius:3px">${escapeHtml(prior.name)}</code></td></tr>
    <tr><td style="padding:6px 0;color:#666">Style preset</td><td>${escapeHtml(prior.style_preset)}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Backend</td><td>${escapeHtml(prior.backend)}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Versions</td><td>v${prior.version} → v${newVer.version}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Addressed signals</td><td>${addressedCount}</td></tr>
  </table>
  <h3 style="margin:24px 0 8px 0;font-size:14px;color:#555">Prior prompt (v${prior.version})</h3>
  <pre style="background:#fff5f5;border:1px solid #fdd;border-radius:4px;padding:12px;font-family:Menlo,monospace;font-size:12px;white-space:pre-wrap;overflow-wrap:break-word">${priorPrompt}</pre>
  <h3 style="margin:24px 0 8px 0;font-size:14px;color:#555">Proposed prompt (v${newVer.version})</h3>
  <pre style="background:#f5fff5;border:1px solid #dfd;border-radius:4px;padding:12px;font-family:Menlo,monospace;font-size:12px;white-space:pre-wrap;overflow-wrap:break-word">${newPrompt}</pre>
  <div style="margin:32px 0">
    <a href="${approveUrl}" style="display:inline-block;background:#0a0;color:#fff;text-decoration:none;padding:12px 24px;border-radius:4px;margin-right:12px">Approve v${newVer.version}</a>
    <a href="${rejectUrl}" style="display:inline-block;background:#888;color:#fff;text-decoration:none;padding:12px 24px;border-radius:4px">Reject (keep v${prior.version})</a>
  </div>
  <p style="color:#999;font-size:12px;margin-top:24px">Expires <code>${escapeHtml(expiresAt)}</code> (~7 days). Rejection leaves v${prior.version} active; the addressed signals remain unprocessed for the next refinement cycle to consider.</p>
</body></html>`;
}

function truncate(s: string, max: number): string {
  return s.length > max ? s.slice(0, max) + "…" : s;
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
  if (req.method !== "POST") {
    return new Response(
      JSON.stringify({ error_kind: "method_not_allowed", expected: "POST" }),
      { status: 405, headers: { "Content-Type": "application/json" } },
    );
  }
  let payload: InputPayload;
  try {
    payload = (await req.json()) as InputPayload;
  } catch {
    return new Response(
      JSON.stringify({ error_kind: "invalid_json" }),
      { status: 400, headers: { "Content-Type": "application/json" } },
    );
  }
  const out = await handleSend(payload);
  return new Response(JSON.stringify(out.body), {
    status: out.status,
    headers: { "Content-Type": "application/json" },
  });
});
