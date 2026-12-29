from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pandas as pd
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.schema import FeatureContract
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sentinel_api import presenters, schemas
from sentinel_api.db import get_db
from sentinel_api.errors import ApiError, not_found
from sentinel_api.models import (
    ApprovalDecision,
    ExperimentRun,
    ModelVersion,
    PipelineVersion,
    PredictionEvent,
    Project,
    ReferenceSnapshot,
    Workspace,
)
from sentinel_api.routes.common import request_id, resolve_as_of
from sentinel_api.security import Principal, current_principal, project_for
from sentinel_api.services import audit, registry
from sentinel_api.services import monitoring as mon
from sentinel_api.services.ingest import (
    IngestResult,
    OutcomeIn,
    PredictionIn,
    ingest_outcomes,
    ingest_predictions,
)
from sentinel_api.settings import get_settings

router = APIRouter(prefix="/v1", tags=["projects"])


@router.get("/workspaces", response_model=list[schemas.WorkspaceOut])
def workspaces(
    db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.WorkspaceOut]:
    out = []
    for ws in db.scalars(select(Workspace).order_by(Workspace.id)):
        role = me.role_in(ws.id)
        if role is None:
            continue
        n = db.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == ws.id)) or 0
        out.append(
            schemas.WorkspaceOut(
                id=ws.id, slug=ws.slug, name=ws.name, kind=ws.kind, role=role, project_count=n
            )
        )
    return out


@router.get("/projects", response_model=list[schemas.ProjectOut])
def list_projects(
    workspace_id: int | None = None, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.ProjectOut]:
    q = select(Project).order_by(Project.id.desc())
    if workspace_id is not None:
        q = q.where(Project.workspace_id == workspace_id)
    return [
        presenters.project_out(db, p)
        for p in db.scalars(q)
        if me.role_in(p.workspace_id) and (me.key_project_id in (None, p.id))
    ]


class MonitoringWindowIn(BaseModel):
    """Per-project window sizes. Everything else comes from the versioned default policy."""

    window_seconds: int = Field(
        36_000,
        ge=3_600,
        le=30 * 86_400,
        description="Metric window. For data with a daily cycle use a multiple of 86400, "
        "so every window covers whole days like the reference does.",
    )
    checkpoint_seconds: int = Field(9_000, ge=600, le=7 * 86_400)


class ProjectIn(BaseModel):
    workspace_id: int
    name: str = Field(min_length=2, max_length=200)
    description: str = ""
    positive_label: str = "positive"
    contract: FeatureContract
    monitoring: MonitoringWindowIn | None = None


@router.post("/projects", response_model=schemas.ProjectOut, status_code=201)
def create_project(
    body: ProjectIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.ProjectOut:
    me.require(body.workspace_id, "operator")
    ws = db.get(Workspace, body.workspace_id)
    if ws is None:
        raise not_found("workspace")
    if ws.kind == "demo":
        raise ApiError(
            409,
            "demo_workspace",
            "the demo workspace holds replay projects only and is emptied by a demo reset; "
            "create projects in your own workspace",
        )
    slug = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:60] or "project"
    if db.scalar(select(Project).where(Project.workspace_id == ws.id, Project.slug == slug)):
        raise ApiError(409, "project_exists", f"a project named {slug} already exists in this workspace")
    if body.contract.positive_class != 1:
        raise ApiError(422, "unsupported_positive_class", "positive_class must be 1 (encode labels as 0/1)")
    mcfg = MonitoringConfig()
    if body.monitoring is not None:
        if body.monitoring.checkpoint_seconds > body.monitoring.window_seconds:
            raise ApiError(422, "invalid_monitoring", "checkpoint_seconds must not exceed window_seconds")
        mcfg = mcfg.model_copy(update=body.monitoring.model_dump())
    p = Project(
        workspace_id=ws.id,
        slug=slug,
        name=body.name,
        description=body.description,
        positive_label=body.positive_label,
        contract=body.contract.model_dump(mode="json"),
        contract_version=body.contract.version,
        clock="wall",
        monitoring_config=mcfg.model_dump(),
        window_origin=datetime(2020, 1, 1, tzinfo=UTC),
    )
    db.add(p)
    db.flush()
    audit.record(
        db, ws.id, me.actor, "project.create", f"project:{p.id}", {"name": p.name}, request_id(request)
    )
    db.commit()
    return presenters.project_out(db, p)


