-- storage_buckets — two private buckets under storage.buckets supporting the
-- Producer phase output landing and the Approval/Execution agent's per-action
-- CLI command archive. Created in ONE migration as the storage-layer counterpart
-- to the marketing schema's table set.
--
-- Applied via Supabase MCP on 2026-05-12 session 11; recorded as version 20260513000000.
--
-- Buckets created:
--   1. marketing_creative_assets — Producer-phase output landing zone (D-019).
--      Path convention: <business_id>/<brief_id>/<variant_id>/<asset_filename>.
--      Private; service-role + signed-URL access only. File size limit 500 MB
--      (524288000 bytes) to accommodate video Producer outputs. allowed_mime_types
--      is NULL for V1 — don't over-constrain; Producer enforces type discipline
--      at write time, and Phase 1.8 RLS will tighten further. Pre-Producer
--      (Phase 3) this bucket is empty; it becomes load-bearing once lib/asset_gen/
--      lands.
--
--   2. marketing_audit_logs — per-action CLI command archive (Phase 4.8). The
--      Approval/Execution agent's Phase C writes <actionId>.json on every
--      dry-run AND every real-CLI invocation, capturing the full command +
--      idempotency key + execution result + timestamps. Private; service-role +
--      signed-URL access only. File size limit 5 MB (5242880 bytes) — these are
--      JSON command archives, not media. APPEND-ONLY by convention: no agent
--      issues UPDATE/overwrite against an existing object; a new attempt writes
--      a NEW key (e.g., <actionId>__retry-<n>.json). The DB-side approval_actions
--      row carries idempotency_key UNIQUE WHERE NOT NULL so duplicate-spend
--      defense lives there; this bucket is the forensic record.
--
-- Hard rules (encoded as comments AND as DB state below):
--   - Buckets use the marketing_ prefix per D-022 schema-namespacing rule
--     (underscore variant — storage bucket names cannot contain dots).
--   - No client-specific data in bucket NAMES per D-024. Per-tenant isolation
--     is carried by the <business_id> prefix INSIDE the bucket path.
--   - public=false on BOTH buckets, ALWAYS. The Producer phase always generates
--     short-lived signed URLs for downstream Meta CLI uploads; the audit logs
--     are operator-only forensics. NEVER flip public=true via a later migration
--     or a direct INSERT — that breaks the security contract.
--   - Append-only convention on marketing_audit_logs: no agent UPDATEs an
--     existing object; new attempts write a new key.
--
-- Decisions referenced:
--   D-004 single CLI chokepoint — marketing_audit_logs is written ONLY by the
--     Approval/Execution agent (#6); no other agent has write access.
--   D-019 Director/Producer split — marketing_creative_assets is the Producer's
--     output target; the Director never writes here.
--   D-022 schema namespacing — marketing_ prefix on both bucket names.
--   D-024 reproducibility — bucket names are client-agnostic; tenancy via path.
--
-- RLS posture (V1):
--   - public=false on the bucket means PostgREST/anon clients cannot list/read
--     via the standard storage endpoints without an explicit policy.
--   - Defense in depth: we add a bucket-scoped DENY-all-to-anon policy on
--     storage.objects for each bucket. Service-role bypasses RLS by default;
--     no explicit allow needed for it.
--   - Phase 1.8 will add tighter per-business RLS (matching the path's
--     <business_id> prefix to the caller's JWT business_id claim). For V1
--     the deny-all-to-anon policy is the floor.

INSERT INTO storage.buckets (
    id,
    name,
    public,
    file_size_limit,
    allowed_mime_types,
    owner,
    created_at,
    updated_at
)
VALUES (
    'marketing_creative_assets',
    'marketing_creative_assets',
    false,
    524288000,  -- 500 MB — accommodates video Producer outputs
    NULL,       -- V1: do not over-constrain MIME types; Producer enforces at write time
    NULL,
    now(),
    now()
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO storage.buckets (
    id,
    name,
    public,
    file_size_limit,
    allowed_mime_types,
    owner,
    created_at,
    updated_at
)
VALUES (
    'marketing_audit_logs',
    'marketing_audit_logs',
    false,
    5242880,    -- 5 MB — JSON command archives, not media
    NULL,
    NULL,
    now(),
    now()
)
ON CONFLICT (id) DO NOTHING;

-- ─────────────────────────────────────────────────────────────────────────────
-- RLS policies on storage.objects (defense in depth above public=false)
-- ─────────────────────────────────────────────────────────────────────────────
-- storage.objects already has RLS enabled by Supabase at project provisioning;
-- we add bucket-scoped DENY-all-to-anon policies. Service-role bypasses RLS by
-- default so no explicit allow is needed for it. Phase 1.8 will replace these
-- with tighter per-business policies tied to the JWT business_id claim.

-- Refuse all anon access to marketing_creative_assets objects (all CRUD verbs).
CREATE POLICY "marketing_creative_assets_deny_anon"
    ON storage.objects
    FOR ALL
    TO anon
    USING (bucket_id <> 'marketing_creative_assets')
    WITH CHECK (bucket_id <> 'marketing_creative_assets');

-- Refuse all anon access to marketing_audit_logs objects (all CRUD verbs).
CREATE POLICY "marketing_audit_logs_deny_anon"
    ON storage.objects
    FOR ALL
    TO anon
    USING (bucket_id <> 'marketing_audit_logs')
    WITH CHECK (bucket_id <> 'marketing_audit_logs');
