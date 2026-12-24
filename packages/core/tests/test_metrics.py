import numpy as np
import pytest
from sentinel_core.metrics.classification import (
    apply_maturity_policy,
    calibration_metrics,
    classification_report,
    observed_cohort_metrics,
    ranking_metrics,
    threshold_metrics,
    wilson_interval,
)


def test_arithmetic_fixture_full_cohort():
    # Independent hand calculation: TP=1 (idx0), FN=1 (idx1), FP=1 (idx2), TN=1 (idx3)
    y = np.array([1, 1, 0, 0])
    pred = np.array([1, 0, 1, 0])
    m = threshold_metrics(y, pred)
    assert m["confusion"] == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}
    assert m["precision"]["value"] == pytest.approx(0.5)
    assert m["recall"]["value"] == pytest.approx(0.5)


def test_arithmetic_fixture_partial_labels_raw():
    # Only the first two labels have arrived.
    y = np.array([1, 1, np.nan, np.nan])
    pred = np.array([1, 0, 1, 0])
    m = observed_cohort_metrics(y, pred)
    assert m["coverage"]["value"] == pytest.approx(0.5)
    assert m["precision"]["value"] == pytest.approx(1.0)  # TP=1, FP=0 among labelled
    assert m["recall"]["value"] == pytest.approx(0.5)


def test_arithmetic_fixture_partial_labels_masked_by_policy():
    y = np.array([1, 1, np.nan, np.nan])
    pred = np.array([1, 0, 1, 0])
    raw = observed_cohort_metrics(y, pred)
    masked = apply_maturity_policy(raw, min_coverage=0.6, min_positives=1)
    assert masked["precision"]["value"] is None
    assert masked["precision"]["raw_value"] == pytest.approx(1.0)
    assert masked["precision"]["reason"] == "immature_coverage"
    assert masked["maturity"]["mature"] is False
    ok = apply_maturity_policy(raw, min_coverage=0.5, min_positives=2)
    assert ok["recall"]["value"] == pytest.approx(0.5)
    few = apply_maturity_policy(raw, min_coverage=0.5, min_positives=3)
    assert few["recall"]["value"] is None and few["recall"]["reason"] == "insufficient_positives"


def test_undefined_metrics_return_reason():
    m = threshold_metrics(np.array([0, 0]), np.array([0, 0]))
    assert m["precision"]["value"] is None and m["precision"]["reason"] == "no_predicted_positives"
    assert m["recall"]["value"] is None and m["recall"]["reason"] == "no_actual_positives"
    r = ranking_metrics(np.array([0, 0, 0]), np.array([0.1, 0.2, 0.3]))
    assert r["average_precision"]["value"] is None
    empty = observed_cohort_metrics(np.array([]), np.array([]))
    assert empty["coverage"]["value"] is None and empty["coverage"]["reason"] == "no_predictions"


def test_no_labels_policy():
    raw = observed_cohort_metrics(np.array([np.nan, np.nan]), np.array([1, 0]))
    masked = apply_maturity_policy(raw, 0.5, 1)
    assert masked["maturity"]["reason"] == "no_labels"


def test_average_precision_differs_from_trapezoid():
    y = np.array([1, 0, 1, 0, 0, 1, 0, 0])
    s = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2])
    r = ranking_metrics(y, s)
    # AP by hand: precision at each positive: 1/1, 2/3, 3/6 -> mean = (1 + 0.6667 + 0.5)/3
    assert r["average_precision"]["value"] == pytest.approx((1 + 2 / 3 + 0.5) / 3)
    assert r["pr_auc_trapezoid"]["value"] != pytest.approx(r["average_precision"]["value"])


def test_wilson_interval_known_value():
    lo, hi = wilson_interval(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-3) and hi == pytest.approx(0.7634, abs=1e-3)
    assert wilson_interval(0, 0) == (None, None)


def test_calibration_perfect_and_brier():
    y = np.array([0, 1, 0, 1])
    s = np.array([0.0, 1.0, 0.0, 1.0])
    c = calibration_metrics(y, s)
    assert c["brier"]["value"] == 0.0 and c["ece"]["value"] == 0.0
    rep = classification_report(y, np.array([0.2, 0.8, 0.4, 0.6]), 0.5)
    assert rep["brier"]["value"] == pytest.approx((0.04 + 0.04 + 0.16 + 0.16) / 4)
