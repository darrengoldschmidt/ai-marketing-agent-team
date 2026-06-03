-- research_corpus_tables — three tables backing the three-tier research model
-- (D-036) introduced by the Session A research substrate build (2026-05-14).
--
-- Three tables created:
--
--   1. marketing.research_foundation (L1 — stable, refreshed quarterly OR on
--      positioning change OR D-016 break trigger OR /research-foundation manual)
--      Carries the slow-moving market understanding: audience pain themes,
--      anti-patterns for the audience, voice/aesthetic conventions, proof-stack
--      patterns, common offer types, white-space opportunities. UPSERT per
--      business_id — one current row + monotonic version bumps. Distinct from
--      L2 cycle-fresh which carries 'what's running NOW.'
--      Schema pair: schemas/ResearchFoundation.schema.json.
--
--   2. marketing.research_cycle (L2 — cycle-fresh, refreshed every /run-pipeline)
--      Carries the raw scraped corpus: Reddit threads + Ads Library snapshot +
--      competitor landing pages for THIS cycle. Per-cycle rows; old rows
--      retained for 90 days for forensics then archived. Foreign-keyed to
--      marketing.business_profiles.
--      Schema pair: schemas/ResearchCorpus.schema.json.
--
--   3. marketing.research_refresh_triggers (L3 — append-only ledger)
--      Every event that suggests the foundation is stale writes a row here.
--      D-016 detector (CUSUM CPM shift, catastrophic outcome, sustained CTR
--      decline, Review-rejection-rate high) fans out to this table. The
--      orchestrator's research-foundation gate reads pending triggers on every
--      /run-pipeline call and refuses to proceed when one is unresolved.
--      Append-only by convention (no UPDATEs except `resolved_at`/`resolution_notes`).
--
-- Decisions referenced:
--   D-022 schema namespacing — all three tables live under the marketing schema.
--   D-024 reproducibility — all body content is per-business; nothing here
--     references a client identifier in committed source.
--   D-036 (this migration coining) three-tier research refresh model.
--   D-037 V1 research source scope (Reddit + Ads Library + landing pages).
--
-- RLS posture (V1):
--   RLS ENABLED on all three tables. No policies (Phase 1.8 will add per-business
--   policies tied to JWT business_id claim). Service-role bypasses RLS by default.

