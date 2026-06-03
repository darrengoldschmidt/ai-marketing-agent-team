"""Axis-based rollup helper for the Analytics agent (#7).

D-008 + D-021 cross-campaign rollup. Given a flat list of "performance rows"
(joined per_ad_metrics + creative_attributes entries the orchestrator constructs
in Phase B), groups by (scope, axis_key, axis_value), computes win_rate +
sample_size + bootstrap CI, and DROPS every group with sample_size < 3 (the
D-021 floor).

The caller is responsible for the join — `performance_rows` is already a flat
list. Each row is a dict with these keys (extras ignored):

    {
      "ad_id": str,
      "variant_id": str,
      "hook_id": str | None,
      "intent_filter_id": str | None,
      "matrix_coords": dict | None,
      "attributes": dict,         # creative_attributes.attributes_json — flat object
      "cpa": float | None,        # primary metric (lower = better)
      "roas": float | None,       # secondary metric (higher = better)
    }

The "winner" definition is: row is in the TOP QUARTILE by the chosen metric.
For CPA (lower=better), the top quartile is the LOWEST 25% of values. For
ROAS, the top quartile is the HIGHEST 25%.

Stdlib-only. No numpy / scipy / pandas. Bootstrap CI uses random.sample with
a deterministic seed when one is passed (lets the smoke test be reproducible).
"""

from __future__ import annotations

import math
import random
import statistics
from typing import Any, Callable, Iterable


# ─────────────────────────────────────────────────────────────────────────────
# D-021 sample-size floor
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_SIZE_FLOOR = 3


# ─────────────────────────────────────────────────────────────────────────────
# Top-quartile membership for the "winner" definition
# ─────────────────────────────────────────────────────────────────────────────


def _top_quartile_threshold(values: list[float], *, lower_is_better: bool) -> float | None:
    """Compute the threshold value for top-quartile membership.

    For CPA (lower_is_better=True), returns the 25th percentile — rows AT OR BELOW
    threshold are winners. For ROAS (lower_is_better=False), returns the 75th
    percentile — rows AT OR ABOVE threshold are winners.

    Returns None when fewer than 4 values are present (quartiles ill-defined).
    """
    if len(values) < 4:
        return None
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    if lower_is_better:
        # 25th percentile
        idx = max(0, math.floor(n * 0.25) - 1)
        return sorted_vals[idx]
    # 75th percentile
    idx = min(n - 1, math.ceil(n * 0.75) - 1)
    return sorted_vals[idx]


def _is_winner(row: dict, threshold: float, *, lower_is_better: bool, metric_key: str) -> bool:
    val = row.get(metric_key)
    if val is None:
        return False
    if lower_is_better:
        return val <= threshold
    return val >= threshold


# ─────────────────────────────────────────────────────────────────────────────
# Bootstrap CI on win_rate
# ─────────────────────────────────────────────────────────────────────────────


