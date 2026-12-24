"""Shape stored results for the UI. No statistics are computed here beyond selection
and formatting of values already produced by sentinel_core."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sentinel_core.monitoring.config import MonitoringConfig
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sentinel_api import schemas
from sentinel_api.models import (
    Alert,
    ApprovalDecision,
    CandidateEvaluation,
    Checkpoint,
    Deployment,
    ExperimentRun,
    Job,
    ModelVersion,
    PipelineVersion,
    Project,
)
from sentinel_api.services import monitoring as mon


def mv_out(mv: ModelVersion) -> schemas.ModelVersionOut:
    return schemas.ModelVersionOut(
        id=mv.id,
        version=mv.version,
        label=f"m{mv.version}",
        name=mv.name,
        family=mv.family,
        origin=mv.origin,
        artifact_sha256=mv.artifact_sha256,
        features=list(mv.features),
        threshold=mv.threshold,
        train_rows=mv.train_rows,
        train_checksum=mv.train_checksum,
        training_cutoff=mv.training_cutoff,
        val_metrics=mv.val_metrics or {},
        feature_importance=mv.feature_importance or {},
        lineage=mv.lineage or {},
        created_at=mv.created_at,
    )


def pv_out(db: Session, pv: PipelineVersion, serving_id: int | None) -> schemas.PipelineOut:
    mv = db.get(ModelVersion, pv.model_version_id)
    return schemas.PipelineOut(
        id=pv.id,
        version=pv.version,
        label=f"p{pv.version}",
        model_version_id=pv.model_version_id,
        model_label=f"m{mv.version}" if mv else "?",
        description=pv.description,
        spec=pv.spec,
        spec_hash=pv.spec_hash,
        parent_id=pv.parent_id,
        created_from_evaluation_id=pv.created_from_evaluation_id,
        created_at=pv.created_at,
        serving=pv.id == serving_id,
    )


def project_out(db: Session, p: Project) -> schemas.ProjectOut:
    dep = db.scalar(select(Deployment).where(Deployment.project_id == p.id))
    serving = None
    if dep:
        pv = db.get(PipelineVersion, dep.pipeline_version_id)
        serving = f"p{pv.version}" if pv else None
    latest = db.scalar(select(func.max(Checkpoint.as_of)).where(Checkpoint.project_id == p.id))
    return schemas.ProjectOut(
        id=p.id,
        workspace_id=p.workspace_id,
        slug=p.slug,
        name=p.name,
        description=p.description,
        positive_label=p.positive_label,
        clock=p.clock,
        run_id=p.run_id,
        created_at=p.created_at,
        serving=serving,
        latest_as_of=latest,
    )


def alert_out(a: Alert) -> schemas.AlertOut:
    return schemas.AlertOut(
        id=a.id,
        key=a.key,
        type=a.type,
        severity=a.severity,
        title=a.title,
        feature=a.feature,
        segment=a.segment,
        first_seen=a.first_seen,
        evidence=a.evidence,
        coverage_at_alert=a.coverage_at_alert,
        incident_id=a.incident_id,
    )


def _mv(m: dict[str, Any] | None) -> schemas.MetricValue:
    m = m or {}
    return schemas.MetricValue(
        value=m.get("value"),
        reason=m.get("reason"),
        raw_value=m.get("raw_value"),
        ci_low=m.get("ci_low"),
        ci_high=m.get("ci_high"),
        k=m.get("k"),
        n=m.get("n"),
    )


def timeline_point(w: dict[str, Any], model_inputs: set[str]) -> schemas.TimelinePoint:
    eff = w.get("drift_effects") or {}
    used = {k: v for k, v in eff.items() if k in model_inputs and v is not None}
    top = max(used, key=lambda k: used[k]) if used else None
    mat = w.get("maturity") or {}
    return schemas.TimelinePoint(
        start=w["start"],
        end=w["end"],
        partial=bool(w.get("partial")),
        revision_as_of=w["revision_as_of"],
        n=int(w.get("n_predictions") or 0),
        coverage=_mv(w.get("coverage")),
        positives=int(w.get("positives") or 0),
        mature=bool(mat.get("mature")),
        maturity_reason=mat.get("reason"),
        precision=_mv(w.get("precision")),
        recall=_mv(w.get("recall")),
        fpr=_mv(w.get("fpr")),
        average_precision=_mv(w.get("average_precision")),
        mean_score=w.get("mean_score"),
        predicted_positive_rate=(w.get("predicted_positive_rate") or {}).get("value"),
        drift_max_model_input=used[top] if top else None,
        drift_max_feature=top,
        drift_effects=eff,
        score_drift=w.get("score_drift"),
        integrity_violations=sum(int(f.get("count") or 0) for f in w.get("integrity") or []),
        model_versions=w.get("model_versions") or [],
        pipeline_versions=w.get("pipeline_versions") or [],
        segments=w.get("segments") or {},
    )


def incident_out(db: Session, project: Project, item: dict[str, Any], as_of: datetime) -> schemas.IncidentOut:
    inc = item["incident"]
    alerts: list[Alert] = item["alerts"]
    types = sorted({a.type for a in alerts})
    perf = [a for a in alerts if a.type == "performance"]
    cp = mon.checkpoint_as_of(db, project, as_of)
    cov = (((cp or {}).get("trailing") or {}).get("outcomes") or {}).get("coverage_trailing") or {}
    if perf:
        e = perf[0].evidence
        status = "measured impact"
        impact = f"{perf[0].title}: {e['value']:.3f} vs ref {e['reference']:.3f} (n={e['n']})"
    elif "label_delay" in types:
        a = next(a for a in alerts if a.type == "label_delay")
        status = "outcomes delayed"
        impact = (
            f"outcome coverage {a.evidence['value']:.0%} vs usual {a.evidence['baseline']:.0%}"
            + (f" for {a.segment}" if a.segment else "")
            + "; performance not measurable there yet"
        )
    elif "label_shift" in types:
        a = next(a for a in alerts if a.type == "label_shift")
        status = "base rate changed"
        impact = (
            f"{a.title}: {a.evidence['value']:.3f} vs ref {a.evidence['reference']:.3f} (n={a.evidence['n']})"
        )
    elif any(t in types for t in ("contract", "input_drift", "score_drift")):
        if all(a.type == "input_drift" and not a.evidence.get("model_input", True) for a in alerts):
            status = "signal, no model input affected"
        else:
            status = (
                "awaiting outcomes" if (cov.get("value") or 0) < 0.6 else "signal, impact not demonstrated"
            )
        impact = "not yet measured" if status == "awaiting outcomes" else "no demonstrated performance change"
    else:
        status, impact = "detector alarm", "see evidence"
    ev = db.scalar(
        select(CandidateEvaluation)
        .where(CandidateEvaluation.incident_id == inc.id)
        .order_by(CandidateEvaluation.id.desc())
    )
    dec = db.scalar(
        select(ApprovalDecision)
        .where(ApprovalDecision.project_id == project.id, ApprovalDecision.created_at >= inc.created_at)
        .order_by(ApprovalDecision.id.desc())
    )
    if dec is not None and dec.action == "approve" and (dec.clock is None or dec.clock <= as_of):
        nxt = "verify mitigation"
    elif ev is not None and ev.created_at and ev.decision_time <= as_of:
        nxt = {
            "queued": "evaluation queued",
            "running": "evaluating candidates",
            "forward_pending": "awaiting forward test",
            "complete": "review decision",
            "failed": "evaluation failed",
        }.get(ev.status, ev.status)
    elif not item.get("active", True):
        nxt = "review and resolve"
    elif "performance" in types or "contract" in types:
        nxt = "investigate"
    elif status == "outcomes delayed":
        nxt = "check outcome feed"
    elif status == "base rate changed":
        nxt = "review threshold"
    elif status == "signal, no model input affected":
        nxt = "no model change"
    else:
        nxt = "wait for outcomes"
    mv = db.scalar(
        select(ModelVersion).where(ModelVersion.project_id == project.id).order_by(ModelVersion.version)
    )
    return schemas.IncidentOut(
        id=inc.id,
        project_id=project.id,
        project_name=project.name,
        ordinal=inc.ordinal,
        title=item["title"],
        severity=item["severity"],
        status=inc.status,
        first_seen=inc.first_seen,
        last_seen=item["last_seen"],
        active=item.get("active", True),
        owner=inc.owner,
        alert_count=len(alerts),
        alert_types=types,
        evidence_status=status,
        impact=impact,
        next_action=nxt,
        model_version=f"m{mv.version}" if mv else None,
    )


def run_out(db: Session, r: ExperimentRun) -> schemas.RunOut:
    job = db.get(Job, r.job_id) if r.job_id else None
    start = None
    if r.project_id:
        p = db.get(Project, r.project_id)
        start = p.window_origin if p else None
    return schemas.RunOut(
        id=r.id,
        workspace_id=r.workspace_id,
        project_id=r.project_id,
        job_id=r.job_id,
        scenario=r.scenario,
        label=r.label,
        seed=r.seed,
        config=r.config,
        config_hash=r.config_hash,
        status=r.status,
        speed=r.speed,
        clock=r.clock,
        clock_end=r.clock_end,
        start_time=start,
        progress=r.progress or {},
        error=r.error,
        created_at=r.created_at,
        finished_at=r.finished_at,
        job_status=job.status if job else None,
    )


def reference_values(project: Project, ref_metrics: dict[str, Any], snap: Any) -> schemas.ReferenceValues:
    cfg = MonitoringConfig.model_validate(project.monitoring_config)
    return schemas.ReferenceValues(
        precision=(ref_metrics.get("precision") or {}).get("value"),
        recall=(ref_metrics.get("recall") or {}).get("value"),
        fpr=(ref_metrics.get("fpr") or {}).get("value"),
        average_precision=(ref_metrics.get("average_precision") or {}).get("value"),
        threshold=float(snap.metrics.get("threshold", 0.5)),
        n=snap.n_rows,
        period=[
            snap.period_start.isoformat() if snap.period_start else None,
            snap.period_end.isoformat() if snap.period_end else None,
        ],
        drift_cutoff=cfg.drift_effect_numeric,
    )
