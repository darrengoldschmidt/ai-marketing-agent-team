-- produced_assets_reference_image_fidelity — D-058 reference-image fidelity
-- guardrail storage columns. ALTERs marketing.produced_assets to add two
-- columns the Producer writes when a variant binds an operator-supplied
-- reference image to an image-to-image generation call: reference_image_url
-- (the bucket URL passed to the provider's img2img mode) and
-- reference_fidelity_check (the post-render vision-LLM verdict: pending /
-- passed / failed / not_applicable).
--
-- Applied via Supabase MCP on the date this migration file is committed.
-- Append-only convention: never edits an applied migration.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Why two columns (not one)
-- ─────────────────────────────────────────────────────────────────────────────
-- reference_image_url is FACT: "this asset was rendered with this reference."
-- It is written at Producer-call time and never mutates.
--
-- reference_fidelity_check is JUDGMENT: "the post-render vision-LLM check
-- decided the output depicts the reference correctly." It evolves: starts as
-- 'pending' when the reference is bound but vision hasn't run yet, transitions
-- to 'passed' or 'failed' when the orchestrator's vision-check subagent
-- completes, or remains 'not_applicable' / NULL when no reference is bound.
--
-- The two-column shape separates "what happened" from "what we decided about
-- what happened" — same pattern as brand_check_passed / nsfw_check_passed
-- already on this table.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Enum semantics (reference_fidelity_check)
-- ─────────────────────────────────────────────────────────────────────────────
--   NULL              → no reference image was bound (text-to-image render);
--                       check is conceptually undefined. The Producer leaves
--                       NULL when reference_image_url IS NULL.
--   'pending'         → reference WAS bound; vision-LLM check has not yet run.
--                       The Producer writes 'pending' right after the render
--                       lands; the orchestrator's vision-check subagent flips
--                       to 'passed' or 'failed' on completion.
--   'passed'          → vision check confirmed the output depicts the reference.
--   'failed'          → vision check rejected the output. The Producer (or the
--                       orchestrator) increments regeneration_count and retries
--                       up to D-019's cap of 3; the fourth attempt is a
--                       human-review halt.
--   'not_applicable'  → the variant explicitly opts out of fidelity checking
--                       (e.g., a pure-typographic variant where no product is
--                       shown — the reference would be vacuously satisfied).
--
-- Defense in depth: CHECK constraint enforces the enum at storage. Producer
-- + orchestrator enforce the transition logic at the application layer.
--
-- ─────────────────────────────────────────────────────────────────────────────
-- Interaction with regeneration_count (D-019)
-- ─────────────────────────────────────────────────────────────────────────────
-- reference_fidelity_check='failed' is one of the conditions that drives
-- regeneration_count increment. The 3-attempt cap from D-019 is NOT relaxed by
-- this column — failing fidelity at attempt 3 raises a human-review halt, not
-- another retry. The Producer's halt logic is the consumer of this column.
--
-- Decisions referenced:
--   D-058 — reference-image fidelity guardrail (this migration is the storage half).
--   D-019 — Director/Producer split + regeneration_count cap (interacts with this column).
--   D-021 — telemetry keys (none added; D-058 reuses existing variant_id / hook_id / etc.).
--   D-022 — schema namespacing (every reference under marketing schema).
--   D-024 — reproducibility (no client data in DDL).

ALTER TABLE marketing.produced_assets
    ADD COLUMN reference_image_url TEXT NULL,
    ADD COLUMN reference_fidelity_check TEXT NULL
        CHECK (reference_fidelity_check IS NULL
               OR reference_fidelity_check IN ('pending', 'passed', 'failed', 'not_applicable'));

-- Coherence constraint: when fidelity_check is set to anything other than
-- not_applicable, the reference URL MUST also be set. (not_applicable is the
-- escape hatch for variants that legitimately have no reference.)
ALTER TABLE marketing.produced_assets
    ADD CONSTRAINT produced_assets_fidelity_check_requires_url
        CHECK (
            reference_fidelity_check IS NULL
            OR reference_fidelity_check = 'not_applicable'
            OR reference_image_url IS NOT NULL
        );

COMMENT ON COLUMN marketing.produced_assets.reference_image_url IS
'D-058 — the marketing_brand_assets bucket URL of the operator-supplied reference image passed to the provider in image-to-image mode for this render. NULL means the render was text-to-image (no reference bound). Written at Producer-call time; immutable after that. The orchestrator''s vision-check subagent reads this when running the fidelity verdict, then writes reference_fidelity_check accordingly.';

COMMENT ON COLUMN marketing.produced_assets.reference_fidelity_check IS
'D-058 — verdict from the post-render vision-LLM fidelity check (D-040 subagent path, no Anthropic API call). NULL = no reference bound, conceptually undefined. ''pending'' = reference bound, vision check not yet run. ''passed'' / ''failed'' = check completed with the named verdict. ''not_applicable'' = variant opts out of fidelity check (e.g., typographic-only variant). On ''failed'' at regeneration_count=3, the Producer raises a human-review halt per D-019. The CHECK constraint enforces the enum + the coherence rule "if not_applicable, no URL needed; otherwise URL must be set."';
