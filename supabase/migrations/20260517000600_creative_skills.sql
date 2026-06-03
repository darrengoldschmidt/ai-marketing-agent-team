-- creative_skills — D-052 winner→skill promotion pipeline.
-- CREATEs marketing.creative_skills: the table that stores versioned,
-- reusable Producer recipes derived from variants whose post-launch metrics
-- cleared a lift threshold. Plus ALTERs marketing.produced_assets to add the
-- skill_id back-reference for Analytics joins (wins-by-skill).
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- What is a "skill"
-- ─────────────────────────────────────────────────────────────────────────────
-- A skill is a NAMED, VERSIONED Producer recipe: prompt template + backend +
-- style_preset + aspect_ratio + (optional) reference image. The Director
-- consumes skills via the `availableSkills[]` Input — when a skill matches
-- the brief's requested style_preset for this business, the Director cites
-- the skill_id on the variant and uses the skill's `prompt_template` as the
-- base for `visualSpec.imageOrVideoDescription` rather than generating from
-- scratch.
--
-- The point is COMPOUNDING QUALITY: a winning variant's prompt pattern stops
-- being a one-off and becomes a reusable starting point for future variants.
-- The operator's YouTube transcript named this as the engine of long-term
-- agent improvement ("reverse-engineer a skill from this prompt so any time
-- I ask for a hypermotion-style video, it's always consistent").
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why nullable business_id (cross-business templates)
-- ─────────────────────────────────────────────────────────────────────────────
-- Most skills are per-business: the brand's voice, products, and audience
-- live on `business_profiles`. But some skills are about visual MECHANICS
-- that transfer across brands — e.g., "calm-direct portrait with rim light +
-- warm wood" is a composition pattern, not brand voice. Those skills get
-- `business_id IS NULL` (template-level) and any business's Director MAY
-- cite them.
--
-- The lookup logic (Director-side): prefer per-business skill (business_id
-- match) over template-level (business_id NULL) when both match the
-- requested style_preset. Tests cover both paths.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why version + retired_at instead of edit-in-place (D-053 pairing)
-- ─────────────────────────────────────────────────────────────────────────────
-- D-053 requires append-only versioning of skills: when the operator edits
-- a variant generated via a skill, that edit appends to skill_revisions and
-- a weekly mode=skill_refinement run proposes a `version + 1` of the
-- prompt_template. The old version doesn't get DELETEd — `retired_at` is
-- set on the prior version, the new row gets `version = prior + 1`, and
-- both rows coexist (the active one is the latest non-retired version).
--
-- This means: lookups always filter `retired_at IS NULL` (active only). The
-- UNIQUE constraint on (business_id, name, version) lets multiple versions
-- coexist; the (business_id, name) WHERE retired_at IS NULL partial unique
-- index ensures at most one ACTIVE version per name per business.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why activated_at separate from created_at
-- ─────────────────────────────────────────────────────────────────────────────
-- mode=skill_promotion creates a DRAFT row (proposed-but-not-approved). The
-- operator approves via the email flow (extends existing send_approval_email
-- pipeline — future Phase 5.x). On approval, `activated_at` is set; until
-- then, the Director does NOT load this skill into availableSkills[]. This
-- prevents auto-application of an unproved skill — the operator has to
-- consciously activate.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-052 — this migration (table + skill_id back-ref).
--   D-053 — pairing — skill_revisions append-only version history;
--           refinement loop lands in a separate migration.
--   D-006 — two-step approval; skill activation routes through the existing
--           email approval pipeline (extends, not replaces, the Build/Launch
--           two-step).
--   D-008 — sample_size >= 3 statistical floor for any cross-campaign
--           learning surface; same floor applies here.
--   D-019 — Director/Producer split; skills are a Director-side concept
--           (Director chooses to cite a skill_id) that surfaces on the
--           produced_assets row (Producer threads the skill_id through).
--   D-021 — telemetry keys; skill_id becomes a new D-021 axis once
--           Analytics rollups join wins-by-skill.
--   D-022 — schema namespacing.
--   D-024 — reproducibility (no client identifiers in DDL).

CREATE TABLE marketing.creative_skills (
    skill_id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- NULLABLE: template-level skills (cross-business) carry business_id=NULL
    business_id             UUID NULL REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    name                    TEXT NOT NULL CHECK (length(name) > 0),
    description             TEXT NULL,
    style_preset            TEXT NOT NULL CHECK (style_preset IN (
        'editorial_documentary',
        'typographic_poster',
        'pov_native',
        'environmental_gritty',
        'framework_diagram',
        'hypermotion'
    )),
    prompt_template         TEXT NOT NULL CHECK (length(prompt_template) > 0),
    backend                 TEXT NOT NULL CHECK (length(backend) > 0),
    aspect_ratio            TEXT NOT NULL CHECK (aspect_ratio IN ('1:1', '4:5', '9:16', '16:9')),
    reference_image_url     TEXT NULL,
    derived_from_asset_id   UUID NULL,
    derived_from_variant_id TEXT NULL,
    lift_score              NUMERIC NULL CHECK (lift_score IS NULL OR lift_score >= 0),
    sample_size             INTEGER NULL CHECK (sample_size IS NULL OR sample_size >= 3),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    activated_at            TIMESTAMPTZ NULL,  -- NULL = draft (not yet operator-approved)
    last_used_at            TIMESTAMPTZ NULL,
    usage_count             INTEGER NOT NULL DEFAULT 0 CHECK (usage_count >= 0),
    version                 INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    retired_at              TIMESTAMPTZ NULL,
    notes                   TEXT NULL,
    UNIQUE (business_id, name, version)
);

-- Partial unique index: at most one ACTIVE (non-retired) version per
-- (business_id, name). Template-level skills (business_id IS NULL) use the
-- name as the unique key across the global namespace; per-business skills
-- scope by business_id.
CREATE UNIQUE INDEX creative_skills_active_per_name_idx
    ON marketing.creative_skills (COALESCE(business_id::text, '__template__'), name)
    WHERE retired_at IS NULL;

-- Lookup index for the Director's availableSkills[] pre-fetch: filter by
-- business_id (or NULL for template-level) + style_preset + active.
CREATE INDEX creative_skills_lookup_idx
    ON marketing.creative_skills (business_id, style_preset)
    WHERE retired_at IS NULL AND activated_at IS NOT NULL;

COMMENT ON TABLE marketing.creative_skills IS
'D-052 — versioned reusable Producer recipes derived from winning variants. Director consumes via availableSkills[] Input; when a skill matches the brief''s style_preset, variant cites skill_id and uses prompt_template as the base. business_id NULL = template-level (cross-business). Skills are append-only versioned (D-053 pairing): on refinement, a new version row INSERTs and prior row''s retired_at is set; both coexist. activated_at NULL = draft (proposed but not operator-approved); Director does NOT load draft skills into availableSkills[]. The CHECK constraints enforce style_preset (matches D-060 6-value enum), aspect_ratio (matches existing Producer enum), sample_size >= 3 (D-008 statistical floor). The two indexes support the Director''s lookup pattern: scoped by (business_id, style_preset, active).';

COMMENT ON COLUMN marketing.creative_skills.business_id IS
'D-052 — NULL for template-level skills (cross-business visual mechanics like "calm-direct portrait with rim light"). Per-business skills set this to the marketing.business_profiles.id. Lookup precedence: per-business wins over template-level when both match the requested style_preset.';

COMMENT ON COLUMN marketing.creative_skills.activated_at IS
'D-052 — NULL = draft skill (created by mode=skill_promotion, awaiting operator approval). Non-null = active (operator approved via email; Director may load into availableSkills[]). Activation flow extends the existing send_approval_email Edge Function (future Phase 5.x); the table-level support lands here. Director NEVER loads a skill with activated_at IS NULL.';

COMMENT ON COLUMN marketing.creative_skills.retired_at IS
'D-052 + D-053 — non-null = retired (a newer version has been activated). Lookups filter retired_at IS NULL. The two-version invariant: at most one ACTIVE version per (business_id, name) at any time, enforced by the partial unique index. retired_at is set by mode=skill_refinement when a new version activates.';

-- ─────────────────────────────────────────────────────────────────────────────
-- ALTER produced_assets: add skill_id back-reference for Analytics joins
-- ─────────────────────────────────────────────────────────────────────────────
-- The variant cites skill_id in the brief (variantPlan[i].skill_id, JSONB on
-- creative_briefs). The Producer threads the skill_id through to the
-- produced_assets row so Analytics can JOIN wins-by-skill without parsing
-- the brief''s JSONB body. NULL when the variant did NOT cite a skill (cold-
-- start cycles or skill-less variants).

ALTER TABLE marketing.produced_assets
    ADD COLUMN skill_id UUID NULL REFERENCES marketing.creative_skills(skill_id) ON DELETE SET NULL;

CREATE INDEX produced_assets_skill_id_idx
    ON marketing.produced_assets (business_id, skill_id)
    WHERE skill_id IS NOT NULL;

COMMENT ON COLUMN marketing.produced_assets.skill_id IS
'D-052 — back-reference to the marketing.creative_skills row the variant cited (NULL when the variant did NOT cite a skill — cold-start cycles or skill-less variants). FK ON DELETE SET NULL: if a skill is permanently deleted (rare; retired_at is the normal path), the produced_assets row keeps its audit trail intact. Analytics joins wins-by-skill via this column without parsing creative_briefs.variant_plan JSONB.';
