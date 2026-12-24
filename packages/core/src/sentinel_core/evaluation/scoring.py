"""Experiment evaluator: the ONLY module that reads generator truth.

Metric definitions are published in docs/benchmarks.md before scoring:

* Alarm matching: an alarm matches the fault episode if first_seen ∈ [onset, end + tolerance].
  One-to-one: the earliest matching alarm is the true positive; later matching alarms are
  duplicates; non-matching alarms are false alerts. A run without a fault has no episode,
  so every alarm is a false alert.
* Detection delay: first matching alarm time − onset, in events and simulated seconds.
* Diagnosis: top-1 cause accuracy against the injected cause; affected-feature match;
  abstentions counted separately and in "accuracy including abstentions" (abstain = wrong).
* Recovery: 100 × (repaired − impaired) / (clean − impaired) on matched forward rows,
  higher-is-better metric (AP). Undefined when clean − impaired < ``min_gap``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from sentinel_core.sim.faults import FaultTruth


def _ts(x: str | datetime) -> pd.Timestamp:
    return pd.Timestamp(x)


def match_alarms(
    alerts: list[dict[str, Any]],
    truth: FaultTruth,
    interval_s: int,
    start: datetime,
    tolerance_events: int = 1500,
    types: set[str] | None = None,
) -> dict[str, Any]:
    al = [a for a in alerts if types is None or a["type"] in types]
    al = sorted(al, key=lambda a: _ts(a["first_seen"]))
    if truth.onset_event is None:
        return {
            "episode": False,
            "detected": None,
            "delay_events": None,
            "delay_seconds": None,
            "true_positive": 0,
            "duplicates": 0,
            "false_alerts": len(al),
            "n_alarms": len(al),
        }
    onset = _ts(truth.onset_time)  # type: ignore[arg-type]
    end = _ts(truth.end_time) + pd.Timedelta(seconds=tolerance_events * interval_s)  # type: ignore[arg-type]
    matched = [a for a in al if onset <= _ts(a["first_seen"]) <= end]
    false = [a for a in al if a not in matched]
    if matched:
        d = (_ts(matched[0]["first_seen"]) - onset).total_seconds()
        return {
            "episode": True,
            "detected": True,
            "delay_seconds": d,
            "delay_events": d / interval_s,
            "first_alarm": matched[0]["key"],
            "true_positive": 1,
            "duplicates": len(matched) - 1,
            "false_alerts": len(false),
            "n_alarms": len(al),
        }
    return {
        "episode": True,
        "detected": False,
        "delay_events": None,
        "delay_seconds": None,
        "true_positive": 0,
        "duplicates": 0,
        "false_alerts": len(false),
        "n_alarms": len(al),
    }


def score_diagnosis(report: dict[str, Any] | None, truth: FaultTruth) -> dict[str, Any]:
    if report is None:
        return {
            "identifiable": truth.cause != "none",
            "abstained": True,
            "top1_correct": False,
            "feature_match": None,
            "segment_match": None,
        }
    top = report.get("top_cause")
    hyps = report.get("hypotheses") or []
    named = next((h for h in hyps if h.get("cause") == top), None) if top else None
    feat = named.get("feature") if named else None
    correct = (top == truth.cause) if not report.get("abstained") else False
    return {
        "identifiable": truth.cause != "none",
        "abstained": bool(report.get("abstained")),
        "predicted": top,
        "truth": truth.cause,
        "top1_correct": correct,
        "feature_match": (feat == truth.feature) if truth.feature and top else None,
        # where the fault is: only scored when the cause is right and the fault has a segment
        "segment_match": (named.get("segment") == truth.segment)
        if correct and named and truth.segment
        else None,
        "recommended_action": report.get("recommended_action"),
    }


def recovery_percent(clean: float, impaired: float, repaired: float, min_gap: float = 0.02) -> dict[str, Any]:
    gap = clean - impaired
    out: dict[str, Any] = {
        "clean": clean,
        "impaired": impaired,
        "repaired": repaired,
        "abs_delta": repaired - impaired,
        "gap": gap,
        "recovery_pct": None,
        "reason": None,
    }
    if not np.isfinite(gap) or gap < min_gap:
        out["reason"] = "no_meaningful_clean_impaired_gap"
    else:
        out["recovery_pct"] = 100.0 * (repaired - impaired) / gap
    return out
