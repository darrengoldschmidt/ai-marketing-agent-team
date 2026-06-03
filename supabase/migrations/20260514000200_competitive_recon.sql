-- Session B (research-driven agent upgrade) — competitive recon storage.
--
-- Two tables in one migration:
--   marketing.competitive_recon_extractions (per-ad vision-LLM extraction rows)
--   marketing.competitive_recon              (aggregate, one row per cycle)
--
-- The competitive-recon agent runs in two phases per cycle:
--   Phase A — Vision-LLM pass over ads_library_snapshot[]. The subagent reads
--             each ad's screenshot_local_path via its multimodal Read tool
--             (D-040) and emits one CompetitiveReconExtraction per ad.
--   Phase B — Deterministic aggregation pass (lib/competitive_recon/aggregate.py)
--             rolls extractions into the CompetitiveRecon shape consumed
--             downstream by Research/Positioning (Session C), Ideation (Session
--             C), and the Director (Session D).
--
-- Why two tables:
--   The per-ad extractions are the raw signal; the aggregate is the
--   consumer-facing artifact. The same split exists in Phase 7 — Analytics's
--   creative_attributes (per-asset) feed creative_learning (rolled). Same
--   discipline (D-008 / D-021 floor mirror), same conventions (JSONB body,
--   extraction_attempt_count CHECK 1..3, multi-business isolation via FK).
--
-- Applied via Supabase MCP on 2026-05-14 Session B; recorded as version 20260514000200.
--
-- Decisions referenced:
--   D-008  vision-LLM cost discipline (~$0.005/call ceiling; 3-attempt cap)
--   D-021  telemetry-keys floor — every aggregate row carries cycle_id
--   D-022  schema namespacing (marketing.*)
--   D-024  reproducibility — no client identifiers in migration
--   D-036  three-tier research refresh (this lands in L2-adjacent territory)
--   D-040  vision via Claude Code subagent (Read tool), not Anthropic API

