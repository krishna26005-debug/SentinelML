"""Baselines compared against SentinelML in ``scripts/bench.py``.

Both baselines see exactly the replayed stream SentinelML sees (same predictions, same
label arrival times) and never read generator truth; scoring against truth happens in
``sentinel_core.evaluation`` afterwards.

* ``fixed_threshold_alerts``: the common rule-of-thumb monitor. On the trailing window at
  each checkpoint it alerts when any model input has PSI > ``psi_limit`` against the
  reference (10 frozen quantile bins; category frequencies for categorical inputs), or
  when the labelled false-positive rate exceeds the reference FPR by more than
  ``fpr_margin`` with at least ``min_labelled`` labelled negatives. No maturity rule, no
  confidence bound, no multiple-testing correction. An alert fires when a condition
  becomes true; it fires again if the condition clears and returns.
* ``periodic_retrain_scores``: retrain the logistic model every ``every_events`` events
  on the most recent ``train_events`` rows whose labels have arrived by the retrain time
  (the same fitting code as the ``retrain_recent`` candidate), and score each forward row
  with the model in service at its event time.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sentinel_core.drift.stats import frozen_bins, psi
from sentinel_core.model.train import CATEGORICAL, MODEL_INPUTS
from sentinel_core.monitoring.engine import Reference, visible
from sentinel_core.repair.candidates import (
    Candidate,
    RecoveryPolicy,
    _ap,
    block_bootstrap_delta,
    build_candidates,
)

PSI_EPS = 1e-4


def _value(m: Any) -> float | None:
    v = m.get("value") if isinstance(m, dict) else m
    return None if v is None else float(v)


def categorical_psi(ref: pd.Series, cur: pd.Series) -> float | None:
    if len(ref) == 0 or len(cur) == 0:
        return None
    cats = sorted(set(ref.astype(str)) | set(cur.astype(str)))
    pr = ref.astype(str).value_counts(normalize=True).reindex(cats, fill_value=0).to_numpy()
    pc = cur.astype(str).value_counts(normalize=True).reindex(cats, fill_value=0).to_numpy()
    pr, pc = np.clip(pr, PSI_EPS, None), np.clip(pc, PSI_EPS, None)
    return float(np.sum((pc - pr) * np.log(pc / pr)))


def fixed_threshold_alerts(
    preds: pd.DataFrame,
    labels: pd.DataFrame,
    ref: Reference,
    times: list[pd.Timestamp],
    window_seconds: int,
    model_inputs: list[str] | None = None,
    psi_limit: float = 0.2,
    fpr_margin: float = 0.05,
    min_labelled: int = 50,
) -> list[dict[str, Any]]:
    inputs = model_inputs or MODEL_INPUTS
    edges = {f: frozen_bins(ref.features[f]) for f in inputs if f not in CATEGORICAL}
    ref_fpr = _value(ref.metrics["fpr"])
    active: dict[str, bool] = {}
    alerts: list[dict[str, Any]] = []
    for t in times:
        data = visible(preds, labels, t.to_pydatetime())
        trailing = data[data["event_time"] > t - pd.Timedelta(seconds=window_seconds)]
        conds: dict[str, tuple[bool, dict[str, Any]]] = {}
        for f in inputs:
            val = (
                categorical_psi(ref.features[f], trailing[f])
                if f in CATEGORICAL
                else psi(ref.features[f], trailing[f], edges[f])
            )
            conds[f"psi:{f}"] = (val is not None and val > psi_limit, {"psi": val, "feature": f})
        neg = trailing[trailing["label"] == 0]
        if len(neg) >= min_labelled and ref_fpr is not None:
            fpr = float((neg["decision"] == 1).mean())
            conds["fpr"] = (fpr > ref_fpr + fpr_margin, {"fpr": fpr, "reference": ref_fpr, "n": len(neg)})
        else:
            conds["fpr"] = (False, {"n": len(neg)})
        for key, (on, ev) in conds.items():
            if on and not active.get(key, False):
                alerts.append(
                    {
                        "key": f"fixed:{key}:{t.isoformat()}",
                        "type": "psi" if key.startswith("psi:") else "performance",
                        "first_seen": t.isoformat(),
                        "evidence": ev,
                    }
                )
            active[key] = on
    return alerts


def periodic_retrain_scores(
    joined: pd.DataFrame,
    forward: pd.DataFrame,
    origin: pd.Timestamp,
    event_interval_s: int,
    serving: Candidate,
    policy: RecoveryPolicy,
    seed: int,
    every_events: int = 2000,
    train_events: int = 3000,
) -> dict[str, Any]:
    """Scores of the periodic-retraining strategy on ``forward`` rows (time-ordered)."""
    every = pd.Timedelta(seconds=every_events * event_interval_s)
    ticks = ((forward["event_time"] - origin) // every).astype(int)
    scores = np.empty(len(forward))
    models = []
    pos = np.arange(len(forward))
    for k in sorted(ticks.unique()):
        tick_time = origin + k * every
        lab = joined[(joined["arrived_at"] <= tick_time) & joined["label"].notna()]
        lab = lab[lab["event_time"] <= tick_time].sort_values("event_time").iloc[-train_events:]
        cands = build_candidates(
            {"train": lab, "val": lab.iloc[:0]},
            serving.spec,
            serving.estimator,
            serving.features,
            serving.threshold,
            None,
            policy,
            seed,
        )
        c = next(x for x in cands if x.kind == "retrain_recent")
        if c.abstained or k == 0:
            c = serving  # nothing to retrain on yet: keep serving the incumbent
        mask = (ticks == k).to_numpy()
        scores[pos[mask]] = c.score(forward.iloc[pos[mask]])[0]
        models.append(
            {
                "retrained_at": tick_time.isoformat(),
                "kind": c.kind,
                "train_rows": len(lab),
                "abstained": c.abstained if c is not serving else None,
                "forward_rows": int(mask.sum()),
            }
        )
    return {"scores": scores, "models": models}


def compare_on_forward(
    y: np.ndarray, base: np.ndarray, other: np.ndarray, policy: RecoveryPolicy, seed: int
) -> dict[str, Any]:
    d = block_bootstrap_delta(y, base, other, _ap, policy.block_size, policy.bootstrap_reps, seed)
    return {"ap_no_change": _ap(y, base), "ap": _ap(y, other), **d}


__all__ = [
    "compare_on_forward",
    "fixed_threshold_alerts",
    "periodic_retrain_scores",
]
