"""Kolmogorov-Smirnov helpers for the simulator's leakage tests (no scipy: a few lines).

Critical values are the asymptotic ones: D_crit = c(alpha) * scale, with
c(alpha) = sqrt(-ln(alpha / 2) / 2).
"""

import bisect
import math
from datetime import datetime


def ks_c(alpha: float) -> float:
    """Asymptotic Kolmogorov-Smirnov constant c(alpha) = sqrt(-ln(alpha/2) / 2)."""
    return math.sqrt(-math.log(alpha / 2) / 2)


def ks_critical(n: int, alpha: float) -> float:
    """One-sample KS critical D: c(alpha) / sqrt(n).

    Ranks are drawn without replacement from a finite population, which makes the true
    spread slightly smaller, so this bound is a little conservative (less likely to fail).
    """
    return ks_c(alpha) / math.sqrt(n)


def ks_statistic(u: list[float]) -> float:
    """Largest gap between the empirical CDF of `u` (values in (0, 1)) and Uniform(0, 1)."""
    u = sorted(u)
    n = len(u)
    return max(max((i + 1) / n - x, x - i / n) for i, x in enumerate(u))


def ks_two_sample(a: list[datetime], b: list[datetime]) -> float:
    """Largest gap between the two empirical CDFs."""
    xa, xb = sorted(a), sorted(b)
    return max(
        abs(bisect.bisect_right(xa, x) / len(xa) - bisect.bisect_right(xb, x) / len(xb))
        for x in xa + xb
    )


def ks_two_sample_critical(n: int, m: int, alpha: float) -> float:
    """Two-sample KS critical D: c(alpha) * sqrt((n + m) / (n * m))."""
    return ks_c(alpha) * math.sqrt((n + m) / (n * m))
