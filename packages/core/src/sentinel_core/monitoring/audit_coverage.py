"""Is the outcome audit big enough to be read per segment?

The label_disagreement rule reads a scope only once it holds ``audit_min_n`` audit/primary pairs in the audit
window. A segment that is small, or rarely audited, can stay below that for the whole incident; its label
problems are then never flagged (docs/detection.md, "Audit coverage"). This module reports those segments and
how much larger their audit would need to be. It is advice for whoever runs the audit, not an alert, and it
changes no detector.

The pair count in a window is treated as Poisson with mean equal to the count observed now. ``factor`` is the
multiple of the current audit rate for that segment at which the count reaches ``min_n`` with probability
``confidence``.
"""

from __future__ import annotations

from typing import Any

from scipy.optimize import brentq
from scipy.stats import poisson


def poisson_mean_for(min_n: int, confidence: float) -> float:
    """Smallest Poisson mean m with P(N >= min_n) >= confidence."""
    if min_n <= 0:
        return 0.0
    return float(brentq(lambda m: poisson.sf(min_n - 1, m) - confidence, 1e-9, 10.0 * min_n + 100.0))


def audit_shortfall(audit: dict[str, Any] | None, confidence: float = 0.9) -> list[dict[str, Any]]:
    """Segments of a checkpoint's ``trailing["audit"]`` with fewer than ``min_n`` pairs, smallest first.

    Each entry: segment, n (pairs now), min_n, and factor (None when n is 0: no rate to scale)."""
    if not audit:
        return []
    min_n = int(audit["min_n"])
    need = poisson_mean_for(min_n, confidence)
    out = []
    for seg, v in audit.get("segments", {}).items():
        n = int(v["n"])
        if n < min_n:
            out.append({"segment": str(seg), "n": n, "min_n": min_n, "factor": need / n if n else None})
    return sorted(out, key=lambda e: (e["n"], e["segment"]))
