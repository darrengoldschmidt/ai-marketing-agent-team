-- brand_assets_bucket_and_brand_reference_assets — D-063 + D-058 dependency.
-- Lands the OPERATOR-INPUT brand-asset surface that the Producer's reference-image
-- fidelity guardrail (D-058) reads from. Two changes in one migration because
-- they are inseparable: the bucket holds the bytes, the JSONB slot map points to
-- the URLs inside the bucket. Splitting them would leave a half-functional state.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why a NEW bucket (not just a folder in marketing_creative_assets)
-- ─────────────────────────────────────────────────────────────────────────────
-- marketing_creative_assets holds Producer-OUTPUT assets — agent-generated,
-- ephemeral by lifecycle, regenerated per cycle. marketing_brand_assets holds
-- operator-INPUT reference material — human-curated, stable, the input the
-- Producer reads from. Mixing the two breaks two invariants:
--
--   1. Lifecycle: a Producer cleanup job that archives old creative assets
--      would clobber operator-uploaded reference images if they shared a bucket.
--   2. Trust boundary: Producer output is "agent wrote it"; brand assets are
--      "operator wrote it." Distinct buckets make the audit trail unambiguous.
--
-- Path convention (enforced by Producer hard rule, not by storage DDL):
--   <business_id>/<asset_kind>/<filename>
-- where asset_kind ∈ {product, logo, model_release, mood_board, voice_sample}.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why a JSONB slot map on business_profiles (not a separate brand_assets table)
-- ─────────────────────────────────────────────────────────────────────────────
-- The slot map is small (typically 3-7 named slots per business), read on every
-- Producer call, and never queried independently of the business_profile. A
-- side table would force every Producer call to JOIN through business_id; the
-- JSONB column collocates with the rest of the brand surface (brand_voice,
-- forbidden_claims, hard_floors, daily_spend_cap, preferred_backends future)
-- and reads in one row fetch.
--
-- Slot map shape (validated by Producer at read time, not by DB constraint —
-- operator may add new slot names as products evolve):
--   {
--     "primary_product": "<bucket URL>",
--     "logo": "<bucket URL>",
--     "model": "<bucket URL>",
--     "mood_board": "<bucket URL>",
--     "voice_sample": "<bucket URL>",
--     "<product_sku_1>": "<bucket URL>",
--     "<product_sku_2>": "<bucket URL>",
--     ...
--   }
--
-- The Producer looks up `brand_reference_assets[<creative_brief.variant.product_sku>]`
-- when product_sku is set on a variant, falling back to `primary_product` when
-- the SKU-specific slot is missing.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Hard rules (encoded as comments AND enforced at the application layer)
-- ─────────────────────────────────────────────────────────────────────────────
--   - public=false on marketing_brand_assets. Brand assets are private; signed
--     URLs only. NEVER flip to public via a later migration.
--   - File size limit 50 MB — accommodates high-resolution product photography
--     and short voice samples. NOT video-sized (Producer videos live in the
--     other bucket and are agent-generated, not operator-uploaded).
--   - Append-only convention: re-uploading the same path overwrites the prior
--     bytes (Supabase Storage default), but the operator is expected to version
--     new assets with versioned filenames (e.g., `primary_product_v2.png`) so
--     the audit trail of which reference was active at each Producer call is
--     preserved via the produced_assets.reference_image_url column (D-058).
--
-- Decisions referenced:
--   D-058 — reference-image fidelity guardrail (this is the dependency).
--   D-063 — marketing_brand_assets bucket convention (this migration).
--   D-022 — schema namespacing (marketing_ prefix on bucket name).
--   D-024 — reproducibility (bucket name client-agnostic; tenancy via path).

-- ─────────────────────────────────────────────────────────────────────────────
-- Part 1: marketing_brand_assets storage bucket (D-063)
-- ─────────────────────────────────────────────────────────────────────────────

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
    'marketing_brand_assets',
    'marketing_brand_assets',
    false,
    52428800,   -- 50 MB — high-res product photography + short voice samples
    NULL,       -- V1: do not over-constrain MIME types; Producer validates at read time
    NULL,
    now(),
    now()
)
ON CONFLICT (id) DO NOTHING;

-- Defense-in-depth RLS: deny-all-to-anon on storage.objects for this bucket.
-- Matches the pattern from 20260513000000_storage_buckets.sql. Service-role
-- bypasses RLS by default. Phase 1.8 will replace with per-business RLS tied
-- to JWT business_id claim.
CREATE POLICY "marketing_brand_assets_deny_anon"
    ON storage.objects
    FOR ALL
    TO anon
    USING (bucket_id <> 'marketing_brand_assets')
    WITH CHECK (bucket_id <> 'marketing_brand_assets');

-- ─────────────────────────────────────────────────────────────────────────────
-- Part 2: business_profiles.brand_reference_assets JSONB slot map (D-058 dep)
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE marketing.business_profiles
    ADD COLUMN brand_reference_assets JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE marketing.business_profiles
    ADD CONSTRAINT business_profiles_brand_reference_assets_is_object
        CHECK (jsonb_typeof(brand_reference_assets) = 'object');

COMMENT ON COLUMN marketing.business_profiles.brand_reference_assets IS
'D-058 / D-063 — JSONB slot map from asset name (e.g., "primary_product", "logo", "<product_sku>") to a marketing_brand_assets bucket URL. Read by the Producer when binding a reference image to an image-to-image generation call. The CHECK constraint business_profiles_brand_reference_assets_is_object enforces object shape at the column level. Slot names are NOT enforced by DDL — operator may add new keys (typically per product SKU) without a migration. The Producer''s D-058 hard rule looks up brand_reference_assets[variant.product_sku] first, falls back to brand_reference_assets["primary_product"] when SKU-specific slot is missing, surfaces fidelity_check=not_applicable when no reference is bound.';
