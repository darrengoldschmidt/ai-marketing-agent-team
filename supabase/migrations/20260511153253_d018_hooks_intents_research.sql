-- d018_hooks_intents_research — D-018 storage-layer upgrade.
-- Promotes HookLibrary and IntentFilter to their own tables (so downstream agents reference
-- them by ID and never inline the text), and creates research_and_positioning (one row per
-- campaign_brief) that stores IDs rather than bodies.
--
-- Applied via Supabase MCP on 2026-05-11; recorded as version 20260511153253.
--
-- Decisions referenced:
--   D-013 anti-customer profile + intent filter as mandatory research outputs (preserved here).
--   D-018 restructure — three named phases (audience_excavation, hook_engineering, intent_filter_design),
--     HookLibrary and IntentFilter promoted to own tables. research_and_positioning stores IDs, not bodies.
--   D-021 telemetry keys — hook_id and intent_filter_id become axis keys for Analytics rollups.
--   D-022 schema namespacing — all enums and tables under marketing schema.
--   D-024 reproducibility — no client data committed; rows inserted at runtime.

-- ─────────────────────────────────────────────────────────────────────────────
-- Enums
-- ─────────────────────────────────────────────────────────────────────────────

-- Schwartz 5-stage awareness ladder per 7agentsPlan.md §V1 HookLibrary.
CREATE TYPE marketing.hook_awareness_stage AS ENUM (
    'unaware',
    'problem_aware',
    'solution_aware',
    'product_aware',
    'most_aware'
);

COMMENT ON TYPE marketing.hook_awareness_stage IS
'Schwartz 5-stage awareness ladder per D-018 HookLibrary spec. Used by hook_libraries.awareness_stage.';

-- Shared low/medium/high used by both ai_tells_risk and compliance_risk (same value set,
-- one enum — avoids duplicating two enums with identical members).
CREATE TYPE marketing.risk_level AS ENUM (
    'low',
    'medium',
    'high'
);

COMMENT ON TYPE marketing.risk_level IS
'Shared low/medium/high risk grading. Reused for hook_libraries.ai_tells_risk and hook_libraries.compliance_risk per D-018.';

-- Intent filter axis ranking per 7agentsPlan.md §V1 IntentFilter and §D-018 intentFilterDesign.
CREATE TYPE marketing.intent_filter_axis AS ENUM (
    'situation_or_event',
    'role',
    'credential',
    'geography',
    'income',
    'behavior',
    'belief',
    'awareness_stage'
);

COMMENT ON TYPE marketing.intent_filter_axis IS
'Filter-axis options per D-018 intentFilterDesign.filterAxesRanked. Higher-power axes appear earlier in the list.';

-- Lifecycle status shared by hook_libraries and intent_filters (same lifecycle: a hook
-- or filter gets drafted, approved/rejected, retired when superseded).
CREATE TYPE marketing.research_artifact_status AS ENUM (
    'draft',
    'approved',
    'rejected',
    'retired'
);

COMMENT ON TYPE marketing.research_artifact_status IS
'Lifecycle status for research artifacts (hook_libraries.status, intent_filters.status). Per D-018: a rewrite is a new row with a new ID, never an in-place edit — retired marks the prior row.';

