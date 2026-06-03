// receive_skill_activation_decision — D-052 winner→skill activation receive-side.
//
// The operator clicks the Activate / Reject button in the email rendered by
// send_skill_activation_email. This Edge Function verifies the HMAC URL and
// flips the creative_skills row accordingly:
//
//   activate_skill  → UPDATE creative_skills SET activated_at = now() WHERE
//                     skill_id = X AND activated_at IS NULL AND retired_at IS NULL
//                     (race-safe predicate: another simultaneous click returns
//                     empty rows → 409 already-active).
//   reject_skill    → UPDATE creative_skills SET notes = append rejection note
//                     WHERE skill_id = X AND activated_at IS NULL.
//                     Skill stays in DRAFT state. Operator may activate later
//                     via a fresh email, or hand-retire by setting retired_at.
//
// Security model mirrors receive_approval_decision (Phase 5.4):
//   - HMAC-SHA256 signing via EMAIL_SIGNING_SECRET
//   - expires_at signed AND checked
//   - constant-time hex compare
//
// Refuse paths (HTTP status):
//   400  missing_field / invalid_query
//   403  hmac_mismatch / unknown_decision_intent
//   404  skill_not_found
//   409  skill_already_active / skill_retired
//   410  expired
//   500  signing_secret_missing / unhandled
//   502  service_role_db_error
//
// Code lands as Phase 5.x ready — deploy gated on Phase 5b real-CLI go-live.

import { verifyApprovalUrl, type DecisionIntent } from "../_shared/hmac.ts";

const PROJECT_REF_URL = Deno.env.get("SUPABASE_URL") ?? "";
const SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const EMAIL_SIGNING_SECRET = Deno.env.get("EMAIL_SIGNING_SECRET") ?? "";

interface ReceiveOutcome {
  status: number;
  body: string;
  error_kind?: string;
}

function coldStartFailure(): string | null {
  if (!EMAIL_SIGNING_SECRET) return "signing_secret_missing";
  if (!PROJECT_REF_URL) return "supabase_url_missing";
  if (!SERVICE_ROLE_KEY) return "service_role_key_missing";
  return null;
}

