"""In-memory replay used by tests and benchmarks.

It calls the same functions as the worker (score_with_pipeline, compute_checkpoint,
evaluate_alerts, build_report, recovery protocol); only persistence differs.
Truth is passed to ``sentinel_core.evaluation`` after the system outputs are fixed.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
from sklearn.inspection import permutation_importance

from sentinel_core.evaluation.scoring import match_alarms, recovery_percent, score_diagnosis
from sentinel_core.investigate.investigator import InvestigationContext, build_report
from sentinel_core.model.pipeline import PipelineSpec, score_with_pipeline
from sentinel_core.model.train import TrainedModel, train_model
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.monitoring.engine import Reference, compute_checkpoint, reference_from_validation
from sentinel_core.monitoring.policy import evaluate_alerts, group_incidents
from sentinel_core.repair.candidates import (
    RecoveryPolicy,
    _ap,
    build_candidates,
    evaluate_on,
    freeze_hash,
    select,
    split_blocks,
)
from sentinel_core.schema import transaction_contract
from sentinel_core.sim.audit import AuditConfig, audit_outcomes
from sentinel_core.sim.faults import FaultSpec, inject
from sentinel_core.sim.generator import StreamConfig, detector_view, generate


def dirty_windows(event_times: pd.Series, origin: pd.Timestamp, w: int) -> list[pd.Timestamp]:
    if len(event_times) == 0:
        return []
    ks = sorted(((event_times - origin).dt.total_seconds() // w).astype(int).unique())
    return [origin + timedelta(seconds=int(k) * w) for k in ks]


def feature_importance(model: TrainedModel, val: pd.DataFrame, seed: int, n: int = 1500) -> dict[str, float]:
    sub = val.iloc[:n]
    r = permutation_importance(
        model.estimator,
        sub[model.features],
        sub["label"],
        scoring="average_precision",
        n_repeats=5,
        random_state=seed,
    )
    return {f: float(v) for f, v in zip(model.features, r.importances_mean, strict=True)}


def checkpoint_times(cfg: StreamConfig, mc: MonitoringConfig, tail_events: int = 600) -> list[pd.Timestamp]:
    start = pd.Timestamp(cfg.start_time)
    end = start + pd.Timedelta(seconds=cfg.event_interval_s * (cfg.n_replay + tail_events))
    out, t = [], start + pd.Timedelta(seconds=mc.checkpoint_seconds)
    while t <= end:
        out.append(t)
        t += pd.Timedelta(seconds=mc.checkpoint_seconds)
    return out


def run_monitoring(
    preds: pd.DataFrame,
    labels: pd.DataFrame,
    ref: Reference,
    mc: MonitoringConfig,
    origin: pd.Timestamp,
    times: list[pd.Timestamp],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    contract = transaction_contract()
    windows: dict[str, Any] = {}
    history = []
    prev = origin - pd.Timedelta(seconds=1)
    for t in times:
        t0 = time.perf_counter()
        new_p = preds[(preds["observed_at"] > prev) & (preds["observed_at"] <= t)]["event_time"]
        arr = labels[(labels["arrived_at"] > prev) & (labels["arrived_at"] <= t)]["prediction_id"]
        new_l = preds[preds["prediction_id"].isin(arr)]["event_time"]
        ws = sorted(
            set(dirty_windows(new_p, origin, mc.window_seconds))
            | set(dirty_windows(new_l, origin, mc.window_seconds))
        )
        cp = compute_checkpoint(
            preds,
            labels,
            t.to_pydatetime(),
            ref,
            contract,
            mc,
            origin.to_pydatetime(),
            [w.to_pydatetime() for w in ws],
        )
        for w in cp["windows"]:
            windows[w["start"]] = w
        history.append(
            {
                "checkpoint": cp,
                "windows": [windows[k] for k in sorted(windows)],
                "elapsed_ms": 1000 * (time.perf_counter() - t0),
            }
        )
        prev = t
    return history, windows


def run_scenario(
    stream: StreamConfig,
    fault: FaultSpec,
    mc: MonitoringConfig | None = None,
    policy: RecoveryPolicy | None = None,
    decision_delay_events: int = 1500,
    with_recovery: bool = True,
    keep_frames: bool = False,
    audit: AuditConfig | None = None,
) -> dict[str, Any]:
    """Replay one scenario end to end.

    ``keep_frames`` adds an ``_frames`` entry (data frames, model, reference, history,
    timings) for benchmark baselines; it is not JSON-serialisable and callers pop it."""
    t_start = time.perf_counter()
    mc = mc or MonitoringConfig()
    policy = policy or RecoveryPolicy()
    data = generate(stream)
    model = train_model(data.train, data.val, "logistic", seed=stream.seed)
    control, impaired, truth = inject(data, fault)
    origin = pd.Timestamp(stream.start_time)

    spec = PipelineSpec()
    view = detector_view(impaired).copy()
    s, d, _ = score_with_pipeline(view, spec, model.estimator, model.features, model.threshold)
    view["score"], view["decision"] = s, d
    view["observed_at"], view["model_version"], view["pipeline_version"] = view["event_time"], "m1", "p1"
    labels = pd.DataFrame(
        {
            "prediction_id": impaired["prediction_id"],
            "label": impaired["label"],
            "arrived_at": impaired["label_time"],
        }
    )
    # an optional independent audit of a sample of predictions; monitoring compares it with the primary labels,
    # and every other consumer (recovery, baselines) sees primary labels only
    audit_labels = audit_outcomes(impaired, audit or AuditConfig(), stream.seed, stream.event_interval_s)
    monitored_labels = (
        pd.concat([labels.assign(source="primary"), audit_labels.assign(source="audit")], ignore_index=True)
        if len(audit_labels)
        else labels
    )
    ref = reference_from_validation(data.val, model.score(data.val), model.threshold)
    times = checkpoint_times(stream, mc)
    history, _windows = run_monitoring(view, monitored_labels, ref, mc, origin, times)
    t_alerts = time.perf_counter()
    alerts = evaluate_alerts(history, ref.metrics, mc, set(model.features))
    alert_eval_ms = 1000 * (time.perf_counter() - t_alerts)
    incidents = group_incidents(alerts, [h["checkpoint"]["as_of"] for h in history], mc)
    imp = feature_importance(model, data.val, stream.seed)

    def report_at(t: pd.Timestamp) -> dict[str, Any]:
        h = max(
            (x for x in history if pd.Timestamp(x["checkpoint"]["as_of"]) <= t),
            key=lambda x: x["checkpoint"]["as_of"],
        )
        vis_alerts = [a for a in alerts if pd.Timestamp(a["first_seen"]) <= t]
        ctx = InvestigationContext(
            as_of=h["checkpoint"]["as_of"],
            model_version="m1",
            model_inputs=model.features,
            feature_importance=imp,
            trailing=h["checkpoint"]["trailing"],
            windows=h["windows"],
            alerts=vis_alerts,
            reference_metrics=ref.metrics,
        )
        return build_report(ctx).model_dump(mode="json")

    first_alert = pd.Timestamp(alerts[0]["first_seen"]) if alerts else None
    out: dict[str, Any] = {
        "seed": stream.seed,
        "scenario": fault.kind,
        "alerts": alerts,
        "incidents": incidents,
        "n_checkpoints": len(history),
        "threshold": model.threshold,
        "val_metrics": _brief(model.val_metrics),
        "prevalence_replay": float(impaired["label"].mean()),
    }
    decision_time = None
    report = None
    if first_alert is not None:
        decision_time = first_alert + pd.Timedelta(seconds=decision_delay_events * stream.event_interval_s)
        t_rep = time.perf_counter()
        report = report_at(decision_time)
        out["report_ms"] = 1000 * (time.perf_counter() - t_rep)
    out["report"] = report
    out["detection"] = match_alarms(alerts, truth, stream.event_interval_s, stream.start_time)
    out["diagnosis"] = score_diagnosis(report, truth)

    if with_recovery and decision_time is not None and first_alert is not None:
        change_est = first_alert - pd.Timedelta(seconds=mc.window_seconds)
        out["recovery"] = recovery_protocol(
            view, labels, control, impaired, model, report, decision_time, policy, stream, spec, change_est
        )
    out["truth"] = truth.model_dump(exclude={"affected_ids"})
    out["decision_time"] = decision_time.isoformat() if decision_time is not None else None
    out["timings"] = {
        "checkpoint_ms": [h["elapsed_ms"] for h in history],
        "alert_evaluation_ms": alert_eval_ms,
    }
    out["elapsed_s"] = time.perf_counter() - t_start
    if keep_frames:
        out["_frames"] = {
            "data": data,
            "model": model,
            "view": view,
            "labels": labels,
            "control": control,
            "impaired": impaired,
            "ref": ref,
            "history": history,
            "times": times,
            "origin": origin,
            "spec": spec,
            "mc": mc,
            "policy": policy,
            "decision_time": decision_time,
        }
    return out


def recovery_protocol(
    view: pd.DataFrame,
    labels: pd.DataFrame,
    control: pd.DataFrame,
    impaired: pd.DataFrame,
    model: TrainedModel,
    report: dict[str, Any] | None,
    decision_time: pd.Timestamp,
    policy: RecoveryPolicy,
    stream: StreamConfig,
    spec: PipelineSpec,
    change_estimate: pd.Timestamp | None = None,
) -> dict[str, Any]:
    from sentinel_core.investigate.investigator import RepairProposal

    joined = view.merge(labels, on="prediction_id", how="left")
    blocks = split_blocks(joined, decision_time, policy, change_estimate)
    repair = None
    if report and report.get("repair"):
        rp = RepairProposal.model_validate(report["repair"])
        repair = rp.step
    cands = build_candidates(
        blocks, spec, model.estimator, model.features, model.threshold, repair, policy, stream.seed
    )
    val_res = evaluate_on(blocks["val"], cands, policy, stream.seed)
    sel = select(
        val_res, policy, len(blocks["val"]), int(blocks["val"]["label"].sum()) if len(blocks["val"]) else 0
    )
    lineage: dict[str, Any] = {k.kind: k.lineage for k in cands}
    frozen = freeze_hash(sel, lineage)
    # forward test: future rows, scored once, after the choice is frozen
    fwd = (
        joined[(joined["event_time"] > decision_time)].sort_values("event_time").iloc[: policy.forward_events]
    )
    fwd_res = evaluate_on(fwd, cands, policy, stream.seed) if len(fwd) >= policy.min_val_rows else {}
    out = {
        "decision_time": decision_time.isoformat(),
        "validation": _strip(val_res),
        "selection": sel,
        "train_rows": len(blocks["train"]),
        "val_rows": len(blocks["val"]),
        "restricted_to_change": blocks["restricted_to_change"],
        "frozen_hash": frozen,
        "forward": _strip(fwd_res),
        "n_forward": len(fwd),
        "forward_span": [str(fwd["event_time"].min()), str(fwd["event_time"].max())] if len(fwd) else None,
    }
    # retrospective, uses the clean twin (experiment review only)
    if len(fwd) and fwd_res:
        ctrl = detector_view(control.set_index("prediction_id").loc[fwd["prediction_id"]].reset_index())
        y = fwd["label"].to_numpy(int)
        clean_s = model.score(ctrl)
        imp_s = next(c for c in cands if c.kind == "no_change").score(fwd)[0]
        winner = sel["winner"]
        win_c = next(c for c in cands if c.kind == winner)
        rep_s = win_c.score(fwd)[0]
        y_clean = control.set_index("prediction_id").loc[fwd["prediction_id"], "label"].to_numpy(int)
        out["retrospective"] = {
            "metric": "average_precision",
            "winner": winner,
            **recovery_percent(_ap(y_clean, clean_s), _ap(y, imp_s), _ap(y, rep_s)),
            "per_candidate": {c.kind: (_ap(y, c.score(fwd)[0]) if not c.abstained else None) for c in cands},
        }
    return out


def _brief(rep: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.get("value") if isinstance(v, dict) else v) for k, v in rep.items() if k != "confusion"}


def _strip(res: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in res.items():
        if "abstained" in v:
            out[k] = v
            continue
        out[k] = {
            "ap": v["report"]["average_precision"]["value"],
            "precision": v["report"]["precision"]["value"],
            "recall": v["report"]["recall"]["value"],
            "fpr": v["report"]["fpr"]["value"],
            "brier": v["report"]["brier"]["value"],
            "n": v["n"],
            "positives": v["positives"],
            "threshold": v["threshold"],
            "ap_delta_vs_no_change": v["ap_delta_vs_no_change"],
            "segment_regressions": v["segment_regressions"],
            "latency_ms": v["latency_ms"],
            "segments": v["segments"],
        }
    return out


__all__ = ["np", "run_scenario"]
