-- d019_creative_briefs_produced_assets_matrix_tests — D-019 Creative agent storage layer.
-- Adds the three tables produced by the Creative and Copy agent (#3) under its internal
-- Director/Producer split: matrix_tests (opt-in matrix definitions), creative_briefs
-- (Director-phase output — references hooks/intent filters by ID, never rewrites), and
-- produced_assets (Producer-phase output — one row per generated asset, carrying D-021
-- telemetry keys so Analytics can roll up by axis).
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511161020. Advisor
-- post-apply sweep: clean on the marketing schema (only the expected `rls_enabled_no_policy`
-- INFO on the three new tables and `unused_index` INFO on new indexes — both deferred per
-- PLAN.md Phase 1.8 + standard new-index behavior). WARN-level lints in the project belong
-- to the unrelated `public`-schema app and are out of scope.
--
-- Decisions referenced:
--   D-019 Creative agent internal Director/Producer split + opt-in matrix testing.
--     Director writes creative_briefs (hooks/filters referenced by ID, never rewritten).
--     Producer writes produced_assets (mechanical asset generation, no creative judgment;
--     hard cap of 3 regenerations per asset; native aspect ratios only).
--     matrix_tests is opt-in per campaign; validator enforces unique cells + count match.
--   D-021 telemetry keys — produced_assets carries business_id, campaign_brief_id, brief_id,
--     variant_id, hook_id, intent_filter_id, matrix_coords so Analytics rollups slice by axis
--     and the CreativeLearning loop (D-008) has consistent foreign keys to learn from.
--   D-022 schema namespacing — all three tables (and every reference) under marketing schema.
--   D-024 reproducibility — no client data committed; rows inserted at runtime.
--   Note: D-020 compliance_lint_results is a separate future migration that will FK into
--     produced_assets.id via its asset_id column — not created here.

-- ─────────────────────────────────────────────────────────────────────────────
-- matrix_tests (D-019 opt-in matrix definition; created first so creative_briefs can FK)
-- ─────────────────────────────────────────────────────────────────────────────
-- One row per opt-in matrix-test definition. creative_briefs.matrix_test_id is nullable
-- and only populated when matrix testing is enabled for that brief. Validator results are
-- persisted in `validation` so we can audit cell-count + uniqueness checks after the fact.

CREATE TABLE marketing.matrix_tests (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    matrix_name TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT false,

    -- Axis definitions: array of {axis, values[]}. The D-019 example for coaching is
    -- pain_point × identity × time_commitment; for ecommerce, benefit_angle × visual_subject
    -- × offer_framing. Stored as JSONB so axes can vary per business / per campaign.
    axes JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Cartesian product cardinality of the axes above. CHECK >= 0 (zero is legal: a
    -- matrix_tests row may be created with enabled=false and empty axes as a placeholder).
    expected_cell_count INTEGER NOT NULL
        CHECK (expected_cell_count >= 0),

    -- Enumerated coords for every cell, e.g. [{"pain_point":"X","identity":"Y"}, ...].
    -- The D-019 validator checks every produced variant has a coord row here and the
    -- coords are unique. Persisting the enumeration lets us audit later.
    cells JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Validator output: {cells_unique: bool, count_matches: bool, errors: [...]}.
    -- Empty object until validator runs after Producer finishes.
    validation JSONB NOT NULL DEFAULT '{}'::jsonb,

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.matrix_tests IS
'D-019 opt-in matrix-test definition. One row per matrix per campaign_brief. Validator (Phase 3.11.2) enforces that every produced_assets variant has unique matrix_coords matching one of the cells here, and that the actual cell count matches expected_cell_count. Enabled flag toggles matrix mode for the parent creative_brief.';

COMMENT ON COLUMN marketing.matrix_tests.axes IS
'Array of axis definitions: [{"axis":"<name>","values":[...]}]. Each axis is a creative variable being tested (e.g., pain_point, identity, time_commitment). Order is preserved but not semantically meaningful for the validator.';

COMMENT ON COLUMN marketing.matrix_tests.expected_cell_count IS
'Cartesian product cardinality of the axes (product of len(values) across axes). D-019 validator fails if cells JSONB does not enumerate exactly this many unique combinations.';

COMMENT ON COLUMN marketing.matrix_tests.cells IS
'Enumerated coord rows for every cell, e.g. [{"pain_point":"X","identity":"Y"}, ...]. Each entry is a coord object; the keys are axis names and values are drawn from axes[i].values. Used by the D-019 validator to assert produced_assets coverage.';

COMMENT ON COLUMN marketing.matrix_tests.validation IS
'D-019 validator output snapshot: {cells_unique: bool, count_matches: bool, errors: [...]}. Empty object until the validator runs after Producer finishes. Failure here halts the pipeline (Phase 3.11.2).';

CREATE TRIGGER trg_marketing_matrix_tests_set_updated_at
    BEFORE UPDATE ON marketing.matrix_tests
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_matrix_tests_business
    ON marketing.matrix_tests (business_id);

CREATE INDEX idx_marketing_matrix_tests_campaign_brief
    ON marketing.matrix_tests (campaign_brief_id);

CREATE INDEX idx_marketing_matrix_tests_business_campaign_brief
    ON marketing.matrix_tests (business_id, campaign_brief_id);

ALTER TABLE marketing.matrix_tests ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- creative_briefs (D-019 Director-phase output — references by ID, never rewrites)
-- ─────────────────────────────────────────────────────────────────────────────
-- One row per Director-phase creative direction. Hooks are referenced via
-- approved_hook_ids (FKs into marketing.hook_libraries by UUID); intent filters via
-- intent_filter_ids (FKs into marketing.intent_filters by UUID). The Director MUST NOT
-- rewrite hook or filter text — a rewrite is a new row in the source table, not an edit
-- of the body stored here (D-019 hard rule, mirrors D-018 for hook_libraries / intent_filters).

CREATE TABLE marketing.creative_briefs (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Director's high-level creative strategy summary (free-form prose).
    creative_strategy TEXT,

    -- JSONB arrays of UUIDs into marketing.hook_libraries / marketing.intent_filters.
    -- Stored as JSONB (not a relational join table) because the Director's selection is
    -- the authored artifact, and downstream agents read these as ordered lists.
    approved_hook_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    intent_filter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- variant_plan: array of variant specs. Each entry carries variant_id (Producer-assigned
    -- TEXT, matches produced_assets.variant_id), hook_id (FK target in hook_libraries),
    -- intent_filter_id (FK target in intent_filters), matrix_coords (only present when
    -- matrix_test_id IS NOT NULL), format, aspect_ratios[], backend_routing (per-variant
    -- override of the brief-level backend_routing map).
    variant_plan JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Default backend routing map for this brief; entries in variant_plan may override
    -- per variant. Shape: {"image": "flux2_pro" | "seedream_4_5",
    --                      "video": "veo_3_1_fast",
    --                      "voiceover": "elevenlabs_multilingual_v2"}.
    backend_routing JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Director-flagged compliance considerations (e.g., "claim 'guaranteed' requires
    -- substantiation block on landing page"). Array of objects, free-form shape.
    compliance_notes JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Brand voice / visual notes the Producer must honor (free-form object).
    brand_notes JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Optional matrix-test linkage. Nullable: only populated when matrix testing is
    -- enabled for this brief. ON DELETE SET NULL: dropping a matrix definition leaves
    -- the brief in place (the brief continues to exist as a non-matrix brief).
    matrix_test_id UUID
        REFERENCES marketing.matrix_tests(id) ON DELETE SET NULL,

    -- Lifecycle status. TEXT + CHECK matches the precedent set by campaign_briefs.status
    -- and business_profiles.status — no new enum (D-019 status values may evolve as the
    -- Review workflow stabilizes; an enum would force a migration for every new value).
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'rejected', 'superseded')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.creative_briefs IS
'D-019 Director-phase output. One row per Director creative direction. HARD RULE (D-019): the Director references hooks via approved_hook_ids and intent filters via intent_filter_ids — bodies live in marketing.hook_libraries / marketing.intent_filters and are NEVER rewritten here. A rewrite means a new row in the source table with a new ID; this brief then points to the new ID. The Producer reads variant_plan and writes produced_assets rows.';

COMMENT ON COLUMN marketing.creative_briefs.approved_hook_ids IS
'JSONB array of UUIDs into marketing.hook_libraries. The Director''s selected hooks for this brief, ordered by Director preference. The Producer MUST NOT rewrite hook text — pull from marketing.hook_libraries.hook_text by hook_id.';

COMMENT ON COLUMN marketing.creative_briefs.intent_filter_ids IS
'JSONB array of UUIDs into marketing.intent_filters. The Director''s selected opening-line filters for this brief. The Producer MUST NOT rewrite filter text — pull from marketing.intent_filters.opening_line by intent_filter_id.';

COMMENT ON COLUMN marketing.creative_briefs.variant_plan IS
'Array of variant specs. Each entry MUST carry variant_id (TEXT, Producer-assigned, matches produced_assets.variant_id), hook_id (UUID into hook_libraries), intent_filter_id (UUID into intent_filters), format, aspect_ratios[], and optionally per-variant backend_routing overrides. matrix_coords is REQUIRED on every entry when matrix_test_id IS NOT NULL, and MUST be absent (or null) otherwise.';

COMMENT ON COLUMN marketing.creative_briefs.backend_routing IS
'Default backend routing map for this brief. Shape: {"image": "flux2_pro" | "seedream_4_5", "video": "veo_3_1_fast", "voiceover": "elevenlabs_multilingual_v2"}. Per-variant overrides live inside variant_plan entries. Backend identifiers are TEXT (not enum) because the set evolves as new models ship.';

COMMENT ON COLUMN marketing.creative_briefs.matrix_test_id IS
'Optional FK into marketing.matrix_tests. NULL means this brief is not part of a matrix test (the common case). When non-NULL, every variant_plan entry MUST carry matrix_coords, and the D-019 validator (Phase 3.11.2) enforces unique coords + count match against marketing.matrix_tests.expected_cell_count.';

CREATE TRIGGER trg_marketing_creative_briefs_set_updated_at
    BEFORE UPDATE ON marketing.creative_briefs
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_creative_briefs_business
    ON marketing.creative_briefs (business_id);

CREATE INDEX idx_marketing_creative_briefs_campaign_brief
    ON marketing.creative_briefs (campaign_brief_id);

CREATE INDEX idx_marketing_creative_briefs_status
    ON marketing.creative_briefs (status);

CREATE INDEX idx_marketing_creative_briefs_matrix_test
    ON marketing.creative_briefs (matrix_test_id);

CREATE INDEX idx_marketing_creative_briefs_business_campaign_brief
    ON marketing.creative_briefs (business_id, campaign_brief_id);

ALTER TABLE marketing.creative_briefs ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- produced_assets (D-019 Producer-phase output + D-021 telemetry keys)
-- ─────────────────────────────────────────────────────────────────────────────
-- One row per generated asset. Producer is mechanical: no creative judgment, no hook
-- rewrites. Carries the full D-021 telemetry key set (business_id, campaign_brief_id,
-- brief_id, variant_id, hook_id, intent_filter_id, matrix_coords) so Analytics can roll
-- up by axis without grepping JSON. Heavy indexing because every telemetry key is a
-- slicing axis in the 5 named Analytics reports.

CREATE TABLE marketing.produced_assets (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- brief_id is the creative_briefs row this asset belongs to (D-019, D-021).
    brief_id UUID NOT NULL
        REFERENCES marketing.creative_briefs(id) ON DELETE CASCADE,

    -- Denormalized for D-021 fast axis rollups: every produced_assets row carries the
    -- campaign_brief_id directly so Analytics doesn't have to join through creative_briefs
    -- on every axis query. Also acts as a consistency anchor (must match the
    -- creative_briefs row pointed to by brief_id; enforced by application code).
    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- Producer-assigned variant identifier. TEXT (not UUID) because the Producer mints
    -- these and they match an entry in creative_briefs.variant_plan[i].variant_id.
    variant_id TEXT NOT NULL,

    -- D-021 telemetry keys. SET NULL on parent delete so an asset row survives even if
    -- the upstream hook or filter is retired — analytics history outlives the source.
    hook_id UUID
        REFERENCES marketing.hook_libraries(id) ON DELETE SET NULL,
    intent_filter_id UUID
        REFERENCES marketing.intent_filters(id) ON DELETE SET NULL,

    -- D-021 matrix coords. Nullable: only set when the parent brief carries a matrix_test_id.
    matrix_coords JSONB,

    -- Asset type. TEXT + CHECK (not enum) because the asset type set is expected to
    -- evolve as new modalities are added (e.g., interactive cards, story stickers).
    asset_type TEXT NOT NULL
        CHECK (asset_type IN ('image', 'video', 'voiceover', 'overlay', 'carousel_card')),

    -- Native aspect ratio (D-019 hard rule: no cropping 1:1 → 9:16 and calling it vertical).
    -- Required for image/video/carousel_card; null for voiceover. Application-enforced.
    aspect_ratio TEXT,

    -- Generator backend identifier (e.g., flux2_pro, seedream_4_5, veo_3_1_fast,
    -- elevenlabs_multilingual_v2, sharp_text_overlay). TEXT not enum — the set evolves
    -- with each new model release.
    backend TEXT NOT NULL,

    -- Reproducibility: prompt + negative_prompt + seed are persisted for every asset so
    -- generation can be replayed (D-007/Phase 3 rule).
    prompt TEXT,
    negative_prompt TEXT,
    seed TEXT,

    -- Supabase Storage URI for the generated artifact. Nullable until upload completes.
    uri TEXT,

    -- For video / voiceover assets; null otherwise.
    duration_seconds NUMERIC,

    -- Deterministic text overlay applied on top of the image, when applicable. Captured
    -- so the compliance lint (D-015/D-020) and OCR readability check (Phase 0.26.3) can
    -- audit overlay text without re-OCR'ing the image.
    rendered_text_overlay TEXT,

    -- Paired voiceover: separate from `uri` because an image variant may carry a paired
    -- voiceover artifact stored at its own Storage URI.
    voiceover_uri TEXT,
    voiceover_script TEXT,

    -- Per-asset QA flags. NULL = check not yet run; TRUE = passed; FALSE = failed.
    brand_check_passed BOOLEAN,
    nsfw_check_passed BOOLEAN,

    -- D-019 cap of 3 regenerations per asset. CHECK enforces the cap at the row level.
    regeneration_count INTEGER NOT NULL DEFAULT 0
        CHECK (regeneration_count BETWEEN 0 AND 3),

    notes JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.produced_assets IS
'D-019 Producer-phase output. One row per generated asset. Producer is mechanical: no creative judgment, no hook rewrites — only technical formatting flagged in `notes`. Carries the full D-021 telemetry key set (business_id, campaign_brief_id, brief_id, variant_id, hook_id, intent_filter_id, matrix_coords) so Analytics rollups slice by axis and the CreativeLearning loop (D-008) can correlate hooks/filters/coords with quality leads across campaigns. The D-020 compliance_lint_results table (future migration) will reference produced_assets.id via its asset_id column.';

COMMENT ON COLUMN marketing.produced_assets.variant_id IS
'Producer-assigned variant identifier. TEXT not UUID — matches an entry in marketing.creative_briefs.variant_plan[i].variant_id. The same variant_id appears on every asset (image + overlay + voiceover) that belongs to that variant.';

COMMENT ON COLUMN marketing.produced_assets.matrix_coords IS
'D-021 telemetry key. JSONB coord object (e.g., {"pain_point":"X","identity":"Y"}) when the parent creative_brief carries a matrix_test_id; NULL otherwise. Application-enforced to match one of the cells in the linked matrix_tests row.';

COMMENT ON COLUMN marketing.produced_assets.backend IS
'Generator backend identifier (e.g., flux2_pro, seedream_4_5, veo_3_1_fast, elevenlabs_multilingual_v2, sharp_text_overlay). TEXT not enum because the model set evolves; the locked-model list lives in D-007 / AGENT.md, not in the database schema.';

COMMENT ON COLUMN marketing.produced_assets.seed IS
'Backend-specific generation seed. TEXT (not INTEGER) because some backends (e.g., Veo) accept string seeds. Persisted for D-007/Phase 3 reproducibility — regeneration of the same asset must replay seed + prompt + backend.';

COMMENT ON COLUMN marketing.produced_assets.regeneration_count IS
'D-019 hard cap of 3 regenerations per asset. CHECK constraint enforces 0..3 at the row level. If the cap is hit, the variant is flagged for human review rather than auto-retried.';

COMMENT ON COLUMN marketing.produced_assets.brand_check_passed IS
'Per-asset brand-voice / brand-visual QA flag. NULL = check not yet run; TRUE = passed; FALSE = failed. Failure routes the asset to Review (#5) rather than auto-blocking.';

COMMENT ON COLUMN marketing.produced_assets.nsfw_check_passed IS
'Per-asset NSFW filter flag. NULL = check not yet run; TRUE = passed; FALSE = failed. Failure halts the asset (no auto-retry; surface to human).';

CREATE TRIGGER trg_marketing_produced_assets_set_updated_at
    BEFORE UPDATE ON marketing.produced_assets
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_produced_assets_business
    ON marketing.produced_assets (business_id);

CREATE INDEX idx_marketing_produced_assets_brief
    ON marketing.produced_assets (brief_id);

CREATE INDEX idx_marketing_produced_assets_campaign_brief
    ON marketing.produced_assets (campaign_brief_id);

CREATE INDEX idx_marketing_produced_assets_variant
    ON marketing.produced_assets (variant_id);

CREATE INDEX idx_marketing_produced_assets_hook
    ON marketing.produced_assets (hook_id);

CREATE INDEX idx_marketing_produced_assets_intent_filter
    ON marketing.produced_assets (intent_filter_id);

CREATE INDEX idx_marketing_produced_assets_asset_type
    ON marketing.produced_assets (asset_type);

CREATE INDEX idx_marketing_produced_assets_business_brief
    ON marketing.produced_assets (business_id, brief_id);

CREATE INDEX idx_marketing_produced_assets_business_campaign_brief
    ON marketing.produced_assets (business_id, campaign_brief_id);

ALTER TABLE marketing.produced_assets ENABLE ROW LEVEL SECURITY;
