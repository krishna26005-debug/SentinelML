"""Simulation-lab scenarios. Presets are starting configurations, not results."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sentinel_core.schema import SOURCES
from sentinel_core.sim.faults import DEFAULT_SEVERITY, FaultKind

PRESETS: dict[str, dict] = {
    "unit_fault": {
        "label": "Unit mismatch: src_c amounts ×100",
        "kind": "unit_scale",
        "segment": "src_c",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "One source starts sending cents as dollars. Labels and true amounts are unchanged.",
    },
    "harmless_shift": {
        "label": "Harmless shift: ui_latency_ms ×3 on src_c",
        "kind": "harmless_shift",
        "segment": "src_c",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "A logged feature the model does not use shifts. The right action is no model change.",
    },
    "concept_change": {
        "label": "Concept change: fraud pattern reverses",
        "kind": "concept_change",
        "segment": None,
        "onset_event": 3001,
        "duration_events": 9000,
        "summary": "Inputs are unchanged; P(fraud | inputs) changes for all sources.",
    },
    "null": {
        "label": "Clean stream (negative control)",
        "kind": "none",
        "segment": None,
        "onset_event": 3001,
        "duration_events": 0,
        "summary": "No fault. Any alert is a false alarm.",
    },
    "missing_values": {
        "label": "Missing merchant_risk on src_b",
        "kind": "missing_values",
        "segment": "src_b",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "60% of merchant_risk values go null.",
    },
    "schema_violation": {
        "label": "Schema violation: unseen channel",
        "kind": "schema_violation",
        "segment": "src_d",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "A source sends channel='kiosk'.",
    },
    "prevalence_change": {
        "label": "Prevalence change on src_a",
        "kind": "prevalence_change",
        "segment": "src_a",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "Positive odds ×3; P(X|Y) fixed.",
    },
    "label_noise": {
        "label": "Label noise on src_e",
        "kind": "label_noise",
        "segment": "src_e",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "30% of outcomes flipped; the model is unchanged.",
    },
    "delayed_outcomes": {
        "label": "Delayed outcomes on src_c",
        "kind": "delayed_outcomes",
        "segment": "src_c",
        "onset_event": 3001,
        "duration_events": 6000,
        "summary": "Outcome lag ×4: observability issue.",
    },
}


class RunConfig(BaseModel):
    scenario: str = "unit_fault"
    seed: int = Field(42, ge=0, le=2**31 - 1)
    onset_event: int | None = Field(None, ge=1)
    duration_events: int | None = Field(None, ge=0)
    severity: float | None = Field(None, gt=0)
    segment: str | None = "__preset__"
    label_lag_events: int = Field(500, ge=0, le=5000)
    n_replay: int = Field(12_000, ge=2000, le=50_000)
    speed: float = Field(250.0, ge=0, le=100_000)  # events per wall-clock second; 0 = as fast as possible
    ramp_events: int = Field(0, ge=0)
    # share of predictions that also get an independent audit outcome (0 = no audit); see sentinel_core.sim.audit
    audit_fraction: float = Field(0.0, ge=0.0, le=1.0)
    # how the audit sample is drawn: in proportion to traffic, or the same budget split equally by source
    audit_allocation: Literal["uniform", "by_segment"] = "uniform"

    @model_validator(mode="after")
    def _check(self) -> RunConfig:
        if self.scenario not in PRESETS:
            raise ValueError(f"unknown scenario {self.scenario}")
        if self.segment not in (None, "__preset__") and self.segment not in SOURCES:
            raise ValueError(f"segment must be one of {SOURCES} or null")
        return self

    def resolved(self) -> dict:
        p = PRESETS[self.scenario]
        kind: FaultKind = p["kind"]
        return {
            "scenario": self.scenario,
            "label": p["label"],
            "kind": kind,
            "seed": self.seed,
            "segment": p["segment"] if self.segment == "__preset__" else self.segment,
            "onset_event": self.onset_event or p["onset_event"],
            "duration_events": p["duration_events"] if self.duration_events is None else self.duration_events,
            "severity": self.severity if self.severity is not None else DEFAULT_SEVERITY.get(kind),
            "label_lag_events": self.label_lag_events,
            "n_replay": self.n_replay,
            "ramp_events": self.ramp_events,
            # only when used, so configurations without an audit keep their hash
            **({"audit_fraction": self.audit_fraction} if self.audit_fraction > 0 else {}),
            **(
                {"audit_allocation": self.audit_allocation}
                if self.audit_fraction > 0 and self.audit_allocation != "uniform"
                else {}
            ),
        }

    def config_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.resolved(), sort_keys=True).encode()).hexdigest()[:16]


Scenario = Literal[tuple(PRESETS)]  # type: ignore[valid-type]
