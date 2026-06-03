# schemas/

JSON Schema definitions for every agent's input and output contract.

These schemas are the **machine-checked truth** of the JSON shape every agent in the 7-agent Meta marketing system produces. PLAN.md Phase 2.2 / 2.3 wires them into the orchestrator as a hard gate between agent handoffs: every JSON payload is validated before it crosses into the next agent.

## Conventions

- **Spec:** JSON Schema draft 2020-12 (`$schema: "https://json-schema.org/draft/2020-12/schema"`).
- **Filename:** `<ContractName>.schema.json` in PascalCase, e.g., `CampaignBrief.schema.json`.
- **`$id`:** `"https://marketing.local/schemas/<ContractName>.schema.json"` — opaque identifier; never resolved over the network.
- **`additionalProperties: false`** on every object schema unless explicitly noted. Strict schemas catch agent drift; loose ones hide it.
- **`required`** lists every non-optional field. If a field is conditionally required, encode it via `if/then/else` or a `oneOf` branch — do not relax `required` and rely on prose.
- **No client identifiers** inside example values per D-024. Use generic placeholders (`test_business_001`, `https://example.test/...`).
- **Schema drift policy:** if you change a schema, find every agent prompt + helper module that produces or consumes the schema and update them in the same change. Schemas are append-only in spirit — adding optional fields is safe, renaming or tightening required fields is a breaking change.

## How to validate

The schemas are runtime-validated by the orchestrator (`/run-pipeline` per PLAN.md Phase 2.1). The exact validator (ajv via Node, jsonschema via Python, etc.) is determined when the orchestrator is built. The schemas are language-neutral so the choice does not bind us.

For ad-hoc validation during development, any draft-2020-12 validator works:

```bash
# Node + ajv-cli (example only; not yet wired into the repo)
npx ajv-cli validate -s schemas/CampaignBrief.schema.json -d examples/campaign_brief_example.json --spec=draft2020

# Python + jsonschema
python -c "import json, jsonschema; \
  schema = json.load(open('schemas/CampaignBrief.schema.json')); \
  data = json.load(open('examples/campaign_brief_example.json')); \
  jsonschema.validate(data, schema)"
```

## Current state (2026-05-14 Session C)

