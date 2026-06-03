# lib/orchestrator/fixtures/

Fixtures backing the Phase 2.11 snapshot test (`lib/orchestrator/snapshot_test.py`).

Last updated: 2026-05-12 session 11.

## What lives here

| File | What it is |
|------|-----------|
| `business_profile.json` | Stable fake business profile used as the orchestrator's pre-fetched `businessProfile`. Placeholder id `test_business_999` — bland generic archetype (weekly meal-prep service for working professionals). |
| `user_goal.json` | The orchestrator's `/run-pipeline` arg payload — `business_id`, `userGoal`, `budgetPreference`, `campaignTimeframe`. |
| `stub_output_head-of-marketing.json` | Canned CampaignBrief output. Schema: `schemas/CampaignBrief.schema.json`. |
| `stub_output_research-and-positioning.json` | Canned ResearchAndPositioning output. Schema: `schemas/ResearchAndPositioning.schema.json`. |
| `stub_output_creative-and-copy.json` | Canned CreativeBrief output. Schema: `schemas/CreativeBrief.schema.json`. |
| `stub_output_meta-campaign.json` | Canned MetaCampaignPlan output. Schema: `schemas/MetaCampaignPlan.schema.json`. |
| `stub_output_review.json` | Canned ReviewReport output (pre_launch, result='approved'). Schema: `schemas/ReviewReport.schema.json`. |
| `stub_output_approval-and-execution.json` | Canned ApprovalCard output (CREATE_PAUSED_META_CAMPAIGN, build-class). Schema: `schemas/ApprovalCard.schema.json`. |
| `stub_output_approval-and-execution-execution-result.json` | Canned ExecutionResult output (Phase 4 dry-run, status='ok'). Schema: `schemas/ExecutionResult.schema.json`. Paired with the ApprovalCard stub by action_id. |
| `stub_output_analytics-and-growth.json` | Canned AnalyticsReport output (report_type='summary', in_lockout=false). Schema: `schemas/AnalyticsReport.schema.json`. |
| `snapshots/<slug>.snapshot.json` | Canonicalized form of the matching stub output (sorted keys, 2-space indent, trailing newline). Committed alongside stubs so diffs surface in PR review. |

The Approval/Execution agent emits two distinct JSON shapes (one per phase) so it
maps to two slugs in the snapshot chain: `approval-and-execution` (ApprovalCard)
and `approval-and-execution-execution-result` (ExecutionResult).

## How the harness uses these

`python -m lib.orchestrator.snapshot_test` walks the eight-stub chain:

1. Loads `stub_output_<slug>.json`.
2. Validates it against `schemas/<SchemaName>.schema.json` via `lib.orchestrator.validate`.
3. Canonicalizes the stub (`json.dumps(payload, sort_keys=True, indent=2) + "\n"`).
4. Compares to `snapshots/<slug>.snapshot.json` byte-for-byte.

Failure exit codes:
- Stub does not validate against its schema -> contract drift; fix the stub or the schema.
- Stub validates but does not match snapshot -> intentional change without re-baseline; run `--update`.

## Re-baselining after intentional changes

```bash
python -m lib.orchestrator.snapshot_test --update
```

Re-writes every `snapshots/*.snapshot.json` from the current stub state. The resulting snapshot diff lands in the PR for human review.

## Why these are pre-canned (not live LLM)

This harness's job is to catch prompt drift early — when an agent prompt edit produces a JSON shape the test no longer expects. To do that without LLM dependency, the harness treats `stub_output_<slug>.json` as the authoritative "what this agent would emit." A future test layer can wire actual subagent invocations (LLM calls) and compare to the same snapshots; until then, the stubs are the test artifact.

## D-024 reproducibility

The fixture business is `test_business_999` — bland generic archetype, deliberately distinct from:
- The five agent-prompt archetypes (`test_business_001` habit-tracking; `test_business_002` bookkeeping cleanup; `test_business_003` mobile pet grooming; `test_business_004` CSA farm; `test_business_005` B2B SaaS meeting-notes add-on).
- Track C's Review agent prompt archetype (`test_business_006` online adult ESL tutoring).

The 999 id is deliberately chosen to mark "fixture only — never a real-shaped example" so future maintenance does not mistake it for a representative archetype. Per D-024 the fixture is reproducibility-clean: generic descriptors, generic landing URL (`https://example.test/test999`), no real client identifiers anywhere.
