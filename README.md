# AI Marketing Agent Team

> A 10-agent system that researches, ideates, produces, reviews, and launches Meta (Facebook/Instagram) ad campaigns — with strict JSON contracts between every agent and a hard human-in-the-loop approval gate before a single dollar is ever spent.

**Stack:** Python · JSON Schema (draft 2020-12) · Supabase Postgres (`marketing` schema, RLS) · Deno edge functions · Meta Marketing API

> **Note on scope:** This repository is the **framework and architecture** — the agent contracts, the schema-validated pipeline, the Postgres data model, and the approval infrastructure. Produced creative, client campaign data, and live credentials are deliberately **not** included; every committed file is client-agnostic by design (see *Multi-tenant by construction* below).

## What it does

Running paid social well is a pipeline: understand the market, find an angle, write and produce the creative, check it against policy, then launch carefully and read the results. This system models that pipeline as **ten specialized agents**, each with one job and a strict input/output contract. The agents don't free-associate — every handoff is a JSON document validated against a schema before the next agent is allowed to run. If `ideation` emits something that doesn't match `IdeationReport.schema.json`, the pipeline stops there rather than passing malformed state downstream.

The design priority is **control, not autonomy.** Nothing paid happens without a human. All Meta resources are created `PAUSED`. Going live requires a second, separate approval. Budget *increases* require double approval. Only one agent in the entire system is permitted to touch the Meta Ads CLI — every external side effect funnels through a single chokepoint, so there's exactly one place to audit.

## The agent pipeline

| # | Agent | Responsibility | Contract (output) |
|---|-------|----------------|-------------------|
| 1 | **Head of Marketing** (director) | Orchestrates the pipeline, owns strategy and budget-direction calls, dispatches the specialists | — |
| 2 | **Research / Positioning** | Pull market + audience signal (ad libraries, landing pages, communities) into a structured corpus | `ResearchCorpus`, `ResearchAndPositioning` |
| 3 | **Competitive Recon** | Vision-LLM extraction of competitor ads → structured creative attributes | `CompetitiveReconExtraction`, `CompetitiveRecon` |
| 4 | **Ideation** | Generate and score angles; surface the top candidates | `IdeationReport` |
| 5 | **Creative / Copy** | Turn a brief into copy + produced image/video variants | `CreativeBrief`, `ProducedAssets` |
| 6 | **Ads Plumbing** | Verify the tracking substrate — pixel/CAPI health, account wiring, naming — before spend | `AdsPlumbingReport` |
| 7 | **Meta Campaign** | Package the approved creative into a concrete Meta campaign structure | `MetaCampaignPlan` |
| 8 | **Review** | Judge brand voice, conversion strength, and claim risk on top of the regex compliance lint | `ReviewReport` |
| 9 | **Approval / Execution** | The *only* agent allowed to call the Meta CLI; builds the campaign PAUSED, emits an approval card | `ApprovalCard`, `ApprovalDecision`, `ExecutionResult` |
| 10 | **Analytics / Growth** | Read performance back, attribute it, and feed learnings forward into the next cycle | `PerformanceReport`, `AnalyticsReport`, `CreativeLearning` |

The **orchestrator** (`lib/orchestrator/`) is the loop body: it dispatches agents in order, validates each handoff against `schemas/*.schema.json`, and persists every validated payload to Postgres. It is a *workflow*, not a daemon — deterministic, inspectable, resumable from database state.

## Architecture highlights — the non-obvious engineering

- **Strict JSON contracts, validated at every step.** 19 schemas define the boundary between agents. The validator (`lib/orchestrator/validate.py`) is a **dependency-free, stdlib-only implementation of JSON Schema draft 2020-12** — `enum`, `$ref`, `allOf/anyOf/oneOf`, `if/then/else`, union types, the lot. No `jsonschema` dependency to drift; the contract layer has zero supply-chain surface.

- **One chokepoint for all side effects.** CLI calls, email sends, and Meta API writes go through a single designated agent. Every other agent is pure: data in, validated JSON out. That makes the dangerous surface exactly one file to audit.

- **Two-step, fail-closed approval.** Build approval and Launch approval are separate gates. Resources are created `PAUSED`; activation is a distinct human decision. Budget increases need two approvals, decreases one. Approvals arrive as **HMAC-signed email links** — the Deno edge functions under `supabase/functions/` sign an approval token, email it, and verify the signature on the callback (`receive_approval_decision`), so an approval can't be forged or replayed.

- **Multi-tenant by construction.** No client name, offer, price, audience, or pixel/account ID is permitted anywhere in committed source. Every client-specific value is read at runtime from `marketing.business_profiles` rows or environment variables; test fixtures use placeholders like `acme_coaching`. This is what lets the same codebase serve any business — and it's why this repo can be public without leaking anyone's data.

- **A real data model, not a scratchpad.** 35 append-only migrations under the schema-qualified `marketing` Postgres namespace: campaign briefs, competitive-recon extractions, ideation reports, produced-asset matrices, performance facts, and an audit **ledger** of every agent action and cost.

## Repository structure

```
lib/
  orchestrator/      # dispatch loop + stdlib JSON Schema validator
  research_corpus/   # market/audience research helpers
  competitive_recon/ # competitor-ad vision extraction
  ideation/          # angle generation + scoring
  asset_gen/         # copy + image/video production helpers
  compliance_lint/   # regex policy linter (pre-review gate)
  variation/         # creative variation logic
  analytics/         # performance read + attribution
  ledger/            # append-only action/cost ledger
  meta_cli/          # Meta Marketing API wrapper (called only by the approval agent)
  prompt_blocks/     # reusable prompt components
  skills/            # skill activation helpers
schemas/             # 19 JSON Schema contracts between agents
supabase/
  functions/         # 8 Deno edge functions (HMAC approval flow, alert emails)
  migrations/        # 35 append-only Postgres migrations (marketing schema)
scripts/             # ledger export + schema backup utilities
```

## Running locally

This is a framework extract; it expects a Supabase project and Meta API credentials supplied via environment variables (never committed). The pieces that run standalone:

```bash
# Validate the JSON Schema contract layer (no external deps, no network)
python lib/orchestrator/validate_test.py

# Run the asset-gen / ideation / recon unit tests
python -m pytest lib/
```

## Author

Darren Goldschmidt · [darrengoldschmidt@gmail.com](mailto:darrengoldschmidt@gmail.com)

## License

MIT — see [LICENSE](LICENSE).
