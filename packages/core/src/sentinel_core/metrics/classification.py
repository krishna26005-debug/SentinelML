"""Binary classification metrics with explicit undefined states.

Every metric is returned as ``{"value": float | None, "reason": str | None, ...}``.
``None`` always carries a machine-readable reason. Definitions: docs/metrics.md.

* precision = TP / (TP + FP)          undefined when no predicted positives
* recall    = TP / (TP + FN)          undefined when no actual positives
* fpr       = FP / (FP + TN)          undefined when no actual negatives
* average_precision (AP) = sum_n (R_n - R_{n-1}) P_n   (step-wise, sklearn convention)
* pr_auc_trapezoid = trapezoidal area under the PR curve (reported separately: it is
  NOT the same as AP and is optimistic on step curves)
* brier = mean((score - y)^2); ece = sum_b |B_b|/n * |mean(y_b) - mean(score_b)| (10 equal-width bins)
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from sklearn.metrics import auc, average_precision_score, precision_recall_curve

Metric = dict[str, Any]


def _m(value: float | None, reason: str | None = None, **extra: Any) -> Metric:
    if value is not None and not math.isfinite(value):
        value, reason = None, reason or "non_finite"
    return {"value": None if value is None else float(value), "reason": reason, **extra}


def wilson_interval(k: int, n: int, z: float = 1.959964) -> tuple[float | None, float | None]:
    if n <= 0:
        return None, None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def confusion(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, int]:
    y_true = np.asarray(y_true).astype(int)
    y_pred = np.asarray(y_pred).astype(int)
    return {
        "tp": int(((y_true == 1) & (y_pred == 1)).sum()),
        "fp": int(((y_true == 0) & (y_pred == 1)).sum()),
        "fn": int(((y_true == 1) & (y_pred == 0)).sum()),
        "tn": int(((y_true == 0) & (y_pred == 0)).sum()),
    }


def ratio_metric(num: int, den: int, undefined_reason: str) -> Metric:
    if den == 0:
        return _m(None, undefined_reason, k=num, n=den, ci_low=None, ci_high=None)
    lo, hi = wilson_interval(num, den)
    return _m(num / den, None, k=num, n=den, ci_low=lo, ci_high=hi)


def threshold_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Metric]:
    c = confusion(y_true, y_pred)
    prec = ratio_metric(c["tp"], c["tp"] + c["fp"], "no_predicted_positives")
    rec = ratio_metric(c["tp"], c["tp"] + c["fn"], "no_actual_positives")
    fpr = ratio_metric(c["fp"], c["fp"] + c["tn"], "no_actual_negatives")
    if prec["value"] is None or rec["value"] is None:
        f1 = _m(None, prec["reason"] or rec["reason"])
    elif prec["value"] + rec["value"] == 0:
        f1 = _m(0.0)
    else:
        f1 = _m(2 * prec["value"] * rec["value"] / (prec["value"] + rec["value"]))
    return {"precision": prec, "recall": rec, "fpr": fpr, "f1": f1, "confusion": c}  # type: ignore[dict-item]


def ranking_metrics(y_true: np.ndarray, scores: np.ndarray) -> dict[str, Metric]:
    y_true = np.asarray(y_true).astype(int)
    scores = np.asarray(scores, float)
    n_pos = int(y_true.sum())
    if len(y_true) == 0:
        return {"average_precision": _m(None, "empty"), "pr_auc_trapezoid": _m(None, "empty")}
    if n_pos == 0:
        return {
            "average_precision": _m(None, "no_actual_positives"),
            "pr_auc_trapezoid": _m(None, "no_actual_positives"),
        }
    ap = float(average_precision_score(y_true, scores))
    p, r, _ = precision_recall_curve(y_true, scores)
    trap = float(auc(r, p))
    return {
        "average_precision": _m(ap, None, n=len(y_true), positives=n_pos, prevalence=n_pos / len(y_true)),
        "pr_auc_trapezoid": _m(trap, None, n=len(y_true), positives=n_pos),
    }


def calibration_metrics(y_true: np.ndarray, scores: np.ndarray, bins: int = 10) -> dict[str, Metric]:
    y_true = np.asarray(y_true).astype(float)
    scores = np.asarray(scores, float)
    n = len(y_true)
    if n == 0:
        return {"brier": _m(None, "empty"), "ece": _m(None, "empty")}
    brier = float(np.mean((scores - y_true) ** 2))
    edges = np.linspace(0.0, 1.0, bins + 1)
    idx = np.clip(np.digitize(scores, edges[1:-1]), 0, bins - 1)
    ece = 0.0
    for b in range(bins):
        sel = idx == b
        if sel.any():
            ece += sel.sum() / n * abs(y_true[sel].mean() - scores[sel].mean())
    return {"brier": _m(brier, None, n=n), "ece": _m(ece, None, n=n, bins=bins)}


def classification_report(y_true: np.ndarray, scores: np.ndarray, threshold: float) -> dict[str, Any]:
    y_true = np.asarray(y_true).astype(int)
    scores = np.asarray(scores, float)
    pred = (scores >= threshold).astype(int)
    out: dict[str, Any] = {"n": len(y_true), "positives": int(y_true.sum()), "threshold": float(threshold)}
    out.update(threshold_metrics(y_true, pred))
    out.update(ranking_metrics(y_true, scores))
    out.update(calibration_metrics(y_true, scores))
    return out


def observed_cohort_metrics(
    y_true_or_nan: np.ndarray, y_pred: np.ndarray, scores: np.ndarray | None = None
) -> dict[str, Any]:
    """Metrics on the *labelled* part of a prediction cohort.

    ``y_true_or_nan`` holds the label where it has arrived and NaN otherwise.
    Coverage = labelled / predictions. Raw values are returned unmasked; apply
    :func:`apply_maturity_policy` before presenting them.
    """
    y = np.asarray(y_true_or_nan, float)
    pred = np.asarray(y_pred).astype(int)
    labelled = ~np.isnan(y)
    n, n_lab = len(y), int(labelled.sum())
    yl = y[labelled].astype(int)
    out: dict[str, Any] = {
        "n_predictions": n,
        "n_labelled": n_lab,
        "coverage": _m(n_lab / n if n else None, None if n else "no_predictions", k=n_lab, n=n),
        "positives": int(yl.sum()),
        "predicted_positive_rate": _m(pred.mean() if n else None, None if n else "no_predictions"),
    }
    out.update(threshold_metrics(yl, pred[labelled]))
    if scores is not None:
        out.update(ranking_metrics(yl, np.asarray(scores, float)[labelled]))
    return out


MASKABLE = ("precision", "recall", "fpr", "f1", "average_precision", "pr_auc_trapezoid")


def apply_maturity_policy(
    raw: dict[str, Any], min_coverage: float, min_positives: int, min_labelled: int = 1
) -> dict[str, Any]:
    """Suppress immature metrics. Raw values move to ``raw_value``; ``value`` becomes
    None with reason ``immature_*``. The policy is versioned with the monitoring config."""
    out = dict(raw)
    cov = (raw.get("coverage") or {}).get("value")
    reason = None
    if raw.get("n_labelled", 0) < min_labelled:
        reason = "no_labels"
    elif cov is None or cov < min_coverage:
        reason = "immature_coverage"
    elif raw.get("positives", 0) < min_positives:
        reason = "insufficient_positives"
    for key in MASKABLE:
        if key in out and isinstance(out[key], dict):
            m = dict(out[key])
            m["raw_value"] = m.get("value")
            if reason is not None:
                m["value"] = None
                m["reason"] = m.get("reason") or reason
                if m["raw_value"] is not None:
                    m["reason"] = reason
            out[key] = m
    out["maturity"] = {
        "mature": reason is None,
        "reason": reason,
        "min_coverage": min_coverage,
        "min_positives": min_positives,
    }
    return out
