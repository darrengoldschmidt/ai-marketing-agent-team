"""
Fixture-based snapshot test for the orchestrator agent pipeline (Phase 2.11 + Session E extension).

Runs corpus-scrape -> competitive-recon -> head-of-marketing -> research-and-positioning ->
ideation -> creative-and-copy -> meta-campaign -> review ->
approval-and-execution (ApprovalCard) -> approval-and-execution (ExecutionResult) ->
analytics-and-growth against pre-canned stub outputs (under lib/orchestrator/fixtures/),
validates each stub against the matching schemas/*.schema.json file, and compares the
canonicalized stub to the stored snapshot under fixtures/snapshots/.

This harness does NOT invoke live agents — no LLM calls, no API keys, stdlib-only.
The stub_output_*.json files are the canned authoritative output we treat as
"what the agent would produce on this input" until a future test layer wires
actual invocations. Each stub also commits its canonicalized form in
snapshots/<slug>.snapshot.json. Prompt drift surfaces as a snapshot-file diff
in PR review when someone edits a stub without re-baselining.

To intentionally change a stub: edit the stub file, then run with --update to
re-baseline the snapshot. The snapshot diff lands in the PR for human review.

Coverage as of 2026-05-14 Session E:
    corpus-scrape                              -> schemas/ResearchCorpus.schema.json   (NEW Session E)
    competitive-recon                          -> schemas/CompetitiveRecon.schema.json (NEW Session E)
    head-of-marketing                          -> schemas/CampaignBrief.schema.json
    research-and-positioning                   -> schemas/ResearchAndPositioning.schema.json
    ideation                                   -> schemas/IdeationReport.schema.json   (NEW Session E)
    creative-and-copy                          -> schemas/CreativeBrief.schema.json
    meta-campaign                              -> schemas/MetaCampaignPlan.schema.json
    review                                     -> schemas/ReviewReport.schema.json
    approval-and-execution                     -> schemas/ApprovalCard.schema.json
    approval-and-execution-execution-result    -> schemas/ExecutionResult.schema.json
    analytics-and-growth                       -> schemas/AnalyticsReport.schema.json

approval-and-execution maps to TWO schemas because Phase A emits an ApprovalCard
(pre-decision) and Phase C emits an ExecutionResult (post-CLI / dry-run); the
two are paired by action_id but validated against distinct schemas, so they
get distinct slug entries in the CHAIN list.

ads-plumbing is excluded because its V1 inputs are manual-form populated, not
derivable from a business_profile fixture. The Layer 0 agent gets its own test
layer in Phase 0.25.

Fixture business: test_business_999 — bland generic archetype (weekly meal-prep
service for working professionals). Per D-024 the fixture is reproducibility-clean:
no real client identifiers anywhere. The Session-E additions (corpus-scrape,
competitive-recon, ideation) reuse the same archetype + a shared cycle_id
(`20260601-snapshot-fixture`) so the join surface is concrete.

Run via:
    python -m lib.orchestrator.snapshot_test            # expect 11/11 match
    python -m lib.orchestrator.snapshot_test --update   # re-baseline
    python -m lib.orchestrator.snapshot_test --verbose  # show stub on failure
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

from .validate import load_schema, validate


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
SNAPSHOT_DIR = FIXTURE_DIR / "snapshots"
SCHEMA_DIR = PROJECT_ROOT / "schemas"


CHAIN: list[tuple[str, str]] = [
    ("corpus-scrape", "ResearchCorpus"),
    ("competitive-recon", "CompetitiveRecon"),
    ("head-of-marketing", "CampaignBrief"),
    ("research-and-positioning", "ResearchAndPositioning"),
    ("ideation", "IdeationReport"),
    ("creative-and-copy", "CreativeBrief"),
    ("meta-campaign", "MetaCampaignPlan"),
    ("review", "ReviewReport"),
    ("approval-and-execution", "ApprovalCard"),
    ("approval-and-execution-execution-result", "ExecutionResult"),
    ("analytics-and-growth", "AnalyticsReport"),
]


def _canonicalize(payload: dict) -> str:
    """Stable serialization for snapshot comparison."""
    return json.dumps(payload, sort_keys=True, indent=2) + "\n"


def _run_chain(update: bool, verbose: bool) -> int:
    passed = 0
    total = 0
    for slug, schema_name in CHAIN:
        total += 1
        stub_path = FIXTURE_DIR / f"stub_output_{slug}.json"
        snapshot_path = SNAPSHOT_DIR / f"{slug}.snapshot.json"
        schema_path = SCHEMA_DIR / f"{schema_name}.schema.json"

        if not stub_path.exists():
            print(f"BAD  {slug}: missing stub fixture at {stub_path}")
            continue
        if not schema_path.exists():
            print(f"BAD  {slug}: missing schema at {schema_path}")
            continue

        stub = json.loads(stub_path.read_text(encoding="utf-8"))
        schema = load_schema(schema_path)
        errors = validate(stub, schema)
        if errors:
            print(f"BAD  {slug}: stub output does not validate against {schema_name}")
            for e in errors[:5]:
                print(f"      {e['path']}: {e['message']}")
            continue

        canonical = _canonicalize(stub)

        if update or not snapshot_path.exists():
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_path.write_text(canonical, encoding="utf-8")
            print(f"OK   {slug}: snapshot written ({len(canonical)} bytes)")
            passed += 1
            continue

        stored = snapshot_path.read_text(encoding="utf-8")
        if stored == canonical:
            print(f"OK   {slug}: snapshot match")
            passed += 1
            continue

        print(f"BAD  {slug}: snapshot drift")
        diff = difflib.unified_diff(
            stored.splitlines(keepends=True),
            canonical.splitlines(keepends=True),
            fromfile=f"{slug}.snapshot.json (stored)",
            tofile=f"{slug}.snapshot.json (current stub)",
        )
        for line in diff:
            print("    " + line.rstrip())
        if verbose:
            print("--- stub content ---")
            print(canonical)

    print(f"\n{passed}/{total} stubs in chain matched their snapshots")
    return 0 if passed == total else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        action="store_true",
        help="Re-baseline snapshots from current stub fixtures.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="On failure, also print the canonicalized stub content.",
    )
    args = parser.parse_args()
    return _run_chain(update=args.update, verbose=args.verbose)


if __name__ == "__main__":
    sys.exit(main())
