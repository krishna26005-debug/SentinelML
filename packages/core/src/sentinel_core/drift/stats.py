"""Distribution-shift statistics. Definitions and caveats: docs/metrics.md.

* Numeric: two-sample KS statistic and p-value (scipy, ``method='auto'``), and the
  1-Wasserstein distance in the feature's own units. ``wasserstein_norm`` divides
  by the reference IQR (falls back to std, then to 1) to give a unit-free effect size.
* Categorical: Jensen–Shannon divergence, log base 2 (range [0, 1]), computed on the
  union of reference and current categories (missing counts as its own category).
* PSI on frozen reference quantile bins with epsilon smoothing (1e-4) of proportions.

Small samples, constants, ties and all-null inputs return ``value=None`` with a reason.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats
from scipy.spatial.distance import jensenshannon

MIN_N = 30
PSI_EPS = 1e-4


def _clean(x: Any) -> tuple[np.ndarray, int, int]:
    arr = pd.to_numeric(pd.Series(x), errors="coerce").to_numpy(float)
    finite = np.isfinite(arr)
    return arr[finite], len(arr), int((~finite).sum())


def numeric_drift(ref: Any, cur: Any, min_n: int = MIN_N) -> dict[str, Any]:
    r, n_r, miss_r = _clean(ref)
    c, n_c, miss_c = _clean(cur)
    out: dict[str, Any] = {
        "type": "numeric",
        "n_ref": len(r),
        "n_cur": len(c),
        "missing_ref": miss_r / n_r if n_r else None,
        "missing_cur": miss_c / n_c if n_c else None,
        "ks": None,
        "ks_pvalue": None,
        "wasserstein": None,
        "wasserstein_norm": None,
        "reason": None,
    }
    if n_c == 0:
        out["reason"] = "empty_window"
        return out
    if len(r) == 0 or len(c) == 0:
        out["reason"] = "all_null"
        return out
    if len(r) < min_n or len(c) < min_n:
        out["reason"] = "insufficient_samples"
        return out
    w = float(stats.wasserstein_distance(r, c))
    q75, q25 = np.percentile(r, [75, 25])
    scale = float(q75 - q25) or float(np.std(r)) or 1.0
    out["wasserstein"] = w
    out["wasserstein_norm"] = w / scale
    out["ref_scale"] = scale
    out["median_ref"] = float(np.median(r))
    out["median_cur"] = float(np.median(c))
    if np.ptp(r) == 0 and np.ptp(c) == 0:
        out["ks"] = 0.0 if r[0] == c[0] else 1.0
        out["ks_pvalue"] = None
        out["reason"] = "constant_input"
        return out
    res = stats.ks_2samp(r, c, method="auto")
    out["ks"] = float(res.statistic)
    out["ks_pvalue"] = float(res.pvalue)
    # ties: KS p-values are conservative with heavy ties (documented)
    out["tie_fraction_cur"] = 1.0 - len(np.unique(c)) / len(c)
    return out


def categorical_drift(ref: Any, cur: Any, min_n: int = MIN_N) -> dict[str, Any]:
    rs = pd.Series(ref).astype(object).where(pd.notna(pd.Series(ref)), "__missing__")
    cs = pd.Series(cur).astype(object).where(pd.notna(pd.Series(cur)), "__missing__")
    cats = sorted(set(rs.unique()) | set(cs.unique()), key=str)
    rc = rs.value_counts().reindex(cats, fill_value=0)
    cc = cs.value_counts().reindex(cats, fill_value=0)
    out: dict[str, Any] = {
        "type": "categorical",
        "n_ref": int(rc.sum()),
        "n_cur": int(cc.sum()),
        "categories": [str(c) for c in cats],
        "ref_counts": [int(v) for v in rc],
        "cur_counts": [int(v) for v in cc],
        "unseen": [str(c) for c in cats if rc[c] == 0 and cc[c] > 0],
        "jsd": None,
        "chi2_pvalue": None,
        "missing_ref": float((rs == "__missing__").mean()) if len(rs) else None,
        "missing_cur": float((cs == "__missing__").mean()) if len(cs) else None,
        "reason": None,
    }
    if out["n_cur"] == 0:
        out["reason"] = "empty_window"
        return out
    if out["n_ref"] < min_n or out["n_cur"] < min_n:
        out["reason"] = "insufficient_samples"
        return out
    p = rc.to_numpy(float) / rc.sum()
    q = cc.to_numpy(float) / cc.sum()
    out["jsd"] = float(jensenshannon(p, q, base=2) ** 2)
    if len(cats) > 1:
        table = np.vstack([rc.to_numpy(), cc.to_numpy()])
        table = table[:, table.sum(0) > 0]
        if table.shape[1] > 1:
            out["chi2_pvalue"] = float(stats.chi2_contingency(table)[1])
    return out


def frozen_bins(ref: Any, n_bins: int = 10) -> np.ndarray:
    r, _, _ = _clean(ref)
    if len(r) == 0:
        return np.array([-np.inf, np.inf])
    qs = np.unique(np.quantile(r, np.linspace(0, 1, n_bins + 1)[1:-1]))
    return np.concatenate([[-np.inf], qs, [np.inf]])


def psi(ref: Any, cur: Any, edges: np.ndarray) -> float | None:
    r, _, _ = _clean(ref)
    c, _, _ = _clean(cur)
    if len(r) == 0 or len(c) == 0:
        return None
    pr = np.histogram(r, edges)[0] / len(r)
    pc = np.histogram(c, edges)[0] / len(c)
    pr = np.clip(pr, PSI_EPS, None)
    pc = np.clip(pc, PSI_EPS, None)
    val = float(np.sum((pc - pr) * np.log(pc / pr)))
    return val if math.isfinite(val) else None


def benjamini_hochberg(pvalues: list[float | None]) -> list[float | None]:
    """BH-adjusted q-values; None entries are passed through and excluded from m."""
    idx = [i for i, p in enumerate(pvalues) if p is not None]
    m = len(idx)
    out: list[float | None] = [None] * len(pvalues)
    if m == 0:
        return out
    ps = np.array([pvalues[i] for i in idx], float)
    order = np.argsort(ps)
    ranked = ps[order] * m / (np.arange(m) + 1)
    q = np.minimum.accumulate(ranked[::-1])[::-1].clip(0, 1)
    for j, o in enumerate(order):
        out[idx[o]] = float(q[j])
    return out


def histogram_comparison(
    ref: Any, cur: Any, n_bins: int = 24, log_scale: bool | None = None
) -> dict[str, Any]:
    """Identical bin edges for both samples, normalised to proportions, with counts and missingness."""
    r, n_r, miss_r = _clean(ref)
    c, n_c, miss_c = _clean(cur)
    both = np.concatenate([r, c])
    if len(both) == 0:
        return {"edges": [], "ref": [], "cur": [], "reason": "all_null", "n_ref": n_r, "n_cur": n_c}
    if log_scale is None:
        log_scale = bool(both.min() > 0 and np.percentile(both, 99) / max(np.percentile(both, 1), 1e-9) > 50)
    lo, hi = np.percentile(both, [0.5, 99.5]) if len(both) > 50 else (both.min(), both.max())
    if hi <= lo:
        hi = lo + 1.0
    edges = np.geomspace(max(lo, 1e-6), hi, n_bins + 1) if log_scale else np.linspace(lo, hi, n_bins + 1)
    # open the outer bins so no observation is dropped
    rc = np.histogram(np.clip(r, edges[0], edges[-1]), edges)[0]
    cc = np.histogram(np.clip(c, edges[0], edges[-1]), edges)[0]
    return {
        "edges": [float(e) for e in edges],
        "log_scale": log_scale,
        "ref_counts": [int(v) for v in rc],
        "cur_counts": [int(v) for v in cc],
        "ref": [float(v) for v in (rc / max(len(r), 1))],
        "cur": [float(v) for v in (cc / max(len(c), 1))],
        "n_ref": n_r,
        "n_cur": n_c,
        "missing_ref": miss_r,
        "missing_cur": miss_c,
        "note": "outer bins include clipped tails (0.5/99.5 percentile of pooled data)",
    }


def quantile_ratio_signature(ref: Any, cur: Any) -> dict[str, Any] | None:
    """Evidence for a pure multiplicative rescaling (e.g. a unit error).

    If cur ≈ k · ref in distribution, log10 quantile ratios are constant across
    quantiles. Returns the median log10 ratio and its spread (IQR across q10..q90).
    """
    r, _, _ = _clean(ref)
    c, _, _ = _clean(cur)
    r, c = r[r > 0], c[c > 0]
    if len(r) < MIN_N or len(c) < MIN_N:
        return None
    qs = np.linspace(0.1, 0.9, 9)
    lr = np.log10(np.quantile(c, qs)) - np.log10(np.quantile(r, qs))
    return {
        "quantiles": [float(q) for q in qs],
        "log10_ratios": [float(v) for v in lr],
        "median_log10_ratio": float(np.median(lr)),
        "implied_factor": float(10 ** np.median(lr)),
        "ratio_spread": float(np.percentile(lr, 75) - np.percentile(lr, 25)),
        "n_ref": len(r),
        "n_cur": len(c),
    }
