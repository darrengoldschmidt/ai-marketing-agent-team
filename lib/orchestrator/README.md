# lib/orchestrator/

Helpers backing the `/run-pipeline` slash command (PLAN.md Phase 2.1).

The orchestrator is **a workflow the parent Claude executes** — it is not a long-running daemon. Its job is to dispatch agents in order, validate each handoff JSON against the matching `schemas/*.schema.json` file (D-027), and persist validated payloads to the `marketing` Postgres schema (D-022) via the Supabase MCP. The parent Claude is the loop body; this directory ships the validator that gates every step.

## What lives here

| File | Purpose |
|------|---------|
| `validate.py` | Stdlib-only JSON Schema draft 2020-12 validator (D-027). Covers the subset used by `schemas/`. Public API + CLI. |
| `validate_test.py` | Smoke test: 28 cases against the fourteen schemas live as of 2026-05-12 session 9 — clean + intentionally-bad per schema. |
| `snapshot_test.py` | Fixture-based snapshot test (Phase 2.11 + Session E extension). Stub-based (no live LLM calls); catches prompt drift. **Session E grew the chain from 8 → 11 stubs** by adding `corpus-scrape` → `ResearchCorpus`, `competitive-recon` → `CompetitiveRecon`, `ideation` → `IdeationReport` at the head of the chain. |
| `README.md` | This file. |

No long-running runner module. The dispatch loop lives in `.claude/commands/run-pipeline.md` as a prompt template the parent Claude follows.

## Validator quick reference

### Subset supported (matches `schemas/`):

- `type` (including union arrays like `["string", "null"]`)
- `enum`, `const`
- `properties`, `required`, `additionalProperties` (`false` or schema)
- `items`, `minItems`, `maxItems`, `uniqueItems`
- `minLength`, `maxLength`, `pattern`
- `minimum`, `maximum`
- `$ref` (in-document only, against root `$defs`)
- `allOf`, `anyOf`, `oneOf`
- `if`/`then`/`else`

Unsupported keywords are silently ignored. If a future schema needs a new keyword, extend `validate.py` in the same change.

### Library use

```python
from lib.orchestrator.validate import validate, load_schema

schema = load_schema("schemas/CampaignBrief.schema.json")
errors = validate(payload_dict, schema)
if errors:
    for e in errors:
        print(e["path"], e["message"])
```

### CLI use (called from the slash command between handoffs)

```bash
python -m lib.orchestrator.validate schemas/CampaignBrief.schema.json /tmp/head-of-marketing.json
```

Exits:

- **0** — instance validates; stdout `{"valid": true}`
- **1** — validation failed; stderr `{"valid": false, "errors": [...]}` (max 20 shown via `validate_or_raise`)
- **2** — usage error or file read error

### Smoke test

```bash
python -m lib.orchestrator.validate_test
# → 28/28 cases passed
```

Covers conditional-invariant branches in addition to clean / required / enum / additionalProperties paths:

- D-017 `launchEligible=true ⇒ buildEligible=true` (AdsPlumbingReport)
- D-018 `is_assumption=false ⇒ source_url_or_file required` (ResearchAndPositioning VOC quotes)
- D-019 `matrixTestId set ⇒ every variantPlan entry has matrixCoords` (CreativeBrief)
- Budget-mode invariant `budgetMode='daily' ⇒ dailyBudgetCents required` (MetaCampaignPlan)
- D-020 `passed=true ⇒ no failed_rules item has severity='block'` (ComplianceLintResult; symmetric `passed=false ⇒ minItems:1` enforced as a floor — see schemas/README.md for the keyword-subset limitation)
- ReviewReport mode invariant: `mode='pre_launch' ⇒ meta_campaign_plan_id required AND performance_report_id null` (mirror for post_analytics)
- ReviewReport result invariants: `result='approved' ⇒ findings items restricted to warning/suggestion`; `result='rejected' ⇒ findings.minItems:1`
- D-006 + D-012 ApprovalCard invariant: `action_type='LAUNCH_META_CAMPAIGN' ⇒ approval_class='launch' AND plumbing_status.launchEligible=true`
- ApprovalDecision invariant: `decision='edit' ⇒ edited_payload required`; `decision='approved' AND approval_class='edit_increase' ⇒ secondary.required=true` (D-006 double-approval)
- ExecutionResult status/exit coherence: `status='ok' ⇒ exit_code=0 AND stderr empty`; `status='refused_by_guardrail' ⇒ failure_kind in deterministic set AND meta_resource_ids empty`
- D-019 ProducedAssets invariant: `asset_type='voiceover' ⇒ voiceover_script + duration_seconds required and non-null`
- D-021 PerformanceReport invariant: every `per_ad_metrics[i]` requires the full telemetry key set (`ad_id` + `variant_id` + `hook_id` + `intent_filter_id`)
- D-012 AnalyticsReport EDIT_LOCKOUT invariant: `in_lockout=true ⇒ recommendations items' action_type restricted to {WAIT, ANALYTICS_SUMMARY, PULL_META_PERFORMANCE}`; plus `flagged_for_emergency_pause=true ⇒ reason non-empty`
- D-021 CreativeLearning floor: every `surfaced[i].sample_size >= 3`

