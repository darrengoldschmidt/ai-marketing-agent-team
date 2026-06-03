-- prompt_blocks — D-051 restricted-prompt learning ledger.
-- CREATEs marketing.prompt_blocks: a typed, growing ledger of phrases /
-- patterns that have been refused by a content-policy gate (Meta Ads Review,
-- a generation backend, or the OCR readability check). The compliance lint
-- pre-gate reads this ledger to apply business-specific learned blocks on
-- top of the static regex pack — the lint module's static rules stay
-- immutable, while learned blocks accumulate per-business.
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- The shape of a content-policy refusal vs. a static lint rule
-- ─────────────────────────────────────────────────────────────────────────────
-- Static lint rules (lib/compliance_lint/) are author-vetted regex patterns
-- that ship with the agent: "guaranteed", "lose 30 lbs in 30 days", "cure".
-- They block 90% of the obvious cases. The other 10% are surface-specific:
--
--   - Meta Ads Review rejects an ad for "implies personal attributes"
--     because the headline mentions "are you tired of feeling…"
--   - Replicate's safety filter refuses an image because the prompt names a
--     real public figure
--   - Higgsfield Marketing Studio refuses a video for sensitive content
--     because the script mentions "weight loss"
--   - ElevenLabs refuses a voice clone of "Morgan Freeman"
--   - The OCR overlay check fails because the rendered text is illegible
--
-- The static pack can't catch all of these — they're surface-specific, brand-
-- specific, and evolve. The ledger captures each refusal as a typed row so
-- compliance lint can refuse the SAME phrase up-front next time, without
-- burning another generation credit / Meta review cycle / operator approval.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why per-business (not global)
-- ─────────────────────────────────────────────────────────────────────────────
-- "Lose 30 lbs in 30 days" is a hard block for a coaching business but
-- legitimate for a weight-management clinic with FDA-cleared evidence. A
-- global ledger would over-block one client to protect another. The
-- business_id FK is the isolation boundary — each client's ledger is their
-- own.
--
-- Cross-business pattern-learning (e.g., "Meta rejects every ad with
-- 'guaranteed' under the financial-products category") is a Phase 8.x future
-- enhancement keyed on industry vertical, not implemented here.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Severity semantics
-- ─────────────────────────────────────────────────────────────────────────────
--   'hard_block' — compliance lint refuses the candidate at pre-gate. The
--                  Director cannot ship a brief that contains this phrase.
--   'soft_warn'  — compliance lint surfaces a warning but does not block.
--                  Use for first-time refusals where we want operator
--                  visibility without forcing a refactor. The operator may
--                  promote the row to hard_block via UPDATE in the audit
--                  trail when the pattern fires a second time.
--
-- Initial occurrence is severity='soft_warn' by convention. The
-- occurrence_count column lets the agent (or a future trigger) auto-promote
-- to hard_block on the Nth occurrence; for V1 the promotion is manual.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- The is_regex flag
-- ─────────────────────────────────────────────────────────────────────────────
-- Most refusals capture a literal phrase ("are you tired of"). Some capture
-- a class of phrasing (everything matching r'\d+ lbs in \d+ days'). The
-- is_regex flag tells the lint reader which match mode to use. Defaults to
-- false (literal phrase match — cheaper, fewer false-positives).
--
-- ─────────────────────────────────────────────────────────────────────────────
-- The surface column
-- ─────────────────────────────────────────────────────────────────────────────
-- A phrase that got refused by Meta Ads Review is NOT necessarily refused by
-- Replicate's safety filter. The surface enum lets the lint reader scope
-- learned blocks to where they apply:
--
--   - 'meta_review' — Meta Ads Review refused the ad
--   - 'replicate'   — Replicate (Flux / Seedream) safety filter refused
--   - 'fal'         — fal.ai backend refused
--   - 'higgsfield'  — Higgsfield Marketing Studio refused
--   - 'elevenlabs'  — ElevenLabs voice synthesis refused
--   - 'ocr_overlay' — OCR readability check failed on the rendered overlay
--
-- Compliance lint reads all surfaces by default but the Producer-side OCR
-- check only reads 'ocr_overlay' rows.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Source FKs (NULL-able, lossy by design)
-- ─────────────────────────────────────────────────────────────────────────────
-- source_asset_id + source_execution_result_id point to the produced_asset
-- or execution_result that triggered the block — for forensic traceability
-- ("which render produced this learning?"). NULL when the row was hand-
-- curated by an operator (e.g., proactive add of "guaranteed" before any
-- refusal had landed). No CASCADE — if the source row is deleted, the
-- learned block survives as standalone learning.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Idempotency on re-occurrence
-- ─────────────────────────────────────────────────────────────────────────────
-- When the SAME (business_id, phrase_or_pattern, surface) refuses a second
-- time, the writer should UPDATE the existing row (`occurrence_count + 1`,
-- `last_seen_at = now()`) rather than insert a duplicate. A UNIQUE constraint
-- on (business_id, phrase_or_pattern, surface) enforces this — duplicate
-- INSERTs raise a unique-violation that the application catches and
-- translates to an UPDATE. lib/prompt_blocks/ledger.py owns the upsert logic.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Decisions referenced
-- ─────────────────────────────────────────────────────────────────────────────
--   D-051 — this migration.
--   D-015 — compliance lint static rule packs (this ledger is the dynamic
--           overlay above).
--   D-020 — compliance lint pre-gate at orchestrator Step 7a (the consumer).
--   D-022 — schema namespacing.
--   D-024 — reproducibility (no client data in DDL).
--   D-058 — reference-image fidelity (related — fidelity refusals also flow
--           through this ledger when the surface is a generation backend).

CREATE TABLE marketing.prompt_blocks (
    block_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id         UUID NOT NULL REFERENCES marketing.business_profiles(id) ON DELETE CASCADE,
    phrase_or_pattern   TEXT NOT NULL CHECK (length(phrase_or_pattern) > 0),
    is_regex            BOOLEAN NOT NULL DEFAULT false,
    surface             TEXT NOT NULL CHECK (surface IN (
        'meta_review',
        'replicate',
        'fal',
        'higgsfield',
        'elevenlabs',
        'ocr_overlay'
    )),
    severity            TEXT NOT NULL DEFAULT 'soft_warn' CHECK (severity IN (
        'hard_block',
        'soft_warn'
    )),
    first_seen_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    occurrence_count    INTEGER NOT NULL DEFAULT 1 CHECK (occurrence_count >= 1),
    source_asset_id     UUID NULL,
    source_execution_result_id UUID NULL,
    notes               TEXT NULL,
    UNIQUE (business_id, phrase_or_pattern, surface)
);

CREATE INDEX prompt_blocks_business_surface_idx
    ON marketing.prompt_blocks (business_id, surface);

CREATE INDEX prompt_blocks_business_severity_idx
    ON marketing.prompt_blocks (business_id, severity)
    WHERE severity = 'hard_block';

COMMENT ON TABLE marketing.prompt_blocks IS
'D-051 — restricted-prompt learning ledger. Persistent, typed, per-business record of phrases / patterns that have been refused by a content-policy gate (Meta Ads Review, generation backend, or OCR overlay check). Compliance lint pre-gate reads from here at every orchestrator Step 7a invocation; the static lib/compliance_lint/ rule packs stay immutable while learned blocks accumulate per-business. UNIQUE(business_id, phrase_or_pattern, surface) enforces idempotency on re-occurrence — second hit on the same (biz, phrase, surface) triple UPDATEs occurrence_count + last_seen_at rather than inserting a duplicate. Severity defaults to soft_warn on first occurrence; auto-promotion to hard_block is V1-manual (operator UPDATEs in the audit trail).';

COMMENT ON COLUMN marketing.prompt_blocks.phrase_or_pattern IS
'The literal phrase OR regex pattern that triggered the refusal. is_regex column distinguishes mode. Stored verbatim — no normalization (case, whitespace) at the storage layer; the lint reader matches case-insensitively by convention but the underlying phrase is preserved for audit.';

COMMENT ON COLUMN marketing.prompt_blocks.surface IS
'D-051 — which gate refused. Closed enum: meta_review / replicate / fal / higgsfield / elevenlabs / ocr_overlay. Compliance lint reads ALL surfaces by default; the Producer-side OCR check only reads ocr_overlay rows. Cross-surface learning (a phrase that Meta rejects is also likely to fail Replicate safety) is left to the consumer — the ledger captures the EVIDENCE per surface; downstream policy is up to the reader.';

COMMENT ON COLUMN marketing.prompt_blocks.severity IS
'D-051 — hard_block refuses the candidate at pre-gate; soft_warn surfaces a warning but allows passthrough. First-occurrence rows default to soft_warn for operator visibility; promote to hard_block via UPDATE in the audit trail when a pattern repeats. Future enhancement: auto-promote on Nth occurrence (V1 = manual).';

COMMENT ON COLUMN marketing.prompt_blocks.occurrence_count IS
'D-051 — number of times this (business_id, phrase, surface) triple has been refused. Incremented on every UPDATE via the lib/prompt_blocks/ledger.py upsert helper. Useful for: (a) prioritizing manual promotion soft_warn → hard_block; (b) post-mortem visibility on the noisiest phrases per surface; (c) future auto-promotion threshold tuning.';
