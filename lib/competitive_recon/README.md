# lib/competitive_recon — Session B substrate

Vision-LLM categorization of the L2 corpus's `ads_library_snapshot[]` plus the
deterministic aggregate pass that rolls per-ad extractions into the
**CompetitiveRecon** shape consumed downstream by:

- Research/Positioning (Session C — Audience Excavation / Hook Engineering / Intent Filter Design)
- Ideation (Session C — wide-to-narrow angle scoring against the recon)
- Director (Session D — `style_preset` choice + `recon_basis` field)

The agent (`.claude/agents/competitive-recon.md`) is the load-bearing artifact;
this library provides the prompt template, the parse helper, the cost
accumulator, and the deterministic Phase-B rollup. Per **D-040**, the vision
call itself runs inside the Claude Code subagent via its native multimodal
Read tool — NOT against the Anthropic Messages API. Subscription-billed; no
`AGENT_ANTHROPIC_API_KEY` provisioning required.

## Module layout

```
lib/competitive_recon/
├── __init__.py
├── aggregate.py            # Phase-B rollup → CompetitiveRecon shape
├── vision_categorize.py    # Phase-A prompt template + parse + CostAccumulator
├── recon_test.py           # 8 offline tests + live `render` harness
└── README.md               # this file
```

Stdlib only. Same house style as `lib/research_corpus`, `lib/asset_gen`,
`lib/analytics`. Zero pip installs. No Anthropic SDK.

## Public API

```python
from lib.competitive_recon import (
    build_recon,                  # Phase-B aggregate
    prompt_for_ad,                # Phase-A prompt template
    parse_extraction_response,    # Phase-A reply parser
    CostAccumulator, CostCapHalt, # cost discipline
)
```

### `build_recon(extractions, *, business_id, cycle_id, window_end, business_profile=None)`

Deterministic aggregate over a list of CompetitiveReconExtraction dicts.
Returns a dict matching `schemas/CompetitiveRecon.schema.json`. Tolerates an
empty input — emits a valid-but-empty CompetitiveRecon with
`notes='no_extractions'`.

Rollup behavior:

- `hook_patterns`: prevalence-ranked. Each row carries `sample_size`,
  `avg_longevity_days`, up to 5 `example_ad_archive_ids`, up to 5
  `example_hook_texts`.
- `visual_styles`: prevalence-ranked over the 5-preset closed enum.
- `offer_types`: prevalence-ranked over the closed enum.
- `longevity_buckets`: counts across under_30d / 30_to_90d / 90_to_365d /
  over_365d / unknown. Zero-count buckets omitted (schema's `sample_size`
  minimum is 1).
- `anti_patterns_to_avoid`: flags surfaced only when frequency ≥ 2 across
  the corpus (configurable via `anti_pattern_min_frequency`).
- `white_space`: deterministic baseline derivation. Visual-axis suggestions
  for style_presets with prevalence < 0.10 when a competing style is > 0.30.
  Offer-axis for offers < 0.05 when a competing offer is > 0.30.
  Hook-axis invert: top hook with prevalence ≥ 0.30 becomes
  `avoid_<top_hook>`. Audience-axis surfaces business_profile.target_audience
  for the Director to cross-check.

### `prompt_for_ad(ad, *, business_id, cycle_id, business_positioning, business_voice)`

Builds the Phase-A vision-extraction prompt for one ad. The prompt instructs
the model to:

1. Read the screenshot at `ad['screenshot_local_path']` via its built-in
   Read tool (when present). Falls back to "copy-only extraction" when
   `screenshot_local_path` is null.
2. Examine `primary_text` + `page_name` + `matched_query`.
3. Emit a single JSON object matching
   `schemas/CompetitiveReconExtraction.schema.json`.

The prompt interpolates closed-enum values verbatim (single source of truth
lives in the schema; the prompt mirrors them).

### `parse_extraction_response(text) -> dict`