### Snapshot test (Phase 2.11 + Session E extension)

Fixture-based snapshot test for the orchestrator agent chain. Session E grew coverage from 8 → 11 stubs by adding the new research-driven agents at the head (corpus-scrape → competitive-recon → … → ideation → creative-and-copy → meta-campaign → review → approval-and-execution × 2 → analytics-and-growth). Lives at `snapshot_test.py`; fixtures under `fixtures/`.

```bash
python -m lib.orchestrator.snapshot_test           # run (expect 11/11 match)
python -m lib.orchestrator.snapshot_test --update  # re-baseline after intentional changes
```

The harness does NOT invoke live agents — it loads pre-canned stub outputs and verifies they (a) validate against the matching schema and (b) match the stored snapshot byte-for-byte. Prompt drift surfaces when someone edits an agent prompt and the resulting stub no longer matches its canonicalized snapshot. To intentionally change a stub, edit the stub file and run `--update` to re-baseline; the snapshot diff lands in the PR for review.

Fixture business is `test_business_999` — bland generic archetype (weekly meal-prep service for working professionals), deliberately distinct from the ten agent-prompt archetypes. The fixture's job is to be a stable, boring input that catches drift, not to be a creative example. The Session-E additions reuse the same archetype + a shared `cycle_id` (`20260601-snapshot-fixture`) so the corpus → recon → ideation join surface is concrete + reproducibility-clean per D-024.

## Persistence map (D-022 schema-qualified)

The slash command consults this map to know which table to write each validated payload to.

