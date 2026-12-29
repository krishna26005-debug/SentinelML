"""Replay driver: turns a seeded experiment into a live stream through the normal API path.

Each checkpoint step (250 events of event time by default):
  1. score new events with the *currently active* sandbox pipeline (registry.serve)
  2. ingest predictions (observed_at = event time) and outcomes whose label time has passed
     via the same ingestion service the HTTP API uses
  3. compute and persist the monitoring checkpoint, re-derive alerts/incidents
  4. advance the run clock, commit, heartbeat

The run is resumable: generation is deterministic, the clock is persisted after each
committed step, and every insert is idempotent. Generator truth is sealed in
``experiment_runs.truth`` and only read by the experiment review.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sentinel_api.models import (
    CandidateEvaluation,
    ExperimentRun,
    PipelineVersion,
    Project,
    ReferenceSnapshot,
    Workspace,
)
from sentinel_api.services import monitoring as mon
from sentinel_api.services import recovery, registry
from sentinel_api.services.ingest import OutcomeIn, PredictionIn, ingest_outcomes, ingest_predictions
from sentinel_api.settings import get_settings
from sentinel_core.bench.offline import feature_importance
from sentinel_core.model.pipeline import PipelineSpec
from sentinel_core.model.train import train_model
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.monitoring.engine import reference_from_validation
from sentinel_core.schema import transaction_contract
from sentinel_core.sim.audit import AuditConfig, audit_outcomes
from sentinel_core.sim.faults import FaultSpec, inject
from sentinel_core.sim.generator import StreamConfig, dataset_checksum, detector_view, generate
from sqlalchemy import select
from sqlalchemy.orm import Session

log = logging.getLogger("sentinel.replay")
TAIL_EVENTS = 600  # keep running after the last event so its outcomes arrive


@dataclass
class World:
    stream: StreamConfig
    spec: FaultSpec
    events: pd.DataFrame  # detector view of the impaired stream
    labels: pd.DataFrame  # prediction_id, label, label_time, source ("primary" or "audit")
    control: pd.DataFrame
    impaired: pd.DataFrame
    truth: dict[str, Any]
    data: Any


_worlds: dict[int, World] = {}


def monitoring_config() -> MonitoringConfig:
    p = Path(get_settings().configs_dir) / "monitoring" / "monitor-v3.json"
    return MonitoringConfig.load(p) if p.exists() else MonitoringConfig()


def build_world(run: ExperimentRun) -> World:
    if run.id in _worlds:
        return _worlds[run.id]
    cfg = run.config
    stream = StreamConfig(
        seed=cfg["seed"], n_replay=cfg["n_replay"], label_lag_events=cfg["label_lag_events"]
    )
    spec = FaultSpec(
        kind=cfg["kind"],
        onset_event=cfg["onset_event"],
        duration_events=cfg["duration_events"],
        segment=cfg["segment"],
        severity=cfg["severity"],
        ramp_events=cfg.get("ramp_events", 0),
    )
    data = generate(stream)
    control, impaired, truth = inject(data, spec)
    events = detector_view(impaired)
    labels = impaired[["prediction_id", "label", "label_time"]].assign(source="primary")
    audit_cfg = AuditConfig(
        fraction=cfg.get("audit_fraction", 0.0), allocation=cfg.get("audit_allocation", "uniform")
    )
    audit = audit_outcomes(impaired, audit_cfg, stream.seed, stream.event_interval_s)
    if len(audit):
        audit = audit.rename(columns={"arrived_at": "label_time"}).assign(source="audit")
        labels = pd.concat([labels, audit], ignore_index=True)
    w = World(stream, spec, events, labels, control, impaired, truth.model_dump(mode="json"), data)
    _worlds[run.id] = w
    return w


def demo_workspace(db: Session) -> Workspace:
    ws = db.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if ws is None:
        ws = Workspace(slug="demo", name="Demo workspace", kind="demo")
        db.add(ws)
        db.flush()
    return ws


def setup(db: Session, run: ExperimentRun) -> Project:
    """Idempotent: train, register and wire the project once per run."""
    if run.project_id:
        p = db.get(Project, run.project_id)
        assert p is not None
        return p
    w = build_world(run)
    mc = monitoring_config()
    contract = transaction_contract()
    p = Project(
        workspace_id=run.workspace_id,
        slug=f"run-{run.id}",
        name=f"card-fraud · run {run.id}",
        description=f"{run.label} · seed {run.seed} · WHOLLY SYNTHETIC demo data",
        positive_class=1,
        positive_label="fraud",
        contract=contract.model_dump(mode="json"),
        contract_version=contract.version,
        clock="replay",
        run_id=run.id,
        monitoring_config=mc.model_dump(),
        window_origin=w.stream.start_time,
    )
    db.add(p)
    db.flush()
    model = train_model(w.data.train, w.data.val, "logistic", seed=w.stream.seed)
    imp = feature_importance(model, w.data.val, w.stream.seed)
    mv = registry.register_internal_model(
        db,
        p,
        model,
        name="fraud-logreg",
        importance=imp,
        lineage={
            "data": "synthetic card_transactions",
            "seed": w.stream.seed,
            "stream_config_hash": w.stream.config_hash(),
            "train_checksum": model.train_checksum,
            "val_checksum": dataset_checksum(w.data.val),
            "train_period": [str(w.data.train.event_time.min()), str(w.data.train.event_time.max())],
            "val_period": [str(w.data.val.event_time.min()), str(w.data.val.event_time.max())],
            "positive_class": "1 = fraud",
            "threshold_rule": "highest threshold with validation recall >= 0.75",
        },
        training_cutoff=w.data.train.event_time.max().to_pydatetime(),
    )
    pv = registry.create_pipeline(db, p, mv, PipelineSpec())
    registry.ensure_deployment(db, p, pv, w.stream.start_time)
    ref = reference_from_validation(w.data.val, model.score(w.data.val), model.threshold)
    rows = detector_view(w.data.val).drop(
        columns=["event_time", "event_index", "prediction_id"], errors="ignore"
    )
    rows["__score"] = ref.scores
    rows["__label"] = w.data.val["label"].to_numpy()
    db.add(
        ReferenceSnapshot(
            project_id=p.id,
            model_version_id=mv.id,
            name="validation period (model v1)",
            rows=mon._clean(rows.to_dict(orient="records")),
            n_rows=len(rows),
            period_start=w.data.val.event_time.min().to_pydatetime(),
            period_end=w.data.val.event_time.max().to_pydatetime(),
            checksum=dataset_checksum(rows),
            metrics={"threshold": model.threshold, "metrics": mon._clean(ref.metrics)},
        )
    )
    run.project_id = p.id
    run.clock = w.stream.start_time
    run.clock_end = w.stream.start_time + timedelta(
        seconds=w.stream.event_interval_s * (w.stream.n_replay + TAIL_EVENTS)
    )
    run.truth = w.truth  # sealed
    run.progress = {"phase": "ready", "events_total": w.stream.n_replay}
    db.flush()
    return p


def step(db: Session, run: ExperimentRun, project: Project) -> dict[str, Any]:
    w = build_world(run)
    mc = MonitoringConfig.model_validate(project.monitoring_config)
    prev = run.clock
    assert prev is not None and run.clock_end is not None
    until = min(prev + timedelta(seconds=mc.checkpoint_seconds), run.clock_end)
    # (prev, until], except the first step, which must include the event at exactly start_time
    lower = w.events["event_time"] >= prev if prev <= w.stream.start_time else w.events["event_time"] > prev
    ev = w.events[lower & (w.events["event_time"] <= until)]
    serving_label = None
    if len(ev):
        dep = registry.get_deployment(db, project.id)
        pv = db.get(PipelineVersion, dep.pipeline_version_id)
        assert pv is not None
        servable = registry.load_servable(db, pv)
        scores, decisions, _ = registry.serve(servable, ev)
        serving_label = servable["pipeline_label"]
        feats = ev.drop(columns=["event_time", "event_index", "prediction_id"]).to_dict(orient="records")
        recs = [
            PredictionIn(
                prediction_id=pid,
                event_time=t.to_pydatetime(),
                observed_at=t.to_pydatetime(),
                features=mon._clean(f),
                score=float(s),
                decision=int(d),
                threshold=float(servable["threshold"]),
                model_version=servable["model_label"],
                pipeline_version=serving_label,
            )
            for pid, t, f, s, d in zip(
                ev["prediction_id"], ev["event_time"], feats, scores, decisions, strict=True
            )
        ]
        res = ingest_predictions(db, project, recs, now=until)
        if res.rejected:
            log.warning("run %s: %d predictions rejected (%s)", run.id, res.rejected, res.errors[0].code)
    lab = w.labels[(w.labels["label_time"] > prev) & (w.labels["label_time"] <= until)]
    if len(lab):
        outs = [
            OutcomeIn(prediction_id=pid, label=int(y), arrived_at=t.to_pydatetime(), source=src)
            for pid, y, t, src in zip(
                lab["prediction_id"], lab["label"], lab["label_time"], lab["source"], strict=True
            )
        ]
        ingest_outcomes(db, project, outs, now=until)
    db.flush()
    info = mon.run_checkpoint(db, project, until, prev, serving_label)
    # advance pending forward tests
    for cev in db.scalars(
        select(CandidateEvaluation).where(
            CandidateEvaluation.project_id == project.id, CandidateEvaluation.status == "forward_pending"
        )
    ):
        recovery.try_forward(db, cev, until)
    run.clock = until
    done_events = int(((until - w.stream.start_time).total_seconds()) // w.stream.event_interval_s)
    run.progress = {
        "phase": "replaying",
        "events_done": min(done_events, w.stream.n_replay),
        "events_total": w.stream.n_replay,
        "as_of": until.isoformat(),
        "new_alerts": info["new_alerts"],
        "serving": serving_label,
    }
    return info


def finish(db: Session, run: ExperimentRun) -> None:
    """Experiment review: evaluator compares the system's stored outputs against sealed truth."""
    from sentinel_api.models import Alert, Incident
    from sentinel_api.services.investigation import build_incident_report
    from sentinel_core.evaluation.scoring import match_alarms, score_diagnosis
    from sentinel_core.sim.faults import FaultTruth

    w = build_world(run)
    project = db.get(Project, run.project_id)
    assert project is not None
    alerts = [
        {"key": a.key, "type": a.type, "first_seen": a.first_seen.isoformat()}
        for a in db.scalars(select(Alert).where(Alert.project_id == project.id))
    ]
    truth = FaultTruth.model_validate({**w.truth, "affected_ids": []})
    det = match_alarms(alerts, truth, w.stream.event_interval_s, w.stream.start_time)
    first_inc = db.scalar(
        select(Incident).where(Incident.project_id == project.id).order_by(Incident.first_seen)
    )
    diag = None
    if first_inc is not None:
        t = first_inc.first_seen + timedelta(seconds=w.stream.event_interval_s * 1500)
        rep = build_incident_report(db, project, first_inc, min(t, run.clock or t))
        diag = score_diagnosis(rep.model_dump(mode="json"), truth)
    # clean twin series (same monitoring code, full outcome visibility) — experiment review only
    run.review = mon._clean(
        {
            "detection": det,
            "diagnosis": diag,
            "clean_twin": clean_twin_series(db, project, w),
            "evaluated_at": datetime.now(UTC).isoformat(),
        }
    )


