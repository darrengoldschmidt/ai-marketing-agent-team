// receive_skill_v2_decision — D-053 skill refinement receive-side.
//
// The operator clicks the Approve / Reject button in the email rendered by
// send_skill_refinement_proposal_email. This Edge Function verifies the
// HMAC URL and runs the activation transaction OR records the rejection.
//
//   approve_skill_v2 → activation TX (mirrors lib/skills/refine.py
//                       apply_refinement_activation):
//                         BEGIN;
//                         UPDATE creative_skills SET activated_at = now()
//                           WHERE skill_id = NEW AND activated_at IS NULL;
//                         UPDATE creative_skills SET retired_at = now()
//                           WHERE skill_id = PRIOR AND retired_at IS NULL;
//                         UPDATE skill_revisions SET applied_to_skill_version = NEW.version
//                           WHERE skill_id = PRIOR AND applied_to_skill_version IS NULL
//                                 AND skill_version_at_capture <= PRIOR.version;
//                         COMMIT;
//                       Race-safe predicates on each UPDATE so a duplicate
//                       click returns empty results and the function surfaces
//                       409 already-applied.
//
//   reject_skill_v2  → Append rejection annotation to NEW.notes. New version
//                       stays DRAFT (activated_at NULL); prior stays ACTIVE;
//                       skill_revisions stay unprocessed (next refinement
//                       cycle considers them again).
//
// The action_id in the signed URL is the NEW skill_id. The PRIOR skill_id is
// inferred at handler time by looking up the active version of the new
// version's name + business_id with version = NEW.version - 1.
//
// Security mirrors receive_approval_decision. Refuse paths use the same
// status taxonomy as receive_skill_activation_decision.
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

interface Skill {
  skill_id: string;
  business_id: string | null;
  name: string;
  version: number;
  activated_at: string | null;
  retired_at: string | null;
  notes: string | null;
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

  const newSkillId = url.searchParams.get("action_id") ?? "";
  const decision = url.searchParams.get("decision") ?? "";
  const nonce = url.searchParams.get("nonce") ?? "";
  const expiresAt = url.searchParams.get("expires_at") ?? "";
  const sig = url.searchParams.get("sig") ?? "";

  if (!newSkillId || !decision || !nonce || !expiresAt || !sig) {
    return {
      status: 400,
      body: renderErrorPage("Missing query parameter", "missing_field"),
      error_kind: "missing_field",
    };
  }
  if (decision !== "approve_skill_v2" && decision !== "reject_skill_v2") {
    return {
      status: 403,
      body: renderErrorPage(
        "Unknown decision intent",
        `unknown_decision_intent: expected approve_skill_v2 or reject_skill_v2, got ${decision}`,
      ),
      error_kind: "unknown_decision_intent",
    };
  }

