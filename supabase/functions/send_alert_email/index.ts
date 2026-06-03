// Supabase Edge Function: send_alert_email (Phase 5.7).
//
// Out-of-band `[ALERT]`-channel email delivery. The orchestrator
// (.claude/commands/run-pipeline.md) calls this when the pipeline halts on an
// unrecoverable failure mode (Resend not configured at email dispatch, CLI
// auth error, deterministic guardrail refusal, compliance lint fail, revision
// cap reached, idempotency collision, etc.). The operator gets paged
// out-of-band; the original halt is what they see in their terminal, the
// alert is the page that wakes them up at 3am.
//
// Deno + TypeScript. Standard library + Web Crypto only — no npm imports.
// Resend is hit via plain `fetch` against their REST API.
//
// Hard rules encoded here (also restated in the per-function README):
//   1. POST-only endpoint. Non-POST returns 405.
//   2. D-004 single CLI chokepoint. This function does NOT invoke `meta ads ...`.
//   3. D-025 business pre-fetch. This function does NOT query
//      marketing.business_profiles for the recipient — the orchestrator
//      pre-fetched it and passed `recipient_email` in the input. Missing
//      recipient → 400 with error_kind='missing_recipient_email'.
//   4. NEVER touches the database. Pure delivery. `business_id` is
//      informational only (logged + rendered into the email).
//   5. NO HMAC SIGNING. Alerts have no decision URLs — they are
//      informational, not actionable. This function deliberately does NOT
//      import _shared/hmac.ts. There is nothing to authenticate; the alert
//      is read-only.
//   6. RESEND_API_KEY from env. Empty → 502 with error_kind='resend_not_configured'.
//   7. Same DEFAULT_FROM_EMAIL env var as send_approval_email so alerts come
//      from the same domain and the operator's DNS / SPF / DKIM / DMARC
//      setup applies once across both channels.
//   8. Best-effort design partner: the orchestrator dispatches this
//      function with `|| true` so a Resend failure here does NOT cascade
//      into a second halt. This function's job is to refuse cleanly and
//      let the caller move on.

// ---- Input/output type signatures ----

type AlertKind =
  | "auth_error"
  | "cost_cap_halt"
  | "guardrail_refusal"
  | "compliance_lint_fail"
  | "email_pipeline_failure"
  | "revision_cap_reached"
  | "idempotency_collision";

const ALERT_KIND_VALUES: ReadonlyArray<AlertKind> = [
  "auth_error",
  "cost_cap_halt",
  "guardrail_refusal",
  "compliance_lint_fail",
  "email_pipeline_failure",
  "revision_cap_reached",
  "idempotency_collision",
];

interface RequestPayload {
  business_id: string;
  recipient_email: string;     // D-025: orchestrator pre-fetched from business_profiles.contact_email
  alert_kind: AlertKind;
  summary: string;             // one-line human summary
  context: Record<string, unknown>; // free-form JSON; rendered into a <pre> block
  action_id?: string;          // optional; included in subject if present
  related_url?: string;        // optional; e.g., Supabase dashboard link
  from_email?: string;         // optional override; defaults to env DEFAULT_FROM_EMAIL
}

interface SuccessResponse {
  status: "ok";
  resend_message_id: string;
  alert_kind: AlertKind;
  subject: string;
}

interface FailureResponse {
  status: "failed";
  error_kind:
    | "payload_validation"
    | "missing_recipient_email"
    | "unknown_alert_kind"
    | "resend_not_configured"
    | "resend_api_error"
    | "internal_error";
  notes: string;
}

// ---- Environment ----

const RESEND_API_KEY = Deno.env.get("RESEND_API_KEY") ?? "";
const DEFAULT_FROM_EMAIL = Deno.env.get("DEFAULT_FROM_EMAIL") ?? "approvals@example.invalid";

// Deliberately NOT reading EMAIL_SIGNING_SECRET. Alerts have no signed URLs.

