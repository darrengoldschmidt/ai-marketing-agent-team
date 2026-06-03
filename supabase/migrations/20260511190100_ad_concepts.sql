-- ad_concepts — per-variant ad packaging artifact under the D-019 Director/Producer split.
-- One row per variant inside a creative_brief. Snapshots the variant's copy and visualSpec
-- so the Meta Campaign agent (#4) can package campaign / ad set / ad rows without re-reading
-- creative_briefs.variant_plan element-by-element. Carries the full D-021 telemetry key set
-- (business_id, campaign_brief_id, brief_id, variant_id, hook_id, intent_filter_id,
-- matrix_coords) so Analytics rollups can slice by axis from concept-level data.
--
-- The relationship: creative_briefs.variant_plan[i] (Director-authored variant spec, JSONB)
-- is the source of truth for what to render; produced_assets rows (Producer outputs) carry
-- the rendered URIs + reproducibility prompts; ad_concepts is the packaged unit consumed
-- by Meta Campaign — one row per variant, denormalized for fast lookup.
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511190100.
--
-- Decisions referenced:
--   D-019 Director/Producer split — ad_concepts is the per-variant artifact downstream of
--     creative_briefs.variant_plan, before Meta Campaign packaging.
--   D-021 telemetry keys — ad_concepts carries every axis key so Analytics doesn't have
--     to join through creative_briefs to slice by hook_id / intent_filter_id / matrix_coords.
--   D-022 schema namespacing — all objects under the marketing schema.
--   D-024 reproducibility — no client data committed; rows inserted at runtime by the
--     Creative and Copy agent (#3) Director phase.

CREATE TABLE marketing.ad_concepts (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- brief_id is the creative_briefs row this concept is part of (D-021).
    brief_id UUID NOT NULL
        REFERENCES marketing.creative_briefs(id) ON DELETE CASCADE,

    -- Producer-assigned variant identifier. TEXT (not UUID) — matches
    -- creative_briefs.variant_plan[i].variant_id and produced_assets.variant_id.
    -- The same variant_id appears on every produced_assets row that belongs to this concept.
    variant_id TEXT NOT NULL,

    -- D-021 telemetry keys. SET NULL on parent delete so concept rows survive even if
    -- the upstream hook or filter is retired — analytics history outlives the source.
    hook_id UUID
        REFERENCES marketing.hook_libraries(id) ON DELETE SET NULL,
    intent_filter_id UUID
        REFERENCES marketing.intent_filters(id) ON DELETE SET NULL,

    -- D-021 matrix coords. Nullable: only set when the parent brief carries a matrix_test_id.
    -- Application-enforced to match one of the cells in the linked matrix_tests row.
    matrix_coords JSONB,

    -- Identity + categorization.
    concept_name TEXT NOT NULL,
    angle TEXT,

    -- Format matches the CreativeBrief.schema.json enum and creative_briefs.variant_plan[i].format.
    -- TEXT + CHECK (not enum) because the set evolves with new ad formats.
    format TEXT NOT NULL
        CHECK (format IN ('static_image', 'video', 'carousel', 'reel')),

    -- Copy block — snapshotted from creative_briefs.variant_plan[i].copy at concept creation.
    -- Stored as columns (not a single JSONB blob) so Meta Campaign can SELECT them cheaply
    -- and the compliance_lint module (D-015) has a stable corpus shape to lint against.
    primary_text TEXT NOT NULL,
    headline TEXT NOT NULL,
    description TEXT,
    cta TEXT NOT NULL,

    -- Snapshot of the Director's visualSpec for this variant (imageOrVideoDescription,
    -- textOverlay, designNotes, avoid[]). JSONB so the Director's structure passes through
    -- intact for the Producer to read in Phase 3.
    creative_brief JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Director- or Review-flagged risk notes per concept (e.g., "avoid implying medical
    -- condition"). Free-form array of strings or objects.
    risk_notes JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Lifecycle status. Matches the creative_briefs.status precedent: TEXT + CHECK,
    -- evolves via Review (#5) and Approval/Execution (#6) flips.
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'rejected', 'superseded', 'launched', 'paused')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.ad_concepts IS
'D-019 per-variant ad packaging artifact. One row per variant inside a creative_brief — denormalizes variant_plan[i] (copy + visualSpec) so Meta Campaign (#4) can package campaign/ad-set/ad rows directly. Carries the full D-021 telemetry key set (business_id, campaign_brief_id, brief_id, variant_id, hook_id, intent_filter_id, matrix_coords) so Analytics rollups slice by axis from concept-level data without joining through creative_briefs. Copy lives in columns (not JSONB) for cheap SELECT and stable lint corpus shape; visualSpec lives in creative_brief JSONB so the Director''s authored structure passes through to the Producer intact.';

COMMENT ON COLUMN marketing.ad_concepts.variant_id IS
'Producer-assigned variant identifier. TEXT not UUID — matches marketing.creative_briefs.variant_plan[i].variant_id and marketing.produced_assets.variant_id. The same variant_id appears on every produced_assets row + meta_campaign_plans.ads[i] reference that belongs to this concept.';

COMMENT ON COLUMN marketing.ad_concepts.matrix_coords IS
'D-021 telemetry key. JSONB coord object (e.g., {"pain_point":"X","identity":"Y"}) when the parent creative_brief carries a matrix_test_id; NULL otherwise. Application-enforced to match one of the cells in the linked matrix_tests row.';

COMMENT ON COLUMN marketing.ad_concepts.format IS
'Variant format. TEXT + CHECK constraint matches CreativeBrief.schema.json VariantPlanEntry.format enum. Mirrors the Director''s authored format on variant_plan[i].format.';

COMMENT ON COLUMN marketing.ad_concepts.primary_text IS
'Body copy authored by the Director. Drawn from the hook (referenced by hook_id) but NEVER a verbatim paste of the hook text — D-019 hard rule. The hook_text lives in marketing.hook_libraries and is not duplicated here.';

COMMENT ON COLUMN marketing.ad_concepts.creative_brief IS
'Snapshot of the Director''s visualSpec for this variant: {imageOrVideoDescription, textOverlay?, designNotes, avoid[]}. JSONB so the structure passes through intact to the Producer (Phase 3) and to Meta Campaign packaging. NOT the upstream campaign_brief — different artifact.';

COMMENT ON COLUMN marketing.ad_concepts.status IS
'Lifecycle: draft (Director just produced it) → approved/rejected (Review flips) → launched (Approval/Execution turned the parent campaign ACTIVE) / paused. TEXT + CHECK matches the creative_briefs.status precedent.';

CREATE TRIGGER trg_marketing_ad_concepts_set_updated_at
    BEFORE UPDATE ON marketing.ad_concepts
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- Telemetry-axis indexes per D-021 (every key is a slicing axis in Analytics rollups).
CREATE INDEX idx_marketing_ad_concepts_business
    ON marketing.ad_concepts (business_id);

CREATE INDEX idx_marketing_ad_concepts_campaign_brief
    ON marketing.ad_concepts (campaign_brief_id);

CREATE INDEX idx_marketing_ad_concepts_brief
    ON marketing.ad_concepts (brief_id);

CREATE INDEX idx_marketing_ad_concepts_variant
    ON marketing.ad_concepts (variant_id);

CREATE INDEX idx_marketing_ad_concepts_hook
    ON marketing.ad_concepts (hook_id);

CREATE INDEX idx_marketing_ad_concepts_intent_filter
    ON marketing.ad_concepts (intent_filter_id);

CREATE INDEX idx_marketing_ad_concepts_status
    ON marketing.ad_concepts (status);

CREATE INDEX idx_marketing_ad_concepts_business_brief
    ON marketing.ad_concepts (business_id, brief_id);

CREATE INDEX idx_marketing_ad_concepts_business_campaign_brief
    ON marketing.ad_concepts (business_id, campaign_brief_id);

-- Uniqueness anchor: one ad_concept row per (brief, variant). The Director cannot mint
-- two ad_concepts for the same variant inside the same brief — that would mean Producer
-- has two different copy/visualSpec snapshots for one variant_id, which breaks Analytics.
CREATE UNIQUE INDEX uq_marketing_ad_concepts_brief_variant
    ON marketing.ad_concepts (brief_id, variant_id);

ALTER TABLE marketing.ad_concepts ENABLE ROW LEVEL SECURITY;
