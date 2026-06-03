"""
lib/competitive_recon — Session B substrate for the competitive-recon agent.

The agent (`.claude/agents/competitive-recon.md`) is the load-bearing artifact;
this library provides:

  - aggregate.build_recon(...)     deterministic Phase-B rollup over per-ad
                                   CompetitiveReconExtraction rows → the
                                   CompetitiveRecon aggregate shape consumed
                                   downstream by Research/Positioning, Ideation,
                                   and the Director.

  - vision_categorize.{prompt_for_ad, parse_extraction_response,
    CostAccumulator}             helpers the agent uses (or the test harness
                                   uses) to call the vision pass. The actual
                                   model call happens inside the Claude Code
                                   subagent via its multimodal Read tool
                                   (D-040) — this lib carries the prompt
                                   template and the schema-validated parse.

  - recon_test                     offline smoke tests with fixture
                                   extractions + a documented live-render
                                   harness against the existing corpus.

Stdlib-only. No pip dependencies. No Anthropic SDK install. Same house style
as lib/research_corpus and lib/asset_gen.
"""

from .aggregate import build_recon, AggregateError
from .vision_categorize import (
    prompt_for_ad,
    parse_extraction_response,
    VisionCategorizeError,
    CostAccumulator,
    CostCapHalt,
)

__all__ = [
    "build_recon",
    "AggregateError",
    "prompt_for_ad",
    "parse_extraction_response",
    "VisionCategorizeError",
    "CostAccumulator",
    "CostCapHalt",
]
