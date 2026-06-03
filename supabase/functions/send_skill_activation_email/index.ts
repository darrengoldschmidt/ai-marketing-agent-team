// send_skill_activation_email — D-052 winner→skill activation send-side.
//
// The orchestrator's mode=skill_promotion step calls this function after
// lib/skills/promote_winner.build_draft_skill_row has produced a draft
// creative_skills row (activated_at IS NULL). The function:
//   1. Reads the draft skill row (refuses if activated_at IS NOT NULL OR
//      retired_at IS NOT NULL).
//   2. Mints HMAC-signed activate / reject URLs pointing at the future
//      receive_skill_activation_decision endpoint.
//   3. Renders the operator-facing HTML email with:
//        - skill name + description
//        - prompt_template preview (the winning prompt verbatim, ≤500 chars)
//        - provenance: derived_from_asset_id + lift_score + sample_size
//        - style_preset + backend + aspect_ratio
//        - approve / reject buttons
//   4. Posts to Resend.
//
// Approve click → sets creative_skills.activated_at = now() → Director's
// availableSkills[] pre-fetch now includes this skill on subsequent cycles.
// Reject click → leaves activated_at NULL; skill stays in draft state for
// possible future activation OR manual retire (operator-side UPDATE in audit).
//
// Code lands as Phase 5.x ready — deploy gated on Phase 5b real-CLI go-live.
// The receive_skill_activation_decision endpoint is the next ticket (not in
// this slice) but the contract documented in the rendered HTML is stable.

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
const RECEIVE_SKILL_ACTIVATION_URL = Deno.env.get(
  "RECEIVE_SKILL_ACTIVATION_URL",
) ?? "";

// Skill activation emails expire 7 days out — longer than build approval
// emails (which are 60 minutes / 4 hours) because skills aren't urgent and
// the operator may want to think about a refinement. 7 days * 24 hours *
// 60 minutes * 60 seconds * 1000 ms.
const EXPIRY_MS = 7 * 24 * 60 * 60 * 1000;

interface SendOutcome {
  status: number;
  body: Record<string, unknown>;
  error_kind?: string;
}

interface InputPayload {
  business_id: string;
  skill_id: string;
  recipient_email: string;
  from_email?: string;
}