def clean_twin_series(db: Session, project: Project, w: World) -> list[dict[str, Any]]:
    from sentinel_core.metrics.classification import observed_cohort_metrics

    mv_pv = registry.get_deployment(db, project.id)
    first_pv = db.scalar(
        select(PipelineVersion)
        .where(PipelineVersion.project_id == project.id)
        .order_by(PipelineVersion.version)
    )
    assert first_pv is not None and mv_pv is not None
    servable = registry.load_servable(db, first_pv)
    ctrl = detector_view(w.control)
    s, d, _ = registry.serve(servable, ctrl)
    y = w.control["label"].to_numpy()
    mc = MonitoringConfig.model_validate(project.monitoring_config)
    origin = pd.Timestamp(w.stream.start_time)
    k = ((ctrl["event_time"] - origin).dt.total_seconds() // mc.window_seconds).astype(int)
    out = []
    for kk in sorted(k.unique()):
        m = (k == kk).to_numpy()
        r = observed_cohort_metrics(y[m].astype(float), d[m], s[m])
        out.append(
            {
                "start": (origin + pd.Timedelta(seconds=int(kk) * mc.window_seconds)).isoformat(),
                "precision": r["precision"]["value"],
                "recall": r["recall"]["value"],
                "fpr": r["fpr"]["value"],
                "average_precision": r["average_precision"]["value"],
                "n": int(m.sum()),
                "mean_score": float(s[m].mean()),
            }
        )
    return out


def run_replay_job(db: Session, run_id: int, heartbeat: Any, cancelled: Any) -> dict[str, Any]:
    run = db.get(ExperimentRun, run_id)
    if run is None:
        return {"error": "run not found"}
    if run.status in ("finished", "cancelled"):
        return {"status": run.status}
    project = setup(db, run)
    if run.status == "queued":
        run.status = "running"
    db.commit()
    while True:
        db.refresh(run)
        if cancelled() or run.status == "cancelled":
            run.status = "cancelled"
            run.finished_at = datetime.now(UTC)
            db.commit()
            return {"status": "cancelled"}
        if run.status == "paused":
            if (run.progress or {}).get("phase") != "paused":
                # acknowledge: no step is in flight from here on, so clients can act on a still clock
                run.progress = {**(run.progress or {}), "phase": "paused"}
                db.commit()
            heartbeat(run.progress)
            time.sleep(0.4)
            continue
        assert run.clock is not None and run.clock_end is not None
        if run.clock >= run.clock_end:
            break
        t0 = time.perf_counter()
        step(db, run, project)
        db.commit()
        if not heartbeat(run.progress):
            raise RuntimeError("lease lost; another worker owns this run")
        if run.speed and run.speed > 0:
            mc = MonitoringConfig.model_validate(project.monitoring_config)
            events_per_step = mc.checkpoint_seconds / build_world(run).stream.event_interval_s
            delay = events_per_step / run.speed - (time.perf_counter() - t0)
            end = time.perf_counter() + max(0.0, delay)
            while time.perf_counter() < end:
                time.sleep(min(0.2, max(0.0, end - time.perf_counter())))
                db.refresh(run)
                if run.status != "running":
                    break
    finish(db, run)
    run.status = "finished"
    run.finished_at = datetime.now(UTC)
    run.progress = {**run.progress, "phase": "finished"}
    db.commit()
    return {"status": "finished", "project_id": run.project_id}
