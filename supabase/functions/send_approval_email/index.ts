// Supabase Edge Function: send_approval_email (Phase 5.3).
//
// Receives an ApprovalCard JSON payload + the action_id (already inserted by
// the orchestrator into marketing.approval_actions) and dispatches a single
// email — or TWO emails for approval_class='edit_increase' (D-006 double
// approval) — to the operator. Returns the signed URLs + Resend message
// id(s) so the orchestrator can log them.
//
// Deno + TypeScript. Standard library + Web Crypto only — no npm imports.
// Resend is hit via plain `fetch` against their REST API.
//
// Hard rules encoded here (also restated in the per-function README):
//   1. D-004 single CLI chokepoint. This function does NOT invoke `meta ads ...`.
//   2. D-025 business pre-fetch. This function does NOT query
//      marketing.business_profiles for the recipient — the orchestrator
//      pre-fetched it and passed `recipient_email` in the input. Missing
//      recipient → 400 with error_kind='missing_recipient_email'.
//   3. EMAIL_SIGNING_SECRET from env. Empty secret refuses at cold start
//      (the signing primitive throws; we surface that as 500).
//   4. RESEND_API_KEY from env. Empty → 502 with error_kind='resend_not_configured'.
//   5. Launch-class subject line is visually distinct from build-class so the
//      operator never confuses a paused-resource creation with a money-spending
//      LAUNCH at a glance.

import {
  mintNonce,
  signApprovalUrl,
} from "../_shared/hmac.ts";

// ---- Input/output type signatures (shape comes from schemas/ApprovalCard.schema.json) ----

interface AdPreview {
  adConceptId: string;
  variantId: string;
  primaryText: string;
  headline: string;
  description?: string;
  cta: string;
  link: string;
  creativePreviewUrl?: string | null;
}

interface ApprovalCardInner {
  action_id: string;
  action_type: string;
  approval_class: "build" | "launch" | "edit_decrease" | "edit_increase";
  budget_direction: "increase" | "decrease" | "hold" | "na";
  cli_command_preview?: string | null;
  expires_at: string;
  summary: string;
  affected_resources: {
    meta_campaign_plan_id: string | null;
    ads: AdPreview[];
  };
  thresholds_snapshot: {
    daily_spend_cap: number | null;
    max_cpa: number | null;
    min_roas: number | null;
    naming_pattern_overrides?: Record<string, unknown>;
  };
  plumbing_status: {
    buildEligible: boolean;
    launchEligible: boolean;
    capi_green: boolean;
    report_id?: string | null;
  };
  signed_approve_url?: string; // ignored on input; we re-mint
  signed_reject_url?: string;
  signed_edit_url?: string;
  nonce?: string;
  hmac_signature?: string;
  notes?: string;
}

interface RequestPayload {
  business_id: string;
  campaign_brief_id: string;
  approvalCard: ApprovalCardInner;
  recipient_email: string;     // D-025: orchestrator pre-fetched from business_profiles.contact_email
  campaign_name: string;       // Surfaced in the subject line; orchestrator passes from the upstream plan.
  from_email?: string;         // Optional override; defaults to env DEFAULT_FROM_EMAIL.
}

interface SuccessResponse {
  status: "ok";
  resend_message_id: string;
  resend_message_id_secondary?: string; // populated for edit_increase
  approve_url: string;
  reject_url: string;
  edit_url: string;
  approve_url_secondary?: string;       // populated for edit_increase
  nonce: string;
  nonce_secondary?: string;             // populated for edit_increase
  hmac_signature: string;
  expires_at: string;
  dual_emit: boolean;
}

interface FailureResponse {
  status: "failed";
  error_kind:
    | "payload_validation"
    | "missing_recipient_email"
    | "resend_not_configured"
    | "signing_secret_missing"
    | "resend_api_error"
    | "internal_error";
  notes: string;
}

// ---- Environment ----

