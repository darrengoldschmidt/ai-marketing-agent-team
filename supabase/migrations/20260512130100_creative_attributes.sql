-- creative_attributes — D-008 vision-LLM-extracted attribute storage. One row
-- per produced_asset (or per Meta-side ad once the asset lands on Meta) that
-- the Analytics agent has run through the vision-LLM attribute-extraction
-- pass. The structured attribute set (subject_type, color_palette,
-- composition, text_overlay_density, voiceover_tone, …) is the input to the
-- D-008 creative learning loop: cross-campaign rollups by attribute (D-021)
-- correlate visual characteristics with quality leads.
--
-- The Analytics agent NEVER invokes the Meta Ads CLI per D-004 — but it DOES
-- invoke the vision LLM (Claude Sonnet 4.6 with vision per AGENT.md env vars).
-- Each extraction call costs ~$0.005; the cap of 3 attempts per asset mirrors
-- D-019's regeneration_count cap.
--
-- Applied via Supabase MCP on 2026-05-12 session 9; recorded as version 20260512130100.
--
-- Decisions referenced:
--   D-008 creative learning loop — attributes feed CreativeLearning rollups.
--   D-021 telemetry keys — every row carries brief_id + variant_id + hook_id +
--     intent_filter_id + matrix_coords + matrix_test_id so axis rollups slice
--     by both visual attributes AND creative axes simultaneously.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client identifiers.

