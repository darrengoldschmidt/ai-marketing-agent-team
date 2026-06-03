"""CUSUM regime-shift detector for the Analytics agent's D-016 cpm_regime_shift trigger.

Stdlib-only. Tracks cumulative positive + negative drift over a CPM time series;
fires when either exceeds threshold * series_std.

Public API
----------
cusum_detect(cpm_series, threshold=2.0, k=0.5, prior_state=None)
    -> {fired: bool, shift_pct: float, window_start, window_end, state: dict}

The caller (the orchestrator) reads `marketing.cpm_baselines.cusum_state` for
`prior_state`, runs the detector, and writes the updated `state` back to the
column. When `fired=true`, the orchestrator queues an event_cpm_regime_shift
Analytics run.

Algorithm
---------
Standard tabular CUSUM:

    S+_t = max(0, S+_{t-1} + (x_t - mean) / std - k)
    S-_t = max(0, S-_{t-1} - (x_t - mean) / std - k)

Fires when S+ > threshold OR S- > threshold. Default k=0.5 (slack parameter),
threshold=2.0 (standard "out of control" threshold). The CPM series is
typically a 14d / 30d / 90d rolling-window mean — the prior_state carries the
mean + std of the prior window, which is what (x_t - mean) / std is normalized
against.

The `state` returned matches the JSONB shape stored on cpm_baselines.cusum_state:
{positive_drift, negative_drift, last_observation, threshold, fired_at, reset_after_fire}.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timezone
from typing import Any


def cusum_detect(
    cpm_series: list[float],
    *,
    threshold: float = 2.0,
    k: float = 0.5,
    prior_state: dict[str, Any] | None = None,
    series_start: str | None = None,
    series_end: str | None = None,
) -> dict[str, Any]:
    """Run the CUSUM detector over `cpm_series`.

    Parameters
    ----------
    cpm_series
        Ordered list of CPM observations (numeric, oldest first). Length >= 3
        required for a meaningful std; length < 3 returns fired=False with
        notes.
    threshold
        Out-of-control threshold in std units. Default 2.0.
    k
        Slack parameter in std units. Default 0.5. Higher k = less sensitive.
    prior_state
        Optional state dict carried forward from the previous detect call. When
        present, positive_drift / negative_drift are seeded from it. When None,
        starts from zero.
    series_start / series_end
        Optional ISO-8601 timestamps for the series window — passed through to
        the result for downstream `event_cpm_regime_shift` provenance.

    Returns
    -------
    dict
        {
          "fired": bool,
          "shift_pct": float,   # signed % change last_obs vs series mean
          "window_start": str | None,
          "window_end": str | None,
          "state": {
            "positive_drift": float,
            "negative_drift": float,
            "last_observation": float,
            "threshold": float,
            "fired_at": str | None,   # ISO-8601 when fired this call; null otherwise
            "reset_after_fire": bool, # default true — reset drifts on fire
          },
        }
    """
    # Edge case: not enough data for a useful std.
    if len(cpm_series) < 3:
        return {
            "fired": False,
            "shift_pct": 0.0,
            "window_start": series_start,
            "window_end": series_end,
            "state": (prior_state or {})
            | {
                "positive_drift": (prior_state or {}).get("positive_drift", 0.0),
                "negative_drift": (prior_state or {}).get("negative_drift", 0.0),
                "last_observation": cpm_series[-1] if cpm_series else 0.0,
                "threshold": threshold,
                "fired_at": None,
                "reset_after_fire": (prior_state or {}).get("reset_after_fire", True),
                "notes": "insufficient samples (need >= 3)",
            },
        }

    mean = statistics.fmean(cpm_series)
    # Use sample std (n-1) for the conservative estimate. statistics.pstdev would
    # be population std; sample is the conservative choice when the series is a
    # window from a longer process.
    try:
        std = statistics.stdev(cpm_series)
    except statistics.StatisticsError:
        std = 0.0
    if std == 0.0:
        # Degenerate series — no variation. CUSUM cannot fire.
        return {
            "fired": False,
            "shift_pct": 0.0,
            "window_start": series_start,
            "window_end": series_end,
            "state": {
                "positive_drift": 0.0,
                "negative_drift": 0.0,
                "last_observation": cpm_series[-1],
                "threshold": threshold,
                "fired_at": None,
                "reset_after_fire": (prior_state or {}).get("reset_after_fire", True),
                "notes": "series std is zero (no variation)",
            },
        }

    pos = (prior_state or {}).get("positive_drift", 0.0)
    neg = (prior_state or {}).get("negative_drift", 0.0)
    reset_after_fire = (prior_state or {}).get("reset_after_fire", True)

    fired = False
    for x in cpm_series:
        z = (x - mean) / std
        pos = max(0.0, pos + z - k)
        neg = max(0.0, neg - z - k)
        if pos > threshold or neg > threshold:
            fired = True
            if reset_after_fire:
                pos = 0.0
                neg = 0.0

    last_obs = cpm_series[-1]
    shift_pct = ((last_obs - mean) / mean) if mean != 0 else 0.0
    fired_at: str | None = None
    if fired:
        fired_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    return {
        "fired": fired,
        "shift_pct": shift_pct,
        "window_start": series_start,
        "window_end": series_end,
        "state": {
            "positive_drift": pos,
            "negative_drift": neg,
            "last_observation": last_obs,
            "threshold": threshold,
            "fired_at": fired_at,
            "reset_after_fire": reset_after_fire,
        },
    }