// ---- Server entry point ----

Deno.serve(async (req: Request) => {
  if (req.method !== "POST") {
    return jsonResponse(405, {
      status: "failed",
      error_kind: "payload_validation",
      notes: "method_not_allowed; expected POST",
    } satisfies FailureResponse);
  }

  let payload: RequestPayload;
  try {
    payload = (await req.json()) as RequestPayload;
  } catch (_err) {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "payload_validation",
      notes: "request body is not valid JSON",
    } satisfies FailureResponse);
  }

  const validation = validateInput(payload);
  if (validation) return validation;

  if (!RESEND_API_KEY) {
    return jsonResponse(502, {
      status: "failed",
      error_kind: "resend_not_configured",
      notes:
        "RESEND_API_KEY env var is empty; operator must provision Resend " +
        "before alert email delivery will work. No email was sent.",
    } satisfies FailureResponse);
  }

  const fromEmail = payload.from_email ?? DEFAULT_FROM_EMAIL;
  const subject = buildSubject(payload);
  const html = renderAlertHtml(payload);

  try {
    const sendResult = await sendViaResend({
      fromEmail,
      toEmail: payload.recipient_email,
      subject,
      html,
    });
    if ("error_kind" in sendResult) return jsonResponse(502, sendResult);

    const success: SuccessResponse = {
      status: "ok",
      resend_message_id: sendResult.id,
      alert_kind: payload.alert_kind,
      subject,
    };
    return jsonResponse(200, success);
  } catch (err) {
    return jsonResponse(500, {
      status: "failed",
      error_kind: "internal_error",
      notes: `unhandled exception: ${(err as Error).message}`,
    } satisfies FailureResponse);
  }
});

// ---- Helpers ----

function validateInput(p: RequestPayload): Response | null {
  if (!p || typeof p !== "object") {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "payload_validation",
      notes: "request body must be a JSON object",
    } satisfies FailureResponse);
  }

  // recipient_email gets its own dedicated error_kind per D-025.
  if (!("recipient_email" in p) || !p.recipient_email) {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "missing_recipient_email",
      notes:
        "recipient_email is missing from the request payload. The " +
        "orchestrator pre-fetches the business row per D-025 and must " +
        "pass contact_email here. This function refuses to invent a " +
        "recipient.",
    } satisfies FailureResponse);
  }

  const requiredTop: Array<keyof RequestPayload> = [
    "business_id",
    "recipient_email",
    "alert_kind",
    "summary",
    "context",
  ];
  for (const key of requiredTop) {
    if (!(key in p) || p[key] === undefined || p[key] === null) {
      return jsonResponse(400, {
        status: "failed",
        error_kind: "payload_validation",
        notes: `missing required top-level field: ${String(key)}`,
      } satisfies FailureResponse);
    }
  }

  if (typeof p.summary !== "string" || p.summary.length === 0) {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "payload_validation",
      notes: "summary must be a non-empty string",
    } satisfies FailureResponse);
  }

  if (typeof p.context !== "object" || Array.isArray(p.context)) {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "payload_validation",
      notes: "context must be a JSON object (not array, not scalar)",
    } satisfies FailureResponse);
  }

  if (!ALERT_KIND_VALUES.includes(p.alert_kind)) {
    return jsonResponse(400, {
      status: "failed",
      error_kind: "unknown_alert_kind",
      notes:
        `alert_kind '${String(p.alert_kind)}' not in the closed V1 enum. ` +
        `Allowed: ${ALERT_KIND_VALUES.join(", ")}. ` +
        "A future migration may extend the enum; until then the function refuses.",
    } satisfies FailureResponse);
  }

  return null;
}

function buildSubject(p: RequestPayload): string {
  // Subject prefix: [ALERT][<alert_kind>] <one-line normalization>
  // Truncate the normalized summary to ~80 chars after the prefix so the
  // overall subject stays comfortable in mobile inboxes.
  const normalized = normalizeOneLine(p.summary, 80);
  const actionTail = p.action_id ? ` (${p.action_id})` : "";
  return `[ALERT][${p.alert_kind}] ${normalized}${actionTail}`;
}

