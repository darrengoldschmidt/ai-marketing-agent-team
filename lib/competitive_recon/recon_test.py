"""
Smoke tests for lib/competitive_recon.

Offline mode (default)
----------------------
    python -m lib.competitive_recon.recon_test
    python -m lib.competitive_recon.recon_test offline

Runs against a fixture set of fake CompetitiveReconExtraction rows (no
network, no LLM, no fixture I/O). Validates:
  1. build_recon produces a CompetitiveRecon shape that schema-validates.
  2. Prevalence math matches by-hand counts.
  3. Anti-pattern surfacing respects the min_frequency=2 floor.
  4. parse_extraction_response handles ```json fences + leading prose.
  5. Empty-extractions input emits a valid empty-shaped CompetitiveRecon
     with notes='no_extractions'.
  6. prompt_for_ad renders without raising.
  7. compute_longevity_bucket boundaries.
  8. CostAccumulator cap raises CostCapHalt before charging.

Live render mode
----------------
    python -m lib.competitive_recon.recon_test render \
        --corpus artifacts/<biz>/<cycle>/research/ResearchCorpus.json \
        --cycle 20260514-session-a-final-1778766931 \
        --max-ads 5

This mode does NOT make a model call from Python. It iterates the corpus,
builds the prompt for each ad, prints it to stdout, and (when --aggregate
is passed with a path to a JSON file containing extractions) runs the
aggregate pass and writes CompetitiveRecon.json to disk.

Per D-040, the live vision pass runs INSIDE the competitive-recon
subagent, not from this lib. This harness exists to let the operator
sanity-check the prompt template + aggregate output.

Exit codes: 0 ok, 1 test failure, 2 usage error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .aggregate import build_recon, AggregateError
from .vision_categorize import (
    prompt_for_ad,
    parse_extraction_response,
    VisionCategorizeError,
    CostAccumulator,
    CostCapHalt,
    compute_longevity_bucket,
)


_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCHEMA_RECON = _REPO_ROOT / "schemas" / "CompetitiveRecon.schema.json"
_SCHEMA_EXTR = _REPO_ROOT / "schemas" / "CompetitiveReconExtraction.schema.json"


def _make_fixture_extraction(
    *, ad_id: str, hook: str, style: str, offer: str,
    longevity_days: int | None, vision: bool = True,
    anti_patterns: list[str] | None = None,
    page_name: str = "FixturePage",
    meta_angle: str = "curiosity",
) -> dict:
    return {
        "business_id": "test_business_999",
        "cycle_id": "fixture-cycle",
        "ad_archive_id": ad_id,
        "page_name": page_name,
        "matched_query": "fixture query",
        "extracted_at": "2026-05-14T12:00:00+00:00",
        "model_used": "claude-sonnet-4-6",
        "extraction_attempt_count": 1,
        "extraction_cost_usd": 0.0,
        "screenshot_local_path": f"file:///fake/{ad_id}.jpg" if vision else None,
        "vision_input_present": vision,
        "hook_pattern": hook,
        "meta_angle": meta_angle,
        "hook_text_normalized": f"Fixture hook line {ad_id}",
        "primary_visual_style": style,
        "secondary_visual_styles": ["text_overlay_bold"] if style == "typographic_poster" else [],
        "offer_type": offer,
        "longevity_days": longevity_days,
        "longevity_bucket": compute_longevity_bucket(longevity_days),
        "audience_signal": "fixture_audience",
        "anti_pattern_flags": anti_patterns or [],
        "differentiation_notes": None,
        "extraction_notes": "",
    }


def _fixture_corpus() -> list[dict]:
    return [
        _make_fixture_extraction(
            ad_id="A1", hook="leader_culture_workshop", style="editorial_documentary",
            offer="free_webinar", longevity_days=365,
            anti_patterns=["explicit_outcome_promise", "athletic_only_imagery"],
        ),
        _make_fixture_extraction(
            ad_id="A2", hook="leader_culture_workshop", style="editorial_documentary",
            offer="free_webinar", longevity_days=300,
            anti_patterns=["explicit_outcome_promise"],
        ),
        _make_fixture_extraction(
            ad_id="A3", hook="discount_offer", style="typographic_poster",
            offer="discount_offer", longevity_days=45,
            anti_patterns=["scarcity_countdown_timer"],
        ),
        _make_fixture_extraction(
            ad_id="A4", hook="identity_callout_athlete", style="environmental_gritty",
            offer="trial_signup", longevity_days=14,
            anti_patterns=["athletic_only_imagery", "before_after_dramatic"],
        ),
        _make_fixture_extraction(
            ad_id="A5", hook="leader_culture_workshop", style="editorial_documentary",
            offer="free_webinar", longevity_days=180,
            anti_patterns=["athletic_only_imagery"],
        ),
        # Ad with no vision input.
        _make_fixture_extraction(
            ad_id="A6", hook="discount_offer", style="typographic_poster",
            offer="discount_offer", longevity_days=None, vision=False,
        ),
    ]


# ──────────────────────────────────────────────────────────────────────────
# Test cases
# ──────────────────────────────────────────────────────────────────────────

def _t1_build_recon_shape_valid() -> tuple[bool, str]:
    extr = _fixture_corpus()
    recon = build_recon(
        extr,
        business_id="test_business_999",
        cycle_id="fixture-cycle",
        window_end="2026-05-14T12:00:00+00:00",
        business_profile={"target_audience": "fixture target audience description"},
    )
    if not _validate_against_schema(recon, _SCHEMA_RECON):
        return False, "build_recon output failed schema validation"
    return True, "ok"


def _t2_prevalence_math() -> tuple[bool, str]:
    extr = _fixture_corpus()
    recon = build_recon(
        extr,
        business_id="test_business_999",
        cycle_id="fixture-cycle",
        window_end="2026-05-14T12:00:00+00:00",
    )
    body = recon["competitiveRecon"]
    # leader_culture_workshop: A1, A2, A5 → 3/6 = 0.5
    leader = next(r for r in body["hook_patterns"] if r["hook_pattern"] == "leader_culture_workshop")
    if leader["sample_size"] != 3 or leader["prevalence"] != 0.5:
        return False, f"hook prevalence wrong: {leader}"
    # editorial_documentary visual: A1, A2, A5 → 3/6 = 0.5
    ed = next(r for r in body["visual_styles"] if r["style_preset"] == "editorial_documentary")
    if ed["sample_size"] != 3 or ed["prevalence"] != 0.5:
        return False, f"visual prevalence wrong: {ed}"
    return True, "ok"


def _t3_anti_pattern_floor() -> tuple[bool, str]:
    extr = _fixture_corpus()
    recon = build_recon(
        extr,
        business_id="test_business_999",
        cycle_id="fixture-cycle",
        window_end="2026-05-14T12:00:00+00:00",
    )
    body = recon["competitiveRecon"]
    flags = {r["anti_pattern"]: r["frequency"] for r in body["anti_patterns_to_avoid"]}
    # explicit_outcome_promise on A1+A2 → 2 ; surfaces
    # athletic_only_imagery on A1+A4+A5 → 3 ; surfaces
    # scarcity_countdown_timer on A3 alone → 1 ; DOES NOT surface
    # before_after_dramatic on A4 alone → 1 ; DOES NOT surface
    if "explicit_outcome_promise" not in flags or flags["explicit_outcome_promise"] != 2:
        return False, f"explicit_outcome_promise miscounted: {flags}"
    if "athletic_only_imagery" not in flags or flags["athletic_only_imagery"] != 3:
        return False, f"athletic_only_imagery miscounted: {flags}"
    if "scarcity_countdown_timer" in flags:
        return False, f"scarcity_countdown_timer should be dropped (freq=1): {flags}"
    if "before_after_dramatic" in flags:
        return False, f"before_after_dramatic should be dropped (freq=1): {flags}"
    return True, "ok"


def _t4_parse_extraction_response() -> tuple[bool, str]:
    cases = [
        ('{"a": 1, "b": "two"}', {"a": 1, "b": "two"}),
        ('  prose first\n{"a": 1}\n', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('```\n{"nested": {"x": 2}}\n```', {"nested": {"x": 2}}),
    ]
    for raw, expected in cases:
        parsed = parse_extraction_response(raw)
        if parsed != expected:
            return False, f"parse mismatch: input={raw!r} got={parsed!r}"
    # bad cases
    try:
        parse_extraction_response("no JSON anywhere")
    except VisionCategorizeError:
        pass
    else:
        return False, "parse should have raised on no-JSON input"
    return True, "ok"


def _t5_empty_input() -> tuple[bool, str]:
    recon = build_recon(
        [],
        business_id="test_business_999",
        cycle_id="empty-cycle",
        window_end="2026-05-14T12:00:00+00:00",
    )
    if not _validate_against_schema(recon, _SCHEMA_RECON):
        return False, "empty-input recon failed schema validation"
    if recon["n_extractions"] != 0:
        return False, f"n_extractions should be 0, got {recon['n_extractions']}"
    if "no_extractions" not in recon["competitiveRecon"]["notes"]:
        return False, "notes should mention no_extractions"
    return True, "ok"


def _t6_prompt_renders() -> tuple[bool, str]:
    ad = {
        "ad_archive_id": "12345",
        "page_name": "FixturePage",
        "matched_query": "fixture",
        "first_seen": "Sep 14, 2024",
        "format": "image",
        "primary_text": "Some primary text.",
        "screenshot_local_path": "file:///fake/12345.jpg",
    }
    prompt = prompt_for_ad(
        ad,
        business_id="test_business_999",
        cycle_id="fixture",
        business_positioning="placeholder positioning",
        business_voice="placeholder voice",
    )
    if "FixturePage" not in prompt:
        return False, "page_name not interpolated"
    if "editorial_documentary" not in prompt:
        return False, "primary_visual_style enum not in prompt"
    if "file:///fake/12345.jpg" not in prompt:
        return False, "screenshot path not interpolated"
    # Also test no-screenshot variant
    ad_no_image = {**ad, "screenshot_local_path": None}
    prompt_b = prompt_for_ad(
        ad_no_image,
        business_id="test_business_999",
        cycle_id="fixture",
    )
    if "copy-only extraction" not in prompt_b:
        return False, "no-image variant should include 'copy-only extraction' directive"
    return True, "ok"


def _t7_longevity_bucket() -> tuple[bool, str]:
    cases = [
        (None, "unknown"),
        (0, "under_30d"),
        (29, "under_30d"),
        (30, "30_to_90d"),
        (89, "30_to_90d"),
        (90, "90_to_365d"),
        (364, "90_to_365d"),
        (365, "over_365d"),
        (10000, "over_365d"),
    ]
    for days, expected in cases:
        got = compute_longevity_bucket(days)
        if got != expected:
            return False, f"compute_longevity_bucket({days}) = {got}, expected {expected}"
    return True, "ok"


def _t8_cost_accumulator_cap() -> tuple[bool, str]:
    acc = CostAccumulator(cap_usd=1.0)
    acc.charge(0.5, label="call_1")
    acc.charge(0.5, label="call_2")
    try:
        acc.charge(0.01, label="call_3")
    except CostCapHalt:
        return True, "ok"
    return False, "CostCapHalt not raised when cap exceeded"


# ──────────────────────────────────────────────────────────────────────────
# Mini stdlib-only JSON Schema validator
# (matches lib/orchestrator/validate.py subset; standalone here to avoid
# circular import)
# ──────────────────────────────────────────────────────────────────────────

def _validate_against_schema(instance: dict, schema_path: Path) -> bool:
    from lib.orchestrator.validate import validate as _v
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = _v(instance, schema)
    if errors:
        for e in errors[:5]:
            print(f"  schema error: {e.get('path')} -> {e.get('message')}", file=sys.stderr)
        return False
    return True


# ──────────────────────────────────────────────────────────────────────────
# Live render mode
# ──────────────────────────────────────────────────────────────────────────

def _live_render(args: list[str]) -> int:
    """Build the per-ad vision prompts for an existing ResearchCorpus and
    print them. Does NOT call any LLM — Phase A vision lives in the agent
    per D-040.

    Args
    ----
    --corpus PATH        Path to ResearchCorpus.json (required)
    --cycle ID           Cycle ID for output (default = corpus.cycle_id)
    --max-ads N          Cap how many ads to render prompts for (default: 5)
    --aggregate JSON     If passed, read extractions JSON from this file
                          and write CompetitiveRecon.json next to it
    --business POS       Business positioning hint for the prompt
    --voice VOICE        Business voice hint for the prompt
    """
    opts: dict = {
        "corpus": None,
        "cycle": None,
        "max_ads": 5,
        "aggregate": None,
        "business": "(not provided)",
        "voice": "(not provided)",
    }
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--corpus" and i + 1 < len(args):
            opts["corpus"] = args[i + 1]; i += 2; continue
        if a == "--cycle" and i + 1 < len(args):
            opts["cycle"] = args[i + 1]; i += 2; continue
        if a == "--max-ads" and i + 1 < len(args):
            opts["max_ads"] = int(args[i + 1]); i += 2; continue
        if a == "--aggregate" and i + 1 < len(args):
            opts["aggregate"] = args[i + 1]; i += 2; continue
        if a == "--business" and i + 1 < len(args):
            opts["business"] = args[i + 1]; i += 2; continue
        if a == "--voice" and i + 1 < len(args):
            opts["voice"] = args[i + 1]; i += 2; continue
        print(f"unknown arg: {a}", file=sys.stderr)
        return 2

    if not opts["corpus"]:
        print("--corpus PATH is required in render mode", file=sys.stderr)
        return 2

    corpus_path = Path(opts["corpus"])
    if not corpus_path.exists():
        print(f"corpus not found: {corpus_path}", file=sys.stderr)
        return 2

    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    cycle_id = opts["cycle"] or corpus.get("cycle_id") or "unknown-cycle"
    business_id = corpus.get("business_id") or "unknown-business"

    ads = corpus.get("ads_library_snapshot", [])[: opts["max_ads"]]
    print(f"# render mode — {len(ads)} prompts (capped at {opts['max_ads']})")
    print(f"# business_id={business_id} cycle_id={cycle_id}")
    print()
    for i, ad in enumerate(ads, 1):
        print(f"\n══════════════ AD {i}/{len(ads)} — {ad.get('ad_archive_id')} ══════════════")
        prompt = prompt_for_ad(
            ad,
            business_id=business_id,
            cycle_id=cycle_id,
            business_positioning=opts["business"],
            business_voice=opts["voice"],
        )
        print(prompt)

    if opts["aggregate"]:
        agg_path = Path(opts["aggregate"])
        if not agg_path.exists():
            print(f"\n--aggregate path not found: {agg_path}", file=sys.stderr)
            return 2
        extractions_data = json.loads(agg_path.read_text(encoding="utf-8"))
        if isinstance(extractions_data, dict) and "extractions" in extractions_data:
            extractions = extractions_data["extractions"]
        elif isinstance(extractions_data, list):
            extractions = extractions_data
        else:
            print(f"\n--aggregate file must be a list or {{extractions:[...]}}, got {type(extractions_data).__name__}", file=sys.stderr)
            return 2

        recon = build_recon(
            extractions,
            business_id=business_id,
            cycle_id=cycle_id,
            window_end=corpus.get("scraped_at") or "2026-05-14T00:00:00+00:00",
        )
        out_path = agg_path.parent / "CompetitiveRecon.json"
        out_path.write_text(json.dumps(recon, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n# wrote {out_path} ({len(extractions)} extractions → 1 recon)")
    return 0


# ──────────────────────────────────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────────────────────────────────

_TESTS = [
    ("build_recon_shape_valid", _t1_build_recon_shape_valid),
    ("prevalence_math", _t2_prevalence_math),
    ("anti_pattern_floor", _t3_anti_pattern_floor),
    ("parse_extraction_response", _t4_parse_extraction_response),
    ("empty_input", _t5_empty_input),
    ("prompt_renders", _t6_prompt_renders),
    ("longevity_bucket_boundaries", _t7_longevity_bucket),
    ("cost_accumulator_cap", _t8_cost_accumulator_cap),
]


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[1] == "render":
        return _live_render(argv[2:])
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
