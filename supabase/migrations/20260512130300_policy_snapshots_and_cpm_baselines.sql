-- policy_snapshots + cpm_baselines — D-016 event-trigger inputs. Two tables in
-- one migration because they share the same purpose: feed the three
-- event-triggered Analytics cadences (Meta policy diff / CPM regime shift /
-- catastrophic outcome) alongside scheduled cadence.
--
-- policy_snapshots: one row per Meta policy scrape. Append-only audit trail.
--   diff_from_prior carries the structured diff vs the previous snapshot
--   (e.g., new prohibited categories, changed required disclosures). When the
--   diff is non-trivial, the orchestrator queues an event_meta_policy_diff
--   Analytics run.
--
-- cpm_baselines: rolling-window CPM statistics per (business_id, ad_account_id).
--   cusum_state carries the CUSUM detector state across pulls. When the CUSUM
--   crosses threshold, the orchestrator queues an event_cpm_regime_shift
--   Analytics run.
--
-- Applied via Supabase MCP on 2026-05-12 session 9; recorded as version 20260512130300.
--
-- Decisions referenced:
--   D-016 event-triggered cadence — three triggers: Meta policy diff, CPM
--     regime shift (CUSUM over cpm_baselines), catastrophic outcome. The
--     first two read these tables.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client identifiers.
--   D-021 telemetry keys are not relevant for these tables (they are
--     business-level / Meta-platform-level, not per-creative-axis).

