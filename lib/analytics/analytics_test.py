"""Smoke test for lib/analytics/.

Four cases:

    1. rollup_by_axis — clean rollup. Multiple ads with attribute axes;
       sample_size >= 3 entries surface; sub-floor entries drop.
    2. rollup_by_axis — sub-floor-only corpus. Every axis value has sample_size
       < 3 → surfaced[] empty (cold-start path).
    3. cusum_detect — fires above threshold. Series with a clear step-up in
       the second half.
    4. cusum_detect — stays silent below threshold. Stable series with mild
       noise; CUSUM should not fire.

Run via:
    python -m lib.analytics.analytics_test
"""

from __future__ import annotations

import sys

from .rollup import rollup_by_axis, SAMPLE_SIZE_FLOOR
from .cusum import cusum_detect


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────


def _make_row(ad_id: str, cpa: float, attributes: dict, **extras: object) -> dict:
    row = {
        "ad_id": ad_id,
        "variant_id": extras.get("variant_id", f"v_{ad_id}"),
        "hook_id": extras.get("hook_id"),
        "intent_filter_id": extras.get("intent_filter_id"),
        "matrix_coords": extras.get("matrix_coords"),
        "attributes": attributes,
        "cpa": cpa,
        "roas": extras.get("roas"),
    }
    return row


# 8 rows total. color_palette=warm_earth has 5 entries (low CPA — many winners).
# color_palette=cool_blues has 3 entries (high CPA — likely no winners).
# voiceover_tone is mixed (calm 4 / enthusiastic 1 — calm clears floor; enthusiastic drops).
CLEAN_ROLLUP_ROWS: list[dict] = [
    _make_row("a1", 8.0, {"color_palette": "warm_earth", "voiceover_tone": "calm"}),
    _make_row("a2", 9.0, {"color_palette": "warm_earth", "voiceover_tone": "calm"}),
    _make_row("a3", 10.0, {"color_palette": "warm_earth", "voiceover_tone": "calm"}),
    _make_row("a4", 11.0, {"color_palette": "warm_earth", "voiceover_tone": "calm"}),
    _make_row("a5", 30.0, {"color_palette": "warm_earth", "voiceover_tone": "enthusiastic"}),
    _make_row("a6", 28.0, {"color_palette": "cool_blues", "voiceover_tone": "neutral"}),
    _make_row("a7", 27.0, {"color_palette": "cool_blues", "voiceover_tone": "neutral"}),
    _make_row("a8", 29.0, {"color_palette": "cool_blues", "voiceover_tone": "neutral"}),
]


# Only 2 rows — every axis value will be sub-floor.
SUB_FLOOR_ROWS: list[dict] = [
    _make_row("a1", 10.0, {"color_palette": "warm_earth"}),
    _make_row("a2", 12.0, {"color_palette": "warm_earth"}),
]


# CPM series: stable around $8 for 10 obs, then jumps to $14 for 5 obs.
CUSUM_FIRES_SERIES: list[float] = (
    [8.0, 8.2, 7.9, 8.1, 8.0, 8.3, 7.8, 8.0, 8.1, 8.2]
    + [14.0, 14.5, 13.8, 14.2, 14.1]
)


# CPM series: stable around $8 throughout, low noise. CUSUM should not fire.
CUSUM_SILENT_SERIES: list[float] = [
    8.0, 8.1, 7.9, 8.2, 8.0, 7.8, 8.1, 8.0, 7.9, 8.2, 8.0, 8.1,
]


# ─────────────────────────────────────────────────────────────────────────────
# Test runner
# ─────────────────────────────────────────────────────────────────────────────