-- ─────────────────────────────────────────────────────────────────────────────
-- hook_libraries (D-018 — own table; downstream agents reference by hook_id)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.hook_libraries (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    hook_text TEXT NOT NULL,
    awareness_stage marketing.hook_awareness_stage NOT NULL,

    -- Provenance: which voice-of-customer quote IDs (rows in audience_excavation.voiceOfCustomerQuotes)
    -- this hook is drawn from. Stored as JSONB array of VOC IDs.
    source_voc_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- Caples-style specificity score 1–10.
    specificity_score INT NOT NULL
        CHECK (specificity_score BETWEEN 1 AND 10),

    -- Risk gradings (shared marketing.risk_level enum).
    ai_tells_risk marketing.risk_level NOT NULL,
    compliance_risk marketing.risk_level NOT NULL,

    -- 0–3 score: how many targeting signals the hook itself carries (used when SAC/broad
    -- targeting puts the hook into a targeting role).
    targeting_signal_density INT NOT NULL
        CHECK (targeting_signal_density BETWEEN 0 AND 3),

    status marketing.research_artifact_status NOT NULL DEFAULT 'draft',
    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.hook_libraries IS
'D-018 HookLibrary table. One row per hook. Downstream agents (Creative Director, Meta Campaign, Analytics) reference by hook_id; a rewrite is a new row with a new ID, never an in-place edit. Enables D-021 axis-based Analytics rollups by hook_id.';

COMMENT ON COLUMN marketing.hook_libraries.source_voc_ids IS
'Array of voiceOfCustomerQuote vocIds (from research_and_positioning.audience_excavation) this hook is drawn from. Empty array means assumption-based (must be flagged in research).';

COMMENT ON COLUMN marketing.hook_libraries.specificity_score IS
'Caples-style specificity 1–10. Higher = more concrete/specific. Used by Creative Director to bias toward specific over generic hooks.';

COMMENT ON COLUMN marketing.hook_libraries.targeting_signal_density IS
'0–3 score: how many targeting signals the hook text itself carries. Relevant when SAC/broad targeting puts the hook into a targeting role.';

CREATE TRIGGER trg_marketing_hook_libraries_set_updated_at
    BEFORE UPDATE ON marketing.hook_libraries
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_hook_libraries_business
    ON marketing.hook_libraries (business_id);

CREATE INDEX idx_marketing_hook_libraries_campaign_brief
    ON marketing.hook_libraries (campaign_brief_id);

CREATE INDEX idx_marketing_hook_libraries_status
    ON marketing.hook_libraries (status);

CREATE INDEX idx_marketing_hook_libraries_business_campaign_brief
    ON marketing.hook_libraries (business_id, campaign_brief_id);

ALTER TABLE marketing.hook_libraries ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- intent_filters (D-018 — own table; downstream agents reference by intent_filter_id)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.intent_filters (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    campaign_brief_id UUID NOT NULL
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    opening_line TEXT NOT NULL,
    filter_axis marketing.intent_filter_axis NOT NULL,

    -- 0–1 normalized strengths. repulsion = "how strongly does this filter push away
    -- wrong-fit clickers"; qualification = "how strongly does it qualify right-fit ones".
    repulsion_strength NUMERIC NOT NULL
        CHECK (repulsion_strength BETWEEN 0 AND 1),
    qualification_strength NUMERIC NOT NULL
        CHECK (qualification_strength BETWEEN 0 AND 1),

    wrong_fit_clickers_repelled JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- D-013: compliance-safe conditional grammar required ("Did you experience X?" not
    -- "If you're someone who suffers from X"). Defaults true; the agent flips this to
    -- false (and the lint should catch it) only when grammar drifts.
    compliance_safe_grammar BOOLEAN NOT NULL DEFAULT true,

    -- Provenance: which research IDs (VOC quotes, customer-segment IDs, etc.) back this filter.
    source_research_ids JSONB NOT NULL DEFAULT '[]'::jsonb,

    rationale TEXT,
    status marketing.research_artifact_status NOT NULL DEFAULT 'draft',

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.intent_filters IS
'D-018 IntentFilter table. One row per opening-line filter. Downstream agents reference by intent_filter_id. Enables D-021 axis-based Analytics rollups by intent_filter_id. D-013 anti-customer + intent-filter mandate is preserved (filter row + research row both required).';

COMMENT ON COLUMN marketing.intent_filters.repulsion_strength IS
'0–1 normalized. How strongly this filter pushes away wrong-fit clickers. Primary filter targets >= 0.85 when offer requires strong qualification (D-018 hard rule).';

COMMENT ON COLUMN marketing.intent_filters.qualification_strength IS
'0–1 normalized. How strongly this filter qualifies right-fit clickers (separate axis from repulsion).';

COMMENT ON COLUMN marketing.intent_filters.compliance_safe_grammar IS
'D-013: conditional grammar required ("Did you experience X?" not "If you''re someone who suffers from X"). False indicates the agent flagged grammar drift; should be caught by compliance_lint.';

CREATE TRIGGER trg_marketing_intent_filters_set_updated_at
    BEFORE UPDATE ON marketing.intent_filters
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_intent_filters_business
    ON marketing.intent_filters (business_id);

CREATE INDEX idx_marketing_intent_filters_campaign_brief
    ON marketing.intent_filters (campaign_brief_id);

CREATE INDEX idx_marketing_intent_filters_status
    ON marketing.intent_filters (status);

CREATE INDEX idx_marketing_intent_filters_business_campaign_brief
    ON marketing.intent_filters (business_id, campaign_brief_id);

ALTER TABLE marketing.intent_filters ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- research_and_positioning (D-018 restructured — stores IDs, not bodies)
-- ─────────────────────────────────────────────────────────────────────────────
-- One row per campaign_brief (UNIQUE on campaign_brief_id). Bodies of hooks and intent
-- filters live in hook_libraries / intent_filters; this row references them by ID.

CREATE TABLE marketing.research_and_positioning (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    campaign_brief_id UUID NOT NULL UNIQUE
        REFERENCES marketing.campaign_briefs(id) ON DELETE CASCADE,

    -- audienceExcavation block per 7agentsPlan.md §2 output. Contains customerSegments,
    -- antiCustomerProfile, voiceOfCustomerQuotes (each with source_url_or_file or is_assumption=true),
    -- painPoints, desires, objections, buyingTriggers, wrongFitClickRisks, emotionalDrivers,
    -- practicalDrivers, customerLanguage, assumptions.
    audience_excavation JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- hookEngineering block — stores hook_library_ids array only. Hook bodies live in marketing.hook_libraries.
    -- Per D-018: { "hook_library_ids": [...] } plus optional rollups like hooksToAvoid.
    hook_engineering JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- intentFilterDesign block — stores primary_intent_filter_id + alternate_intent_filter_ids
    -- + filter_axes_ranked. Bodies live in marketing.intent_filters.
    intent_filter_design JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Positioning + messaging outputs (flat per spec).
    positioning_statement TEXT,
    message_pillars JSONB NOT NULL DEFAULT '[]'::jsonb,
    angles_to_test JSONB NOT NULL DEFAULT '[]'::jsonb,
    angles_to_avoid JSONB NOT NULL DEFAULT '[]'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.research_and_positioning IS
'D-018 restructured research output. One row per campaign_brief (UNIQUE FK). Stores IDs into hook_libraries / intent_filters rather than inline bodies — so downstream agents reference by ID, never rewrite (D-018 hard rule).';

COMMENT ON COLUMN marketing.research_and_positioning.audience_excavation IS
'D-018 audienceExcavation block. JSONB object: customerSegments, antiCustomerProfile, voiceOfCustomerQuotes (each VOC has vocId + source_url_or_file OR is_assumption=true), painPoints, desires, objections, buyingTriggers, wrongFitClickRisks, emotionalDrivers, practicalDrivers, customerLanguage, assumptions.';

COMMENT ON COLUMN marketing.research_and_positioning.hook_engineering IS
'D-018 hookEngineering block. Stores hook_library_ids array (FKs into marketing.hook_libraries). Bodies live in hook_libraries, not here, so downstream agents reference hooks by ID and never rewrite.';

COMMENT ON COLUMN marketing.research_and_positioning.intent_filter_design IS
'D-018 intentFilterDesign block. Stores primary_intent_filter_id, alternate_intent_filter_ids[], filter_axes_ranked[]. Bodies live in intent_filters, not here.';

CREATE TRIGGER trg_marketing_research_and_positioning_set_updated_at
    BEFORE UPDATE ON marketing.research_and_positioning
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_research_and_positioning_business
    ON marketing.research_and_positioning (business_id);

-- campaign_brief_id is already UNIQUE (implicit index) but we mirror the explicit-index
-- style used elsewhere in this schema for readability.
CREATE INDEX idx_marketing_research_and_positioning_campaign_brief
    ON marketing.research_and_positioning (campaign_brief_id);

ALTER TABLE marketing.research_and_positioning ENABLE ROW LEVEL SECURITY;
