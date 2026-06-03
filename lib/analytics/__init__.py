"""lib/analytics/ — Analytics agent (#7) helpers.

Stdlib-only. Pure offline. Matches the zero-dep precedent set by
lib/compliance_lint/, lib/orchestrator/, and lib/meta_cli/.

Public API
----------
rollup_by_axis(performance_rows, scope, window_end, top_quartile_metric='cpa')
    -> list[CreativeLearning surfaced entries]
    D-008 + D-021 cross-campaign rollup. Drops entries with sample_size < 3
    (the D-021 floor) and returns the surfaced[] payload the Analytics agent
    writes to marketing.creative_learning.

cusum_detect(cpm_series, threshold=2.0, k=0.5, prior_state=None)
    -> {fired, shift_pct, window_start, window_end, state}
    D-016 CPM regime-shift detector. CUSUM over a CPM time series; fires when
    cumulative positive (or negative) drift exceeds threshold * std.

These helpers are language-neutral in semantics — the agent's invocation goes
through the Agent tool, but the helpers can run on a Windows Task Scheduler
host without a Python venv beyond the system installation.
"""

from .rollup import rollup_by_axis  # noqa: F401
from .cusum import cusum_detect  # noqa: F401
