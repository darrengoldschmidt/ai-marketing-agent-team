-- business_profile_research_seeds — adds three JSONB columns to
-- marketing.business_profiles that drive the L1 research substrate
-- (Session A 2026-05-14):
--
--   1. research_seeds JSONB — operator-curated search queries, subreddits,
--      competitor names, and manual landing-page URLs. Read by the
--      corpus-scrape agent (Session B) and the foundation builder
--      (/research-foundation slash command, TBD). Shape:
--          {
--            "direct_competitors":        [string, ...],
--            "adjacent_market_queries":   [string, ...],
--            "reddit_subreddits":         [string, ...],   // names, no /r/ prefix
--            "reddit_query_terms":        [string, ...],
--            "competitor_landing_urls_manual": [string, ...],
--            "youtube_adjacent_creators": [string, ...],   // V3
--            "notes":                     string
--          }
--      Default '{}'::jsonb — empty means "operator has not seeded this business
--      yet; corpus-scrape agent halts with seeds_not_configured."
--
--   2. anti_patterns_in_visuals JSONB DEFAULT '[]'::jsonb — what visual moves
--      ACTIVELY repel this audience. Distinct from imagery_rules.forbidden_in_visuals
--      (which is identity-level — what is forbidden full stop) — anti_patterns
--      are AUDIENCE-LEVEL — even if not formally forbidden, these moves lose
--      this audience. Populated by the L1 foundation build; read by the Director
--      at visualSpec construction time.
--          Shape: [{pattern: string, reason: string, evidence?: string}, ...]
--
--   3. anti_patterns_in_copy JSONB DEFAULT '[]'::jsonb — same shape, copy-side.
--      Distinct from forbidden_claims (which is compliance-driven) — these
--      are audience-rejection moves the Director must avoid.
--
-- Decisions referenced:
--   D-036 three-tier research refresh model — research_seeds is the operator
--     input that drives BOTH L1 (foundation build) and L2 (cycle scrape).
--   D-024 reproducibility — committed source carries NO client identifiers;
--     research_seeds is per-business JSONB on the business_profiles row.
--   D-037 V1 source scope — the relevant keys are direct_competitors,
--     adjacent_market_queries, reddit_subreddits, reddit_query_terms,
--     competitor_landing_urls_manual. youtube_adjacent_creators is V3-deferred.

ALTER TABLE marketing.business_profiles
    ADD COLUMN IF NOT EXISTS research_seeds JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE marketing.business_profiles
    ADD COLUMN IF NOT EXISTS anti_patterns_in_visuals JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE marketing.business_profiles
    ADD COLUMN IF NOT EXISTS anti_patterns_in_copy JSONB NOT NULL DEFAULT '[]'::jsonb;

-- Shape constraints — research_seeds is an OBJECT; the two anti_patterns are ARRAYS.
ALTER TABLE marketing.business_profiles
    ADD CONSTRAINT business_profiles_research_seeds_is_object
    CHECK (jsonb_typeof(research_seeds) = 'object');

ALTER TABLE marketing.business_profiles
    ADD CONSTRAINT business_profiles_anti_patterns_visuals_is_array
    CHECK (jsonb_typeof(anti_patterns_in_visuals) = 'array');

ALTER TABLE marketing.business_profiles
    ADD CONSTRAINT business_profiles_anti_patterns_copy_is_array
    CHECK (jsonb_typeof(anti_patterns_in_copy) = 'array');