-- ─────────────────────────────────────────────────────────────────────────────
-- research_refresh_trigger_kind ENUM
-- ─────────────────────────────────────────────────────────────────────────────
-- The closed set of break-signals that can fire an L1 refresh. Adding a new
-- kind is its own ALTER TYPE migration so the surface stays explicit.
DO $$ BEGIN
    CREATE TYPE marketing.research_refresh_trigger_kind AS ENUM (
        'positioning_change_detected',
        'cpm_regime_shift',
        'catastrophic_outcome',
        'sustained_ctr_decline',
        'review_rejection_rate_high',
        'manual_operator_request',
        'scheduled_quarterly'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;


-- ─────────────────────────────────────────────────────────────────────────────
-- marketing.research_foundation
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS marketing.research_foundation (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id UUID NOT NULL REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    last_built_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    build_reason TEXT NOT NULL CHECK (build_reason IN (
        'onboarding_initial',
        'scheduled_quarterly',
        'positioning_change',
        'performance_break',
        'manual_operator_request'
    )),
    -- sha256 of canonicalized business_profile.brand_voice + offer_summary at
    -- build time. Compared against current values on every /run-pipeline to
    -- detect positioning drift requiring rebuild.
    positioning_change_hash TEXT NOT NULL,
    -- L1 body: audience_pain_themes / anti_patterns_in_visuals / anti_patterns_in_copy
    -- / voice_conventions / proof_stack_patterns / common_offer_types / white_space_opportunities.
    -- Shape matches schemas/ResearchFoundation.schema.json minus the top-level
    -- business_id (denormalized to FK above) + last_built_at + build_reason +
    -- positioning_change_hash + version (also denormalized as columns).
    body JSONB NOT NULL,
    -- Audit pointer to the corpus snapshots this build was distilled from.
    underlying_corpus_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One LIVE row per business — version-bumped on rebuild. The (business_id, version)
-- pair is the strict identity. Looking up "current" is "version=MAX(version) WHERE business_id=X".
CREATE UNIQUE INDEX IF NOT EXISTS research_foundation_business_version_uq
    ON marketing.research_foundation (business_id, version);

-- Fast lookup of latest row per business — partial index by max version per group
-- is awkward in pg; instead we index (business_id, last_built_at DESC) and the
-- orchestrator does ORDER BY last_built_at DESC LIMIT 1.
CREATE INDEX IF NOT EXISTS research_foundation_business_last_built_idx
    ON marketing.research_foundation (business_id, last_built_at DESC);

CREATE TRIGGER set_research_foundation_updated_at
    BEFORE UPDATE ON marketing.research_foundation
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

ALTER TABLE marketing.research_foundation ENABLE ROW LEVEL SECURITY;


-- ─────────────────────────────────────────────────────────────────────────────
-- marketing.research_cycle
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS marketing.research_cycle (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id UUID NOT NULL REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    cycle_id TEXT NOT NULL,
    foundation_version INTEGER,  -- soft FK — which foundation version this cycle was built against
    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- L2 body: sources[] + reddit_threads[] + ads_library_snapshot[] + landing_pages[].
    -- Shape matches schemas/ResearchCorpus.schema.json.
    body JSONB NOT NULL,
    -- Denormalized counts for fast scans without unpacking body.
    reddit_thread_count INTEGER NOT NULL DEFAULT 0 CHECK (reddit_thread_count >= 0),
    ads_library_entry_count INTEGER NOT NULL DEFAULT 0 CHECK (ads_library_entry_count >= 0),
    landing_page_count INTEGER NOT NULL DEFAULT 0 CHECK (landing_page_count >= 0),
    -- Overall scrape status — 'ok' / 'partial' / 'failed'. Even on partial/failed
    -- a row is INSERTed so the orchestrator sees the attempt.
    status TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'failed')),
    failure_summary TEXT,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Per-cycle uniqueness — re-running the same cycle_id overwrites via UPSERT not double-INSERT.
CREATE UNIQUE INDEX IF NOT EXISTS research_cycle_business_cycle_uq
    ON marketing.research_cycle (business_id, cycle_id);

CREATE INDEX IF NOT EXISTS research_cycle_business_scraped_idx
    ON marketing.research_cycle (business_id, scraped_at DESC);

CREATE TRIGGER set_research_cycle_updated_at
    BEFORE UPDATE ON marketing.research_cycle
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

ALTER TABLE marketing.research_cycle ENABLE ROW LEVEL SECURITY;


-- ─────────────────────────────────────────────────────────────────────────────
-- marketing.research_refresh_triggers
-- ─────────────────────────────────────────────────────────────────────────────
-- Append-only ledger. The D-016 trigger surface in analytics-and-growth + the
-- positioning-change detector + the operator-initiated manual command all
-- write rows here. The orchestrator's Step 0 (research-foundation gate) reads
-- pending triggers (resolved_at IS NULL) for the business and refuses to
-- proceed until each is resolved (typically by a foundation rebuild).
CREATE TABLE IF NOT EXISTS marketing.research_refresh_triggers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id UUID NOT NULL REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    kind marketing.research_refresh_trigger_kind NOT NULL,
    fired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Source-of-truth payload — the detector writes its full context here so
    -- the operator can audit. Shape varies by kind.
    reason_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Resolution state: NULL until acted on; set to 'foundation_rebuilt' /
    -- 'dismissed' / 'superseded' when handled.
    resolved_at TIMESTAMPTZ,
    resolution_kind TEXT CHECK (resolution_kind IN (
        'foundation_rebuilt',
        'dismissed_no_action',
        'superseded_by_later_trigger'
    )),
    resolution_notes TEXT,
    -- Optional pointer to the foundation row that resolved this trigger (when
    -- resolution_kind='foundation_rebuilt'). FK SET NULL preserves the ledger
    -- even if the foundation row is later replaced.
    resolved_by_foundation_id UUID REFERENCES marketing.research_foundation(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Coherence: if resolution fields are populated, they must be populated together.
ALTER TABLE marketing.research_refresh_triggers
    ADD CONSTRAINT research_refresh_triggers_resolution_coherent
    CHECK (
        (resolved_at IS NULL AND resolution_kind IS NULL)
        OR
        (resolved_at IS NOT NULL AND resolution_kind IS NOT NULL)
    );

CREATE INDEX IF NOT EXISTS research_refresh_triggers_business_fired_idx
    ON marketing.research_refresh_triggers (business_id, fired_at DESC);

-- Hot index for the Step 0 gate: pending (unresolved) triggers per business.
CREATE INDEX IF NOT EXISTS research_refresh_triggers_pending_idx
    ON marketing.research_refresh_triggers (business_id, fired_at DESC)
    WHERE resolved_at IS NULL;

ALTER TABLE marketing.research_refresh_triggers ENABLE ROW LEVEL SECURITY;