function normalizeOneLine(s: string, maxLen: number): string {
  const collapsed = String(s ?? "")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim();
  if (collapsed.length <= maxLen) return collapsed;
  return collapsed.slice(0, maxLen - 1) + "…";
}

interface SendArgs {
  fromEmail: string;
  toEmail: string;
  subject: string;
  html: string;
}

async function sendViaResend(
  args: SendArgs,
): Promise<{ id: string } | FailureResponse> {
  try {
    const res = await fetch("https://api.resend.com/emails", {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${RESEND_API_KEY}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        from: args.fromEmail,
        to: [args.toEmail],
        subject: args.subject,
        html: args.html,
      }),
    });
    if (!res.ok) {
      const text = await res.text();
      return {
        status: "failed",
        error_kind: "resend_api_error",
        notes: `resend returned ${res.status}: ${text.slice(0, 500)}`,
      };
    }
    const body = await res.json() as { id?: string };
    if (!body.id) {
      return {
        status: "failed",
        error_kind: "resend_api_error",
        notes: "resend success response missing 'id'",
      };
    }
    return { id: body.id };
  } catch (err) {
    return {
      status: "failed",
      error_kind: "resend_api_error",
      notes: `fetch threw: ${(err as Error).message}`,
    };
  }
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

// ---- "What to do" mapping (per alert_kind) ----

function whatToDoFor(kind: AlertKind): string {
  // Each alert_kind gets a short, operator-facing remediation line. Keep
  // these in sync with the README's table. The orchestrator's halt
  // message in the terminal carries the deep technical detail; this line
  // is the page that tells the operator where to start.
  switch (kind) {
    case "auth_error":
      return "Refresh the Meta system user token via Business Manager and re-run the pipeline. Do NOT attempt token refresh in code.";
    case "cost_cap_halt":
      return "The Phase 3.9 daily provider cost cap has been exceeded. Inspect lib/cost_tracker logs, decide whether to raise the cap, and re-run.";
    case "guardrail_refusal":
      return "Inspect the latest marketing.ads_plumbing_reports row and the marketing.business_profiles row for this business. The deterministic D-012 guardrail re-checks at CLI time, so a value flipped between card emission and execution. Fix the underlying state (rename, lower budget, fix CAPI) and re-run from Step 8a with a fresh action_id.";
    case "compliance_lint_fail":
      return "Step 7a halted because compliance_lint_results.passed=false on at least one variant. Inspect failed_rules in the row, route the work back to creative-and-copy for revision, and re-run.";
    case "email_pipeline_failure":
      return "Provision RESEND_API_KEY (and EMAIL_SIGNING_SECRET for send_approval_email) in the Edge Function secrets via `supabase secrets set ...` and re-run the pipeline. Verify DNS / SPF / DKIM / DMARC for the From: domain (CLIENT_ONBOARDING.md §0.19).";
    case "revision_cap_reached":
      return "The creative revision loop has hit the 3-round cap (Phase 5.6). The campaign cannot proceed automatically. Operator decides whether to override (manual edit on the brief) or shelve.";
    case "idempotency_collision":
      return "The minted idempotency_key collides with a prior approval_actions row. Find the prior action_id (in the alert context block), confirm it serves the same request, and either resume the prior action or change the request shape so a fresh key mints.";
  }
}

// ---- HTML template ----