-- ──────────────────────────────────────────────────────────────────────────
-- Table 1 — marketing.competitive_recon_extractions
-- One row per (business_id, cycle_id, ad_archive_id) — every ad in the cycle's
-- ads_library_snapshot that the agent has visually extracted attributes for.
-- ──────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.competitive_recon_extractions (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- cycle_id is the join key to marketing.research_cycle.cycle_id (TEXT, not
    -- a UUID FK because research_cycle's primary key is cycle_id itself, an
    -- operator-shaped string like '20260514-run01'). Denormalized for fast
    -- lookups; the Phase B aggregate joins on (business_id, cycle_id).
    cycle_id TEXT NOT NULL,

    -- Meta Ads Library numeric ID. Joins back to
    -- research_cycle.payload.ads_library_snapshot[i].ad_archive_id.
    ad_archive_id TEXT NOT NULL,

    -- Denormalized for read convenience; full row stays in research_cycle.
    page_name TEXT NOT NULL,
    matched_query TEXT NOT NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Vision-LLM call provenance (mirrors marketing.creative_attributes)
    -- ─────────────────────────────────────────────────────────────────────

    extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Vision model identifier (e.g., 'claude-sonnet-4-6'). TEXT not enum —
    -- locked-model list lives in AGENT.md / D-007 / D-040. Persisted for replay.
    model_used TEXT NOT NULL,

    -- Per-extraction cost in USD. 0.0 acceptable when subscription-billed
    -- (D-040) — the column exists for accounting symmetry with creative_attributes.
    extraction_cost_usd NUMERIC NOT NULL DEFAULT 0,

    -- 1..3 mirrors D-008 / D-019 regeneration cap. Fourth attempt is a
    -- human-review halt rather than auto-retry.
    extraction_attempt_count INTEGER NOT NULL DEFAULT 1
        CHECK (extraction_attempt_count BETWEEN 1 AND 3),

    -- Local file:// URI of the screenshot the vision pass read. Null when the
    -- ad had no downloadable screenshot and extraction fell back to copy-only.
    screenshot_local_path TEXT,

    -- TRUE when the extraction had image bytes; FALSE when copy-only. Sets a
    -- credibility floor for downstream readers (primary_visual_style + anti-
    -- pattern_flags from copy-only extraction are weaker signal).
    vision_input_present BOOLEAN NOT NULL DEFAULT FALSE,

    -- ─────────────────────────────────────────────────────────────────────
    -- Extracted attribute set (the agent's structured output)
    -- ─────────────────────────────────────────────────────────────────────

    -- Hook archetype tag (e.g., 'leader_culture_workshop', 'free_training_funnel').
    hook_pattern TEXT NOT NULL,
    -- Paraphrased hook copy, ≤ 200 chars (the agent enforces the truncation;
    -- the schema enforces minLength).
    hook_text_normalized TEXT,

    -- One of the 5 fixed style presets. TEXT + CHECK matches D-021 enum
    -- precedent for style_preset.
    primary_visual_style TEXT NOT NULL
        CHECK (primary_visual_style IN (
            'editorial_documentary',
            'typographic_poster',
            'pov_native',
            'environmental_gritty',
            'framework_diagram'
        )),
    -- Free-form secondary style tags (JSONB array of strings).
    secondary_visual_styles JSONB NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(secondary_visual_styles) = 'array'),

    -- Offer/funnel archetype.
    offer_type TEXT NOT NULL
        CHECK (offer_type IN (
            'free_webinar',
            'free_training',
            'lead_magnet',
            'discount_offer',
            'trial_signup',
            'direct_purchase',
            'book_call',
            'newsletter_signup',
            'app_install',
            'brand_awareness',
            'unknown'
        )),

    -- Computed by the agent from first_seen vs extracted_at. NULL when
    -- first_seen wasn't captured.
    longevity_days INTEGER CHECK (longevity_days IS NULL OR longevity_days >= 0),
    longevity_bucket TEXT NOT NULL
        CHECK (longevity_bucket IN (
            'under_30d',
            '30_to_90d',
            '90_to_365d',
            'over_365d',
            'unknown'
        )),

    -- Inferred audience tag (free-form; the aggregate pass clusters these).
    audience_signal TEXT,

    -- JSONB array of anti-pattern flag tags. Vocabulary lives in the agent
    -- prompt; aggregate pass surfaces only those that fire across ≥ 2 ads.
    anti_pattern_flags JSONB NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(anti_pattern_flags) = 'array'),

    differentiation_notes TEXT,
    extraction_notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- UNIQUE (business_id, cycle_id, ad_archive_id) prevents duplicate per-ad
    -- extractions for the same cycle. A re-run within the same cycle replaces
    -- the prior row via ON CONFLICT UPDATE in the agent's persistence step
    -- (extraction_attempt_count incremented).
    UNIQUE (business_id, cycle_id, ad_archive_id)
);

COMMENT ON TABLE marketing.competitive_recon_extractions IS
'Per-ad vision-LLM extraction rows produced by Phase A of the competitive-recon agent (Session B, D-040). One row per (business_id, cycle_id, ad_archive_id). The Phase B aggregate-pass reads these rows and produces marketing.competitive_recon. Mirrors marketing.creative_attributes shape (D-008) but operates on COMPETITOR ads (ads_library_snapshot) not our own produced_assets. extraction_attempt_count CHECK 1..3 mirrors D-008 / D-019 discipline.';

COMMENT ON COLUMN marketing.competitive_recon_extractions.vision_input_present IS
'TRUE when the agent had image bytes (screenshot_local_path resolved + readable) at extraction time; FALSE when it ran copy-only (primary_text only). Sets a credibility floor for downstream readers — primary_visual_style from copy-only extraction is a weaker signal than from a vision pass.';

COMMENT ON COLUMN marketing.competitive_recon_extractions.extraction_attempt_count IS
'CHECK 1..3 mirrors D-008 / D-019 regeneration_count cap. Fourth attempt is a human-review halt rather than auto-retry — same discipline as Analytics creative_attributes and Producer.';

CREATE TRIGGER trg_marketing_competitive_recon_extractions_set_updated_at
    BEFORE UPDATE ON marketing.competitive_recon_extractions
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_competitive_recon_extractions_biz_cycle
    ON marketing.competitive_recon_extractions (business_id, cycle_id);

CREATE INDEX idx_marketing_competitive_recon_extractions_biz_extracted
    ON marketing.competitive_recon_extractions (business_id, extracted_at DESC);

