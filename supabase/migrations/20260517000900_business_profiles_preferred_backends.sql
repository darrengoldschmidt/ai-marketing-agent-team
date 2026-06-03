-- business_profiles_preferred_backends — D-059 multi-model spread preferences.
-- ALTERs marketing.business_profiles to add a JSONB column the Director reads
-- to decide whether to render a variant in single-backend mode (preferred
-- already known) OR spread mode (still exploring which backend best renders
-- this brand's style at this style_preset).
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Shape of the map
-- ─────────────────────────────────────────────────────────────────────────────
-- preferred_backends is a JSONB OBJECT mapping style_preset → backend:
--   {
--     "editorial_documentary": "flux2_pro",
--     "typographic_poster":    "seedream_4_5",
--     "pov_native":            "flux2_pro",
--     "hypermotion":           "cinematic_studio_3_0"
--   }
--
-- The Director reads this on every variant: if `preferred_backends[
-- variant.style_preset]` is set, the variant renders single-backend
-- (no spread). If unset AND the brand is fresh (no winners yet for this
-- style_preset), the Director sets `variant.backendRouting.spread=true`
-- so the Producer renders across the canonical spread list and the
-- operator can pick.
--
-- Once the operator picks a winner from a spread render, they (or a
-- future Analytics-driven trigger) UPDATE this column adding the
-- {style_preset: winning_backend} entry. Subsequent variants for that
-- preset render single-backend with the chosen winner.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why a single JSONB column (not a side table)
-- ─────────────────────────────────────────────────────────────────────────────
-- The map is small (≤ 6 entries per business — one per style_preset) and
-- read on every Producer call. A side table would force a JOIN on every
-- variant render. JSONB collocates with the rest of the brand surface
-- (brand_voice, forbidden_claims, hard_floors, daily_spend_cap,
-- brand_reference_assets, ledger_sheet_id) and reads in one row fetch.
--
-- Validation is at the application layer — the Director's Hard Rule
-- (creative-and-copy.md) enforces backend ∈ {flux2_pro, seedream_4_5,
-- veo_3_1_fast, cinematic_studio_3_0, soul, elevenlabs_multilingual_v2}
-- and style_preset ∈ {<the 6-value D-060 enum>}. We do NOT add a
-- DB-side CHECK on JSONB keys/values because the backend set is expected
-- to grow (D-007 is a V1 lock; new providers land in future phases) and
-- the application layer is the single source of truth for the lock list.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-059 — this migration.
--   D-007 — V1 model lock-in (Flux 2 Pro / Seedream / Veo / ElevenLabs /
--           Higgsfield). The values in this map MUST match the lock list.
--   D-019 — Director/Producer split; Director reads this map at brief time.
--   D-022 — schema namespacing.
--   D-024 — reproducibility (no client-specific data in DDL).
--   D-052 — creative_skills also reads this map: a skill's backend SHOULD
--           match the business's preferred_backends entry for the skill's
--           style_preset when both exist.
--   D-060 — style_preset enum (the keys of this map).

ALTER TABLE marketing.business_profiles
    ADD COLUMN preferred_backends JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE marketing.business_profiles
    ADD CONSTRAINT business_profiles_preferred_backends_is_object
        CHECK (jsonb_typeof(preferred_backends) = 'object');

COMMENT ON COLUMN marketing.business_profiles.preferred_backends IS
'D-059 — JSONB map from style_preset (D-060 enum: editorial_documentary / typographic_poster / pov_native / environmental_gritty / framework_diagram / hypermotion) to the operator''s preferred backend for that preset on this business (e.g., "editorial_documentary": "flux2_pro"). Director reads this on every variant: when the requested style_preset has a preferred backend mapped, render single-backend; when unset, default to spread mode (variantPlan[i].backendRouting.spread=true) so the Producer explores backends and the operator can pick. The map starts empty for fresh brands; operators (or future Analytics signals) populate it after spread renders surface a winning backend. CHECK constraint enforces object shape at the column level. Backend value validation is at the application layer (Director Hard Rule) because the backend lock list (D-007) may grow over time.';