function renderAlertHtml(p: RequestPayload): string {
  const nowIso = new Date().toISOString();
  const whatToDo = whatToDoFor(p.alert_kind);
  // Burnt-red accent for alerts so the operator's inbox preview pane
  // distinguishes them from the blue/green/amber approval emails at a glance.
  const accent = "#b91c1c";

  const contextJson = safeStringify(p.context);

  // Inline CSS only. Gmail / Apple Mail / Outlook all strip <style> blocks
  // aggressively; inline styles render reliably.
  return `<!doctype html>
<html lang="en">
<body style="margin:0;padding:0;background:#f4f4f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr><td align="center" style="padding:24px 16px;">
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e4e4e7;">

        <tr><td style="background:#fef2f2;padding:12px 24px;border-bottom:1px solid #fecaca;">
          <div style="color:${accent};font-size:13px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">[ALERT] System halt</div>
          <div style="color:#7f1d1d;font-size:12px;margin-top:4px;">The pipeline halted out-of-band. This email is informational — there is nothing to approve.</div>
        </td></tr>

        <tr><td style="padding:24px 24px 16px 24px;border-bottom:1px solid #e4e4e7;">
          <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:${accent};color:#ffffff;font-size:11px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">${escapeHtml(p.alert_kind)}</div>
          <span style="margin-left:8px;display:inline-block;padding:4px 10px;border-radius:999px;background:#f4f4f5;color:#3f3f46;font-size:11px;font-weight:600;">business ${escapeHtml(p.business_id)}</span>
          <h1 style="margin:14px 0 0 0;font-size:18px;color:#111827;line-height:1.4;">${escapeHtml(p.summary)}</h1>
          <div style="color:#6b7280;font-size:12px;margin-top:6px;">Fired at ${escapeHtml(nowIso)}</div>
        </td></tr>

        <tr><td style="padding:20px 24px;">
          <div style="font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;margin-bottom:6px;">What to do</div>
          <p style="margin:0;color:#1f2937;font-size:14px;line-height:1.55;">${escapeHtml(whatToDo)}</p>
        </td></tr>

        ${p.action_id ? `
        <tr><td style="padding:0 24px 16px 24px;">
          <div style="font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;margin-bottom:6px;">Action ID</div>
          <code style="display:inline-block;padding:6px 10px;background:#f4f4f5;border:1px solid #e4e4e7;border-radius:4px;font-family:ui-monospace,SFMono-Regular,'Cascadia Mono',Menlo,monospace;font-size:12px;color:#1f2937;">${escapeHtml(p.action_id)}</code>
        </td></tr>
        ` : ""}

        <tr><td style="padding:16px 24px;border-top:1px solid #e4e4e7;">
          <details open>
            <summary style="cursor:pointer;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;">Context</summary>
            <pre style="margin:10px 0 0 0;padding:12px;background:#f4f4f5;border-radius:6px;font-family:ui-monospace,SFMono-Regular,'Cascadia Mono',Menlo,monospace;font-size:12px;color:#1f2937;white-space:pre-wrap;overflow-wrap:anywhere;">${escapeHtml(contextJson)}</pre>
          </details>
        </td></tr>

        ${p.related_url ? `
        <tr><td style="padding:14px 24px;border-top:1px solid #e4e4e7;background:#fafafa;">
          <div style="font-size:12px;color:#6b7280;">Related: <a href="${escapeHtmlAttr(p.related_url)}" style="color:#1d4ed8;text-decoration:underline;">${escapeHtml(p.related_url)}</a></div>
        </td></tr>
        ` : ""}

        <tr><td style="padding:14px 24px;border-top:1px solid #e4e4e7;background:#fafafa;">
          <div style="font-size:11px;color:#9ca3af;">This is an out-of-band [ALERT] page from the orchestrator (Phase 5.7). The dispatch is best-effort — a failure to deliver this email does not cascade into a second halt. The original halt is what you see in your terminal.</div>
        </td></tr>

      </table>
    </td></tr>
  </table>
</body>
</html>`;
}

function safeStringify(obj: unknown): string {
  try {
    return JSON.stringify(obj, null, 2);
  } catch (err) {
    return `<<context not serializable: ${(err as Error).message}>>`;
  }
}

function escapeHtml(s: string): string {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function escapeHtmlAttr(s: string): string {
  return escapeHtml(s);
}