CREATE INDEX idx_marketing_competitive_recon_extractions_hook
    ON marketing.competitive_recon_extractions (hook_pattern);

CREATE INDEX idx_marketing_competitive_recon_extractions_style
    ON marketing.competitive_recon_extractions (primary_visual_style);

ALTER TABLE marketing.competitive_recon_extractions ENABLE ROW LEVEL SECURITY;


-- ──────────────────────────────────────────────────────────────────────────
-- Table 2 — marketing.competitive_recon
-- One row per (business_id, cycle_id) — the aggregate.
-- ──────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.competitive_recon (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- Same cycle_id as the extractions table + research_cycle.cycle_id.
    cycle_id TEXT NOT NULL,

    -- ISO-8601 right edge of the rollup window (typically = the underlying
    -- corpus's scraped_at). The aggregate is a snapshot.
    window_end TIMESTAMPTZ NOT NULL,

    -- Counts persisted for fast scan + downstream-floor logic.
    n_extractions INTEGER NOT NULL DEFAULT 0
        CHECK (n_extractions >= 0),
    n_ads_with_vision_input INTEGER NOT NULL DEFAULT 0
        CHECK (n_ads_with_vision_input >= 0
               AND n_ads_with_vision_input <= n_extractions),

    -- ─────────────────────────────────────────────────────────────────────
    -- The aggregate body (mirrors schemas/CompetitiveRecon.schema.json
    -- competitiveRecon object). JSONB because the row shapes within each
    -- array — HookPatternRow / VisualStyleRow / OfferTypeRow / etc — evolve
    -- with the agent prompt; child tables would freeze the schema.
    -- ─────────────────────────────────────────────────────────────────────

    -- The full CompetitiveRecon.competitiveRecon JSONB payload — the consumer-
    -- facing artifact. Downstream agents (Research/Positioning, Ideation,
    -- Director) read this column directly.
    payload JSONB NOT NULL,

    -- Lifecycle status, matches creative_learning precedent.
    --   'fresh'      → just emitted, not yet consumed downstream
    --   'consumed'   → at least one downstream agent has read it this cycle
    --   'superseded' → a newer cycle's recon replaced it for this business
    --   'archived'   → outside the working window
    status TEXT NOT NULL DEFAULT 'fresh'
        CHECK (status IN ('fresh', 'consumed', 'superseded', 'archived')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- One aggregate per (business, cycle). Re-running Phase B with fresh
    -- extractions UPSERTs via this constraint.
    UNIQUE (business_id, cycle_id)
);

COMMENT ON TABLE marketing.competitive_recon IS
'Phase B aggregate output of the competitive-recon agent (Session B, D-040). One row per (business_id, cycle_id). payload column carries the full CompetitiveRecon.competitiveRecon body (hook_patterns / visual_styles / offer_types / longevity_buckets / anti_patterns_to_avoid / white_space) the Director, Research/Positioning, and Ideation read downstream. Mirrors marketing.creative_learning relationship to creative_attributes — aggregate of per-row vision-LLM extractions.';

COMMENT ON COLUMN marketing.competitive_recon.payload IS
'CompetitiveRecon aggregate body — see schemas/CompetitiveRecon.schema.json. JSONB (not relational) because the row shapes within each array evolve with the agent prompt; child tables would freeze the schema. Indexed via the parent (business_id, cycle_id) UNIQUE — downstream agents read by joining on this composite key.';

COMMENT ON COLUMN marketing.competitive_recon.n_ads_with_vision_input IS
'Subset of n_extractions where vision_input_present=true. CHECK n_ads_with_vision_input <= n_extractions is a coherence floor. When this is much smaller than n_extractions, the recon is leaning on copy-only extraction (lower signal on visual_styles, full signal on hook/offer).';

CREATE TRIGGER trg_marketing_competitive_recon_set_updated_at
    BEFORE UPDATE ON marketing.competitive_recon
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_competitive_recon_business_window
    ON marketing.competitive_recon (business_id, window_end DESC);

CREATE INDEX idx_marketing_competitive_recon_status
    ON marketing.competitive_recon (status);

ALTER TABLE marketing.competitive_recon ENABLE ROW LEVEL SECURITY;