  const v = await verifyApprovalUrl(
    newSkillId,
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

  // Load the proposed new version + look up the prior active version by
  // matching (business_id, name, version = new.version - 1).
  const newRes = await fetchSkill(newSkillId);
  if (!newRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Database lookup failed",
        `service_role_db_error: HTTP ${newRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  const newRows = (await newRes.json()) as Array<Skill>;
  if (!newRows.length) {
    return {
      status: 404,
      body: renderErrorPage("New skill not found", `skill_not_found: ${newSkillId}`),
      error_kind: "skill_not_found",
    };
  }
  const newVer = newRows[0];
  if (newVer.activated_at) {
    return {
      status: 409,
      body: renderErrorPage(
        "Refinement already applied",
        `new_already_active: activated_at=${newVer.activated_at}`,
      ),
      error_kind: "new_already_active",
    };
  }
  if (newVer.retired_at) {
    return {
      status: 409,
      body: renderErrorPage(
        "New version retired",
        `new_retired: retired_at=${newVer.retired_at}`,
      ),
      error_kind: "new_retired",
    };
  }

  // Find prior version: same (business_id, name) at version = new.version - 1
  // AND currently active (retired_at IS NULL AND activated_at IS NOT NULL).
  const priorVersion = newVer.version - 1;
  if (priorVersion < 1) {
    return {
      status: 409,
      body: renderErrorPage(
        "Invalid version chain",
        `version_chain_invalid: new.version=${newVer.version}, prior would be ${priorVersion}`,
      ),
      error_kind: "version_chain_invalid",
    };
  }

  const businessFilter = newVer.business_id
    ? `business_id=eq.${encodeURIComponent(newVer.business_id)}`
    : "business_id=is.null";
  const priorLookupUrl =
    `${PROJECT_REF_URL}/rest/v1/creative_skills` +
    `?${businessFilter}` +
    `&name=eq.${encodeURIComponent(newVer.name)}` +
    `&version=eq.${priorVersion}` +
    `&retired_at=is.null` +
    `&select=skill_id,business_id,name,version,activated_at,retired_at,notes`;
  const priorRes = await fetch(priorLookupUrl, {
    method: "GET",
    headers: {
      apikey: SERVICE_ROLE_KEY,
      Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
      "Content-Profile": "marketing",
      Accept: "application/json",
    },
  });
  if (!priorRes.ok) {
    return {
      status: 502,
      body: renderErrorPage(
        "Prior version lookup failed",
        `service_role_db_error: HTTP ${priorRes.status}`,
      ),
      error_kind: "service_role_db_error",
    };
  }
  const priorRows = (await priorRes.json()) as Array<Skill>;
  if (!priorRows.length) {
    return {
      status: 404,
      body: renderErrorPage(
        "Active prior version not found",
        `prior_not_found: looking for (name=${newVer.name}, version=${priorVersion}, active)`,
      ),
      error_kind: "prior_not_found",
    };
  }
  const prior = priorRows[0];
  if (!prior.activated_at) {
    return {
      status: 409,
      body: renderErrorPage(
        "Prior version is not active",
        `prior_not_active: activated_at=null on the matched prior row`,
      ),
      error_kind: "prior_not_active",
    };
  }

  if (decision === "approve_skill_v2") {
    return await applyActivation(newVer, prior);
  }

  // decision === "reject_skill_v2"
  // Append rejection annotation to new version's notes; new stays draft.
  const priorNotes = newVer.notes ?? "";
  const newNotes = priorNotes +
    (priorNotes ? "; " : "") +
    `rejected_at=${new Date().toISOString()}`;
  const patchRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      newVer.skill_id,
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
    body: renderRejectedPage(prior.name, prior.version, newVer.version),
  };
}

async function applyActivation(
  newVer: Skill,
  prior: Skill,
): Promise<ReceiveOutcome> {
  // ATOMIC activation via marketing.activate_skill_v2(...) RPC (migration
  // 20260518000000). The plpgsql function wraps the three writes (retire
  // prior + activate new + close addressed revisions) in a single TX so a
  // partial network failure can't leave intermediate state. Validates
  // inputs + race-safety + version chain + business_id match upfront;
  // RAISE EXCEPTION rolls back the entire body.
  //
  // The prior V1 path (three sequential PostgREST PATCHes) was replaced
  // 2026-05-18 after a live smoke test exposed two bugs the sequential
  // path couldn't expose: (1) the partial unique index originally covered
  // drafts too, blocking the v1-active + v2-draft state; (2) activating
  // new before retiring prior momentarily violated the unique constraint.
  // Both are fixed in the RPC (correct ordering: retire prior first, then
  // activate new) + the partial index now filters on activated_at IS NOT
  // NULL too.

  const rpcRes = await fetch(
    `${PROJECT_REF_URL}/rest/v1/rpc/activate_skill_v2`,
    {
      method: "POST",
      headers: {
        apikey: SERVICE_ROLE_KEY,
        Authorization: `Bearer ${SERVICE_ROLE_KEY}`,
        "Content-Profile": "marketing",
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({
        p_new_skill_id: newVer.skill_id,
        p_prior_skill_id: prior.skill_id,
      }),
    },
  );

  if (!rpcRes.ok) {
    // PostgREST surfaces RAISE EXCEPTION as a JSON body with a `message`
    // field carrying the plpgsql exception text. Parse + map to HTTP
    // status taxonomy aligned with the receive-side patterns.
    let detail = `HTTP ${rpcRes.status}`;
    let mappedKind = "service_role_db_error";
    let mappedStatus = 502;
    try {
      const errBody = (await rpcRes.json()) as { message?: string; details?: string };
      const msg = errBody.message ?? errBody.details ?? "";
      detail = msg.slice(0, 500);
      // Map common plpgsql RAISE prefixes to our status taxonomy.
      if (
        msg.startsWith("new_already_active") ||
        msg.startsWith("prior_already_retired") ||
        msg.startsWith("new_retired") ||
        msg.startsWith("prior_retired") ||
        msg.startsWith("prior_not_active") ||
        msg.startsWith("version_chain_invalid") ||
        msg.startsWith("name_mismatch") ||
        msg.startsWith("business_id_mismatch") ||
        msg.startsWith("same_skill_id")
      ) {
        mappedKind = msg.split(":")[0];
        mappedStatus = 409;
      } else if (
        msg.startsWith("new_not_found") ||
        msg.startsWith("prior_not_found")
      ) {
        mappedKind = msg.split(":")[0];
        mappedStatus = 404;
      } else if (msg.startsWith("null_skill_id")) {
        mappedKind = "null_skill_id";
        mappedStatus = 400;
      }
    } catch {
      // Body wasn't parseable JSON — keep the default 502 service_role_db_error.
    }
    return {
      status: mappedStatus,
      body: renderErrorPage("Activation failed", `${mappedKind}: ${detail}`),
      error_kind: mappedKind,
    };
  }

  // Success path: RPC returns single-row JSONB
  //   [{ activated_skill_id, retired_skill_id, revisions_closed_count }]
  // We don't need the body for the rendered confirmation, but we read it
  // anyway so the connection cleans up. A future enhancement could log
  // revisions_closed_count alongside Phase 4.8 audit archives.
  await rpcRes.json().catch(() => null);
  return {
    status: 200,
    body: renderApprovedPage(prior.name, prior.version, newVer.version),
  };
}

function fetchSkill(skill_id: string): Promise<Response> {
  return fetch(
    `${PROJECT_REF_URL}/rest/v1/creative_skills?skill_id=eq.${encodeURIComponent(
      skill_id,
    )}&select=skill_id,business_id,name,version,activated_at,retired_at,notes`,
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

function renderErrorPage(title: string, reason: string): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(
    title,
  )}</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333} .reason{background:#fde;border-left:4px solid #c00;padding:8px 12px;font-family:monospace}</style></head><body><h1>${escapeHtml(
    title,
  )}</h1><p class="reason">${escapeHtml(
    reason,
  )}</p></body></html>`;
}

function renderApprovedPage(name: string, priorV: number, newV: number): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>Refinement applied</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333}</style></head><body><h1 style="color:#080">Refinement applied</h1><p>Skill <code>${escapeHtml(
    name,
  )}</code> v${newV} is now active. Prior v${priorV} retired. Addressed signals closed out.</p><p style="margin-top:32px;color:#666;font-size:13px">D-053 skill self-improvement — every future variant of this preset for this business inherits the refined prompt template.</p></body></html>`;
}

function renderRejectedPage(name: string, priorV: number, newV: number): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>Refinement rejected</title><style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333}</style></head><body><h1 style="color:#888">Refinement rejected (v${priorV} stays active)</h1><p>Proposed v${newV} of <code>${escapeHtml(
    name,
  )}</code> stays in DRAFT state. v${priorV} remains the active version. The addressed signals stay unprocessed; next refinement cycle (Sunday) considers them again.</p><p style="margin-top:32px;color:#666;font-size:13px">D-053 — rejection is non-destructive; the draft is preserved for audit.</p></body></html>`;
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
