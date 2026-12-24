"""Seeded fault injection.

``inject`` forks an impaired stream from the clean replay. Event IDs and event
times are identical in both forks, so every impaired row has a paired control
row. The returned :class:`FaultTruth` is generator truth: it must only be read by
``sentinel_core.evaluation`` (the separate evaluator), never by detection or
diagnosis. ``docs/simulation.md`` lists what each generator changes, including
unintended distribution changes.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from sentinel_core.sim.generator import (
    TRUE_COEF,
    GeneratedData,
    Streams,
    _sigmoid,
    generate_block,
    true_logit,
)

FaultKind = Literal[
    "none",
    "unit_scale",
    "missing_values",
    "harmless_shift",
    "concept_change",
    "prevalence_change",
    "label_noise",
    "delayed_outcomes",
    "schema_violation",
]

# Default injected feature per kind (truth for diagnosis scoring).
FAULT_FEATURE: dict[str, str | None] = {
    "none": None,
    "unit_scale": "amount",
    "missing_values": "merchant_risk",
    "harmless_shift": "ui_latency_ms",
    "concept_change": None,
    "prevalence_change": None,
    "label_noise": None,
    "delayed_outcomes": None,
    "schema_violation": "channel",
}

FAULT_CAUSE: dict[str, str] = {
    "none": "none",
    "unit_scale": "unit_mismatch",
    "missing_values": "missing_data",
    "harmless_shift": "harmless_input_shift",
    "concept_change": "concept_drift",
    "prevalence_change": "prevalence_shift",
    "label_noise": "label_quality",
    "delayed_outcomes": "label_delay",
    "schema_violation": "schema_change",
}


class FaultSpec(BaseModel):
    kind: FaultKind = "unit_scale"
    onset_event: int = 3001
    duration_events: int = 5000
    segment: str | None = "src_c"
    severity: float | None = None  # kind-specific; None means the documented default
    ramp_events: int = 0  # 0 = abrupt; >0 = linear ramp of the affected fraction
    unit_field_reflects_fault: bool = True  # unit_scale only

    def end_event(self) -> int:
        return self.onset_event + self.duration_events  # exclusive


DEFAULT_SEVERITY = {
    "unit_scale": 100.0,  # multiplier on reported amount
    "missing_values": 0.6,  # null rate
    "harmless_shift": 3.0,  # multiplier on ui_latency_ms
    "concept_change": 1.0,  # strength of the conditional change (0..1)
    "prevalence_change": 3.0,  # multiplier on positive odds
    "label_noise": 0.3,  # flip rate
    "delayed_outcomes": 4.0,  # lag multiplier
    "schema_violation": 1.0,  # fraction of affected rows with violations
}


class FaultTruth(BaseModel):
    kind: FaultKind
    cause: str
    feature: str | None
    segment: str | None
    onset_event: int | None
    end_event: int | None
    onset_time: str | None
    end_time: str | None
    severity: float | None
    n_affected: int
    affected_ids: list[str] = Field(default_factory=list, repr=False)
    notes: str = ""


def _affected_mask(df: pd.DataFrame, spec: FaultSpec, rng: np.random.Generator) -> np.ndarray:
    idx = df["event_index"].to_numpy()
    in_window = (idx >= spec.onset_event) & (idx < spec.end_event())
    seg = np.ones(len(df), bool) if spec.segment is None else (df["source"].to_numpy() == spec.segment)
    mask = in_window & seg
    if spec.ramp_events > 0:
        frac = np.clip((idx - spec.onset_event + 1) / spec.ramp_events, 0.0, 1.0)
        mask &= rng.random(len(df)) < frac
    return mask


def inject(data: GeneratedData, spec: FaultSpec) -> tuple[pd.DataFrame, pd.DataFrame, FaultTruth]:
    """Return (control, impaired, truth). Both frames keep generator-only columns;
    callers strip them with ``detector_view`` before ingestion."""
    streams = Streams.from_seed(data.config.seed)
    rng = streams.fault
    control = data.replay.copy()
    control["true_label"] = control["label"]
    imp = control.copy()
    sev = spec.severity if spec.severity is not None else DEFAULT_SEVERITY.get(spec.kind)
    notes = ""

    mask = np.zeros(len(imp), bool) if spec.kind == "none" else _affected_mask(imp, spec, rng)

    if spec.kind == "unit_scale":
        assert sev is not None
        imp.loc[mask, "amount"] = (imp.loc[mask, "amount"] * sev).round(2)
        if spec.unit_field_reflects_fault:
            imp.loc[mask, "amount_unit"] = "minor"
        notes = "Reported amount scaled; true amount and label unchanged."
    elif spec.kind == "missing_values":
        assert sev is not None
        drop = mask & (rng.random(len(imp)) < sev)
        imp.loc[drop, "merchant_risk"] = np.nan
        mask = drop
        notes = "merchant_risk nulled at random (MCAR) within the segment; label unchanged."
    elif spec.kind == "harmless_shift":
        assert sev is not None
        imp.loc[mask, "ui_latency_ms"] = (imp.loc[mask, "ui_latency_ms"] * sev).round(1)
        notes = "ui_latency_ms is not a model input and not causal for the target."
    elif spec.kind == "concept_change":
        assert sev is not None
        coef = dict(TRUE_COEF)
        # New fraud pattern ("card testing"): amount, merchant-risk and device-trust
        # effects reverse sign (at sev=1) while every input distribution stays identical.
        coef["log_amount"] = TRUE_COEF["log_amount"] * (1 - 2.0 * sev)
        coef["merchant_risk"] = TRUE_COEF["merchant_risk"] * (1 - 2.0 * sev)
        coef["device_trust"] = TRUE_COEF["device_trust"] * (1 - 2.0 * sev)
        sub = imp.loc[mask]
        p_new = _sigmoid(true_logit(sub, coef=coef))
        imp.loc[mask, "true_p"] = p_new
        imp.loc[mask, "label"] = (sub["label_u"].to_numpy() < p_new).astype(int)
        imp.loc[mask, "true_label"] = imp.loc[mask, "label"]
        notes = "X unchanged; P(Y|X) changed for affected rows (coupled uniform draws)."
    elif spec.kind == "prevalence_change":
        assert sev is not None
        # Label shift: P(X|Y) fixed, P(Y) increased. Replace affected rows with
        # rows drawn from a fresh pool, resampled by class.
        n = int(mask.sum())
        pool = generate_block(streams.pool, streams.pool, max(20 * n, 2000))
        pos, neg = pool[pool.label == 1], pool[pool.label == 0]
        base_prev = float(pool.label.mean())
        odds = base_prev / (1 - base_prev) * sev
        new_prev = odds / (1 + odds)
        n_pos = int(rng.binomial(n, new_prev))
        take = pd.concat(
            [
                pos.sample(n_pos, replace=True, random_state=rng),
                neg.sample(n - n_pos, replace=True, random_state=rng),
            ]
        ).sample(frac=1.0, random_state=rng)
        cols = [c for c in take.columns if c not in ("event_time", "event_index", "prediction_id")]
        if spec.segment is not None:
            take["source"] = spec.segment
        imp.loc[mask, cols] = take[cols].to_numpy()
        imp.loc[mask, "true_label"] = imp.loc[mask, "label"]
        notes = f"Positive odds x{sev}; marginal X changes as a consequence of label shift (P(X|Y) fixed)."
    elif spec.kind == "label_noise":
        assert sev is not None
        flip = mask & (rng.random(len(imp)) < sev)
        imp.loc[flip, "label"] = 1 - imp.loc[flip, "label"]
        mask = flip
        notes = "Observed outcome flipped; true_label retains the clean outcome."
    elif spec.kind == "delayed_outcomes":
        assert sev is not None
        extra = (imp.loc[mask, "label_lag_events"] * (sev - 1)).astype(int)
        imp.loc[mask, "label_lag_events"] += extra
        imp.loc[mask, "label_time"] = imp.loc[mask, "label_time"] + pd.to_timedelta(
            extra * data.config.event_interval_s, unit="s"
        )
        notes = "Outcome arrival delayed; observability problem, not a model fault."
    elif spec.kind == "schema_violation":
        assert sev is not None
        bad = mask & (rng.random(len(imp)) < sev)
        imp.loc[bad, "channel"] = "kiosk"  # category absent from the contract
        mask = bad
        notes = "Unseen category 'kiosk' in channel (encoded as all-zeros by the fitted encoder)."

    imp["_affected"] = mask
    control["_affected"] = False
    ev = imp.loc[mask, "event_index"]
    t = imp.loc[mask, "event_time"]
    has = spec.kind != "none"
    truth = FaultTruth(
        kind=spec.kind,
        cause=FAULT_CAUSE[spec.kind],
        feature=FAULT_FEATURE[spec.kind],
        segment=spec.segment if has else None,
        onset_event=spec.onset_event if has else None,
        end_event=spec.end_event() if has else None,
        onset_time=_iso(imp, spec.onset_event) if has else None,
        end_time=_iso(imp, spec.end_event()) if has else None,
        severity=sev if has else None,
        n_affected=int(mask.sum()),
        affected_ids=imp.loc[mask, "prediction_id"].tolist(),
        notes=notes + (f" First affected event {int(ev.min())} at {t.min()}." if len(ev) else ""),
    )
    return control, imp, truth


def _iso(df: pd.DataFrame, event_index: int) -> str | None:
    row = df.loc[df["event_index"] == event_index, "event_time"]
    if len(row):
        return pd.Timestamp(row.iloc[0]).isoformat()
    # beyond the stream: extrapolate
    t0 = pd.Timestamp(df["event_time"].iloc[0])
    dt = pd.Timestamp(df["event_time"].iloc[1]) - t0
    return (t0 + dt * (event_index - int(df["event_index"].iloc[0]))).isoformat()
