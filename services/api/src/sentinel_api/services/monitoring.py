"""Monitoring persistence and as-of reads.

The worker calls :func:`run_checkpoint` at each checkpoint. All computation is done by
``sentinel_core``; this module loads visible data, persists append-only results and
reads them back "as of" a cursor. As-of reads never return a checkpoint, window
revision, alert or incident whose time is after the cursor.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
from sentinel_core.drift.stats import histogram_comparison
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.monitoring.engine import Reference, compute_checkpoint
from sentinel_core.monitoring.policy import SEVERITY_ORDER, evaluate_alerts, group_incidents
from sentinel_core.schema import FeatureContract
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sentinel_api.models import (
    Alert,
    Checkpoint,
    ExperimentRun,
    Incident,
    MetricWindow,
    ModelVersion,
    OutcomeEvent,
    PredictionEvent,
    Project,
    ReferenceSnapshot,
)


def project_now(db: Session, project: Project) -> datetime:
    """The project's 'now': the replay watermark for simulated runs, wall clock otherwise."""
    if project.clock == "replay" and project.run_id:
        run = db.get(ExperimentRun, project.run_id)
        if run is not None and run.clock is not None:
            return run.clock
        return project.window_origin or datetime.now(UTC)
    return datetime.now(UTC)


def load_frames(
    db: Session, project: Project, until: datetime | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    q = select(
        PredictionEvent.prediction_id,
        PredictionEvent.event_time,
        PredictionEvent.observed_at,
        PredictionEvent.features,
        PredictionEvent.score,
        PredictionEvent.decision,
        PredictionEvent.model_version,
        PredictionEvent.pipeline_version,
    ).where(PredictionEvent.project_id == project.id)
    if until is not None:
        q = q.where(PredictionEvent.observed_at <= until)
    rows = db.execute(q).all()
    if rows:
        base = pd.DataFrame(
            rows,
            columns=[
                "prediction_id",
                "event_time",
                "observed_at",
                "features",
                "score",
                "decision",
                "model_version",
                "pipeline_version",
            ],
        )
        feats = pd.DataFrame(list(base.pop("features")))
        preds = pd.concat([base, feats], axis=1)
    else:
        contract = FeatureContract.model_validate(project.contract)
        preds = pd.DataFrame(
            columns=[
                "prediction_id",
                "event_time",
                "observed_at",
                "score",
                "decision",
                "model_version",
                "pipeline_version",
                *[f.name for f in contract.fields],
            ]
        )
        preds["event_time"] = pd.to_datetime(preds["event_time"], utc=True)
        preds["observed_at"] = pd.to_datetime(preds["observed_at"], utc=True)
    lq = select(
        OutcomeEvent.prediction_id, OutcomeEvent.label, OutcomeEvent.arrived_at, OutcomeEvent.source
    ).where(OutcomeEvent.project_id == project.id)
    if until is not None:
        lq = lq.where(OutcomeEvent.arrived_at <= until)
    lrows = db.execute(lq).all()
    labels = pd.DataFrame(lrows, columns=["prediction_id", "label", "arrived_at", "source"])
    if not len(labels):
        labels["arrived_at"] = pd.to_datetime(labels["arrived_at"], utc=True)
    for c in ("event_time", "observed_at"):
        preds[c] = pd.to_datetime(preds[c], utc=True)
    labels["arrived_at"] = pd.to_datetime(labels["arrived_at"], utc=True)
    return preds, labels


def load_reference(db: Session, project: Project) -> tuple[Reference, ReferenceSnapshot]:
    snap = db.scalar(
        select(ReferenceSnapshot)
        .where(ReferenceSnapshot.project_id == project.id, ReferenceSnapshot.active.is_(True))
        .order_by(ReferenceSnapshot.id.desc())
    )
    if snap is None:
        from sentinel_api.errors import ApiError

        raise ApiError(409, "no_reference", "Upload a reference snapshot before monitoring")
    df = pd.DataFrame(snap.rows)
    scores = df.pop("__score").to_numpy(float) if "__score" in df else np.zeros(len(df))
    labels = df["__label"].to_numpy(int) if "__label" in df else np.zeros(len(df), int)
    thr = float(snap.metrics.get("threshold", 0.5))
    ref = Reference(
        features=df, scores=scores, labels=labels, threshold=thr, metrics=snap.metrics.get("metrics", {})
    )
    return ref, snap


def window_summary(w: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "start",
        "end",
        "partial",
        "n_predictions",
        "n_labelled",
        "coverage",
        "positives",
        "maturity",
        "precision",
        "recall",
        "fpr",
        "f1",
        "average_precision",
        "pr_auc_trapezoid",
        "predicted_positive_rate",
        "mean_score",
        "mean_score_pos",  # read by the label_shift rule (positive-score check)
        "sd_score_pos",
        "model_versions",
        "pipeline_versions",
        "window_reason",
    )
    out = {k: w.get(k) for k in keep}
    out["segments"] = w.get("segments", {})
    out["drift_effects"] = {f: d.get("effect") for f, d in (w.get("drift") or {}).items()}
    out["drift_flagged"] = sorted(f for f, d in (w.get("drift") or {}).items() if d.get("flagged"))
    sd = w.get("score_drift") or {}
    out["score_drift"] = sd.get("wasserstein_norm")
    out["integrity"] = [
        {k: f.get(k) for k in ("check", "feature", "count", "n", "rate", "segment")}
        for f in w.get("integrity", [])
    ]
    return out


def dirty_windows(
    preds: pd.DataFrame, labels: pd.DataFrame, prev: datetime | None, t: datetime, origin: datetime, w: int
) -> list[datetime]:
    lo = prev or (origin - timedelta(days=36500))
    new_p = preds[(preds["observed_at"] > lo) & (preds["observed_at"] <= t)]["event_time"]
    arr = labels[(labels["arrived_at"] > lo) & (labels["arrived_at"] <= t)]["prediction_id"]
    new_l = preds[preds["prediction_id"].isin(arr)]["event_time"]
    ev = pd.concat([new_p, new_l])
    if not len(ev):
        return []
    ks = sorted(((ev - pd.Timestamp(origin)).dt.total_seconds() // w).astype(int).unique())
    return [origin + timedelta(seconds=int(k) * w) for k in ks]


def run_checkpoint(
    db: Session, project: Project, as_of: datetime, prev: datetime | None, serving_label: str | None = None
) -> dict[str, Any]:
    """Compute and persist one checkpoint; then re-derive alerts/incidents. Idempotent."""
    cfg = MonitoringConfig.model_validate(project.monitoring_config)
    contract = FeatureContract.model_validate(project.contract)
    origin = project.window_origin or as_of
    preds, labels = load_frames(db, project, until=as_of)
    ref, _ = load_reference(db, project)
    ws = dirty_windows(preds, labels, prev, as_of, origin, cfg.window_seconds)
    cp = compute_checkpoint(preds, labels, as_of, ref, contract, cfg, origin, ws)
    db.execute(
        insert(Checkpoint)
        .values(
            project_id=project.id,
            as_of=as_of,
            payload=_clean(cp["trailing"]),
            config_version=cfg.version,
            serving_pipeline_version=serving_label,
            created_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["project_id", "as_of"])
    )
    for w in cp["windows"]:
        db.execute(
            insert(MetricWindow)
            .values(
                project_id=project.id,
                window_start=w["start"],
                window_end=w["end"],
                as_of=as_of,
                payload=_clean(w),
                summary=_clean(window_summary(w)),
            )
            .on_conflict_do_nothing(index_elements=["project_id", "window_start", "as_of"])
        )
    db.flush()
    new_alerts = sync_alerts(db, project, cfg, ref.metrics)
    return {"as_of": as_of.isoformat(), "windows": len(cp["windows"]), "new_alerts": new_alerts}


def history(db: Session, project: Project, until: datetime | None = None) -> list[dict[str, Any]]:
    q = select(Checkpoint.as_of, Checkpoint.payload).where(Checkpoint.project_id == project.id)
    if until is not None:
        q = q.where(Checkpoint.as_of <= until)
    cps = db.execute(q.order_by(Checkpoint.as_of)).all()
    wq = select(MetricWindow.window_start, MetricWindow.as_of, MetricWindow.summary).where(
        MetricWindow.project_id == project.id
    )
    if until is not None:
        wq = wq.where(MetricWindow.as_of <= until)
    wrows = db.execute(wq.order_by(MetricWindow.as_of)).all()
    out, latest, j = [], {}, 0
    for as_of, payload in cps:
        while j < len(wrows) and wrows[j][1] <= as_of:
            latest[wrows[j][0]] = wrows[j][2]
            j += 1
        out.append(
            {
                "checkpoint": {"as_of": as_of.isoformat(), "trailing": payload},
                "windows": [latest[k] for k in sorted(latest)],
            }
        )
    return out


def sync_alerts(db: Session, project: Project, cfg: MonitoringConfig, ref_metrics: dict[str, Any]) -> int:
    hist = history(db, project)
    mv = db.scalar(
        select(ModelVersion).where(ModelVersion.project_id == project.id).order_by(ModelVersion.version)
    )
    inputs = set(mv.features) if mv else set()
    alerts = evaluate_alerts(hist, ref_metrics, cfg, inputs)
    groups = group_incidents(alerts, [h["checkpoint"]["as_of"] for h in hist], cfg)
    by_key = {a["key"]: a for a in alerts}
    existing = set(db.scalars(select(Alert.key).where(Alert.project_id == project.id)))
    created = 0
    for g in groups:
        members = [by_key[k] for k in g["alerts"]]
        top = max(members, key=lambda a: (SEVERITY_ORDER[a["severity"]], -members.index(a)))
        inc = db.scalar(
            select(Incident).where(Incident.project_id == project.id, Incident.ordinal == g["ordinal"])
        )
        first = pd.Timestamp(g["first_seen"]).to_pydatetime()
        # last_seen = last checkpoint at which any member condition still held
        last = pd.Timestamp(g.get("last_active", g["first_seen"])).to_pydatetime()
        if inc is None:
            inc = Incident(
                project_id=project.id,
                ordinal=g["ordinal"],
                title=top["title"],
                severity=top["severity"],
                status="open",
                first_seen=first,
                last_seen=last,
            )
            db.add(inc)
            db.flush()
        else:
            inc.title, inc.severity, inc.last_seen = top["title"], top["severity"], last
        for a in members:
            if a["key"] in existing:
                continue
            db.add(
                Alert(
                    project_id=project.id,
                    incident_id=inc.id,
                    key=a["key"],
                    type=a["type"],
                    severity=a["severity"],
                    title=a["title"],
                    feature=a.get("feature"),
                    segment=a.get("segment"),
                    first_seen=pd.Timestamp(a["first_seen"]).to_pydatetime(),
                    evidence=_clean(a["evidence"]),
                    coverage_at_alert=_clean(a["coverage_at_alert"]),
                    config_version=cfg.version,
                )
            )
            created += 1
    db.flush()
    return created


# ---------------- as-of reads ----------------


def windows_as_of(db: Session, project: Project, as_of: datetime, full: bool = False) -> list[dict[str, Any]]:
    col = MetricWindow.payload if full else MetricWindow.summary
    rows = db.execute(
        select(MetricWindow.window_start, MetricWindow.as_of, col)
        .where(MetricWindow.project_id == project.id, MetricWindow.as_of <= as_of)
        .order_by(MetricWindow.as_of)
    ).all()
    latest: dict[Any, Any] = {}
    for start, rev_as_of, payload in rows:
        latest[start] = {**payload, "revision_as_of": rev_as_of.isoformat()}
    return [latest[k] for k in sorted(latest)]


def checkpoint_as_of(db: Session, project: Project, as_of: datetime) -> dict[str, Any] | None:
    row = db.execute(
        select(Checkpoint.as_of, Checkpoint.payload, Checkpoint.serving_pipeline_version)
        .where(Checkpoint.project_id == project.id, Checkpoint.as_of <= as_of)
        .order_by(Checkpoint.as_of.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    return {"as_of": row[0].isoformat(), "trailing": row[1], "serving_pipeline_version": row[2]}


def checkpoint_times(db: Session, project: Project) -> list[str]:
    return [
        t.isoformat()
        for t in db.scalars(
            select(Checkpoint.as_of).where(Checkpoint.project_id == project.id).order_by(Checkpoint.as_of)
        )
    ]


def alerts_as_of(db: Session, project: Project, as_of: datetime) -> list[Alert]:
    return list(
        db.scalars(
            select(Alert)
            .where(Alert.project_id == project.id, Alert.first_seen <= as_of)
            .order_by(Alert.first_seen, Alert.id)
        )
    )


def alert_activity_as_of(
    db: Session, project: Project, as_of: datetime
) -> tuple[dict[str, datetime], list[datetime]]:
    """Re-derive alert conditions from checkpoints at or before ``as_of`` (deterministic, as-of safe).

    Returns {alert key: last checkpoint at which its condition held} and the checkpoint times."""
    hist = history(db, project, until=as_of)
    if not hist:
        return {}, []
    cfg = MonitoringConfig.model_validate(project.monitoring_config)
    try:
        ref, _ = load_reference(db, project)
        ref_metrics = ref.metrics
    except Exception:
        ref_metrics = {}
    mv = db.scalar(
        select(ModelVersion).where(ModelVersion.project_id == project.id).order_by(ModelVersion.version)
    )
    derived = evaluate_alerts(hist, ref_metrics, cfg, set(mv.features) if mv else set())
    cps = [pd.Timestamp(h["checkpoint"]["as_of"]).to_pydatetime() for h in hist]
    return (
        {a["key"]: pd.Timestamp(a.get("last_active", a["first_seen"])).to_pydatetime() for a in derived},
        cps,
    )


def incidents_as_of(db: Session, project: Project, as_of: datetime) -> list[dict[str, Any]]:
    incs = list(
        db.scalars(
            select(Incident)
            .where(Incident.project_id == project.id, Incident.first_seen <= as_of)
            .order_by(Incident.first_seen.desc())
        )
    )
    alerts = alerts_as_of(db, project, as_of)
    activity, cps = alert_activity_as_of(db, project, as_of) if incs else ({}, [])
    last_cp = cps[-1] if cps else None
    out = []
    for inc in incs:
        mine = [a for a in alerts if a.incident_id == inc.id]
        if not mine:
            continue
        top = max(mine, key=lambda a: (SEVERITY_ORDER[a.severity], -a.id))
        last_active = max(activity.get(a.key, a.first_seen) for a in mine)
        out.append(
            {
                "incident": inc,
                "alerts": mine,
                "title": top.title,
                "severity": top.severity,
                "last_seen": last_active,
                "active": last_cp is not None and last_active >= last_cp,
            }
        )
    return out


def feature_distribution(
    db: Session,
    project: Project,
    feature: str,
    as_of: datetime,
    window_start: datetime | None,
    segment: str | None,
) -> dict[str, Any]:
    from sentinel_api.errors import ApiError

    contract = FeatureContract.model_validate(project.contract)
    spec = contract.field(feature)
    if spec is None:
        raise ApiError(404, "not_found", f"feature {feature} is not in the contract")
    cfg = MonitoringConfig.model_validate(project.monitoring_config)
    preds, _ = load_frames(db, project, until=as_of)
    ref, snap = load_reference(db, project)
    if window_start is None:
        start, end = as_of - timedelta(seconds=cfg.window_seconds), as_of
        cur = preds[(preds["event_time"] > start) & (preds["event_time"] <= end)]
    else:
        start, end = window_start, window_start + timedelta(seconds=cfg.window_seconds)
        cur = preds[(preds["event_time"] >= start) & (preds["event_time"] < end)]
    rf = ref.features
    seg_field = contract.segment_field
    if segment:
        cur = cur[cur[seg_field] == segment]
        rf = rf[rf[seg_field] == segment]
    base = {
        "feature": feature,
        "type": spec.type,
        "unit": spec.unit,
        "model_input": spec.model_input,
        "window": [start.isoformat(), end.isoformat()],
        "segment": segment,
        "as_of": as_of.isoformat(),
        "reference": {
            "name": snap.name,
            "n": len(rf),
            "period": [
                snap.period_start.isoformat() if snap.period_start else None,
                snap.period_end.isoformat() if snap.period_end else None,
            ],
        },
    }
    if feature not in cur.columns:
        return {**base, "reason": "feature_absent", "n_cur": 0}
    if spec.type in ("number", "integer"):
        h = histogram_comparison(rf[feature], cur[feature])
        return {**base, **h, "kind": "numeric"}
    from sentinel_core.drift.stats import categorical_drift

    c = categorical_drift(rf[feature], cur[feature])
    n_r, n_c = max(c["n_ref"], 1), max(c["n_cur"], 1)
    return {
        **base,
        "kind": "categorical",
        "categories": c["categories"],
        "ref_counts": c["ref_counts"],
        "cur_counts": c["cur_counts"],
        "ref": [v / n_r for v in c["ref_counts"]],
        "cur": [v / n_c for v in c["cur_counts"]],
        "n_ref": c["n_ref"],
        "n_cur": c["n_cur"],
        "jsd": c["jsd"],
        "unseen": c["unseen"],
        "missing_ref": c["missing_ref"],
        "missing_cur": c["missing_cur"],
    }


def _clean(o: Any) -> Any:
    """JSON-safe: NaN/inf → None, numpy scalars → python."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if not np.isfinite(f) else f
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.isoformat()
    return o