Tolerates leading prose, `` ```json `` fences, and unbalanced text after the
JSON object. Raises `VisionCategorizeError` on parse failure. Does NOT
schema-validate — the caller calls `lib.orchestrator.validate.validate`.

### `CostAccumulator(cap_usd=5.0)`

Mirrors `lib/asset_gen/CostAccumulator`. Charges BEFORE each call so
`CostCapHalt` raises without spending. Default $5 cap; the agent prompt's
hard rule sets per-cycle cap from the orchestrator-passed budget.

Under D-040 the per-call cost is typically `$0.00` (Claude Code subscription
absorbs); the accumulator still exists for accounting symmetry with
`marketing.creative_attributes.extraction_cost_usd`.

## Cost discipline (D-008 parallel + D-040)

The vision pass mirrors D-008's discipline:

- **Three-attempt cap.** `extraction_attempt_count CHECK 1..3` (schema +
  storage). Fourth attempt is a human-review halt, not auto-retry.
- **Per-cycle cost cap.** `CostAccumulator` raises before exceeding the cap.
  Under subscription billing the cap is informational; under any future
  API-fallback it's enforcing.
- **Subscription-billed by default.** D-040 routes vision through the
  Claude Code subagent's Read tool. The `model_used` column persists
  `'claude-sonnet-4-6'` as the canonical identifier.

## Persistence

Two tables under `marketing` schema, applied 2026-05-14 via
`supabase/migrations/20260514000200_competitive_recon.sql`:

| Table | One row per | What it carries |
|---|---|---|
| `marketing.competitive_recon_extractions` | (business_id, cycle_id, ad_archive_id) | Phase-A per-ad extraction. Mirrors creative_attributes shape. CHECK 1..3 on extraction_attempt_count. |
| `marketing.competitive_recon` | (business_id, cycle_id) | Phase-B aggregate. payload JSONB carries the full CompetitiveRecon.competitiveRecon body. |

Both UPSERTable via their UNIQUE constraints. ON DELETE CASCADE from
`business_profiles` keeps multi-business isolation.

## Tests

```bash
cd /c/Users/Owner/OneDrive/GitHub/Agents
PYTHONIOENCODING=utf-8 python -m lib.competitive_recon.recon_test
# 8/8 pass offline (no network, no LLM)
```

Test cases:
1. `build_recon_shape_valid` — output schema-validates
2. `prevalence_math` — counts match by-hand fixtures
3. `anti_pattern_floor` — only ≥ 2 frequency surfaces
4. `parse_extraction_response` — handles ``` fences + leading prose
5. `empty_input` — empty extractions → valid empty recon
6. `prompt_renders` — both vision-input and copy-only variants
7. `longevity_bucket_boundaries` — 0/29/30/89/90/364/365 transitions
8. `cost_accumulator_cap` — CostCapHalt raises before spending

## Live render harness

```bash
python -m lib.competitive_recon.recon_test render \
    --corpus artifacts/<biz>/<cycle>/research/ResearchCorpus.json \
    --max-ads 5 \
    --business "calm-direct individual mental performance" \
    --voice "warm, plainspoken, no hype"
```

Prints the first N per-ad vision prompts to stdout. Does NOT call any LLM —
that runs in the agent per D-040. Use this to sanity-check the prompt
template against a real corpus.

When `--aggregate <path-to-extractions.json>` is passed, the harness also
runs the deterministic aggregate pass and writes `CompetitiveRecon.json`
next to the input — useful for offline integration tests where extractions
are hand-curated.

## What this slice does NOT do

- **Make a vision API call from Python.** Per D-040, vision runs in the
  Claude Code subagent. The lib is the prompt/parse/aggregate harness.
- **Render the recon into Research/Positioning or Ideation outputs.** That's
  Session C.
- **Wire the orchestrator's Step 5 dispatch.** Session E.
- **Re-render samplebrand's ads with the new chain.** Session F.

## Failure handling

- **No screenshot bytes.** `ad['screenshot_local_path']` is null → prompt
  switches to copy-only mode. Extraction still emits, with
  `vision_input_present=false` and `extraction_notes='no_local_screenshot_available'`.
  Downstream readers (Phase B aggregate, Director) read
  `vision_input_present` as a credibility floor on visual_styles findings.
- **Model parse failure.** `parse_extraction_response` raises
  `VisionCategorizeError`. The agent should retry up to `extraction_attempt_count=3`,
  then surface a human-review halt.
- **Cost cap exceeded.** `CostAccumulator.charge` raises `CostCapHalt`
  BEFORE the call. Phase A halts; partial extractions persist; the
  aggregate runs over whatever landed.

## See also

- `schemas/CompetitiveRecon.schema.json` (aggregate output contract)
- `schemas/CompetitiveReconExtraction.schema.json` (per-ad output contract)
- `supabase/migrations/20260514000200_competitive_recon.sql` (storage)
- `.claude/agents/competitive-recon.md` (the agent prompt — load-bearing)
- `DECISIONS.md` D-040 (vision-via-subagent vs Anthropic API rationale)
- `DECISIONS.md` D-008 (the parallel creative-attribute extraction pattern)
- `lib/research_corpus/ads_library.py::download_ad_screenshots` (Session B
  prerequisite extension — fetches CDN bytes to local disk before they expire)
