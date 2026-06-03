# lib/ideation — Session C substrate

Wide-then-narrow angle scoring. The `ideation` agent
(`.claude/agents/ideation.md`) generates 30-50 angle candidates in Phase A
from the upstream research surfaces (`researchFoundation` +
`researchCorpus` + `competitiveRecon` + `researchAndPositioning`); this
library provides the **deterministic Phase B narrowing pass** that scores
every candidate across four axes and ranks the top 5 for the Director
(Session D) to brief variants from.

Per D-040 (and the agent contracts), there is **no LLM call in this
library**. The agent IS Claude — Phase A generation runs in the agent's
own context using its own judgment + the research it was passed. Phase B
is pure stdlib Python. No `AGENT_ANTHROPIC_API_KEY`. No subprocess.

## Module layout

```
lib/ideation/
├── __init__.py
├── score.py             # score_angles + score_one_angle + DEFAULT_WEIGHTS
├── score_test.py        # 8 offline tests
└── README.md            # this file
```

Stdlib only. Same house style as `lib/competitive_recon`,
`lib/research_corpus`, `lib/asset_gen`, `lib/analytics`. Zero pip installs.

## Public API

```python
from lib.ideation import score_angles, score_one_angle, DEFAULT_WEIGHTS

report = score_angles(
    candidates,                # list of Phase-A angle dicts
    business_id="...",
    cycle_id="...",
    window_end="2026-05-14T13:55:58+00:00",
    recon=competitive_recon_dict,         # optional but recommended
    corpus=research_corpus_dict,          # optional
    foundation=research_foundation_dict,  # optional
    research_and_positioning=rap_dict,    # optional
    business_profile=business_profile_dict,
    top_n=5,
    include_all_candidates=False,
    weights=None,                          # defaults to DEFAULT_WEIGHTS
)
# report matches schemas/IdeationReport.schema.json
```

### Required Phase-A candidate fields

Each entry in `candidates[]` MUST carry:

- `angle_id` (snake_case token, stable across the cycle)
- `headline` (one short sentence)
- `pain_named` (the audience pain this angle addresses)
- `hook_pattern` (snake_case tag — vocabulary matches
  `competitiveRecon.hook_patterns[i].hook_pattern`)
- `offer_type_proposed` (closed enum, 11 values — matches recon)
- `audience_signal_implied` (free-form tag — use POSITIVE labels, not
  negations like `non_athletic`; see "Negation handling" below)
- `style_preset_proposed` (closed enum, 5 values — matches recon)

Optional fields preserved through scoring:

- `supporting_evidence` (array of short evidence strings)
- `reasoning` (one paragraph)

Malformed candidates (missing required fields) are silently dropped from
the ranking and surfaced in `notes`. The agent prompt's hard rule is to
pre-validate before calling `score_angles`.

## Scoring axes

All four axes are 0..1 floats. Composite math: weighted sum of the three
positive axes minus weighted anti-pattern collision, clamped to [0, 1].

| Axis | Direction | What it measures |
|---|---|---|
| `real_pain_match` | higher = better | Coverage of angle's pain/headline tokens by the union of `researchCorpus.reddit_threads`, `researchFoundation.audience_pain_themes`, `competitiveRecon.white_space.audience`, `researchAndPositioning.audienceExcavation.painPoints + VOC quotes`. Asymmetric (fraction of angle tokens found in corpus). |
| `anti_pattern_collision` | LOWER = better | Fraction of `competitiveRecon.anti_patterns_to_avoid` that this angle would likely trigger. Composite math subtracts this. |
| `white_space_fit` | higher = better | Fraction of `competitiveRecon.white_space[]` rows the angle clears across visual/offer/hook/audience axes. |
| `brand_voice_fit` | higher = better | Starts at 1.0; drops for each `business_profile.anti_patterns_in_copy` / `anti_patterns_in_visuals` / `brand_voice.imagery_rules.forbidden_styles` hit. |

## Composite weights

```python
DEFAULT_WEIGHTS = {
    "real_pain_match": 0.30,
    "white_space_fit": 0.30,
    "brand_voice_fit": 0.25,
    "anti_pattern_collision": 0.45,  # subtracted, weighted higher
}
```