-- ─────────────────────────────────────────────────────────────────────────────
-- policy_snapshots (D-016 Meta policy diff trigger input)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.policy_snapshots (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    -- Source URL the scraper pulled. TEXT (not enum) — Meta has multiple
    -- policy URLs (Advertising Policies, Community Standards subsets, Special
    -- Ad Category policies); the scraper iterates a configured list.
    policy_url TEXT NOT NULL,

    -- sha256 hex digest of the canonicalized policy text body. The
    -- canonicalization step (whitespace + boilerplate-strip) is documented in
    -- the scraper helper module that lands with Phase 8.12. The hash is the
    -- coarse-grained "did anything change?" signal — diff_from_prior is the
    -- fine-grained structured diff.
    content_hash TEXT NOT NULL,

    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Structured diff vs the previous snapshot at the same policy_url.
    -- Shape: {sections_added: [...], sections_removed: [...],
    --         sections_modified: [{section_id, before_excerpt, after_excerpt}],
    --         summary: "<one-line plain English diff>"}.
    -- JSONB (not relational) because the diff shape may evolve. Empty object
    -- on the first snapshot at a given policy_url (no prior to diff against).
    diff_from_prior JSONB NOT NULL DEFAULT '{}'::jsonb,

    notes TEXT,

    -- Append-only — no updated_at column, no update trigger. A re-scrape mints
    -- a new row (with a new content_hash if anything changed).
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE marketing.policy_snapshots IS
'D-016 Meta policy diff trigger input. One row per Meta policy scrape. APPEND-ONLY: no updated_at, no update trigger — a re-scrape mints a new row. content_hash is the coarse-grained "did anything change?" signal; diff_from_prior is the fine-grained structured diff (sections_added / removed / modified + summary). The orchestrator queues an event_meta_policy_diff Analytics run when diff_from_prior is non-trivial. The scraper helper lands with Phase 8.12 (automated Plumbing checks); v1 may be operator-fed manual entries.';

COMMENT ON COLUMN marketing.policy_snapshots.policy_url IS
'Source URL the scraper pulled. TEXT (not enum) — Meta has multiple policy URLs (Advertising Policies, Community Standards subsets, Special Ad Category policies). The scraper iterates a configured list; this column distinguishes which list entry produced the row.';

COMMENT ON COLUMN marketing.policy_snapshots.content_hash IS
'sha256 hex digest of the canonicalized policy text body (whitespace + boilerplate-strip per the scraper helper). Coarse-grained change signal: matching hash vs the prior row at the same policy_url means no change. Distinct from diff_from_prior which is the structured fine-grained diff.';

COMMENT ON COLUMN marketing.policy_snapshots.diff_from_prior IS
'Structured diff vs the previous snapshot at the same policy_url. Shape: {sections_added, sections_removed, sections_modified, summary}. JSONB because the diff shape may evolve. Empty object on first snapshot at a given policy_url. The orchestrator inspects this column to decide whether to queue an event_meta_policy_diff Analytics run.';

CREATE INDEX idx_marketing_policy_snapshots_url_scraped
    ON marketing.policy_snapshots (policy_url, scraped_at DESC);

CREATE INDEX idx_marketing_policy_snapshots_scraped
    ON marketing.policy_snapshots (scraped_at DESC);

ALTER TABLE marketing.policy_snapshots ENABLE ROW LEVEL SECURITY;

-- ─────────────────────────────────────────────────────────────────────────────
-- cpm_baselines (D-016 CPM regime shift trigger input)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE marketing.cpm_baselines (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- Meta-side ad account this baseline anchors to. TEXT (matches the Meta
    -- act_xxx string format Meta returns). Nullable for business-level
    -- baselines that aggregate across multiple ad accounts.
    ad_account_id TEXT,

    -- Right edge of the trailing window the baseline covers.
    window_end TIMESTAMPTZ NOT NULL,

    -- Rolling-window CPM mean / standard deviation for this account. NUMERIC
    -- because CPM is per-thousand-impressions and may be sub-dollar.
    cpm_mean NUMERIC NOT NULL,
    cpm_std NUMERIC NOT NULL CHECK (cpm_std >= 0),

    -- CUSUM detector state carried across pulls. Shape:
    --   {positive_drift: float, negative_drift: float, last_observation: float,
    --    threshold: float, fired_at: timestamptz|null, reset_after_fire: bool}.
    -- JSONB (not relational) because the detector shape may evolve; the
    -- lib/analytics/cusum_detect helper consumes this verbatim and writes
    -- back the updated state.
    cusum_state JSONB NOT NULL DEFAULT '{}'::jsonb,

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- One row per (business_id, ad_account_id, window_end) — re-running the
    -- baseline computation with the same window_end mints the same row
    -- (idempotent). A later window_end mints a new row.
    UNIQUE (business_id, ad_account_id, window_end)
);

COMMENT ON TABLE marketing.cpm_baselines IS
'D-016 CPM regime shift trigger input. Rolling-window CPM statistics per (business_id, ad_account_id, window_end). cusum_state is the persistent CUSUM detector state — lib/analytics/cusum_detect consumes it, runs the detector against the latest cpm_mean, and writes back the updated state. When the CUSUM crosses threshold, the orchestrator queues an event_cpm_regime_shift Analytics run with trigger_reason=event_cpm_regime_shift on the resulting approval_actions + performance_reports rows.';

COMMENT ON COLUMN marketing.cpm_baselines.ad_account_id IS
'Meta-side ad account string (act_xxx). TEXT not UUID — Meta uses its own identifier format. Nullable for business-level baselines that aggregate across multiple ad accounts (typical for multi-show podcast networks / multi-location chains).';

COMMENT ON COLUMN marketing.cpm_baselines.window_end IS
'Right edge of the trailing window the baseline covers. The window length (14d / 30d / 90d) is documented in the Analytics agent prompt; the column persists only the right edge because the left edge is derivable.';

COMMENT ON COLUMN marketing.cpm_baselines.cusum_state IS
'CUSUM detector state carried across pulls. Shape: {positive_drift, negative_drift, last_observation, threshold, fired_at, reset_after_fire}. lib/analytics/cusum_detect consumes this, runs the detector against the latest cpm_mean, and writes back the updated state. When the CUSUM fires, fired_at is populated; reset_after_fire toggles whether the detector resets state on fire (default true to avoid duplicate triggers).';

CREATE TRIGGER trg_marketing_cpm_baselines_set_updated_at
    BEFORE UPDATE ON marketing.cpm_baselines
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

CREATE INDEX idx_marketing_cpm_baselines_business_window
    ON marketing.cpm_baselines (business_id, window_end DESC);

CREATE INDEX idx_marketing_cpm_baselines_business_account_window
    ON marketing.cpm_baselines (business_id, ad_account_id, window_end DESC);

ALTER TABLE marketing.cpm_baselines ENABLE ROW LEVEL SECURITY;