| Schema (`schemas/*`) | Persisted to (`marketing.*`) | Notes |
|---|---|---|
| `ResearchCorpus` | `research_cycle` (one row, UPSERT keyed on `(business_id, cycle_id)`) | Produced by **`lib.research_corpus.scrape_corpus(...)` helper (Step 4 — NOT a subagent)**. Top-level FK `business_id`; `cycle_id` TEXT is the join key. Columns: `scraped_at`, `sources_summary` JSONB, `reddit_threads_count`/`ads_library_snapshot_count`/`landing_pages_count` INTEGERS, `payload` JSONB (full corpus body), `notes`. Cold-start tolerance per D-039: any individual source `status='failed'` does NOT halt; corpus persists with empty arrays. |
| `CompetitiveRecon` | `competitive_recon` (one row, UPSERT keyed on `(business_id, cycle_id)`) + N `competitive_recon_extractions` rows (UPSERT keyed on `(business_id, cycle_id, ad_archive_id)`) | Produced by `competitive-recon` agent (Step 5). Phase A dispatches the subagent in batches of 15 ads (vision input) or 30 ads (copy-only) via the Agent tool per D-040; each batch returns an array of `CompetitiveReconExtraction` rows the orchestrator UPSERTs to `competitive_recon_extractions`. Phase B is `lib.competitive_recon.aggregate.build_recon(...)` invoked inline by the parent; the resulting `CompetitiveRecon` body is UPSERTed to `competitive_recon.payload` JSONB. Top-level columns: `business_id`, `cycle_id`, `window_end`, `n_extractions`, `n_ads_with_vision_input`. |
| `IdeationReport` | `ideation_reports` (one row, UPSERT keyed on `(business_id, cycle_id)`) | Produced by `ideation` agent (Step 7). Phase A wide-generation runs inside the subagent context; Phase B is `lib.ideation.score.score_angles(...)` called inline by the agent. The orchestrator UPSERTs the full `ideationReport` body into `payload` JSONB + writes denormalized counts (`n_candidates_generated`, `n_candidates_scored`, `n_top_angles` CHECK ≤ 5). Returns `id` UUID which the Director's CreativeBrief carries as `ideationReportId`. |
| `CampaignBrief` | `campaign_briefs` (one row) | Returns `id` (UUID) for downstream FKs. |
| `AdsPlumbingReport` | `ads_plumbing_reports` (append-only row) | `campaign_brief_id` set when available. Read latest by `(business_id, created_at DESC)`. |
| `ResearchAndPositioning` | `research_and_positioning` (one row, UNIQUE on `campaign_brief_id`) + N `hook_libraries` rows + N `intent_filters` rows | Orchestrator inserts hooks/filters first; remaps agent-generated `hookId`/`intentFilterId` to row UUIDs; the wrapping row references the UUIDs only. |
| `CreativeBrief` | `creative_briefs` (one row) + optional `matrix_tests` (one row when `matrixTest` inline) | Director-phase output. `approved_hook_ids` / `intent_filter_ids` already in UUID form. Matrix row written first when inline; `matrix_test_id` substituted into the creative_briefs INSERT. |
| `MetaCampaignPlan` | `meta_campaign_plans` (one row) | Top-level FKs (`business_id`, `campaign_brief_id`, `brief_id`). JSONB columns: `campaign`, `ad_sets`, `ads`, `tracking`, `budget_guardrails`. `status='planned'` and `idempotency_key=NULL` on initial insert — Approval/Execution mutates both downstream. Cross-checks before insert: hookId/intentFilterId/variantId/adConceptId in upstream brief; matrixCoords matches matrixTestId presence; tracking.conversionEvent matches every adSets[].optimizationEvent. |
| `ComplianceLintResult` | `compliance_lint_results` (one row per variant per lint run; append-only) | Produced by the orchestrator's lint pre-gate in Step 7a, **not by an LLM agent**. Orchestrator executes `lib/compliance_lint/lint.py` against each `metaCampaignPlan.ads[i].creative` corpus + asset OCR, sha256-hashes the corpus, and INSERTs one row per variant. Columns: `business_id`, `campaign_brief_id`, `brief_id` (nullable), `variant_id` (TEXT, nullable for hook-level lint), `asset_id` (UUID FK, nullable until Phase 3), `concept_id` (UUID FK, nullable), `passed`, `rule_pack_version`, `failed_rules` JSONB, `warnings` JSONB, `lint_input_text_hash` (sha256 hex). Halt condition: any `passed=false` row halts before Review dispatch (Step 7b). |
| `ReviewReport` | `review_reports` (one row per Review invocation) | Produced by `review` agent (#5). Top-level FKs (`business_id`, `campaign_brief_id`). Mode FKs: `meta_campaign_plan_id` (pre_launch) or `performance_report_id` (post_analytics — **deferred FK** until performance_reports table lands). JSONB columns: `compliance_lint_result_ids` (UUIDs into rows from Step 7a), `findings`, telemetry arrays (`variant_ids`, `hook_ids`, `intent_filter_ids`). FK column: `brief_id` (nullable), `matrix_test_id` (nullable). `status='draft'` on initial insert — human gate flips to `'final'`; re-review writes new row + `'superseded'` on prior. Table-level CHECK `review_reports_mode_target_shape` enforces the mode/anchor invariant a second time at the storage layer. Cross-checks before insert: every `compliance_lint_result_ids[]` UUID was inserted in Step 7a; telemetry keys match upstream brief. |
| `ApprovalCard` | `approval_actions` (one row INSERTed per Phase A card emission) | Produced by `approval-and-execution` agent (#6) in Phase A. The card JSON itself is rendered into the email body and surfaced via the signed approve/reject/edit URLs; the orchestrator persists the underlying row to `marketing.approval_actions`. Columns: `business_id`, `campaign_brief_id`, `meta_campaign_plan_id` (nullable for ANALYTICS_SUMMARY / PULL_META_PERFORMANCE), `review_report_id` (nullable for EMERGENCY_PAUSE / analytics actions), `action_type`, `cli_command_preview`, `approval_class`, `budget_direction`, D-014 provenance set (`rule_id`, `rule_inputs_json`, `thresholds_snapshot_json` from `approvalCard.thresholds_snapshot`, `playbook_versions_pinned_json`), `trigger_reason` (D-016), `idempotency_key=NULL` (minted later in Phase C), `expires_at`, `status='pending'`, D-021 telemetry keys. Cross-checks before insert: schema if/then invariants (LAUNCH ⇒ approval_class='launch' AND launchEligible=true; edit_increase ⇒ budget_direction='increase'); naming-regex check via `lib.meta_cli.commands.validate_command_naming(cli_command_preview, businessProfile.naming_pattern_overrides)`. |
| `ApprovalDecision` | `approval_actions` (UPDATE — same row Phase A INSERTed) | Produced by the `receive_approval_decision` Edge Function (Phase 5.4), consumed by `approval-and-execution` agent in Phase B. The orchestrator UPDATEs the matching row: `decided_at`, `decision_reason`, `secondary_decided_at`, `status` (pending → approved/rejected). For `decision='edit'`, status stays `pending` until the re-emitted card lands as a new row (prior row may be flipped to `'rejected'` with `decision_reason='superseded by edit'`). Cross-checks: schema if/then invariants (edit ⇒ edited_payload required; approved+edit_increase ⇒ secondary.required=true); `now() < expires_at`. |
| `ExecutionResult` | `approval_actions` (UPDATE — same row again) | Produced by `approval-and-execution` agent in Phase C after the CLI invocation (or guardrail refusal). The orchestrator writes the full JSON to `execution_result` column and flips `status` to `'executed'` / `'execution_failed'` / `'blocked_by_guardrail'`. Idempotency: the agent mints `idempotency_key = sha256(business_id \|\| action_type \|\| canonical_payload \|\| nonce)` and the unique index refuses duplicate UPDATEs. Cross-checks: schema if/then invariants (status='ok' ⇒ exit_code=0 AND stderr empty; status='refused_by_guardrail' ⇒ failure_kind in deterministic set AND meta_resource_ids empty). Table CHECK `approval_actions_execution_result_coherent` enforces that terminal statuses carry a non-null execution_result. |
| `ProducedAssets` | `produced_assets` (N rows, one per `producedAssets[i]`) | Producer-phase output (D-019; lands with Phase 3 Producer code). Top-level FKs (`business_id`, `brief_id`, denormalized `campaign_brief_id`). D-021 telemetry keys on every row (`variant_id` TEXT, `hook_id` / `intent_filter_id` FK SET NULL, `matrix_coords` JSONB). `regeneration_count` CHECK 0..3. Cross-checks before insert: every `hook_id` / `intent_filter_id` matches an upstream creative_brief reference; `matrix_coords` non-null iff parent brief carries `matrix_test_id`. |
| `PerformanceReport` | `performance_reports` (one row per insights-pull-cycle) | Produced by `approval-and-execution` Phase C on `action_type=PULL_META_PERFORMANCE` (D-004 single CLI chokepoint). Top-level FKs (`business_id`, `campaign_brief_id`, `meta_campaign_plan_id`, `brief_id`, `action_id`). `pulled_at` NOT NULL; `window_start` / `window_end` nullable when `date_preset` covers them. `trigger_reason` TEXT + CHECK (mirrors `approval_actions.trigger_reason`). `raw_insights_json` is the verbatim CLI output for replay. D-021 telemetry keys at row level + per-entry in `per_ad_metrics`. `status='fresh'` on initial insert; Analytics flips to `'processed'` after consuming. |
| `AnalyticsReport` | (not persisted as a row of its own) | Produced by `analytics-and-growth` Phase A. AnalyticsReports surface into the email channel + drive (a) post_analytics Review (when `nextAgentsToRun=["review"]`) (b) the Approval/Execution loop (recommendations become candidate `approval_actions` rows). Cross-checks before persisting downstream: `in_lockout=true ⇒ recommendations restricted to {WAIT, ANALYTICS_SUMMARY, PULL_META_PERFORMANCE}`; `EMERGENCY_PAUSE` never in recommendations[]; `flagged_for_emergency_pause=true ⇒ reason non-empty`. The orchestrator flips `performance_reports.status='processed'` after Analytics consumes the source row. |
| `CreativeLearning` | `creative_learning` (UPSERT, one row per `surfaced[i]`) | Produced by `analytics-and-growth` Phase B (cross-campaign rollup). UPSERT keyed on `(business_id, scope, axis_key, axis_value, window_end)`. CHECK `sample_size >= 3` enforces the D-021 floor at storage; the agent drops sub-floor rows at output time. `surfaced_to_creative=true` set on every inserted row. After UPSERT, orchestrator flips `creative_attributes.status` from `'fresh'` to `'rolled_up'` on every row in the window. Multi-business isolation enforced via FK to `business_profiles` — never blend across `business_id`s. |
| (creative_attributes — emitted alongside AnalyticsReport in Phase A) | `creative_attributes` (N rows, one per asset extracted) | Produced by `analytics-and-growth` Phase A's vision-LLM extraction pass (D-008). Columns: `asset_id` FK, `ad_id` (Meta-side, nullable), D-021 telemetry keys, `attributes_json` JSONB, `model_used` TEXT (e.g., 'claude-sonnet-4-6'), `extraction_cost_usd` NUMERIC, `extraction_attempt_count` CHECK 1..3 (mirrors D-019 regeneration cap). `status='fresh'` on insert; flipped to `'rolled_up'` by Phase B. |

## How the orchestrator uses these

The slash command (`.claude/commands/run-pipeline.md`) walks the parent Claude through:

1. **Pre-fetch** (D-025): SELECT `marketing.business_profiles` row WHERE `id = $business_id` via `mcp__supabase__execute_sql`. Construct the agent input JSON with `business_id` + `businessProfile` at the top level.
2. **Invoke** the first agent (`head-of-marketing`) via the `Agent` tool with `subagent_type` set to the slug.
3. **Validate**: write the agent's JSON output to a temp path, run `python -m lib.orchestrator.validate schemas/<Schema>.schema.json <tempfile>`. Non-zero exit halts the pipeline.
4. **Persist**: INSERT into the matching `marketing.*` table via `mcp__supabase__execute_sql`. Capture returned `id` for downstream FKs.
5. **Route**: read `nextAgentsToRun[]` (slug form per D-026). Invoke independent agents in parallel via two `Agent` tool calls in a single message.
6. **Loop** steps 3–5 until `nextAgentsToRun` is empty or the agent is `approval-and-execution` (which gates on human approval).

## Hard rules the orchestrator enforces

These mirror the agent-contract rules from `CLAUDE.md` §"Required behaviors" — surfaced here because the orchestrator is the chokepoint that holds them.

- **Validation is a hard gate.** A schema mismatch halts the pipeline; never coerce, never silently drop fields, never `additionalProperties: true` your way past drift.
- **Pre-fetch only.** Agents never query `marketing.business_profiles` directly. The orchestrator loads the row and passes it inline per D-025.
- **Slug-form routing.** `nextAgentsToRun` values must be in the canonical slug set (D-026). The schema enum enforces this; the orchestrator double-checks before dispatch.
- **No CLI invocations.** Only `approval-and-execution` (#6) ever invokes `meta ads ...` per D-004. The orchestrator routes _to_ that agent but never calls the CLI itself.
- **No agent invokes another agent.** Agents return JSON; the orchestrator dispatches. Agents seeing `nextAgentsToRun` is informational — they do not self-route.

## Adding a new schema → agent → table

When a new agent prompt + schema lands (e.g., `CreativeBrief` + `creative-and-copy`):

1. Add the schema file to `schemas/` and update `schemas/README.md`.
2. Add an entry to the **Persistence map** table above with the target `marketing.*` table.
3. If the schema introduces new conditional invariants, add a positive + negative case to `validate_test.py` so the validator is proven against them.
4. Update `.claude/commands/run-pipeline.md` to handle the new agent in its dispatch table.

## Last updated

2026-05-14 (Session E) — persistence map extended with `ResearchCorpus` → `marketing.research_cycle`, `CompetitiveRecon` → `marketing.competitive_recon` + N `marketing.competitive_recon_extractions`, `IdeationReport` → `marketing.ideation_reports`. `.claude/commands/run-pipeline.md` renumbered to 14 steps (Pre-flight + Steps 0-13): new Step 0 (research-foundation gate, V1 best-effort), new Step 4 (corpus-scrape via `lib.research_corpus.scrape_corpus` helper), new Step 5 (competitive-recon — Phase A subagent in batches of 15 ads + Phase B helper), Step 6 extended (research-and-positioning with three new Session C Inputs), new Step 7 (ideation — wide-then-narrow), Step 8 extended (creative-and-copy Director with three new Session D Inputs + D-042 schema if/then enforcement), Step 9 (Producer helper), Steps 10-13 renumbered from old Steps 6-9. Snapshot test grew from 8 → 11 stubs (new: corpus-scrape, competitive-recon, ideation at head of chain); validator regression clean at 28/28. The orchestrator now runs the full research-driven chain end-to-end on a single cycle_id.

2026-05-12 (session 9) — persistence map extended with `ProducedAssets` → `marketing.produced_assets`, `PerformanceReport` → `marketing.performance_reports`, `AnalyticsReport` (not persisted as a row of its own — surfaces email + drives Review post_analytics + Approval/Execution recommendations), `CreativeLearning` → `marketing.creative_learning` (UPSERT keyed on (business_id, scope, axis_key, axis_value, window_end)), plus the side-effect `creative_attributes` insert in Phase A. `.claude/commands/run-pipeline.md` Step 9 is a two-phase Analytics dispatch (performance_analysis → creative_learning_rollup) under D-004 single-chokepoint + D-008 closed-loop + D-012 EDIT_LOCKOUT + D-012 EMERGENCY_PAUSE prohibition + D-016 event triggers + D-021 axis rollups + sample_size floor. Validator smoke test grew to 28 cases (four new schemas + four new conditional-invariant fixtures). The 7-agent pipeline is structurally complete; Phase 5 email pipeline is the next bottleneck.
