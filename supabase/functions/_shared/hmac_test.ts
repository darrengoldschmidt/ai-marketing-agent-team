// Smoke test for the shared HMAC primitives.
//
// Run:
//   deno test supabase/functions/_shared/hmac_test.ts
//
// Six cases: sign+verify round-trip, tampered signature rejection, tampered
// action_id rejection, tampered decision rejection, expired URL rejection,
// empty-secret refusal. Mirrors the discipline of lib/orchestrator/validate_test.py
// and lib/meta_cli/commands_test.py — stdlib-only (no test framework).

import {
  canonicalPayload,
  mintNonce,
  signApprovalUrl,
  verifyApprovalUrl,
} from "./hmac.ts";

const SECRET = "test-signing-secret-do-not-use-in-prod";
const ACTION_ID = "00000000-0000-0000-0000-000000000001";

function assert(condition: boolean, label: string): void {
  if (!condition) {
    throw new Error(`ASSERTION FAILED: ${label}`);
  }
}

function inFuture(minutes: number): string {
  return new Date(Date.now() + minutes * 60_000).toISOString();
}

function inPast(minutes: number): string {
  return new Date(Date.now() - minutes * 60_000).toISOString();
}

Deno.test("case 1 — sign + verify round-trips cleanly", async () => {
  const nonce = mintNonce();
  const expiresAt = inFuture(60);
  const { hexSignature } = await signApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    SECRET,
  );
  const result = await verifyApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    hexSignature,
    SECRET,
  );
  assert(result.valid === true, "valid should be true on clean round-trip");
  assert(result.reason === "ok", "reason should be 'ok'");
});

Deno.test("case 2 — tampered signature is rejected with reason='hmac_mismatch'", async () => {
  const nonce = mintNonce();
  const expiresAt = inFuture(60);
  const { hexSignature } = await signApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    SECRET,
  );
  // Flip one hex character. The constant-time compare must still reject.
  const tampered = (hexSignature[0] === "a" ? "b" : "a") + hexSignature.slice(1);
  const result = await verifyApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    tampered,
    SECRET,
  );
  assert(result.valid === false, "valid should be false on tampered sig");
  assert(result.reason === "hmac_mismatch", `reason should be hmac_mismatch, got ${result.reason}`);
});

Deno.test("case 3 — tampered action_id is rejected (HMAC covers action_id)", async () => {
  const nonce = mintNonce();
  const expiresAt = inFuture(60);
  const { hexSignature } = await signApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    SECRET,
  );
  // Attacker swaps in a different action_id but keeps the original sig.
  const ATTACKER_ACTION_ID = "00000000-0000-0000-0000-000000009999";
  const result = await verifyApprovalUrl(
    ATTACKER_ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    hexSignature,
    SECRET,
  );
  assert(result.valid === false, "valid should be false");
  assert(result.reason === "hmac_mismatch", `reason should be hmac_mismatch, got ${result.reason}`);
});

Deno.test("case 4 — tampered decision is rejected (HMAC covers decision)", async () => {
  const nonce = mintNonce();
  const expiresAt = inFuture(60);
  // Sign an 'approved' URL.
  const { hexSignature } = await signApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    SECRET,
  );
  // Attacker presents the same sig with decision swapped to 'rejected'.
  const result = await verifyApprovalUrl(
    ACTION_ID,
    "rejected",
    nonce,
    expiresAt,
    hexSignature,
    SECRET,
  );
  assert(result.valid === false, "valid should be false");
  assert(result.reason === "hmac_mismatch", `reason should be hmac_mismatch, got ${result.reason}`);
});

Deno.test("case 5 — expired URL is rejected with reason='expired'", async () => {
  const nonce = mintNonce();
  const expiresAt = inPast(5); // 5 minutes ago
  const { hexSignature } = await signApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    SECRET,
  );
  const result = await verifyApprovalUrl(
    ACTION_ID,
    "approved",
    nonce,
    expiresAt,
    hexSignature,
    SECRET,
  );
  assert(result.valid === false, "valid should be false on expired URL");
  assert(result.reason === "expired", `reason should be expired, got ${result.reason}`);
});

Deno.test("case 6 — empty secret refuses to sign", async () => {
  let threw = false;
  try {
    await signApprovalUrl(ACTION_ID, "approved", mintNonce(), inFuture(60), "");
  } catch (err) {
    threw = true;
    assert(
      (err as Error).message.includes("EMAIL_SIGNING_SECRET"),
      `error should name the env var, got: ${(err as Error).message}`,
    );
  }
  assert(threw, "signApprovalUrl should throw on empty secret");

  // Verify side returns a structured failure instead of throwing — Edge
  // Function callers can write a 500 with a clean error_kind.
  const result = await verifyApprovalUrl(
    ACTION_ID,
    "approved",
    mintNonce(),
    inFuture(60),
    "deadbeef".repeat(8),
    "",
  );
  assert(result.valid === false, "valid should be false with empty secret");
  assert(
    result.reason === "signing_secret_missing",
    `reason should be signing_secret_missing, got ${result.reason}`,
  );
});

Deno.test("bonus — canonicalPayload is the documented `|`-joined shape", () => {
  const got = canonicalPayload("aid", "approved", "nonce123", "2026-05-12T00:00:00Z");
  assert(
    got === "aid|approved|nonce123|2026-05-12T00:00:00Z",
    `payload shape changed unexpectedly; got: ${got}`,
  );
});
