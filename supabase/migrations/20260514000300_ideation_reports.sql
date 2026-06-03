-- Session C (research-driven agent upgrade) — ideation_reports storage.
--
-- One table: marketing.ideation_reports — Phase B output of the ideation agent.
-- Wide-then-narrow angle scoring against the corpus + recon.
--
-- The ideation agent runs in two phases per cycle:
--   Phase A — Wide generation. Agent produces 30-50 angle candidates from
--             researchFoundation + researchCorpus + competitiveRecon +
--             researchAndPositioning. Each candidate names the angle, pain,
--             hook_pattern, offer_type, audience_signal, style_preset.
--   Phase B — Deterministic narrowing (lib/ideation/score.py). Scores every
--             candidate across four axes (real_pain_match,
--             anti_pattern_collision, white_space_fit, brand_voice_fit),
--             computes composite, ranks. Top-5 surfaced; all candidates
--             optionally persisted for post-mortem.
--
-- One row per (business_id, cycle_id) UNIQUE. The Director (Session D) reads
-- the payload's top_angles[] to brief variants.
--
-- Applied via Supabase MCP on 2026-05-14 Session C; recorded as version 20260514000300.
--
-- Decisions referenced:
--   D-008  cost discipline parallel (no LLM call in Phase B; Phase A bills
--          subscription per D-040)
--   D-021  telemetry-keys parallel — cycle_id on every row
--   D-022  schema namespacing
--   D-024  reproducibility — no client identifiers
--   D-036  three-tier research refresh (this lands in L2-adjacent territory)
--   D-040  vision/LLM via Claude Code subagent (Read tool) — ideation has no
--          vision pass; Phase A reasons in text against the corpus + recon

CREATE TABLE marketing.ideation_reports (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- cycle_id joins to marketing.research_cycle.cycle_id AND
    -- marketing.competitive_recon.cycle_id. TEXT, not UUID FK, because
    -- research_cycle's PK is cycle_id itself (operator-shaped string).
    cycle_id TEXT NOT NULL,

    -- Window end of the underlying recon (typically = competitive_recon.window_end).
    window_end TIMESTAMPTZ NOT NULL,

    -- Counts persisted for fast scan + downstream-floor logic.
    n_candidates_generated INTEGER NOT NULL DEFAULT 0
        CHECK (n_candidates_generated >= 0),
    n_candidates_scored INTEGER NOT NULL DEFAULT 0
        CHECK (n_candidates_scored >= 0
               AND n_candidates_scored <= n_candidates_generated),
    n_top_angles INTEGER NOT NULL DEFAULT 0
        CHECK (n_top_angles >= 0
               AND n_top_angles <= n_candidates_scored
               AND n_top_angles <= 5),

    -- The full IdeationReport.ideationReport JSONB payload — the consumer-
    -- facing artifact. The Director (Session D) reads payload->'top_angles'
    -- and payload->'inputs_summary' directly.
    payload JSONB NOT NULL,

    -- Lifecycle status, matches creative_learning / competitive_recon precedent.
    --   'fresh'      → just emitted, not yet consumed downstream
    --   'consumed'   → at least one downstream agent has read it this cycle
    --   'superseded' → a newer cycle's ideation replaced it for this business
    --   'archived'   → outside the working window
    status TEXT NOT NULL DEFAULT 'fresh'
        CHECK (status IN ('fresh', 'consumed', 'superseded', 'archived')),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- One ideation report per (business, cycle). Re-running Phase A/B with
    -- fresh inputs UPSERTs via this constraint.
    UNIQUE (business_id, cycle_id)
);

COMMENT ON TABLE marketing.ideation_reports IS
'Output of the ideation agent Phase B (Session C, research-driven agent upgrade). One row per (business_id, cycle_id). payload column carries the full IdeationReport.ideationReport body (top_angles[] + scoring_weights + inputs_summary + optionally all_candidates[]) the Director (Session D) reads downstream when briefing variants. The Director''s variantPlan[i].recon_basis traces back to one of these top_angles[i].angle_id values.';

COMMENT ON COLUMN marketing.ideation_reports.payload IS
'IdeationReport aggregate body — see schemas/IdeationReport.schema.json. JSONB (not relational) because the top_angles[i] shape evolves with the agent prompt; a child table would freeze the schema. Indexed via the parent (business_id, cycle_id) UNIQUE — downstream agents read by joining on this composite key.';

COMMENT ON COLUMN marketing.ideation_reports.n_top_angles IS
'Subset of n_candidates_scored that made the top-N cut. CHECK <= 5 enforces the schema-level maxItems:5 on top_angles[]; CHECK <= n_candidates_scored enforces internal coherence.';

CREATE TRIGGER trg_marketing_ideation_reports_set_updated_at
    BEFORE UPDATE ON marketing.ideation_reports
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

CREATE INDEX idx_marketing_ideation_reports_business_window
    ON marketing.ideation_reports (business_id, window_end DESC);

CREATE INDEX idx_marketing_ideation_reports_status
    ON marketing.ideation_reports (status);

CREATE INDEX idx_marketing_ideation_reports_biz_cycle
    ON marketing.ideation_reports (business_id, cycle_id);

ALTER TABLE marketing.ideation_reports ENABLE ROW LEVEL SECURITY;
