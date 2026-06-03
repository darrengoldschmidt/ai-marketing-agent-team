"""
lib/ideation — Session C substrate for the ideation agent.

The agent (`.claude/agents/ideation.md`) is the load-bearing artifact;
this library provides:

  - score.score_angles(...)        deterministic Phase B narrowing over
                                   per-candidate angle dicts → top-5 ranked
                                   list. Pure stdlib; no LLM call.

  - score_test                     offline smoke tests covering shape
                                   validity, scoring math, anti-pattern
                                   collision flip, white_space overlap,
                                   composite math, empty-input handling.

Stdlib-only. No pip dependencies. Same house style as lib/competitive_recon,
lib/research_corpus, lib/asset_gen, lib/analytics.
"""

from .score import (
    score_angles,
    score_one_angle,
    ScoreError,
    DEFAULT_WEIGHTS,
)

__all__ = [
    "score_angles",
    "score_one_angle",
    "ScoreError",
    "DEFAULT_WEIGHTS",
]
