// Shared HMAC primitives for the email-approval pipeline (Phase 5.3 + 5.4).
//
// Two Edge Functions consume this module:
//   - send_approval_email (Phase 5.3)        signs three URLs per ApprovalCard.
//   - receive_approval_decision (Phase 5.4)  verifies a single URL when the operator clicks.
//
// Canonical signing payload: action_id || decision || nonce || expires_at
// concatenated with the `|` separator (so two different field values can never
// collide with a third by accident). HMAC-SHA256 over the UTF-8 bytes using
// EMAIL_SIGNING_SECRET. Returned signature is lowercase hex.
//
// Deno standard library only — no npm imports. Runs on Supabase Edge runtime.

const SEPARATOR = "|";
const HEX_CHARS = "0123456789abcdef";

/**
 * Result shape for {@link verifyApprovalUrl}. `valid=false` always carries a
 * machine-readable `reason` so the calling Edge Function can write a useful
 * error_kind.
 */
export interface VerifyResult {
  valid: boolean;
  reason: string;
}

/**
 * Mint a 32-byte cryptographically-random nonce as a 64-char lowercase hex
 * string. Baked into all three signed URLs for one ApprovalCard so the
 * decision side can reject replays whose nonce does not match the stored
 * approval_actions.nonce.
 */
export function mintNonce(): string {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  return bytesToHex(bytes);
}

/**
 * Canonical signing string. Exposed so tests can inspect the exact bytes
 * being signed; production callers go through {@link signApprovalUrl} and
 * {@link verifyApprovalUrl}.
 */
export function canonicalPayload(
  actionId: string,
  decision: string,
  nonce: string,
  expiresAt: string,
): string {
  return [actionId, decision, nonce, expiresAt].join(SEPARATOR);
}

/**
 * Sign a single decision URL. Returns the hex signature plus a ready-to-append
 * query string (no leading `?`) carrying every field the verifier needs.
 *
 * Throws if `secret` is empty — callers must read EMAIL_SIGNING_SECRET from
 * env at cold start and refuse to serve traffic when missing.
 *
 * Accepts the original approval intents (Phase 5.3/5.4) AND the D-057 +
 * D-052 + D-053 extensions: `promote_to_build` (D-057 ledger promote click),
 * `activate_skill` / `reject_skill` (D-052 skill activation), and
 * `approve_skill_v2` / `reject_skill_v2` (D-053 refinement proposal).
 */
export type DecisionIntent =
  | "approved"
  | "rejected"
  | "edit"
  | "promote_to_build"
  | "activate_skill"
  | "reject_skill"
  | "approve_skill_v2"
  | "reject_skill_v2";

const VALID_DECISIONS: ReadonlySet<DecisionIntent> = new Set([
  "approved",
  "rejected",
  "edit",
  "promote_to_build",
  "activate_skill",
  "reject_skill",
  "approve_skill_v2",
  "reject_skill_v2",
]);

export async function signApprovalUrl(
  actionId: string,
  decision: DecisionIntent,
  nonce: string,
  expiresAt: string,
  secret: string,
): Promise<{ urlQueryString: string; hexSignature: string }> {
  if (!secret) {
    throw new Error("EMAIL_SIGNING_SECRET is empty; refuse to sign");
  }
  if (!VALID_DECISIONS.has(decision)) {
    throw new Error(`unknown_decision_intent: ${decision}`);
  }
  const payload = canonicalPayload(actionId, decision, nonce, expiresAt);
  const hexSignature = await hmacSha256Hex(payload, secret);
  const urlQueryString = [
    `action_id=${encodeURIComponent(actionId)}`,
    `decision=${encodeURIComponent(decision)}`,
    `nonce=${encodeURIComponent(nonce)}`,
    `expires_at=${encodeURIComponent(expiresAt)}`,
    `sig=${encodeURIComponent(hexSignature)}`,
  ].join("&");
  return { urlQueryString, hexSignature };
}

/**
 * Verify a single decision URL. Performs constant-time signature comparison
 * (Deno does not expose `crypto.timingSafeEqual` on the std runtime as of this
 * writing — we implement an explicit XOR loop and document why below) AND
 * checks `expires_at` against wall-clock now. Returns the failure reason so
 * the Edge Function can surface a clean error.
 *
 * The expiry check lives here so a tampered `expires_at` re-signed by an
 * attacker still fails — the HMAC covers the field too, so any post-issuance
 * change invalidates the signature.
 */
export async function verifyApprovalUrl(
  actionId: string,
  decision: string,
  nonce: string,
  expiresAt: string,
  providedSig: string,
  secret: string,
  nowMs: number = Date.now(),
): Promise<VerifyResult> {
  if (!secret) {
    return { valid: false, reason: "signing_secret_missing" };
  }
  if (!actionId || !decision || !nonce || !expiresAt || !providedSig) {
    return { valid: false, reason: "missing_field" };
  }
  if (!VALID_DECISIONS.has(decision as DecisionIntent)) {
    return { valid: false, reason: "unknown_decision_intent" };
  }
  const payload = canonicalPayload(actionId, decision, nonce, expiresAt);
  const expectedHex = await hmacSha256Hex(payload, secret);
  if (!constantTimeEqualHex(expectedHex, providedSig)) {
    return { valid: false, reason: "hmac_mismatch" };
  }
  const expiresMs = Date.parse(expiresAt);
  if (Number.isNaN(expiresMs)) {
    return { valid: false, reason: "expires_at_unparseable" };
  }
  if (nowMs >= expiresMs) {
    return { valid: false, reason: "expired" };
  }
  return { valid: true, reason: "ok" };
}

/**
 * HMAC-SHA256 over UTF-8 bytes, returning lowercase hex. Uses Web Crypto.
 */
async function hmacSha256Hex(payload: string, secret: string): Promise<string> {
  const enc = new TextEncoder();
  const keyData = enc.encode(secret);
  const msgData = enc.encode(payload);
  const key = await crypto.subtle.importKey(
    "raw",
    keyData,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sigBytes = new Uint8Array(await crypto.subtle.sign("HMAC", key, msgData));
  return bytesToHex(sigBytes);
}

/**
 * Constant-time hex string equality. We compare hex (not raw bytes) because
 * the wire format is hex; converting both sides to bytes first would just
 * shift the comparison surface without removing it. Length-mismatch is
 * detected up front, but we still walk the longer string so an attacker
 * cannot distinguish a length mismatch from a content mismatch by timing.
 *
 * NOTE on Deno: at time of writing, `crypto.timingSafeEqual` is NOT exposed
 * on the Edge runtime's globals. We implement the XOR loop ourselves and
 * keep this helper isolated so a future runtime that ships the primitive
 * can replace the body without changing call sites.
 */
function constantTimeEqualHex(a: string, b: string): boolean {
  const aLower = a.toLowerCase();
  const bLower = b.toLowerCase();
  const len = Math.max(aLower.length, bLower.length);
  let diff = aLower.length === bLower.length ? 0 : 1;
  for (let i = 0; i < len; i++) {
    const ca = i < aLower.length ? aLower.charCodeAt(i) : 0;
    const cb = i < bLower.length ? bLower.charCodeAt(i) : 0;
    diff |= ca ^ cb;
  }
  return diff === 0;
}

function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    out += HEX_CHARS[(b >> 4) & 0x0f];
    out += HEX_CHARS[b & 0x0f];
  }
  return out;
}