async function handle(url: URL): Promise<ReceiveOutcome> {
  const coldFail = coldStartFailure();
  if (coldFail) {
    return {
      status: 500,
      body: renderErrorPage("Server misconfigured", coldFail),
      error_kind: coldFail,
    };
  }

  const skillId = url.searchParams.get("action_id") ?? "";  // protocol parity
  const decision = url.searchParams.get("decision") ?? "";
  const nonce = url.searchParams.get("nonce") ?? "";
  const expiresAt = url.searchParams.get("expires_at") ?? "";
  const sig = url.searchParams.get("sig") ?? "";

  if (!skillId || !decision || !nonce || !expiresAt || !sig) {
    return {
      status: 400,
      body: renderErrorPage("Missing query parameter", "missing_field"),
      error_kind: "missing_field",
    };
  }
  if (decision !== "activate_skill" && decision !== "reject_skill") {
    return {
      status: 403,
      body: renderErrorPage(
        "Unknown decision intent",
        `unknown_decision_intent: expected activate_skill or reject_skill, got ${decision}`,
      ),
      error_kind: "unknown_decision_intent",
    };
  }

  const v = await verifyApprovalUrl(
    skillId,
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

  // Look up the skill row.
  const lookupRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      skillId,
    )}&select=skill_id,name,version,activated_at,retired_at,notes`,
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
  if (!lookupRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Database lookup failed",
        `service_role_db_error: HTTP ${lookupRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  const rows = (await lookupRes.json()) as Array<{
    skill_id: string;
    name: string;
    version: number;
    activated_at: string | null;
    retired_at: string | null;
    notes: string | null;
  }>;
  if (!rows.length) {
    return {
      status: 404,
      body: renderErrorPage("Skill not found", `skill_not_found: ${skillId}`),
      error_kind: "skill_not_found",
    };
  }
  const skill = rows[0];

  // Pre-flight idempotency / state checks (the race-safe UPDATE predicate is
  // the load-bearing check; these surface clean error pages to the operator).
  if (skill.activated_at) {
    return {
      status: 409,
      body: renderErrorPage(
        "Skill already active",
        `skill_already_active: activated_at=${skill.activated_at}`,
      ),
      error_kind: "skill_already_active",
    };
  }
  if (skill.retired_at) {
    return {
      status: 409,
      body: renderErrorPage(
        "Skill retired",
        `skill_retired: retired_at=${skill.retired_at}`,
      ),
      error_kind: "skill_retired",
    };
  }

  if (decision === "activate_skill") {
    // Race-safe UPDATE: predicate filters on activated_at IS NULL so a
    // simultaneous click returns empty rows → 409 already-active.
    const patchRes = await fetch(
      `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
        skillId,
      )}&activated_at=is.null&retired_at=is.null`,
      {
        method: "PATCH",
        headers: {
          apikey: SERVICE_ROLE_KEY,
          Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
          "Content-Profile": "marketing",
          "Content-Type": "application/json",
          Prefer: "return=representation",
        },
        body: JSON.stringify({ activated_at: new Date().toISOString() }),
      },
    );
    if (!patchRes.ok) {
      return {
        status: 502,
        body: renderErrorPage(
          "Activation failed",
          `service_role_db_error: HTTP ${patchRes.status}`,
        ),
        error_kind: "service_role_db_error",
      };
    }
    const flipped = (await patchRes.json()) as Array<unknown>;
    if (!flipped.length) {
      return {
        status: 409,
        body: renderErrorPage(
          "Already activated by another click",
          "skill_already_active: race — another click landed first",
        ),
        error_kind: "skill_already_active",
      };
    }
    return {
      status: 200,
      body: renderActivatedPage(skill.name, skill.version),
    };
  }

  // decision === "reject_skill"
  // Append a rejection annotation to notes; skill stays draft.
  const priorNotes = skill.notes ?? "";
  const newNotes = priorNotes +
    (priorNotes ? "; " : "") +
    `rejected_at=${new Date().toISOString()}`;
  const patchRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      skillId,
    )}&activated_at=is.null`,
    {
      method: "PATCH",
      headers: {
        apikey: SERVICE_ROLE_KEY,
        Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
        "Content-Profile": "marketing",
        "Content-Type": "application/json",
        Prefer: "return=representation",
      },
      body: JSON.stringify({ notes: newNotes }),
    },
  );
  if (!patchRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Rejection annotation failed",
        `service_role_db_error: HTTP ${patchRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  return {
    status: 200,
    body: renderRejectedPage(skill.name, skill.version),
  };
}

function renderErrorPage(title: string, reason: string): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(
    title,
  )}</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333} .reason{background:#fde;border-left:4px solid #c00;padding:8px 12px;font-family:monospace}</style></head><body><h1>${escapeHtml(
    title,
  )}</h1><p class="reason">${escapeHtml(
    reason,
  )}</p><p>Return to the source email and check the link, or contact the operator.</p></body></html>`;
}

function renderActivatedPage(name: string, version: number): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>Skill activated</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333}</style></head><body><h1 style="color:#080">Skill activated</h1><p>Skill <code>${escapeHtml(
    name,
  )}</code> v${version} is now active. The Director will load it into <code>availableSkills[]</code> on the next cycle and cite its <code>skill_id</code> on every variant whose <code>style_preset</code> matches.</p><p style="margin-top:32px;color:#666;font-size:13px">D-052 winner→skill promotion — every future variant of this preset for this business inherits the prompt template; the Director may augment but not rewrite.</p></body></html>`;
}

function renderRejectedPage(name: string, version: number): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>Skill rejected</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333}</style></head><body><h1 style="color:#888">Skill rejected (kept as draft)</h1><p>Skill <code>${escapeHtml(
    name,
  )}</code> v${version} stays in DRAFT state (<code>activated_at IS NULL</code>). The Director will NOT load it. You may activate later via a fresh email OR hand-retire by setting <code>retired_at</code> on the row.</p><p style="margin-top:32px;color:#666;font-size:13px">D-052 — rejection is non-destructive; the draft is preserved for audit.</p></body></html>`;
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
    const out = await handle(url);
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