def _check_clean_rollup() -> bool:
    surfaced = rollup_by_axis(
        CLEAN_ROLLUP_ROWS,
        scope="attribute",
        metric_key="cpa",
        lower_is_better=True,
        bootstrap_iterations=200,
        bootstrap_seed=42,
    )
    # Every surfaced entry must clear the floor.
    for entry in surfaced:
        if entry["sample_size"] < SAMPLE_SIZE_FLOOR:
            print(
                f"BAD  clean_rollup surfaced an entry with sample_size={entry['sample_size']} < {SAMPLE_SIZE_FLOOR}"
            )
            return False
    # color_palette=warm_earth (5 rows) must surface; cool_blues (3 rows) must surface;
    # voiceover_tone=calm (4 rows) must surface; voiceover_tone=enthusiastic (1 row) must NOT;
    # voiceover_tone=neutral (3 rows) must surface.
    keys = {(e["axis_key"], e["axis_value"]) for e in surfaced}
    must_surface = {
        ("color_palette", "warm_earth"),
        ("color_palette", "cool_blues"),
        ("voiceover_tone", "calm"),
        ("voiceover_tone", "neutral"),
    }
    must_drop = {("voiceover_tone", "enthusiastic")}
    missing = must_surface - keys
    leaked = must_drop & keys
    if missing:
        print(f"BAD  clean_rollup missing expected entries: {missing}")
        return False
    if leaked:
        print(f"BAD  clean_rollup leaked sub-floor entries: {leaked}")
        return False
    # warm_earth (4 of 5 rows in the lowest quartile) should have higher win_rate than cool_blues.
    we = next(e for e in surfaced if e["axis_value"] == "warm_earth")
    cb = next(e for e in surfaced if e["axis_value"] == "cool_blues")
    if not (we["win_rate"] > cb["win_rate"]):
        print(
            f"BAD  clean_rollup expected warm_earth win_rate > cool_blues; got "
            f"{we['win_rate']} vs {cb['win_rate']}"
        )
        return False
    print(
        f"OK   clean rollup ({len(surfaced)} surfaced; "
        f"warm_earth.win_rate={we['win_rate']:.2f} > cool_blues.win_rate={cb['win_rate']:.2f}; "
        f"sub-floor enthusiastic dropped)"
    )
    return True


def _check_sub_floor_dropped() -> bool:
    surfaced = rollup_by_axis(
        SUB_FLOOR_ROWS,
        scope="attribute",
        metric_key="cpa",
        lower_is_better=True,
        bootstrap_iterations=100,
        bootstrap_seed=7,
    )
    if surfaced:
        print(
            f"BAD  sub_floor_dropped expected empty surfaced[]; got {len(surfaced)} entries"
        )
        return False
    print("OK   sub-floor-only corpus -> surfaced[]=[] (cold-start path)")
    return True


def _check_cusum_fires() -> bool:
    result = cusum_detect(
        CUSUM_FIRES_SERIES,
        threshold=2.0,
        k=0.5,
        series_start="2026-04-13T00:00:00Z",
        series_end="2026-05-13T00:00:00Z",
    )
    if not result["fired"]:
        print(f"BAD  cusum_fires expected fired=True; got result={result}")
        return False
    if result["shift_pct"] <= 0:
        print(
            f"BAD  cusum_fires expected positive shift_pct; got {result['shift_pct']}"
        )
        return False
    if result["state"]["fired_at"] is None:
        print(f"BAD  cusum_fires expected non-null fired_at on the state")
        return False
    print(
        f"OK   CUSUM fires above threshold (shift_pct={result['shift_pct']:.2f}, "
        f"fired_at={result['state']['fired_at']})"
    )
    return True


def _check_cusum_silent() -> bool:
    result = cusum_detect(
        CUSUM_SILENT_SERIES,
        threshold=2.0,
        k=0.5,
        series_start="2026-04-13T00:00:00Z",
        series_end="2026-05-13T00:00:00Z",
    )
    if result["fired"]:
        print(
            f"BAD  cusum_silent expected fired=False; got result={result}"
        )
        return False
    if result["state"]["fired_at"] is not None:
        print(
            f"BAD  cusum_silent expected fired_at=None on the state; got {result['state']['fired_at']}"
        )
        return False
    print(
        f"OK   CUSUM stays silent below threshold (|shift_pct|={abs(result['shift_pct']):.3f})"
    )
    return True


def main() -> int:
    cases = [
        ("clean rollup (clears D-021 floor on 4 axis values)", _check_clean_rollup),
        ("sub-floor-only corpus (cold-start path)", _check_sub_floor_dropped),
        ("CUSUM fires above threshold", _check_cusum_fires),
        ("CUSUM stays silent below threshold", _check_cusum_silent),
    ]
    results = [check() for _, check in cases]
    passed = sum(results)
    total = len(results)
    print(f"\n{passed}/{total} cases passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
