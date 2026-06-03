-- creative_learning — D-008 cross-campaign rollup storage. One row per
-- (business_id, scope, axis_key, axis_value, window_end) tuple. The Analytics
-- agent (#7) writes these rows after running rollups across performance_reports
-- + creative_attributes joined on D-021 telemetry keys. The Creative agent
-- (#3) reads this table on its next run to populate `historicalWinners` —
-- the load-bearing learning surface that biases the next campaign toward what
-- has actually worked.
--
-- Hard rule encoded as a CHECK: sample_size >= 3. Below the D-021 floor, the
-- rollup is statistical noise — the Analytics agent must NEVER surface a
-- learning row with fewer than three samples. The Creative agent reads only
-- this table; if it's empty for a given scope/axis_key, the agent's next run
-- generates from positioning alone (the cold-start path).
--
-- Multi-business isolation: cross-campaign learning NEVER blends across
-- business_ids — every row is scoped to a single business. Application-level
-- enforcement; the FK to business_profiles is the floor.
--
-- Applied via Supabase MCP on 2026-05-12 session 9; recorded as version 20260512130200.
--
-- Decisions referenced:
--   D-008 creative learning loop — this is the surface the Creative agent
--     consumes as historicalWinners.
--   D-021 axis-based rollups — scope CHECK constraint encodes the four axes
--     Analytics rolls up by.
--   D-022 schema namespacing.
--   D-024 reproducibility — no client identifiers.

CREATE TABLE marketing.creative_learning (
    id UUID PRIMARY KEY DEFAULT extensions.gen_random_uuid(),

    business_id UUID NOT NULL
        REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,

    -- ─────────────────────────────────────────────────────────────────────
    -- Rollup window
    -- ─────────────────────────────────────────────────────────────────────

    -- Right edge of the rollup window. Analytics typically rolls up trailing
    -- 14/30/90 days; the agent prompt documents the canonical windows.
    window_end TIMESTAMPTZ NOT NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- D-021 scope + axis identification
    -- ─────────────────────────────────────────────────────────────────────

    -- The rollup axis class. 'attribute' = visual/audio attribute (e.g.,
    -- color_palette, voiceover_tone). 'hook' = hook_id rollup. 'intent_filter'
    -- = intent_filter_id rollup. 'matrix_axis' = matrix_test axis rollup.
    -- TEXT + CHECK (not enum) — matches the precedent across this schema.
    scope TEXT NOT NULL
        CHECK (scope IN ('attribute', 'hook', 'intent_filter', 'matrix_axis')),

    -- The specific axis name within the scope. For scope='attribute', the
    -- attribute key from creative_attributes.attributes_json (e.g.,
    -- 'color_palette', 'voiceover_tone'). For scope='hook', the literal
    -- 'hook_id'. For scope='intent_filter', the literal 'intent_filter_id'.
    -- For scope='matrix_axis', the matrix axis name (e.g., 'pain_point').
    axis_key TEXT NOT NULL,

    -- The specific value within the axis. For scope='attribute' /
    -- axis_key='color_palette', this might be 'warm_orange'. For scope='hook',
    -- this is the hook_id UUID as TEXT. For scope='intent_filter', the
    -- intent_filter_id UUID as TEXT. TEXT (not UUID) because attribute values
    -- are free-form strings; hook/filter UUIDs are cast to TEXT to fit the
    -- shared shape.
    axis_value TEXT NOT NULL,

    -- ─────────────────────────────────────────────────────────────────────
    -- Rollup metrics (the D-008 learning surface)
    -- ─────────────────────────────────────────────────────────────────────

    -- Number of distinct ads / variants contributing to this row. D-021 floor:
    -- >= 3 — below that, statistical noise. CHECK constraint refuses rows
    -- below the floor at the storage layer.
    sample_size INTEGER NOT NULL
        CHECK (sample_size >= 3),

    -- Win rate for this axis value over the window. Definition is
    -- business-specific (e.g., "fraction of variants in the top quartile by
    -- CPA"); the Analytics agent prompt documents the canonical computation.
    -- NUMERIC because win rates can be fractional; range [0, 1] enforced.
    win_rate NUMERIC NOT NULL
        CHECK (win_rate >= 0 AND win_rate <= 1),

    -- Bootstrap CI on win_rate. Shape: {low: float, high: float, method: str,
    -- bootstrap_iterations: int}. JSONB (not separate columns) because the CI
    -- method may evolve and we want a single column the Creative agent can
    -- inspect verbatim.
    confidence_interval JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Has this row been surfaced to the Creative agent's next run? Set true
    -- when the row is included in a historicalWinners payload; lets us audit
    -- "every learning row that influenced the Director's last creative_brief."
    surfaced_to_creative BOOLEAN NOT NULL DEFAULT false,

    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Free-form notes from the rollup pass (e.g., "matrix axis dropped: only 2
    -- samples cleared the sample_size >= 3 floor for value='X'", "cold-start —
    -- no rollups for this scope yet").
    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- ─────────────────────────────────────────────────────────────────────
    -- Uniqueness
    -- ─────────────────────────────────────────────────────────────────────

    -- One row per (business_id, scope, axis_key, axis_value, window_end) —
    -- re-running the rollup with the same window_end mints the same row
    -- (idempotent at the storage layer). A later window_end mints a new row.
    UNIQUE (business_id, scope, axis_key, axis_value, window_end)
);

COMMENT ON TABLE marketing.creative_learning IS
'D-008 cross-campaign rollup storage. One row per (business_id, scope, axis_key, axis_value, window_end). The Analytics agent (#7) writes these after rolling up performance_reports + creative_attributes joined on D-021 telemetry keys; the Creative agent (#3) reads this table on its next run to populate historicalWinners. Hard rule (CHECK): sample_size >= 3 — below the floor is statistical noise. Multi-business isolation: NEVER blend across business_ids — every row scoped to one business via the FK. Cold-start handling: if the table is empty for a scope/axis_key, the Creative agent generates from positioning alone (no historicalWinners). UNIQUE on (business_id, scope, axis_key, axis_value, window_end) makes the rollup pass idempotent at the storage layer.';

COMMENT ON COLUMN marketing.creative_learning.scope IS
'D-021 axis class. attribute = visual/audio attribute rollup (color_palette, voiceover_tone, ...). hook = hook_id rollup. intent_filter = intent_filter_id rollup. matrix_axis = matrix_test axis (e.g., pain_point). TEXT + CHECK matches the status-precedent across this schema and lets the set evolve without a new migration.';

COMMENT ON COLUMN marketing.creative_learning.axis_key IS
'The specific axis name within the scope. For scope=attribute, the attribute key in creative_attributes.attributes_json (e.g., color_palette). For scope=hook, the literal hook_id. For scope=intent_filter, the literal intent_filter_id. For scope=matrix_axis, the matrix axis name (e.g., pain_point).';

COMMENT ON COLUMN marketing.creative_learning.axis_value IS
'The specific value within the axis. For scope=attribute/axis_key=color_palette, e.g., warm_orange. For scope=hook, the hook_id UUID cast to TEXT. For scope=intent_filter, the intent_filter_id UUID cast to TEXT. TEXT (not UUID) because attribute values are free-form; UUID-valued axes cast to TEXT to share the column shape.';

COMMENT ON COLUMN marketing.creative_learning.sample_size IS
'Number of distinct ads/variants contributing to this rollup. CHECK constraint refuses rows with sample_size < 3 (D-021 floor). Analytics agent is forbidden from emitting rows below the floor; the CHECK is defense in depth.';

COMMENT ON COLUMN marketing.creative_learning.win_rate IS
'Win rate for this axis value over the window. Definition documented in the Analytics agent prompt (typically "fraction of variants in the top quartile by CPA" or business-configured equivalent). CHECK 0..1.';

COMMENT ON COLUMN marketing.creative_learning.confidence_interval IS
'Bootstrap CI on win_rate. Shape: {low, high, method, bootstrap_iterations}. JSONB (not relational) so the CI method can evolve without a new migration. The Creative agent reads this verbatim to decide whether a learning row is robust enough to bias the next variant.';

COMMENT ON COLUMN marketing.creative_learning.surfaced_to_creative IS
'True once the row has been included in a historicalWinners payload handed to the Creative agent. Lets post-mortems audit which learning rows influenced which Director output.';

CREATE TRIGGER trg_marketing_creative_learning_set_updated_at
    BEFORE UPDATE ON marketing.creative_learning
    FOR EACH ROW
    EXECUTE FUNCTION marketing.set_updated_at();

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

-- Creative agent reads: "give me all learning rows for this business with
-- window_end in trailing 30 days".
CREATE INDEX idx_marketing_creative_learning_business_window
    ON marketing.creative_learning (business_id, window_end DESC);

-- Scope-only queries (e.g., "all hook rollups for this business").
CREATE INDEX idx_marketing_creative_learning_business_scope
    ON marketing.creative_learning (business_id, scope);

-- Axis-key queries (e.g., "all color_palette rollups for this business").
CREATE INDEX idx_marketing_creative_learning_business_scope_axis_key
    ON marketing.creative_learning (business_id, scope, axis_key);

-- Audit queries — "every learning row surfaced to Creative in the last cycle".
CREATE INDEX idx_marketing_creative_learning_surfaced
    ON marketing.creative_learning (surfaced_to_creative)
    WHERE surfaced_to_creative = true;

ALTER TABLE marketing.creative_learning ENABLE ROW LEVEL SECURITY;
