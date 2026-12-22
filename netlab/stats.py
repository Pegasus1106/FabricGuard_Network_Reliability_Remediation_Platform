"""Summary statistics for experiment results.

Percentiles use the nearest-rank method: the p-th percentile of n sorted
observations is the value at 1-based rank ceil(p/100 * n). With n = 10,
p95 is the 10th value, i.e. equal to the worst case. That is intentional and
documented: 10 trials cannot support a finer p95 estimate.
"""
from __future__ import annotations

import math
import statistics
from typing import Iterable


def nearest_rank(values: Iterable[float], p: float) -> float | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if not 0 < p <= 100:
        raise ValueError("p must be in (0, 100]")
    rank = max(1, math.ceil(p / 100 * len(vals)))
    return vals[rank - 1]


def describe(values: Iterable[float | None]) -> dict:
    raw = list(values)
    vals = [v for v in raw if v is not None]
    if not vals:
        return {"n": 0, "n_missing": len(raw), "median": None, "p95": None, "max": None, "min": None}
    return {
        "n": len(vals),
        "n_missing": len(raw) - len(vals),
        "min": round(min(vals), 3),
        "median": round(statistics.median(vals), 3),
        "p95": round(nearest_rank(vals, 95), 3),
        "max": round(max(vals), 3),
    }