const EMAIL_SIGNING_SECRET = Deno.env.get("EMAIL_SIGNING_SECRET") ?? "";
const RESEND_API_KEY = Deno.env.get("RESEND_API_KEY") ?? "";
const RESEND_PUBLIC_APPROVAL_URL = Deno.env.get("RESEND_PUBLIC_APPROVAL_URL") ?? "";
const DEFAULT_FROM_EMAIL = Deno.env.get("DEFAULT_FROM_EMAIL") ?? "approvals@example.invalid";

// Refuse to serve traffic when the signing secret is missing.
// Phase 5b will smoke-test this with a placeholder secret + a stub recipient
// before the operator provisions the real Resend account.
if (!EMAIL_SIGNING_SECRET) {
  console.warn(
    "send_approval_email: EMAIL_SIGNING_SECRET is empty; requests will fail with signing_secret_missing.",
  );
}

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

  if (!EMAIL_SIGNING_SECRET) {
    return jsonResponse(500, {
      status: "failed",
      error_kind: "signing_secret_missing",
      notes: "EMAIL_SIGNING_SECRET env var is empty; refused to sign URLs",
    } satisfies FailureResponse);
  }

  if (!RESEND_API_KEY) {
    return jsonResponse(502, {
      status: "failed",
      error_kind: "resend_not_configured",
      notes:
        "RESEND_API_KEY env var is empty; operator must provision Resend " +
        "before email delivery will work. The signed URLs would have been " +
        "minted but no email was sent.",
    } satisfies FailureResponse);
  }

  const { approvalCard, recipient_email, campaign_name } = payload;
  const fromEmail = payload.from_email ?? DEFAULT_FROM_EMAIL;
  const dualEmit = approvalCard.approval_class === "edit_increase";

  try {
    // Mint signed URLs (primary). The card's nonce field is ignored on input;
    // we re-mint here so the URL nonce and the row's nonce are guaranteed to
    // be the same value (verifier matches stored nonce on the row).
    const primaryNonce = mintNonce();
    const primaryUrls = await mintSignedUrls(
      approvalCard.action_id,
      primaryNonce,
      approvalCard.expires_at,
    );

    // Render + send the primary email.
    const subject = buildSubject(approvalCard, campaign_name);
    const html = renderEmailHtml({
      approvalCard,
      campaignName: campaign_name,
      approveUrl: primaryUrls.approveUrl,
      rejectUrl: primaryUrls.rejectUrl,
      editUrl: primaryUrls.editUrl,
      isSecondaryEmail: false,
    });

    const primaryResend = await sendViaResend({
      fromEmail,
      toEmail: recipient_email,
      subject,
      html,
    });
    if ("error_kind" in primaryResend) return jsonResponse(502, primaryResend);

    let secondaryResendId: string | undefined;
    let secondaryNonce: string | undefined;
    let secondaryApproveUrl: string | undefined;

    if (dualEmit) {
      // D-006 double approval: emit a SECOND email with a fresh nonce + sig.
      // The operator must click approve on both before Phase C runs.
      secondaryNonce = mintNonce();
      const secondaryUrls = await mintSignedUrls(
        approvalCard.action_id,
        secondaryNonce,
        approvalCard.expires_at,
      );
      secondaryApproveUrl = secondaryUrls.approveUrl;
      const secondaryHtml = renderEmailHtml({
        approvalCard,
        campaignName: campaign_name,
        approveUrl: secondaryUrls.approveUrl,
        rejectUrl: secondaryUrls.rejectUrl,
        editUrl: secondaryUrls.editUrl,
        isSecondaryEmail: true,
      });
      const secondarySubject = `[SECOND APPROVAL] ${subject.replace(/^\[[^\]]+\]\s*/, "")}`;
      const secondaryResend = await sendViaResend({
        fromEmail,
        toEmail: recipient_email,
        subject: secondarySubject,
        html: secondaryHtml,
      });
      if ("error_kind" in secondaryResend) return jsonResponse(502, secondaryResend);
      secondaryResendId = secondaryResend.id;
    }

    const success: SuccessResponse = {
      status: "ok",
      resend_message_id: primaryResend.id,
      resend_message_id_secondary: secondaryResendId,
      approve_url: primaryUrls.approveUrl,
      reject_url: primaryUrls.rejectUrl,
      edit_url: primaryUrls.editUrl,
      approve_url_secondary: secondaryApproveUrl,
      nonce: primaryNonce,
      nonce_secondary: secondaryNonce,
      hmac_signature: primaryUrls.approveSig,
      expires_at: approvalCard.expires_at,
      dual_emit: dualEmit,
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
  const requiredTop = ["business_id", "campaign_brief_id", "approvalCard", "recipient_email", "campaign_name"];
  for (const key of requiredTop) {
    if (!(key in p) || !p[key as keyof RequestPayload]) {
      if (key === "recipient_email") {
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
      return jsonResponse(400, {
        status: "failed",
        error_kind: "payload_validation",
        notes: `missing required top-level field: ${key}`,
      } satisfies FailureResponse);
    }
  }
  // Minimal validation of approvalCard shape — the full schema check happens
  // in the orchestrator before this function is invoked. We re-check only the
  // fields this function reads directly so a malformed payload fails clean.
  const card = p.approvalCard;
  const requiredCard = [
    "action_id",
    "action_type",
    "approval_class",
    "budget_direction",
    "expires_at",
    "summary",
    "affected_resources",
    "thresholds_snapshot",
    "plumbing_status",
  ];
  for (const key of requiredCard) {
    if (!(key in card)) {
      return jsonResponse(400, {
        status: "failed",
        error_kind: "payload_validation",
        notes: `missing required approvalCard field: ${key}`,
      } satisfies FailureResponse);
    }
  }
  return null;
}

async function mintSignedUrls(
  actionId: string,
  nonce: string,
  expiresAt: string,
): Promise<{
  approveUrl: string;
  rejectUrl: string;
  editUrl: string;
  approveSig: string;
}> {
  const approve = await signApprovalUrl(actionId, "approved", nonce, expiresAt, EMAIL_SIGNING_SECRET);
  const reject = await signApprovalUrl(actionId, "rejected", nonce, expiresAt, EMAIL_SIGNING_SECRET);
  const edit = await signApprovalUrl(actionId, "edit", nonce, expiresAt, EMAIL_SIGNING_SECRET);
  const base = RESEND_PUBLIC_APPROVAL_URL || "https://example.invalid/decide";
  return {
    approveUrl: `${base}?${approve.urlQueryString}`,
    rejectUrl: `${base}?${reject.urlQueryString}`,
    editUrl: `${base}?${edit.urlQueryString}`,
    approveSig: approve.hexSignature,
  };
}

function buildSubject(card: ApprovalCardInner, campaignName: string): string {
  // Launch-class is the only class that touches real spend; the subject line
  // is explicitly distinct so an operator scanning their inbox at a glance
  // cannot confuse a paused-resource creation with a money-spending LAUNCH.
  // Per CLAUDE.md "House rules": "All Meta resources created PAUSED.
  // Activation requires explicit Launch Approval, separate from Build Approval."
  if (card.approval_class === "launch") {
    return `[LAUNCH APPROVAL] ${campaignName} — WILL SPEND MONEY`;
  }
  return `[APPROVAL] ${card.action_type} for ${campaignName}`;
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
  // Resend's REST API: POST https://api.resend.com/emails
  // Headers: Authorization: Bearer <RESEND_API_KEY>
  // Body: { from, to, subject, html }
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

// ---- HTML template ----

interface RenderArgs {
  approvalCard: ApprovalCardInner;
  campaignName: string;
  approveUrl: string;
  rejectUrl: string;
  editUrl: string;
  isSecondaryEmail: boolean;
}

function renderEmailHtml(args: RenderArgs): string {
  const c = args.approvalCard;
  const isLaunch = c.approval_class === "launch";
  const isEditIncrease = c.approval_class === "edit_increase";
  const accent = isLaunch ? "#b91c1c" : isEditIncrease ? "#b45309" : "#1d4ed8";

  // Compute relative expiry phrase. Launch = ~1h; build/edit = ~24h.
  // Real-world skew between server clock and email render time is small;
  // this is a visual aid not a security check.
  const expiresMs = Date.parse(c.expires_at);
  const remainingMin = Math.max(0, Math.round((expiresMs - Date.now()) / 60_000));
  const expiryPhrase = isLaunch
    ? `expires in ~${remainingMin} minutes`
    : `expires in ~${Math.round(remainingMin / 60)} hours`;

  const adsHtml = c.affected_resources.ads.map(renderAdPreview).join("\n");

  // Inline CSS only. Gmail / Apple Mail / Outlook all strip <style> blocks
  // aggressively; inline styles render reliably.
  return `<!doctype html>
<html lang="en">
<body style="margin:0;padding:0;background:#f4f4f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr><td align="center" style="padding:24px 16px;">
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e4e4e7;">

        ${args.isSecondaryEmail ? `
        <tr><td style="background:#fef3c7;padding:12px 24px;border-bottom:1px solid #fcd34d;">
          <div style="color:#78350f;font-size:13px;font-weight:600;">SECOND APPROVAL CLICK REQUIRED (budget increase — D-006 double approval).</div>
          <div style="color:#78350f;font-size:12px;margin-top:4px;">This is the second of two emails for the same action. Both must be approved before the action executes.</div>
        </td></tr>
        ` : ""}

        <tr><td style="padding:24px 24px 16px 24px;border-bottom:1px solid #e4e4e7;">
          <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:${accent};color:#ffffff;font-size:11px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">${escapeHtml(c.approval_class)}</div>
          <span style="margin-left:8px;display:inline-block;padding:4px 10px;border-radius:999px;background:#f4f4f5;color:#3f3f46;font-size:11px;font-weight:600;">${escapeHtml(c.action_type)}</span>
          <h1 style="margin:14px 0 0 0;font-size:20px;color:#111827;">${escapeHtml(args.campaignName)}</h1>
          <div style="color:#6b7280;font-size:13px;margin-top:6px;">${escapeHtml(expiryPhrase)}</div>
        </td></tr>

        <tr><td style="padding:20px 24px;">
          <p style="margin:0;color:#1f2937;font-size:14px;line-height:1.55;">${escapeHtml(c.summary)}</p>
        </td></tr>

        <tr><td style="padding:8px 24px 24px 24px;" align="center">
          <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto;">
            <tr>
              <td style="padding:0 6px;">
                <a href="${escapeHtmlAttr(args.approveUrl)}"
                   style="display:inline-block;padding:12px 22px;background:#16a34a;color:#ffffff;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;">
                  ${isLaunch ? "Approve launch" : isEditIncrease && args.isSecondaryEmail ? "Approve (2nd)" : isEditIncrease ? "Approve (1st)" : "Approve"}
                </a>
              </td>
              <td style="padding:0 6px;">
                <a href="${escapeHtmlAttr(args.rejectUrl)}"
                   style="display:inline-block;padding:12px 22px;background:#dc2626;color:#ffffff;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;">
                  Reject
                </a>
              </td>
              <td style="padding:0 6px;">
                <a href="${escapeHtmlAttr(args.editUrl)}"
                   style="display:inline-block;padding:12px 22px;background:#f4f4f5;color:#1f2937;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;border:1px solid #d4d4d8;">
                  Edit
                </a>
              </td>
            </tr>
          </table>
          <div style="color:#6b7280;font-size:11px;margin-top:10px;">${escapeHtml(expiryPhrase)} · link expires ${escapeHtml(c.expires_at)}</div>
        </td></tr>

        ${c.affected_resources.ads.length > 0 ? `
        <tr><td style="padding:16px 24px;border-top:1px solid #e4e4e7;">
          <div style="font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;margin-bottom:8px;">Affected ads (${c.affected_resources.ads.length})</div>
          ${adsHtml}
        </td></tr>
        ` : ""}

        ${c.cli_command_preview ? `
        <tr><td style="padding:16px 24px;border-top:1px solid #e4e4e7;">
          <div style="font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;margin-bottom:6px;">CLI command preview</div>
          <pre style="margin:0;padding:12px;background:#f4f4f5;border-radius:6px;font-family:ui-monospace,SFMono-Regular,'Cascadia Mono',Menlo,monospace;font-size:12px;color:#1f2937;white-space:pre-wrap;overflow-wrap:anywhere;">${escapeHtml(c.cli_command_preview)}</pre>
        </td></tr>
        ` : ""}

        <tr><td style="padding:16px 24px;border-top:1px solid #e4e4e7;">
          <details>
            <summary style="cursor:pointer;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.5px;font-weight:600;">Thresholds + plumbing snapshot</summary>
            <div style="margin-top:10px;font-size:12px;color:#374151;line-height:1.7;">
              <div><strong>daily_spend_cap:</strong> ${formatUsdOrNull(c.thresholds_snapshot.daily_spend_cap)}</div>
              <div><strong>max_cpa:</strong> ${formatUsdOrNull(c.thresholds_snapshot.max_cpa)}</div>
              <div><strong>min_roas:</strong> ${formatNumberOrNull(c.thresholds_snapshot.min_roas)}</div>
              <div style="margin-top:6px;"><strong>buildEligible:</strong> ${c.plumbing_status.buildEligible ? "yes" : "no"}</div>
              <div><strong>launchEligible:</strong> ${c.plumbing_status.launchEligible ? "yes" : "no"}</div>
              <div><strong>CAPI green:</strong> ${c.plumbing_status.capi_green ? "yes" : "no"}</div>
            </div>
          </details>
        </td></tr>

        <tr><td style="padding:14px 24px;border-top:1px solid #e4e4e7;background:#fafafa;">
          <div style="font-size:11px;color:#9ca3af;">Action ID: <code style="font-family:ui-monospace,monospace;">${escapeHtml(c.action_id)}</code></div>
          ${c.notes ? `<div style="font-size:11px;color:#9ca3af;margin-top:4px;">Notes: ${escapeHtml(c.notes)}</div>` : ""}
        </td></tr>

      </table>
    </td></tr>
  </table>
</body>
</html>`;
}

function renderAdPreview(ad: AdPreview): string {
  const thumb = ad.creativePreviewUrl
    ? `<img src="${escapeHtmlAttr(ad.creativePreviewUrl)}" width="80" height="80" alt="" style="display:block;border-radius:6px;border:1px solid #e4e4e7;object-fit:cover;" />`
    : `<div style="width:80px;height:80px;background:#f4f4f5;border-radius:6px;border:1px solid #e4e4e7;"></div>`;
  return `
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:12px;border:1px solid #e4e4e7;border-radius:6px;">
    <tr>
      <td width="92" style="padding:10px;vertical-align:top;">${thumb}</td>
      <td style="padding:10px 10px 10px 0;vertical-align:top;font-size:12px;color:#1f2937;line-height:1.5;">
        <div style="font-weight:600;color:#3f3f46;font-size:11px;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:4px;">Variant ${escapeHtml(ad.variantId)}</div>
        <div style="margin-bottom:4px;"><strong>Headline:</strong> ${escapeHtml(ad.headline)}</div>
        <div style="margin-bottom:4px;"><strong>Body:</strong> ${escapeHtml(ad.primaryText)}</div>
        <div style="margin-bottom:4px;"><strong>CTA:</strong> ${escapeHtml(ad.cta)}</div>
        <div style="font-size:11px;color:#6b7280;"><strong>Link:</strong> ${escapeHtml(ad.link)}</div>
      </td>
    </tr>
  </table>`;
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

function formatUsdOrNull(n: number | null): string {
  if (n === null || n === undefined) return "—";
  return `$${n.toFixed(2)}`;
}

function formatNumberOrNull(n: number | null): string {
  if (n === null || n === undefined) return "—";
  return n.toFixed(2);
}