| Schema | Produced by | Persisted to | Status |
|--------|-------------|--------------|--------|
| `CampaignBrief.schema.json` | `head-of-marketing` agent | `marketing.campaign_briefs` | Drafted |
| `AdsPlumbingReport.schema.json` | `ads-plumbing` agent (Layer 0) | `marketing.ads_plumbing_reports` | Drafted |
| `ResearchAndPositioning.schema.json` | `research-and-positioning` agent | `marketing.research_and_positioning` + hooks/filters expanded into `marketing.hook_libraries` and `marketing.intent_filters` | Drafted |
| `CreativeBrief.schema.json` | `creative-and-copy` agent (Director phase, D-019) | `marketing.creative_briefs` + optional `marketing.matrix_tests` | Drafted (session 5) |
| `ProducedAssets.schema.json` | `creative-and-copy` agent (Producer phase, D-019 — lands with Phase 3 Producer code) | `marketing.produced_assets` (one row per producedAssets[] entry) | Drafted (session 9) |
| `MetaCampaignPlan.schema.json` | `meta-campaign` agent | `marketing.meta_campaign_plans` | Drafted (session 6) |
| `ComplianceLintResult.schema.json` | Orchestrator's compliance_lint pre-gate (D-015/D-020 — produced by `lib/compliance_lint/lint.py`, not an LLM agent) | `marketing.compliance_lint_results` (one row per (target, rule_pack_version)) | Drafted (session 7) |
| `ReviewReport.schema.json` | `review` agent (#5; pre-launch + post-analytics modes per D-015/D-020) | `marketing.review_reports` | Drafted (session 7) |
| `ApprovalCard.schema.json` | `approval-and-execution` agent (#6) — Phase A card emission | `marketing.approval_actions` (one row INSERTed per card; signed URLs + summary rendered into email) | Drafted (session 8) |
| `ApprovalDecision.schema.json` | `receive_approval_decision` Edge Function (Phase 5.4), consumed by `approval-and-execution` Phase B | `marketing.approval_actions` (UPDATE — same row Phase A wrote) | Drafted (session 8) |
| `ExecutionResult.schema.json` | `approval-and-execution` Phase C (post-CLI or post-guardrail-refusal) | `marketing.approval_actions.execution_result` JSONB + status transition | Drafted (session 8) |
| `PerformanceReport.schema.json` | `approval-and-execution` agent (#6) Phase C on `action_type=PULL_META_PERFORMANCE` (D-004 single CLI chokepoint); consumed by `analytics-and-growth` | `marketing.performance_reports` (one row per insights-pull-cycle) | Drafted (session 9) |
| `AnalyticsReport.schema.json` | `analytics-and-growth` agent (#7) — one per (PerformanceReport, report_type); five named report_types | not persisted as a row of its own — surfaces into the email channel + drives the post_analytics Review mode + the Approval/Execution loop (recommendations[] become candidate approval_actions rows) | Drafted (session 9) |
| `CreativeLearning.schema.json` | `analytics-and-growth` agent (#7) cross-campaign rollup pass (D-008) | `marketing.creative_learning` (one row per surfaced[] entry per the (business_id, scope, axis_key, axis_value, window_end) uniqueness key) | Drafted (session 9) |
| `ResearchCorpus.schema.json` | `corpus-scrape` flow (`lib/research_corpus/scrape_corpus.py`) | `marketing.research_cycle.payload` JSONB body + per-source artifact files at `sources[].artifact_uri` | Drafted (Session A); `screenshot_local_path` field added to AdsLibraryEntry in Session B |
| `ResearchFoundation.schema.json` | `/research-foundation` slash command (future) — operator-triggered quarterly L1 distillation | `marketing.research_foundation` (UPSERT one row per business) | Drafted (Session A; population deferred) |
| `CompetitiveReconExtraction.schema.json` | `competitive-recon` agent Phase A vision pass (D-040) | `marketing.competitive_recon_extractions` (one row per (business_id, cycle_id, ad_archive_id)) | Drafted (Session B) |
| `CompetitiveRecon.schema.json` | `competitive-recon` agent Phase B deterministic aggregate (`lib.competitive_recon.aggregate.build_recon`) | `marketing.competitive_recon` (one row per (business_id, cycle_id); `payload` JSONB carries the body) | Drafted (Session B) |
| `IdeationReport.schema.json` | `ideation` agent Phase B deterministic narrowing (`lib.ideation.score.score_angles`) | `marketing.ideation_reports` (one row per (business_id, cycle_id); `payload` JSONB carries top_angles + scoring_weights + inputs_summary; full all_candidates optional, typically on-disk only) | Drafted (Session C) |

Note (Session C): `ResearchAndPositioning.schema.json` extended in Session C with optional `differentiationAxis` + `reconBasis` fields on Hook + optional `reconBasis` + `antiTargetSignals[]` fields on IntentFilter. Load-bearing (required) when the agent has `competitiveRecon` in its inputs; null/empty in cold-start cycles.

Note (Session D): `CreativeBrief.schema.json` extended with optional `variantPlan[i].style_preset` (closed 5-value enum: editorial_documentary / typographic_poster / pov_native / environmental_gritty / framework_diagram — matches CompetitiveRecon + IdeationReport vocabulary so Analytics axis-rollups join cleanly under D-021), optional `variantPlan[i].ideationAngleId` (references IdeationReport.top_angles[].angle_id), optional `variantPlan[i].visualSpec.recon_basis` (prose grounding the variant in a concrete competitiveRecon row), optional parent `creativeBrief.ideationReportId` (UUID into marketing.ideation_reports), + new conditional `allOf` if/then: when `ideationReportId` is non-null, every variant requires `style_preset` non-null AND `visualSpec.recon_basis` non-null. The new fields are optional at the per-variant schema level for backward-compat with Phase 3 first-slice briefs that pre-date Session D; the if/then makes them required when the brief was generated from an IdeationReport. Captured as D-042.

## Validator

The reference validator lives at `lib/orchestrator/validate.py` (stdlib-only, draft 2020-12 subset matching this directory). Smoke test `lib/orchestrator/validate_test.py` runs the fourteen current schemas against clean + intentionally-bad fixtures (28 cases). Conditional invariants exercised:

- D-017 `launchEligible=true ⇒ buildEligible=true` (AdsPlumbingReport)
- D-018 `is_assumption=false ⇒ source_url_or_file required` (ResearchAndPositioning VOC quotes)
- D-019 `matrixTestId set ⇒ every variantPlan entry has matrixCoords` (CreativeBrief)
- Budget-mode `budgetMode='daily' ⇒ dailyBudgetCents required (and lifetimeBudgetCents null)` (MetaCampaignPlan)
- D-020 `passed=true ⇒ no failed_rules item has severity='block'` (ComplianceLintResult; symmetric `passed=false ⇒ minItems:1` enforced as a floor — the executor enforces the tighter "at least one severity='block' present" rule because `contains`+`minContains` is outside the supported keyword subset)
- ReviewReport mode invariant: `mode='pre_launch' ⇒ meta_campaign_plan_id required AND performance_report_id null` (and the mirror for `post_analytics`)
- ReviewReport result invariant: `result='approved' ⇒ findings items restricted to warning/suggestion` (no blocker); `result='rejected' ⇒ findings.minItems: 1` (the tighter "at least one blocker" enforced by the Review agent prompt, same `contains` limitation)
- D-006 + D-012 ApprovalCard invariants: `action_type='LAUNCH_META_CAMPAIGN' ⇒ approval_class='launch' AND plumbing_status.launchEligible=true`; `action_type='EDIT_META_AD_SET_BUDGET' AND budget_direction='increase' ⇒ approval_class='edit_increase'`
- ApprovalDecision invariants: `decision='edit' ⇒ edited_payload required`; `decision='approved' AND approval_class='edit_increase' ⇒ secondary.required=true` (D-006 double-approval)
- ExecutionResult status/exit coherence: `status='ok' ⇒ exit_code=0 AND stderr empty`; `status='refused_by_guardrail' ⇒ failure_kind in {naming_regex_mismatch, hard_floor_violation, edit_lockout, capi_not_green} AND meta_resource_ids empty`; `status='failed' ⇒ failure_kind in {auth_error, network_error, api_error, meta_validation_error, other}`
- D-019 ProducedAssets invariant: `asset_type='voiceover' ⇒ voiceover_script non-null AND duration_seconds non-null` (the regeneration cap branch is documentary — already enforced by `regeneration_count.maximum:3`)
- D-021 PerformanceReport invariant: every `per_ad_metrics[i]` requires the full telemetry key set (`ad_id`, `variant_id`, `hook_id`, `intent_filter_id` all required — the validator's required-keyword catches missing keys)
- D-012 AnalyticsReport EDIT_LOCKOUT invariant: `edit_lockout_status.in_lockout=true ⇒ recommendations items' action_type restricted to {WAIT, ANALYTICS_SUMMARY, PULL_META_PERFORMANCE}` (encoded as a items.properties.action_type enum override under the lockout branch); plus `flagged_for_emergency_pause=true ⇒ flagged_for_emergency_pause_reason non-empty` (the agent must name the catastrophic-outcome rule)
- D-021 CreativeLearning floor: every `surfaced[i].sample_size >= 3` (encoded as `minimum:3` on the field — the storage CHECK reinforces)

## Coming next

The schemas/ directory is now COMPLETE for the 7-agent pipeline. Future schema additions land alongside any new agent or persistence target — none currently planned for Phase 5 (email pipeline reuses ApprovalCard + ApprovalDecision verbatim).

The orchestrator validates every agent output against the matching schema **before** persisting to the database. A schema mismatch halts the pipeline and surfaces the validation error — never silently coerce.