Anti-pattern collision is weighted 0.45 (vs 0.25-0.30 for the additive
axes) because a single anti-pattern collision is more damaging than a
single white-space miss is helpful. Persisted to
`ideationReport.scoring_weights` so weight changes are auditable.

Override via `weights=` param when an operator wants a different balance
(e.g., emphasizing real_pain_match harder for a positioning-driven cycle).

## Explicit-avoidance bypass

When an angle's `hook_pattern` starts with `avoid_<X>` and `<X>` matches
an anti-pattern tag (substring either direction), the collision is
explicitly bypassed for that anti-pattern. This lets the agent surface
"counter-the-market" angles without false collision penalties.

Example: with `anti_patterns_to_avoid=[athletic_only_imagery]`:
- `hook_pattern='identity_callout_athlete'` → collision fires
- `hook_pattern='avoid_athletic_only_imagery'` → collision skipped (score 0)

## Negation handling

When the anti-pattern tag tokens overlap the angle's combined tag string
BUT the angle contains an explicit negation prefix (`non_<token>`,
`not_<token>`, `no_<token>`, or `non-<token>` in the headline) adjacent
to the shared token, no collision is scored.

Example: with `anti_patterns_to_avoid=[athletic_only_imagery]` and
`audience_signal_implied='non_athletic_individual'`:
- "athletic" is in both token sets → would normally trigger collision
- but "non_athletic" is in the combined tag string → negation bypass fires

The agent prompt should still encourage POSITIVE audience labels
(`individual_adult_professional` is cleaner than `non_athletic_individual`),
but the heuristic catches honest negations.

## Cold-start tolerance

Per the agent's hard rule, every input surface is optional:

- `recon=None` → `anti_pattern_collision` and `white_space_fit` forced
  to 0; `notes` flags `"competitive_recon_absent — results are
  directional only"`.
- `corpus=None` or `corpus.reddit_threads=[]` → `real_pain_match` falls
  back to `foundation` then `research_and_positioning` then `recon.white_space.audience`.
  `notes` documents which source was used.
- `foundation=None` → no impact when corpus or RaP are present.
- `business_profile=None` → `brand_voice_fit` defaults to 1.0 (no constraint).

Zero halts on missing surfaces as long as at least one is present.

## Tests

```bash
cd /c/Users/Owner/OneDrive/GitHub/Agents
PYTHONIOENCODING=utf-8 python -m lib.ideation.score_test
# 8/8 pass offline (no network, no LLM)
```

Cases:
1. `shape_valid` — schema-validates the output
2. `white_space_math` — by-hand count check on white_space_fit
3. `anti_pattern_flips_composite` — clean angle ranks above colliding angle
4. `avoid_hook_bypass` — `hook=avoid_X` skips collision for X
5. `empty_candidates` — empty input → valid notes-flagged report
6. `missing_recon` — null recon forces axes to 0 + flagged notes
7. `ranking_and_ranks` — top-N sorted by composite DESC + rank=1..N
8. `real_pain_fallback` — empty reddit_threads → RaP audience pain points used

## Persistence

One table under `marketing` schema:

| Table | One row per | What it carries |
|---|---|---|
| `marketing.ideation_reports` | `(business_id, cycle_id)` UNIQUE | Phase B aggregate. `payload JSONB` carries the full `IdeationReport.ideationReport` body — `top_angles[]` + `scoring_weights` + `inputs_summary` + optionally `all_candidates[]`. |

UPSERTable via the UNIQUE constraint. ON DELETE CASCADE from
`business_profiles` keeps multi-business isolation.

## See also

- `schemas/IdeationReport.schema.json` (output contract)
- `supabase/migrations/20260514000300_ideation_reports.sql` (storage)
- `.claude/agents/ideation.md` (the agent prompt — load-bearing)
- `DECISIONS.md` D-040 (vision-via-subagent rationale; ideation has no
  vision pass but the same architecture-pivot reasoning applies if any
  future LLM-call helper is added)
- `lib/competitive_recon/aggregate.py` (the parallel deterministic-Phase-B
  pattern; identical discipline)