@router.get("/projects/{project_id}", response_model=schemas.ProjectOut)
def get_project(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> schemas.ProjectOut:
    return presenters.project_out(db, project_for(db, me, project_id))


@router.get("/projects/{project_id}/contract")
def get_contract(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> dict[str, Any]:
    p = project_for(db, me, project_id)
    return {"version": p.contract_version, "contract": p.contract, "monitoring_config": p.monitoring_config}


# ---------- registry ----------
class ExternalModelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    features: list[str]
    threshold: float | None = Field(None, ge=0, le=1)
    lineage: dict[str, Any] = Field(default_factory=dict)


@router.get("/projects/{project_id}/models", response_model=list[schemas.ModelVersionOut])
def list_models(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.ModelVersionOut]:
    p = project_for(db, me, project_id)
    return [
        presenters.mv_out(m)
        for m in db.scalars(
            select(ModelVersion).where(ModelVersion.project_id == p.id).order_by(ModelVersion.version)
        )
    ]


@router.post("/projects/{project_id}/models", response_model=schemas.ModelVersionOut, status_code=201)
def register_model(
    project_id: int,
    body: ExternalModelIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.ModelVersionOut:
    """Register an external model version (metadata only; monitored, never served). Artifacts are not accepted."""
    p = project_for(db, me, project_id, "operator")
    contract = FeatureContract.model_validate(p.contract)
    unknown = set(body.features) - {f.name for f in contract.fields}
    if unknown:
        raise ApiError(422, "unknown_features", "features not in the contract", sorted(unknown))
    mv = registry.register_external_model(db, p, body.name, body.features, body.threshold, body.lineage)
    audit.record(
        db,
        p.workspace_id,
        me.actor,
        "model.register",
        f"project:{p.id}",
        {"version": mv.version},
        request_id(request),
    )
    db.commit()
    return presenters.mv_out(mv)


@router.get("/projects/{project_id}/pipelines", response_model=list[schemas.PipelineOut])
def list_pipelines(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.PipelineOut]:
    p = project_for(db, me, project_id)
    dep = db.scalar(select(registry.Deployment).where(registry.Deployment.project_id == p.id))
    sid = dep.pipeline_version_id if dep else None
    return [
        presenters.pv_out(db, pv, sid)
        for pv in db.scalars(
            select(PipelineVersion)
            .where(PipelineVersion.project_id == p.id)
            .order_by(PipelineVersion.version)
        )
    ]


@router.get("/projects/{project_id}/deployment", response_model=schemas.DeploymentOut)
def deployment(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> schemas.DeploymentOut:
    p = project_for(db, me, project_id)
    dep = registry.get_deployment(db, p.id)
    pv = db.get(PipelineVersion, dep.pipeline_version_id)
    prev = (
        db.get(PipelineVersion, dep.previous_pipeline_version_id)
        if dep.previous_pipeline_version_id
        else None
    )
    assert pv is not None
    return schemas.DeploymentOut(
        project_id=p.id,
        environment=dep.environment,
        pipeline=presenters.pv_out(db, pv, pv.id),
        previous_pipeline=presenters.pv_out(db, prev, pv.id) if prev else None,
        revision=dep.revision,
        activated_at=dep.activated_at,
        activated_at_clock=dep.activated_at_clock,
        activated_by=dep.activated_by,
    )


class SandboxIn(BaseModel):
    records: list[dict[str, Any]] = Field(min_length=1, max_length=256)


@router.post("/projects/{project_id}/sandbox/predict")
def sandbox_predict(
    project_id: int,
    body: SandboxIn,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Score records with the pipeline the sandbox deployment is serving right now (verifies the active version)."""
    p = project_for(db, me, project_id, "viewer")
    dep = registry.get_deployment(db, p.id)
    pv = db.get(PipelineVersion, dep.pipeline_version_id)
    assert pv is not None
    s = registry.load_servable(db, pv)
    contract = FeatureContract.model_validate(p.contract)
    from sentinel_api.services.ingest import validate_features

    for i, r in enumerate(body.records):
        errs, _ = validate_features(r, contract)
        if errs:
            raise ApiError(
                422, "record_invalid", f"record {i}: {errs[0][2]}", {"index": i, "code": errs[0][0]}
            )
    scores, decisions, counts = registry.serve(s, pd.DataFrame(body.records))
    return {
        "pipeline": s["pipeline_label"],
        "model": s["model_label"],
        "deployment_revision": dep.revision,
        "threshold": s["threshold"],
        "normalized": counts,
        "predictions": [
            {"score": float(a), "decision": int(b)} for a, b in zip(scores, decisions, strict=True)
        ],
    }


# ---------- ingestion ----------
class PredictionBatch(BaseModel):
    records: list[PredictionIn]


class OutcomeBatch(BaseModel):
    records: list[OutcomeIn]


class ReferenceIn(BaseModel):
    name: str = "reference"
    rows: list[dict[str, Any]] = Field(min_length=30, max_length=50_000)
    threshold: float = Field(ge=0, le=1)
    model_version_id: int | None = None


@router.post("/projects/{project_id}/predictions", response_model=IngestResult)
def post_predictions(
    project_id: int,
    body: PredictionBatch,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> IngestResult:
    p = project_for(db, me, project_id, "operator")
    if p.clock == "replay":
        raise ApiError(409, "replay_project", "replay projects only accept data from their own replay")
    res = ingest_predictions(
        db, p, body.records, now=datetime.now(UTC), max_records=get_settings().max_batch_records
    )
    db.commit()
    return res


@router.post("/projects/{project_id}/outcomes", response_model=IngestResult)
def post_outcomes(
    project_id: int,
    body: OutcomeBatch,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> IngestResult:
    p = project_for(db, me, project_id, "operator")
    if p.clock == "replay":
        raise ApiError(409, "replay_project", "replay projects only accept data from their own replay")
    res = ingest_outcomes(
        db, p, body.records, now=datetime.now(UTC), max_records=get_settings().max_batch_records
    )
    db.commit()
    return res


@router.post("/projects/{project_id}/reference", status_code=201)
def post_reference(
    project_id: int,
    body: ReferenceIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Upload a reference window: rows with contract features plus ``__score`` and ``__label``."""
    from sentinel_core.monitoring.engine import reference_from_validation
    from sentinel_core.sim.generator import dataset_checksum

    p = project_for(db, me, project_id, "operator")
    df = pd.DataFrame(body.rows)
    missing = {"__score", "__label"} - set(df.columns)
    if missing:
        raise ApiError(422, "reference_invalid", f"reference rows need columns {sorted(missing)}")
    if not df["__label"].isin([0, 1]).all():
        raise ApiError(422, "reference_invalid", "__label must be 0/1")
    ref = reference_from_validation(
        df.rename(columns={"__label": "label"}), df["__score"].to_numpy(float), body.threshold
    )
    for s in db.scalars(select(ReferenceSnapshot).where(ReferenceSnapshot.project_id == p.id)):
        s.active = False
    snap = ReferenceSnapshot(
        project_id=p.id,
        model_version_id=body.model_version_id,
        name=body.name,
        rows=mon._clean(df.to_dict(orient="records")),
        n_rows=len(df),
        checksum=dataset_checksum(df),
        metrics={"threshold": body.threshold, "metrics": mon._clean(ref.metrics)},
    )
    db.add(snap)
    audit.record(
        db,
        p.workspace_id,
        me.actor,
        "reference.upload",
        f"project:{p.id}",
        {"rows": len(df)},
        request_id(request),
    )
    db.commit()
    return {"id": snap.id, "n_rows": snap.n_rows, "checksum": snap.checksum, "metrics": snap.metrics}


class MonitorIn(BaseModel):
    as_of: datetime | None = Field(
        None,
        description="Backfill: compute the checkpoint as of this past time instead of now. It must be later "
        "than the project's latest checkpoint (history is append-only) and not in the future.",
    )


@router.post("/projects/{project_id}/monitor")
def monitor_now(
    project_id: int,
    body: MonitorIn | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Compute a checkpoint now (or at ``as_of``, for backfilling history) for a wall-clock project."""
    from sentinel_api.models import Checkpoint

    p = project_for(db, me, project_id, "operator")
    if p.clock == "replay":
        raise ApiError(409, "replay_project", "replay checkpoints are computed by the replay")
    prev = db.scalar(select(func.max(Checkpoint.as_of)).where(Checkpoint.project_id == p.id))
    now = datetime.now(UTC)
    at = now
    if body is not None and body.as_of is not None:
        at = body.as_of if body.as_of.tzinfo else body.as_of.replace(tzinfo=UTC)
        if at > now:
            raise ApiError(422, "as_of_in_future", "as_of must not be in the future")
        if prev is not None and at <= prev:
            raise ApiError(
                409,
                "checkpoint_order",
                "as_of must be later than the latest checkpoint; history is append-only",
                {"latest": prev.isoformat()},
            )
    if p.window_origin is None or p.window_origin.year == 2020:
        first = db.scalar(
            select(func.min(PredictionEvent.event_time)).where(PredictionEvent.project_id == p.id)
        )
        if first is None:
            raise ApiError(409, "no_predictions", "no predictions ingested yet")
        p.window_origin = first.replace(minute=0, second=0, microsecond=0)
    info = mon.run_checkpoint(db, p, at, prev, None)
    db.commit()
    return info


# ---------- monitoring reads ----------
@router.get("/projects/{project_id}/timeline", response_model=schemas.TimelineOut)
def timeline(
    project_id: int,
    as_of: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.TimelineOut:
    p = project_for(db, me, project_id)
    as_of, latest = resolve_as_of(db, p, as_of)
    cfg = MonitoringConfig.model_validate(p.monitoring_config)
    mv = db.scalar(select(ModelVersion).where(ModelVersion.project_id == p.id).order_by(ModelVersion.version))
    inputs = set(mv.features) if mv else set()
    try:
        ref, snap = mon.load_reference(db, p)
        reference = presenters.reference_values(p, ref.metrics, snap)
    except ApiError:
        reference = schemas.ReferenceValues(
            precision=None,
            recall=None,
            fpr=None,
            average_precision=None,
            threshold=0.5,
            n=0,
            period=[None, None],
            drift_cutoff=cfg.drift_effect_numeric,
        )
    points = [presenters.timeline_point(w, inputs) for w in mon.windows_as_of(db, p, as_of)]
    decisions = [
        d
        for d in db.scalars(
            select(ApprovalDecision).where(ApprovalDecision.project_id == p.id).order_by(ApprovalDecision.id)
        )
        if d.clock is None or d.clock <= as_of
    ]
    deps = []
    for d in decisions:
        to = db.get(PipelineVersion, d.to_pipeline_version_id) if d.to_pipeline_version_id else None
        deps.append(
            {
                "action": d.action,
                "at": d.clock.isoformat() if d.clock else None,
                "to": f"p{to.version}" if to else None,
                "candidate": d.candidate,
                "actor": d.actor,
                "reason": d.reason,
            }
        )
    cp = mon.checkpoint_as_of(db, p, as_of)
    cov = (((cp or {}).get("trailing") or {}).get("outcomes") or {}).get("coverage_trailing")
    cps = [datetime.fromisoformat(t) for t in mon.checkpoint_times(db, p)]
    return schemas.TimelineOut(
        project_id=p.id,
        as_of=as_of,
        latest=latest,
        is_latest=as_of >= latest,
        clock=p.clock,
        window_seconds=cfg.window_seconds,
        checkpoint_seconds=cfg.checkpoint_seconds,
        origin=p.window_origin,
        points=points,
        reference=reference,
        checkpoints=cps,
        alerts=[presenters.alert_out(a) for a in mon.alerts_as_of(db, p, as_of)],
        deployments=deps,
        outcome_coverage_trailing=presenters._mv(cov) if cov else None,
    )


@router.get("/projects/{project_id}/overview", response_model=schemas.OverviewOut)
def overview(
    project_id: int,
    as_of: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.OverviewOut:
    p = project_for(db, me, project_id)
    as_of, latest = resolve_as_of(db, p, as_of)
    cfg = MonitoringConfig.model_validate(p.monitoring_config)
    mv = db.scalar(select(ModelVersion).where(ModelVersion.project_id == p.id).order_by(ModelVersion.version))
    dep = db.scalar(select(registry.Deployment).where(registry.Deployment.project_id == p.id))
    # serving as of the cursor: replay decision history
    decisions = [
        d
        for d in db.scalars(
            select(ApprovalDecision).where(ApprovalDecision.project_id == p.id).order_by(ApprovalDecision.id)
        )
        if d.clock is not None and d.clock <= as_of and d.action in ("approve", "rollback")
    ]
    pv = None
    if decisions:
        pv = db.get(PipelineVersion, decisions[-1].to_pipeline_version_id)
    elif dep:
        pv = db.scalar(
            select(PipelineVersion)
            .where(PipelineVersion.project_id == p.id)
            .order_by(PipelineVersion.version)
        )
    serving_mv = db.get(ModelVersion, pv.model_version_id) if pv else mv
    cp = mon.checkpoint_as_of(db, p, as_of)
    tr = (cp or {}).get("trailing") or {}
    windows = mon.windows_as_of(db, p, as_of)
    mature = [w for w in windows if (w.get("maturity") or {}).get("mature")]
    incs = [
        i for i in mon.incidents_as_of(db, p, as_of) if i["incident"].status not in ("resolved", "dismissed")
    ]
    from sentinel_core.monitoring.policy import SEVERITY_ORDER

    focus = (
        max(incs, key=lambda i: (SEVERITY_ORDER[i["severity"]], i["incident"].first_seen)) if incs else None
    )
    focus_out = presenters.incident_out(db, p, focus, as_of) if focus else None
    try:
        ref, _ = mon.load_reference(db, p)
        ref_ap = (ref.metrics.get("average_precision") or {}).get("value")
    except ApiError:
        ref_ap = None
    out = tr.get("outcomes") or {}
    cov = out.get("coverage_trailing") or {}
    n_tr = tr.get("n", 0)
    hrs = cfg.window_seconds / 3600
    strip = [
        schemas.StripItem(
            key="traffic",
            label="Traffic",
            value=float(n_tr),
            display=f"{n_tr:,}",
            unit="predictions",
            denominator=f"per {hrs:g} h event-time window",
            comparison="trailing window ending at cursor",
            status="ok" if n_tr >= cfg.min_window_n else ("unknown" if n_tr == 0 else "warn"),
        ),
        schemas.StripItem(
            key="coverage",
            label="Outcome coverage",
            value=cov.get("value"),
            display=f"{100 * cov['value']:.0f}%" if cov.get("value") is not None else "—",
            unit="%",
            denominator=f"{cov.get('k', 0):,} of {cov.get('n', 0):,} labelled",
            comparison=f"maturity threshold {100 * cfg.min_label_coverage:.0f}%",
            status="unknown"
            if cov.get("value") is None
            else ("ok" if cov["value"] >= cfg.min_label_coverage else "warn"),
        ),
    ]
    audit = tr.get("audit")
    if audit and audit.get("segments"):
        from sentinel_core.monitoring.audit_coverage import audit_shortfall

        # advice for whoever runs the audit, from the stored checkpoint: which segments the label-disagreement
        # rule cannot read yet. Segments with no audited pair at all are not listed in the checkpoint.
        short, segs = audit_shortfall(audit), audit["segments"]
        first = short[0] if short else None
        strip.append(
            schemas.StripItem(
                key="audit_coverage",
                label="Audit coverage",
                value=float(len(segs) - len(short)),
                display=f"{len(segs) - len(short)}/{len(segs)}",
                unit="segments",
                # the advice goes first: the strip truncates the second half of its subtitle
                denominator=(
                    f"{first['segment']}: {first['n']} of {audit['min_n']} needed"
                    if first
                    else f"each has ≥{audit['min_n']} audited outcomes"
                ),
                comparison=(
                    f"audit about {first['factor']:.1f}× as many {first['segment']}"
                    if first and first["factor"]
                    else (
                        f"no audited {first['segment']} outcomes" if first else "all segments can be checked"
                    )
                ),
                status="warn" if short else "ok",
            )
        )
    if mature:
        w = mature[-1]
        ap = (w.get("average_precision") or {}).get("value")
        worse = ap is not None and ref_ap is not None and ap < ref_ap - cfg.perf_margin
        strip.append(
            schemas.StripItem(
                key="primary_metric",
                label="Average precision",
                value=ap,
                display=f"{ap:.3f}" if ap is not None else "—",
                unit="AP",
                denominator=f"{w.get('n_labelled', 0):,} labelled · {w.get('positives', 0)} positives",
                comparison=f"latest mature window {w['start'][5:16].replace('T', ' ')}; ref {ref_ap:.3f}"
                if ref_ap
                else "no reference",
                status="fail" if worse else "ok",
            )
        )
    else:
        strip.append(
            schemas.StripItem(
                key="primary_metric",
                label="Average precision",
                value=None,
                display="—",
                unit="AP",
                denominator="no mature window yet",
                comparison=f"needs ≥{100 * cfg.min_label_coverage:.0f}% coverage and ≥{cfg.min_positives} positives",
                status="unknown",
            )
        )
    strip.append(
        schemas.StripItem(
            key="incidents",
            label="Open incidents",
            value=float(len(incs)),
            display=str(len(incs)),
            unit="incidents",
            denominator="as of cursor",
            comparison=(
                f"{sum(1 for i in incs if i['active'])} with active conditions" if incs else "all severities"
            ),
            status="fail"
            if any(i["active"] and i["severity"] in ("high", "critical") for i in incs)
            else ("warn" if incs else "ok"),
        )
    )
    # status sentence (every number from stored evidence)
    fmt = lambda t: t.strftime("%b %d %H:%M")  # noqa: E731
    action: dict[str, Any]
    state: schemas.OverviewState
    approved = [d for d in decisions if d.action == "approve"]
    last = decisions[-1] if decisions else None
    if n_tr == 0 and not windows:
        state, sentence = "empty", "No predictions have been observed yet."
        action = {"kind": "quickstart", "label": "Connect a model"}
    elif last is not None and last.action == "approve" and focus:
        state = "mitigated"
        sentence = (
            f"{pv.description if pv else 'New pipeline'} serving since {fmt(last.clock)} "
            f"after approval by {last.actor}; monitoring the incident for regression."
        )
        action = {"kind": "incident", "label": "Review mitigation", "incident_id": focus["incident"].id}
    elif focus and focus_out and not focus["active"]:
        state = "investigating"
        mw = mature[-1] if mature else None
        ap = (mw.get("average_precision") or {}).get("value") if mw else None
        tail = (
            f" Latest mature window AP {ap:.3f} (reference {ref_ap:.3f})."
            if ap is not None and ref_ap is not None
            else ""
        )
        sentence = (
            f"Incident #{focus['incident'].ordinal} ({focus['title']}) is still open, but none of its alert "
            f"conditions has held since {fmt(focus['last_seen'])}.{tail} Review and resolve it."
        )
        action = {"kind": "incident", "label": "Review incident", "incident_id": focus["incident"].id}
    elif focus and focus_out:
        alerts = focus["alerts"]
        perf = [a for a in alerts if a.type == "performance"]
        first = focus["incident"].first_seen
        if perf:
            e = perf[0].evidence
            state = "degraded"
            sentence = (
                f"{perf[0].title} since {fmt(perf[0].first_seen)}: {e['value']:.3f} vs reference "
                f"{e['reference']:.3f} on {e['n']:,} labelled predictions. First signal {fmt(first)}: "
                f"{focus['title'].lower()}."
            )
        elif focus_out.evidence_status == "signal, no model input affected":
            state = "investigating"
            sentence = (
                f"{focus['title']} since {fmt(first)}. The model does not use this feature and no "
                f"performance change is demonstrated on mature outcomes."
            )
        else:
            state = "investigating"
            c = focus["alerts"][0].coverage_at_alert.get("trailing")
            covered = [w for w in mature if datetime.fromisoformat(w["end"]) > first]
            tail = (
                "no outcome-mature window covers the period after onset yet, so impact is not yet measurable."
                if not covered
                else f"{len(covered)} outcome-mature window(s) after onset show no performance alert."
            )
            sentence = (
                f"{focus['title']} first seen {fmt(first)}. When it fired, "
                f"{100 * (c or 0):.0f}% of outcomes for the trailing window had arrived; {tail}"
            )
        action = {"kind": "incident", "label": "Open incident", "incident_id": focus["incident"].id}
    elif not mature:
        state = "insufficient_evidence"
        sentence = (
            f"No alerts. Outcomes are still immature ({100 * (cov.get('value') or 0):.0f}% coverage); "
            f"input integrity and drift are being monitored."
        )
        action = {"kind": "drift", "label": "Explore inputs"}
    else:
        w = mature[-1]
        ap = (w.get("average_precision") or {}).get("value")
        state = "healthy"
        sentence = (
            f"No open incidents. Latest mature window AP {ap:.3f} on {w.get('n_labelled', 0):,} labelled "
            f"predictions (reference {ref_ap:.3f})."
            if ap is not None and ref_ap is not None
            else "No open incidents."
        )
        action = {"kind": "drift", "label": "Explore inputs"}
    if approved and not focus and state not in ("empty",):
        state = "mitigated" if last and last.action == "approve" else state
    drift = tr.get("drift") or {}
    tops = sorted(
        (
            {
                "feature": f,
                "effect": d.get("effect"),
                "qvalue": d.get("qvalue"),
                "flagged": d.get("flagged"),
                "model_input": d.get("model_input"),
                "n_cur": d.get("n_cur"),
                "n_ref": d.get("n_ref"),
                "type": d.get("type"),
                "unit": d.get("unit"),
                "top_segment": _top_segment(d),
            }
            for f, d in drift.items()
            if d.get("effect") is not None
        ),
        key=lambda x: -(x["effect"] or 0),
    )[:6]
    seg = None
    seg_name = None
    if focus:
        seg_name = next((a.segment for a in focus["alerts"] if a.segment), None)
    if seg_name is None and tops and tops[0]["flagged"]:
        seg_name = tops[0]["top_segment"]
    if seg_name and windows:
        sw = (windows[-1].get("segments") or {}).get(seg_name)
        msw = (mature[-1].get("segments") or {}).get(seg_name) if mature else None
        seg = {
            "segment": seg_name,
            "current": sw,
            "mature": msw,
            "mature_window": mature[-1]["start"] if mature else None,
            "current_window": windows[-1]["start"],
        }
    run_info = None
    if p.run_id:
        run = db.get(ExperimentRun, p.run_id)
        if run:
            run_info = presenters.run_out(db, run).model_dump(mode="json")
    return schemas.OverviewOut(
        project=presenters.project_out(db, p),
        as_of=as_of,
        latest=latest,
        is_latest=as_of >= latest,
        model_label=f"m{serving_mv.version}" if serving_mv else None,
        pipeline_label=f"p{pv.version}" if pv else None,
        pipeline_description=pv.description if pv else None,
        state=state,
        sentence=sentence,
        primary_action=action,
        strip=strip,
        focus_incident=focus_out,
        top_features=tops,
        affected_segment=seg,
        run=run_info,
    )


def _top_segment(d: dict[str, Any]) -> str | None:
    segs = d.get("segments") or {}
    ranked = sorted(
        ((s, v.get("wasserstein_norm")) for s, v in segs.items() if v.get("wasserstein_norm") is not None),
        key=lambda x: -x[1],
    )
    return ranked[0][0] if ranked else None


@router.get("/projects/{project_id}/drift")
def drift(
    project_id: int,
    as_of: datetime | None = None,
    window_start: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Feature ranking by effect size for the trailing window (default) or a tumbling window."""
    p = project_for(db, me, project_id)
    as_of, latest = resolve_as_of(db, p, as_of)
    cfg = MonitoringConfig.model_validate(p.monitoring_config)
    if window_start is None:
        cp = mon.checkpoint_as_of(db, p, as_of)
        tr = (cp or {}).get("trailing") or {}
        feats, win = tr.get("drift") or {}, [tr.get("start"), tr.get("end")]
        integrity, scale = tr.get("integrity") or [], tr.get("scale_signatures") or {}
        reason = tr.get("reason")
    else:
        ws = [
            w
            for w in mon.windows_as_of(db, p, as_of, full=True)
            if pd.Timestamp(w["start"]) == pd.Timestamp(window_start)
        ]
        if not ws:
            return {"as_of": as_of, "latest": latest, "features": [], "reason": "no_window", "window": None}
        feats, win, integrity, scale, reason = (
            ws[0].get("drift") or {},
            [ws[0]["start"], ws[0]["end"]],
            ws[0].get("integrity") or [],
            {},
            ws[0].get("window_reason"),
        )
    rows = []
    for f, d in feats.items():
        rows.append(
            {
                "feature": f,
                **{
                    k: d.get(k)
                    for k in (
                        "type",
                        "effect",
                        "effect_cutoff",
                        "pvalue",
                        "qvalue",
                        "flagged",
                        "model_input",
                        "unit",
                        "n_ref",
                        "n_cur",
                        "missing_ref",
                        "missing_cur",
                        "ks",
                        "wasserstein",
                        "jsd",
                        "median_ref",
                        "median_cur",
                        "unseen",
                        "reason",
                        "tie_fraction_cur",
                    )
                },
                "segments": d.get("segments"),
                "top_segment": _top_segment(d),
            }
        )
    rows.sort(key=lambda r: -(r["effect"] or -1))
    return {
        "as_of": as_of,
        "latest": latest,
        "window": win,
        "features": rows,
        "integrity": integrity,
        "scale_signatures": scale,
        "reason": reason,
        "q_alpha": cfg.drift_q_alpha,
        "assumptions": {
            "ks": "two-sample KS assumes independent observations; with heavy ties p-values are conservative",
            "multiple_testing": f"Benjamini–Hochberg across {len(rows)} features at each look; alerts also require "
            f"an effect size ≥ cutoff and {cfg.drift_persistence} consecutive checkpoints",
            "wasserstein": "1-Wasserstein in feature units, normalised by the reference IQR",
            "jsd": "Jensen–Shannon divergence, log base 2, union of categories, missing as a category",
        },
    }


@router.get("/projects/{project_id}/features/{feature}/distribution")
def distribution(
    project_id: int,
    feature: str,
    as_of: datetime | None = None,
    window_start: datetime | None = None,
    segment: str | None = Query(None, max_length=128),
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    p = project_for(db, me, project_id)
    as_of, _ = resolve_as_of(db, p, as_of)
    return mon._clean(mon.feature_distribution(db, p, feature, as_of, window_start, segment))


@router.delete("/projects/{project_id}/data")
def delete_project_data(
    project_id: int,
    request: Request,
    before: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Data minimisation: delete prediction and outcome rows (optionally older than ``before``).
    Derived metrics/alerts are retained as aggregates; see docs/security.md for limitations."""
    from sqlalchemy import delete

    from sentinel_api.models import OutcomeEvent

    p = project_for(db, me, project_id, "approver")
    q1 = delete(PredictionEvent).where(PredictionEvent.project_id == p.id)
    q2 = delete(OutcomeEvent).where(OutcomeEvent.project_id == p.id)
    if before is not None:
        q1 = q1.where(PredictionEvent.event_time < before)
        q2 = q2.where(OutcomeEvent.arrived_at < before)
    n1 = db.execute(q1).rowcount  # type: ignore[attr-defined]
    n2 = db.execute(q2).rowcount  # type: ignore[attr-defined]
    audit.record(
        db,
        p.workspace_id,
        me.actor,
        "data.delete",
        f"project:{p.id}",
        {"predictions": n1, "outcomes": n2, "before": before.isoformat() if before else None},
        request_id(request),
    )
    db.commit()
    return {"deleted_predictions": n1, "deleted_outcomes": n2}


@router.get("/projects/{project_id}/predictions")
def recent_predictions(
    project_id: int,
    limit: int = Query(20, ge=1, le=500),
    after: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Most recent predictions (or the first ``limit`` after ``after``) with the pipeline that scored them."""
    p = project_for(db, me, project_id)
    q = select(PredictionEvent).where(PredictionEvent.project_id == p.id)
    if after is not None:
        q = q.where(PredictionEvent.observed_at > after).order_by(PredictionEvent.observed_at)
    else:
        q = q.order_by(PredictionEvent.observed_at.desc())
    rows = list(db.scalars(q.limit(limit)))
    return {
        "items": [
            {
                "prediction_id": r.prediction_id,
                "event_time": r.event_time,
                "observed_at": r.observed_at,
                "segment": r.segment,
                "score": r.score,
                "decision": r.decision,
                "threshold": r.threshold,
                "model_version": r.model_version,
                "pipeline_version": r.pipeline_version,
                "amount": r.features.get("amount"),
                "amount_unit": r.features.get("amount_unit"),
            }
            for r in rows
        ]
    }