async function handleSend(payload: InputPayload): Promise<SendOutcome> {
  // Cold-start refusal
  if (!RESEND_API_KEY) {
    return {
      status: 502,
      body: { error_kind: "resend_not_configured" },
      error_kind: "resend_not_configured",
    };
  }
  if (!EMAIL_SIGNING_SECRET) {
    return {
      status: 500,
      body: { error_kind: "signing_secret_missing" },
      error_kind: "signing_secret_missing",
    };
  }
  if (!PROJECT_REF_URL || !SERVICE_ROLE_KEY) {
    return {
      status: 500,
      body: { error_kind: "supabase_config_missing" },
      error_kind: "supabase_config_missing",
    };
  }
  if (!RECEIVE_SKILL_ACTIVATION_URL) {
    return {
      status: 500,
      body: { error_kind: "receive_url_missing" },
      error_kind: "receive_url_missing",
    };
  }

  // Input validation
  if (!payload?.skill_id) {
    return {
      status: 400,
      body: { error_kind: "missing_skill_id" },
      error_kind: "missing_skill_id",
    };
  }
  if (!payload?.business_id) {
    return {
      status: 400,
      body: { error_kind: "missing_business_id" },
      error_kind: "missing_business_id",
    };
  }
  if (!payload?.recipient_email) {
    return {
      status: 400,
      body: { error_kind: "missing_recipient_email" },
      error_kind: "missing_recipient_email",
    };
  }

  // Pull the draft skill row
  const skillRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      payload.skill_id,
    )}&select=skill_id,business_id,name,description,style_preset,prompt_template,backend,aspect_ratio,reference_image_url,derived_from_asset_id,derived_from_variant_id,lift_score,sample_size,version,activated_at,retired_at`,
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
  if (!skillRes.ok) {
    return {
      status: 502,
      body: {
        error_kind: "service_role_db_error",
        detail: `skill lookup HTTP ${skillRes.status}`,
      },
      error_kind: "service_role_db_error",
    };
  }
  const rows = (await skillRes.json()) as Array<Skill>;
  if (!rows.length) {
    return {
      status: 404,
      body: { error_kind: "skill_not_found" },
      error_kind: "skill_not_found",
    };
  }
  const skill = rows[0];
  if (skill.activated_at) {
    return {
      status: 409,
      body: { error_kind: "skill_already_active", activated_at: skill.activated_at },
      error_kind: "skill_already_active",
    };
  }
  if (skill.retired_at) {
    return {
      status: 409,
      body: { error_kind: "skill_retired", retired_at: skill.retired_at },
      error_kind: "skill_retired",
    };
  }

  // Mint signed URLs
  const nonce = mintNonce();
  const expiresAt = new Date(Date.now() + EXPIRY_MS).toISOString();
  const activate = await signApprovalUrl(
    skill.skill_id,
    "activate_skill" satisfies DecisionIntent,
    nonce,
    expiresAt,
    EMAIL_SIGNING_SECRET,
  );
  const reject = await signApprovalUrl(
    skill.skill_id,
    "reject_skill" satisfies DecisionIntent,
    nonce,
    expiresAt,
    EMAIL_SIGNING_SECRET,
  );
  const activateUrl = `${RECEIVE_SKILL_ACTIVATION_URL}?${activate.urlQueryString}`;
  const rejectUrl = `${RECEIVE_SKILL_ACTIVATION_URL}?${reject.urlQueryString}`;

  // Send via Resend
  const subject = `[SKILL] Activate "${skill.name}" (v${skill.version})?`;
  const html = renderEmail(skill, activateUrl, rejectUrl, expiresAt);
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
      error_kind: "resend_api_error",
    };
  }
  const resendBody = (await resendRes.json()) as { id?: string };

  return {
    status: 200,
    body: {
      ok: true,
      resend_message_id: resendBody.id ?? null,
      skill_id: skill.skill_id,
      nonce,
      expires_at: expiresAt,
    },
  };
}

interface Skill {
  skill_id: string;
  business_id: string | null;
  name: string;
  description: string | null;
  style_preset: string;
  prompt_template: string;
  backend: string;
  aspect_ratio: string;
  reference_image_url: string | null;
  derived_from_asset_id: string | null;
  derived_from_variant_id: string | null;
  lift_score: number | null;
  sample_size: number | null;
  version: number;
  activated_at: string | null;
  retired_at: string | null;
}

function renderEmail(
  skill: Skill,
  activateUrl: string,
  rejectUrl: string,
  expiresAt: string,
): string {
  const promptPreview = escapeHtml(
    skill.prompt_template.length > 500
      ? skill.prompt_template.slice(0, 500) + "…"
      : skill.prompt_template,
  );
  const description = skill.description
    ? `<p style="margin:8px 0;color:#444">${escapeHtml(skill.description)}</p>`
    : "";
  const lift = typeof skill.lift_score === "number"
    ? skill.lift_score.toFixed(2)
    : "—";
  const samples = typeof skill.sample_size === "number"
    ? String(skill.sample_size)
    : "—";

  return `<!doctype html><html><body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:640px;margin:24px auto;padding:0 16px;color:#333">
  <h2 style="margin:0 0 8px 0">[SKILL] Activate this skill?</h2>
  <p style="margin:0;color:#666;font-size:13px">D-052 winner→skill promotion — a variant cleared the lift threshold and the system proposed a reusable recipe. Activate if you want the Director to use this as the base for future variants of the same style.</p>
  <table style="border-collapse:collapse;width:100%;margin:24px 0;font-size:14px">
    <tr><td style="padding:6px 0;color:#666;width:140px">Skill name</td><td><code style="background:#f5f5f5;padding:2px 6px;border-radius:3px">${escapeHtml(skill.name)}</code> v${skill.version}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Style preset</td><td>${escapeHtml(skill.style_preset)}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Backend</td><td>${escapeHtml(skill.backend)}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Aspect ratio</td><td>${escapeHtml(skill.aspect_ratio)}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Scope</td><td>${skill.business_id ? "per-business" : "template (cross-business)"}</td></tr>
    <tr><td style="padding:6px 0;color:#666">Lift score</td><td>${lift} <span style="color:#999">(n=${samples})</span></td></tr>
  </table>
  ${description}
  <h3 style="margin:24px 0 8px 0;font-size:14px;color:#555">Prompt template (preview)</h3>
  <pre style="background:#f5f5f5;border:1px solid #ddd;border-radius:4px;padding:12px;font-family:Menlo,monospace;font-size:12px;white-space:pre-wrap;overflow-wrap:break-word">${promptPreview}</pre>
  <div style="margin:32px 0">
    <a href="${activateUrl}" style="display:inline-block;background:#0a0;color:#fff;text-decoration:none;padding:12px 24px;border-radius:4px;margin-right:12px">Activate skill</a>
    <a href="${rejectUrl}" style="display:inline-block;background:#888;color:#fff;text-decoration:none;padding:12px 24px;border-radius:4px">Reject (keep draft)</a>
  </div>
  <p style="color:#999;font-size:12px;margin-top:24px">This decision link expires at <code>${escapeHtml(expiresAt)}</code> (~7 days). Reject leaves the draft in place; you may activate later via a fresh email or manual UPDATE. The Director never loads a draft skill (activated_at IS NULL) so no live cycle uses this until you click Activate.</p>
</body></html>`;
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
