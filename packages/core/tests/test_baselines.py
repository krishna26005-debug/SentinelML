"""Benchmark baselines: rule-of-thumb monitor behaviour on constructed streams."""

from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sentinel_core.bench.baselines import categorical_psi, fixed_threshold_alerts
from sentinel_core.monitoring.engine import Reference

T0 = pd.Timestamp(datetime(2026, 1, 1, tzinfo=UTC))


def _stream(x: np.ndarray, decision: np.ndarray, label: np.ndarray) -> tuple[pd.DataFrame, pd.DataFrame]:
    n = len(x)
    t = T0 + pd.to_timedelta(np.arange(n) * 36, unit="s")
    preds = pd.DataFrame(
        {
            "prediction_id": [f"p{i}" for i in range(n)],
            "event_time": t,
            "observed_at": t,
            "x": x,
            "decision": decision,
        }
    )
    labels = pd.DataFrame({"prediction_id": preds["prediction_id"], "label": label, "arrived_at": t})
    return preds, labels


def _ref(rng: np.random.Generator) -> Reference:
    return Reference(
        features=pd.DataFrame({"x": rng.normal(size=2000)}),
        scores=np.zeros(2000),
        labels=np.zeros(2000, int),
        threshold=0.5,
        metrics={"fpr": {"value": 0.1}},
    )


def _times(n: int) -> list[pd.Timestamp]:
    return [T0 + pd.Timedelta(seconds=9000 * k) for k in range(1, n * 36 // 9000 + 1)]


def test_no_alerts_on_reference_distribution():
    rng = np.random.default_rng(0)
    n = 3000
    preds, labels = _stream(rng.normal(size=n), (rng.random(n) < 0.1).astype(int), np.zeros(n, int))
    alerts = fixed_threshold_alerts(preds, labels, _ref(rng), _times(n), 36000, ["x"])
    assert alerts == []


def test_shift_fires_once_while_condition_holds_and_again_after_it_returns():
    rng = np.random.default_rng(1)
    n = 6000
    x = rng.normal(size=n)
    x[1000:2500] += 3.0  # shifted, then back to reference
    x[4500:] += 3.0  # shifted again
    preds, labels = _stream(x, np.zeros(n, int), np.zeros(n, int))
    alerts = fixed_threshold_alerts(preds, labels, _ref(rng), _times(n), 9000, ["x"])
    psi_alerts = [a for a in alerts if a["type"] == "psi"]
    assert len(psi_alerts) == 2
    assert all(a["evidence"]["psi"] > 0.2 for a in psi_alerts)


def test_fpr_rule_needs_enough_labelled_negatives():
    rng = np.random.default_rng(2)
    n = 3000
    preds, labels = _stream(rng.normal(size=n), np.ones(n, int), np.zeros(n, int))  # every negative flagged
    alerts = fixed_threshold_alerts(preds, labels, _ref(rng), _times(n), 36000, ["x"], min_labelled=50)
    assert [a["type"] for a in alerts] == ["performance"]
    few = fixed_threshold_alerts(preds, labels, _ref(rng), _times(n), 36000, ["x"], min_labelled=10**6)
    assert few == []


def test_categorical_psi_zero_for_identical_and_positive_for_new_category():
    a = pd.Series(["a", "b"] * 500)
    assert categorical_psi(a, a) == 0.0
    assert categorical_psi(a, pd.Series(["c"] * 100)) > 1.0
    assert categorical_psi(a, pd.Series([], dtype=str)) is None
