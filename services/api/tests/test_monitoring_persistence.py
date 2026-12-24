"""Stored window summaries must keep every field the alert policy reads, or the API's alerts differ from core's."""

from __future__ import annotations

import numpy as np
import pandas as pd
from sentinel_api.services.monitoring import window_summary
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.monitoring.engine import window_metrics
from sentinel_core.monitoring.policy import _label_shift


def _window(rng: np.random.Generator, n: int, rate: float) -> pd.DataFrame:
    label = (rng.random(n) < rate).astype(int)
    score = np.clip(np.where(label == 1, 0.6, 0.2) + rng.normal(0, 0.15, n), 0, 1)
    return pd.DataFrame(
        {
            "label": label,
            "score": score,
            "decision": (score >= 0.4).astype(int),
            "segment": rng.choice(["a", "b"], n),
            "model_version": "m1",
            "pipeline_version": "p1",
        }
    )


def test_stored_window_gives_the_same_label_shift_evidence_as_core() -> None:
    cfg = MonitoringConfig()
    rng = np.random.default_rng(7)
    raw = window_metrics(_window(rng, 600, 0.03), cfg, "segment")
    raw.update(start="2013-03-02T00:00:00+00:00", end="2013-03-03T00:00:00+00:00")
    ref = {"*": {"k": 1900, "n": 10000, "mean_score_pos": 0.6, "sd_score_pos": 0.15}}
    cp = {"trailing": {"reference_prevalence": ref}}

    from_core = _label_shift(cp, [raw], cfg)
    from_store = _label_shift(cp, [window_summary(raw)], cfg)

    assert "label_shift:*" in from_core
    assert from_core["label_shift:*"]["evidence"]["mean_score_pos"] is not None
    assert from_store == from_core