CREATE TABLE marketing.creative_attributes (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    asset_id UUID NOT NULL
        REFERENCES marketing.produced_assets(id) ON DELETE CASCADE,

    -- Meta-side ad ID this attribute set corresponds to. Nullable: an extraction
    -- can run pre-launch (on the asset alone) before the ad lands in Meta;
    -- post-launch the analytics rollup populates ad_id so per-attribute
    -- performance can join through Meta IDs.
    ad_id TEXT,

    -- ─────────────────────────────────────────────────────────────────────
    -- D-021 telemetry keys (denormalized for fast axis rollups)
    -- ─────────────────────────────────────────────────────────────────────

    -- brief_id is denormalized: every creative_attributes row carries the
    -- creative_brief it belongs to directly so Analytics doesn't join through
    -- produced_assets on every rollup query. SET NULL on parent delete so
    -- attribute history outlives a retired brief.
    brief_id UUID
        REFERENCES marketing.creative_briefs(id) ON DELETE SET NULL,

    -- variant_id matches the produced_asset's variant_id (D-021).
    variant_id TEXT,

    hook_id UUID
        REFERENCES marketing.hook_libraries(id) ON DELETE SET NULL,
    intent_filter_id UUID
        REFERENCES marketing.intent_filters(id) ON DELETE SET NULL,
    matrix_coords JSONB,
    matrix_test_id UUID
        REFERENCES marketing.matrix_tests(id) ON DELETE SET NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Extracted attribute set
    -- ─────────────────────────────────────────────────────────────────────

    -- D-008 attribute payload. Shape is a flat object with keys like:
    --   subject_type           (e.g., "person", "product", "lifestyle_scene")
    --   color_palette          (e.g., ["warm_orange", "deep_brown"])
    --   composition            (e.g., "rule_of_thirds_left", "centered")
    --   text_overlay_density   (e.g., "none", "light", "heavy")
    --   text_overlay_color     (e.g., "white_on_dark", "yellow")
    --   voiceover_tone         (e.g., "enthusiastic", "conversational", "authoritative")
    --   voiceover_pace_wpm     (numeric)
    --   primary_emotion        (e.g., "curiosity", "urgency", "calm")
    --   …other attributes the extractor surfaces per asset_type…
    -- JSONB (not relational) because the attribute set evolves with the model;
    -- a child table would freeze the schema. CreativeLearning rollups read this
    -- column by key.
    attributes_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- ─────────────────────────────────────────────────────────────────────
    -- Extraction metadata
    -- ─────────────────────────────────────────────────────────────────────

    extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Vision LLM identifier, e.g., 'claude-sonnet-4-6'. TEXT not enum — the
    -- model set evolves; the locked-model list lives in AGENT.md / D-007.
    model_used TEXT NOT NULL,

    -- Per-call cost in USD. ~$0.005 per Claude Sonnet 4.6 vision call at the
    -- time of writing; persisted so the daily cost cap (Phase 3.9 spirit) can
    -- be enforced by rolling up this column across a business + date window.
    extraction_cost_usd NUMERIC NOT NULL DEFAULT 0,

    -- Mirrors D-019 regeneration_count cap. 0..3 — fourth attempt is a
    -- human-review halt rather than auto-retry.
    extraction_attempt_count INTEGER NOT NULL DEFAULT 1
        CHECK (extraction_attempt_count BETWEEN 1 AND 3),

    -- 'fresh' = just extracted, not yet consumed by a CreativeLearning rollup.
    -- 'rolled_up' = fed into at least one creative_learning row.
    -- 'archived' = older than the working window.
    status TEXT NOT NULL DEFAULT 'fresh'
        CHECK (status IN ('fresh', 'rolled_up', 'archived')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.creative_attributes IS
'D-008 vision-LLM-extracted attribute storage. One row per produced_asset (or per Meta-side ad) the Analytics agent has run through the vision-LLM attribute-extraction pass. attributes_json carries the structured set (subject_type, color_palette, composition, text_overlay_density, voiceover_tone, primary_emotion, ...) that feeds the CreativeLearning rollups (D-008). The Analytics agent NEVER invokes the Meta Ads CLI (D-004) — but it DOES invoke the vision LLM. extraction_cost_usd lets the daily cost cap roll up across business + date. extraction_attempt_count CHECK 1..3 mirrors D-019 regeneration_count discipline.';

COMMENT ON COLUMN marketing.creative_attributes.ad_id IS
'Meta-side ad ID this attribute set corresponds to. Nullable: extraction may run pre-launch (on the produced_asset alone) before the ad lands in Meta. Post-launch the Analytics rollup populates ad_id so per-attribute performance can join through Meta IDs without going back through produced_assets.';

COMMENT ON COLUMN marketing.creative_attributes.attributes_json IS
'D-008 attribute payload. Flat object with keys like subject_type, color_palette, composition, text_overlay_density, voiceover_tone, primary_emotion. JSONB (not relational) because the attribute set evolves with the model; CreativeLearning rollups read this column by key. The Analytics agent prompt documents the canonical attribute key set; new attributes are additive.';

COMMENT ON COLUMN marketing.creative_attributes.model_used IS
'Vision LLM identifier (e.g., claude-sonnet-4-6). TEXT not enum — the locked-model list lives in AGENT.md / D-007. Persisted for replay: re-running attribute extraction with a different model surface may produce different attributes; this column lets us spot the drift.';

COMMENT ON COLUMN marketing.creative_attributes.extraction_cost_usd IS
'Per-call cost in USD. Used for Phase 3.9 daily-cost-cap rollups. Approximate values: Claude Sonnet 4.6 vision ~$0.005/call as of 2026. Persisted so cost reports can join attribute extraction history without re-fetching from the model provider.';

COMMENT ON COLUMN marketing.creative_attributes.extraction_attempt_count IS
'CHECK 1..3 mirrors D-019 regeneration_count cap. Fourth attempt is a human-review halt rather than auto-retry — same discipline as Producer.';

COMMENT ON COLUMN marketing.creative_attributes.status IS
'Lifecycle: fresh (just extracted, not yet consumed) → rolled_up (fed into at least one creative_learning row) → archived (older than the working window; kept for replay). TEXT + CHECK matches the status precedent across this schema.';

CREATE TRIGGER trg_marketing_creative_attributes_set_updated_at
    BEFORE UPDATE ON marketing.creative_attributes
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

CREATE INDEX idx_marketing_creative_attributes_business_extracted
    ON marketing.creative_attributes (business_id, extracted_at DESC);

CREATE INDEX idx_marketing_creative_attributes_asset
    ON marketing.creative_attributes (asset_id);

CREATE INDEX idx_marketing_creative_attributes_ad
    ON marketing.creative_attributes (ad_id)
    WHERE ad_id IS NOT NULL;

CREATE INDEX idx_marketing_creative_attributes_brief
    ON marketing.creative_attributes (brief_id)
    WHERE brief_id IS NOT NULL;

CREATE INDEX idx_marketing_creative_attributes_hook
    ON marketing.creative_attributes (hook_id)
    WHERE hook_id IS NOT NULL;

CREATE INDEX idx_marketing_creative_attributes_intent_filter
    ON marketing.creative_attributes (intent_filter_id)
    WHERE intent_filter_id IS NOT NULL;

CREATE INDEX idx_marketing_creative_attributes_status
    ON marketing.creative_attributes (status);

ALTER TABLE marketing.creative_attributes ENABLE ROW LEVEL SECURITY;
