"""
Smoke tests for lib/ideation/score.py.

    python -m lib.ideation.score_test
    python -m lib.ideation.score_test offline

Validates:
  1. score_angles produces an IdeationReport that schema-validates.
  2. White-space fit math matches by-hand counts.
  3. Anti-pattern collision FLIPS direction (higher = worse, composite subtracts).
  4. Explicit-avoidance bypass: hook_pattern='avoid_X' AND X in anti_patterns → no collision.
  5. Empty candidates → valid empty IdeationReport with notes='no_candidates_supplied'.
  6. Missing-recon path: anti_pattern_collision + white_space_fit forced to 0; notes flagged.
  7. Ranking: scored candidates sorted by composite DESC; ranks 1..N.
  8. Cold-start audience-pain fallback: empty reddit_threads but non-empty
     research_and_positioning.audienceExcavation.painPoints → real_pain_match > 0.

Exit codes: 0 ok, 1 test failure, 2 usage error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .score import (
    score_angles, score_one_angle, DEFAULT_WEIGHTS, ScoreError,
)


_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCHEMA = _REPO_ROOT / "schemas" / "IdeationReport.schema.json"


def _make_angle(
    *, angle_id: str, headline: str, pain: str, hook: str,
    offer: str = "free_training", audience: str = "test_audience",
    style: str = "editorial_documentary",
    meta_angle: str = "curiosity",
) -> dict:
    return {
        "angle_id": angle_id,
        "headline": headline,
        "pain_named": pain,
        "hook_pattern": hook,
        "meta_angle": meta_angle,
        "offer_type_proposed": offer,
        "audience_signal_implied": audience,
        "style_preset_proposed": style,
        "supporting_evidence": [f"fixture evidence for {angle_id}"],
        "reasoning": f"fixture reasoning for {angle_id}",
    }


def _make_recon(
    *, antis: list[str] | None = None,
    white_space: list[dict] | None = None,
    n_extractions: int = 30,
) -> dict:
    return {
        "business_id": "test_business_999",
        "cycle_id": "fixture",
        "window_end": "2026-05-14T12:00:00+00:00",
        "n_extractions": n_extractions,
        "n_ads_with_vision_input": n_extractions,
        "competitiveRecon": {
            "hook_patterns": [],
            "visual_styles": [],
            "offer_types": [],
            "longevity_buckets": [],
            "anti_patterns_to_avoid": [
                {
                    "anti_pattern": a,
                    "frequency": 3,
                    "sample_size": 3,
                    "example_ad_archive_ids": ["A1"],
                }
                for a in (antis or [])
            ],
            "white_space": white_space or [],
            "notes": "",
        },
    }


def _validate_against_schema(instance: dict) -> bool:
    from lib.orchestrator.validate import validate as _v
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    errors = _v(instance, schema)
    if errors:
        for e in errors[:5]:
            print(f"  schema error: {e.get('path')} -> {e.get('message')}", file=sys.stderr)
        return False
    return True


# ──────────────────────────────────────────────────────────────────────────
# Tests
# ──────────────────────────────────────────────────────────────────────────

def _t1_shape_valid() -> tuple[bool, str]:
    angles = [
        _make_angle(
            angle_id="a1", headline="A calm 30-minute call about overthinking",
            pain="cannot stop looping after mindfulness apps failed",
            hook="diagnostic_offer",
        ),
        _make_angle(
            angle_id="a2", headline="Discounted starter for athletes",
            pain="athletic performance", hook="discount_offer",
            audience="athletes", style="environmental_gritty",
        ),
    ]
    recon = _make_recon(
        antis=["athletic_only_imagery"],
        white_space=[
            {"axis": "visual", "claim": "editorial_documentary",
             "rationale": "open lane", "supporting_evidence": []},
        ],
    )
    out = score_angles(
        angles,
        business_id="test_business_999",
        cycle_id="fixture-1",
        window_end="2026-05-14T12:00:00+00:00",
        recon=recon,
        business_profile={"anti_patterns_in_copy": [], "anti_patterns_in_visuals": []},
    )
    if not _validate_against_schema(out):
        return False, "output failed schema validation"
    return True, "ok"


def _t2_white_space_math() -> tuple[bool, str]:
    angle = _make_angle(
        angle_id="a1", headline="anything",
        pain="anything", hook="diagnostic_offer",
        offer="free_training", style="editorial_documentary",
    )
    recon = _make_recon(
        white_space=[
            {"axis": "visual", "claim": "editorial_documentary",
             "rationale": "", "supporting_evidence": []},
            {"axis": "offer", "claim": "free_training",
             "rationale": "", "supporting_evidence": []},
            {"axis": "visual", "claim": "pov_native",
             "rationale": "", "supporting_evidence": []},
            {"axis": "offer", "claim": "trial_signup",
             "rationale": "", "supporting_evidence": []},
        ],
    )
    s = score_one_angle(angle, recon=recon)
    # 2 of 4 cleared (visual=editorial_documentary, offer=free_training) → 0.5
    if abs(s["white_space_fit"] - 0.5) > 0.01:
        return False, f"white_space_fit should be 0.5, got {s['white_space_fit']}"
    return True, "ok"


def _t3_anti_pattern_flips_composite() -> tuple[bool, str]:
    angle_collision = _make_angle(
        angle_id="bad", headline="athletes only — bulletproof game",
        pain="athletic",
        hook="identity_callout_athlete", audience="athletic_only_pros",
        style="environmental_gritty",
    )
    angle_clean = _make_angle(
        angle_id="good", headline="A quiet call about your specific pattern",
        pain="loops after apps",
        hook="diagnostic_offer", audience="non_athletic_individual",
        style="editorial_documentary",
    )
    recon = _make_recon(antis=["athletic_only_imagery"])
    out = score_angles(
        [angle_collision, angle_clean],
        business_id="test_business_999", cycle_id="fixture-3",
        window_end="2026-05-14T12:00:00+00:00",
        recon=recon,
    )
    top = out["ideationReport"]["top_angles"]
    if top[0]["angle_id"] != "good":
        return False, f"clean angle should rank above collider; got {[a['angle_id'] for a in top]}"
    if top[0]["scores"]["composite"] <= top[1]["scores"]["composite"]:
        return False, "composite ordering should be DESC"
    return True, "ok"


def _t4_avoid_hook_bypass() -> tuple[bool, str]:
    angle = _make_angle(
        angle_id="explicit_avoidance",
        headline="anything",
        pain="anything",
        hook="avoid_athletic_only_imagery",  # explicitly avoiding the anti-pattern
        audience="individual_adult",
        style="editorial_documentary",
    )
    recon = _make_recon(antis=["athletic_only_imagery"])
    s = score_one_angle(angle, recon=recon)
    if s["anti_pattern_collision"] != 0.0:
        return False, f"explicit avoidance should score collision 0.0, got {s['anti_pattern_collision']}"
    return True, "ok"


def _t5_empty_candidates() -> tuple[bool, str]:
    out = score_angles(
        [],
        business_id="test_business_999", cycle_id="fixture-5",
        window_end="2026-05-14T12:00:00+00:00",
    )
    if out["ideationReport"]["n_candidates_generated"] != 0:
        return False, "n_candidates_generated should be 0"
    if "no_candidates_supplied" not in out["ideationReport"]["notes"]:
        return False, "notes should mention no_candidates_supplied"
    # top_angles is empty here → schema requires minItems:1, so the empty-input
    # case is one we explicitly DON'T schema-validate (the orchestrator skips
    # persist when top_angles is empty per the agent prompt's halt logic).
    return True, "ok"


def _t6_missing_recon() -> tuple[bool, str]:
    angles = [
        _make_angle(angle_id="a1", headline="x", pain="y", hook="z"),
    ]
    out = score_angles(
        angles,
        business_id="test_business_999", cycle_id="fixture-6",
        window_end="2026-05-14T12:00:00+00:00",
        recon=None,
    )
    s = out["ideationReport"]["top_angles"][0]["scores"]
    if s["anti_pattern_collision"] != 0.0:
        return False, f"missing recon should force anti_pattern_collision=0, got {s['anti_pattern_collision']}"
    if s["white_space_fit"] != 0.0:
        return False, f"missing recon should force white_space_fit=0, got {s['white_space_fit']}"
    if "competitive_recon_absent" not in out["ideationReport"]["notes"]:
        return False, "notes should flag competitive_recon_absent"
    return True, "ok"


def _t7_ranking_and_ranks() -> tuple[bool, str]:
    angles = [
        _make_angle(angle_id=f"a{i}", headline=f"angle {i}",
                    pain=f"pain {i}", hook=f"hook_{i}",
                    style="editorial_documentary" if i % 2 == 0 else "typographic_poster")
        for i in range(8)
    ]
    recon = _make_recon(
        white_space=[
            {"axis": "visual", "claim": "editorial_documentary",
             "rationale": "", "supporting_evidence": []},
        ],
    )
    out = score_angles(
        angles,
        business_id="test_business_999", cycle_id="fixture-7",
        window_end="2026-05-14T12:00:00+00:00",
        recon=recon,
    )
    top = out["ideationReport"]["top_angles"]
    if len(top) != 5:
        return False, f"top should be 5 entries, got {len(top)}"
    for i, a in enumerate(top, start=1):
        if a["rank"] != i:
            return False, f"rank should be {i}, got {a['rank']}"
    composites = [a["scores"]["composite"] for a in top]
    if composites != sorted(composites, reverse=True):
        return False, f"top composites not DESC-sorted: {composites}"
    return True, "ok"


def _t8_real_pain_fallback() -> tuple[bool, str]:
    angle = _make_angle(
        angle_id="a1",
        headline="A calm conversation about overthinking",
        pain="loops after mindfulness apps",
        hook="diagnostic_offer",
    )
    rap = {
        "researchAndPositioning": {
            "audienceExcavation": {
                "painPoints": [
                    "keeps looping in their head after meditation apps failed",
                    "high performer who already tried therapy",
                ],
                "voiceOfCustomerQuotes": [],
            },
        },
    }
    s = score_one_angle(
        angle,
        recon=_make_recon(),
        corpus={"reddit_threads": []},  # empty
        foundation=None,
        research_and_positioning=rap,
    )
    if s["real_pain_match"] <= 0:
        return False, f"real_pain_match should be > 0 via RaP fallback, got {s['real_pain_match']}"
    return True, "ok"


_TESTS = [
    ("shape_valid", _t1_shape_valid),
    ("white_space_math", _t2_white_space_math),
    ("anti_pattern_flips_composite", _t3_anti_pattern_flips_composite),
    ("avoid_hook_bypass", _t4_avoid_hook_bypass),
    ("empty_candidates", _t5_empty_candidates),
    ("missing_recon", _t6_missing_recon),
    ("ranking_and_ranks", _t7_ranking_and_ranks),
    ("real_pain_fallback", _t8_real_pain_fallback),
]


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[1] not in ("offline", "test"):
        print(f"unknown mode: {argv[1]}", file=sys.stderr)
        return 2
    print(f"running {len(_TESTS)} offline tests")
    failures = 0
    for name, fn in _TESTS:
        try:
            ok, msg = fn()
        except Exception as e:
            ok = False
            msg = f"raised {type(e).__name__}: {e}"
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {name}: {msg}")
        if not ok:
            failures += 1
    print(f"\nsummary: {len(_TESTS) - failures}/{len(_TESTS)} passed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