def _bootstrap_ci(
    winners: int,
    sample_size: int,
    *,
    iterations: int = 1000,
    seed: int | None = None,
) -> dict:
    """Bootstrap percentile CI on win_rate over `iterations` resamples.

    Returns {"low": float, "high": float, "method": "bootstrap_percentile",
             "bootstrap_iterations": int}.
    """
    if sample_size == 0:
        return {
            "low": 0.0,
            "high": 0.0,
            "method": "bootstrap_percentile",
            "bootstrap_iterations": iterations,
        }
    rng = random.Random(seed)
    observations = [1] * winners + [0] * (sample_size - winners)
    win_rates: list[float] = []
    for _ in range(iterations):
        resample = [rng.choice(observations) for _ in range(sample_size)]
        win_rates.append(sum(resample) / sample_size)
    win_rates.sort()
    low_idx = max(0, math.floor(iterations * 0.025) - 1)
    high_idx = min(iterations - 1, math.ceil(iterations * 0.975) - 1)
    return {
        "low": win_rates[low_idx],
        "high": win_rates[high_idx],
        "method": "bootstrap_percentile",
        "bootstrap_iterations": iterations,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Axis-key extractor per scope
# ─────────────────────────────────────────────────────────────────────────────


def _extract_axis_values(
    row: dict,
    scope: str,
) -> Iterable[tuple[str, str]]:
    """Yield (axis_key, axis_value) pairs for a single row under a given scope.

    For scope='attribute', emits one pair per key in row["attributes"].
    For scope='hook', emits ('hook_id', row['hook_id']) when non-null.
    For scope='intent_filter', emits ('intent_filter_id', row['intent_filter_id']) when non-null.
    For scope='matrix_axis', emits one pair per key in row['matrix_coords'] when non-null.
    """
    if scope == "attribute":
        attrs = row.get("attributes") or {}
        if not isinstance(attrs, dict):
            return
        for k, v in attrs.items():
            if v is None or v == "":
                continue
            # Coerce to TEXT — attribute values may be int/float/bool occasionally.
            yield (k, str(v))
    elif scope == "hook":
        hid = row.get("hook_id")
        if hid:
            yield ("hook_id", str(hid))
    elif scope == "intent_filter":
        iid = row.get("intent_filter_id")
        if iid:
            yield ("intent_filter_id", str(iid))
    elif scope == "matrix_axis":
        coords = row.get("matrix_coords") or {}
        if not isinstance(coords, dict):
            return
        for k, v in coords.items():
            if v is None or v == "":
                continue
            yield (k, str(v))
    else:
        raise ValueError(
            f"unknown scope {scope!r}; expected one of "
            "{attribute, hook, intent_filter, matrix_axis}"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────


def rollup_by_axis(
    performance_rows: list[dict],
    scope: str,
    *,
    metric_key: str = "cpa",
    lower_is_better: bool = True,
    bootstrap_iterations: int = 1000,
    bootstrap_seed: int | None = None,
) -> list[dict]:
    """D-008 + D-021 rollup pass.

    Parameters
    ----------
    performance_rows
        Flat list of joined per_ad_metrics + creative_attributes entries.
    scope
        One of {"attribute", "hook", "intent_filter", "matrix_axis"}.
    metric_key
        Which row metric drives the winner definition. Default "cpa"
        (lower_is_better=True). Switch to "roas" + lower_is_better=False for
        revenue-tracking businesses.
    lower_is_better
        See metric_key. CPA is lower-better; ROAS is higher-better.
    bootstrap_iterations
        Number of bootstrap resamples for the CI. Default 1000.
    bootstrap_seed
        Optional integer seed for the random.Random instance — pass an explicit
        value to get reproducible test output; pass None in production for
        non-deterministic bootstraps.

    Returns
    -------
    list[dict]
        Each dict is a CreativeLearning.surfaced[] entry. Sub-floor entries
        (sample_size < 3) are DROPPED — the caller's `notes` line can document
        the drop count.
    """
    # Threshold for top-quartile membership across the WHOLE corpus.
    metric_values = [
        r[metric_key] for r in performance_rows if r.get(metric_key) is not None
    ]
    threshold = _top_quartile_threshold(metric_values, lower_is_better=lower_is_better)
    if threshold is None:
        return []  # cold start — fewer than 4 metric-bearing rows; nothing to surface

    # Group rows by (axis_key, axis_value) under this scope.
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in performance_rows:
        for axis_key, axis_value in _extract_axis_values(row, scope):
            groups.setdefault((axis_key, axis_value), []).append(row)

    surfaced: list[dict] = []
    for (axis_key, axis_value), rows in groups.items():
        sample_size = len(rows)
        if sample_size < SAMPLE_SIZE_FLOOR:
            continue  # D-021 floor — drop sub-floor entries
        winners = sum(
            1
            for r in rows
            if _is_winner(r, threshold, lower_is_better=lower_is_better, metric_key=metric_key)
        )
        win_rate = winners / sample_size if sample_size > 0 else 0.0
        ci = _bootstrap_ci(
            winners,
            sample_size,
            iterations=bootstrap_iterations,
            seed=bootstrap_seed,
        )
        recommendation_text = (
            f"Bias toward {axis_key}={axis_value}; {winners}/{sample_size} "
            f"variants in the top quartile by {metric_key}."
        )
        surfaced.append(
            {
                "scope": scope,
                "axis_key": axis_key,
                "axis_value": axis_value,
                "sample_size": sample_size,
                "win_rate": win_rate,
                "confidence_interval": ci,
                "recommendation_text": recommendation_text,
            }
        )
    return surfaced
