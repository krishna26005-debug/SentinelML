from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sentinel_core.repair.candidates import RecoveryPolicy
from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel_api import presenters, schemas
from sentinel_api.db import get_db
from sentinel_api.errors import ApiError, not_found
from sentinel_api.models import (
    ApprovalDecision,
    CandidateEvaluation,
    Incident,
    Investigation,
    PipelineVersion,
    Project,
)
from sentinel_api.routes.common import request_id, resolve_as_of
from sentinel_api.security import Principal, current_principal, project_for
from sentinel_api.services import audit, jobs, recovery, registry
from sentinel_api.services import monitoring as mon
from sentinel_api.services.investigation import build_incident_report, report_markdown

router = APIRouter(prefix="/v1", tags=["incidents", "recovery"])


def _incident(db: Session, me: Principal, incident_id: int, role: str = "viewer") -> tuple[Incident, Project]:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise not_found("incident")
    p = project_for(db, me, inc.project_id, role)
    return inc, p


@router.get("/projects/{project_id}/incidents", response_model=list[schemas.IncidentOut])
def list_incidents(
    project_id: int,
    as_of: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> list[schemas.IncidentOut]:
    p = project_for(db, me, project_id)
    as_of, _ = resolve_as_of(db, p, as_of)
    return [presenters.incident_out(db, p, i, as_of) for i in mon.incidents_as_of(db, p, as_of)]


@router.get("/incidents/{incident_id}")
def get_incident(
    incident_id: int,
    as_of: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    inc, p = _incident(db, me, incident_id)
    as_of, latest = resolve_as_of(db, p, as_of)
    if inc.first_seen > as_of:
        return {
            "visible": False,
            "reason": "incident_not_yet_opened",
            "first_seen": inc.first_seen,
            "as_of": as_of,
            "latest": latest,
            "project": presenters.project_out(db, p),
        }
    items = [i for i in mon.incidents_as_of(db, p, as_of) if i["incident"].id == inc.id]
    out = presenters.incident_out(db, p, items[0], as_of)
    evals = list(
        db.scalars(
            select(CandidateEvaluation)
            .where(CandidateEvaluation.incident_id == inc.id)
            .order_by(CandidateEvaluation.id.desc())
        )
    )
    return {
        "visible": True,
        "as_of": as_of,
        "latest": latest,
        "project": presenters.project_out(db, p),
        "incident": out,
        "alerts": [presenters.alert_out(a) for a in items[0]["alerts"]],
        "evaluations": [
            {
                "id": e.id,
                "status": e.status,
                "decision_time": e.decision_time,
                "winner": (e.selection or {}).get("winner"),
            }
            for e in evals
            if e.decision_time <= as_of
        ],
    }


@router.get("/incidents/{incident_id}/investigation")
def investigation(
    incident_id: int,
    as_of: datetime | None = None,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """Deterministic investigation using only evidence visible at ``as_of``."""
    inc, p = _incident(db, me, incident_id)
    as_of, _ = resolve_as_of(db, p, as_of)
    if inc.first_seen > as_of:
        raise ApiError(409, "incident_not_yet_opened", "the incident had not opened at this cursor")
    return build_incident_report(db, p, inc, as_of).model_dump(mode="json")


@router.get("/incidents/{incident_id}/report")
def export_report(
    incident_id: int,
    request: Request,
    as_of: datetime | None = None,
    format: Literal["markdown", "json"] = "markdown",
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> Any:
    inc, p = _incident(db, me, incident_id)
    as_of, _ = resolve_as_of(db, p, as_of)
    rep = build_incident_report(db, p, inc, as_of)
    if me.via != "anonymous":
        db.add(
            Investigation(incident_id=inc.id, as_of=as_of, mode=rep.mode, report=rep.model_dump(mode="json"))
        )
        audit.record(
            db,
            p.workspace_id,
            me.actor,
            "report.export",
            f"incident:{inc.id}",
            {"as_of": as_of.isoformat()},
            request_id(request),
        )
        db.commit()
    if format == "json":
        return rep.model_dump(mode="json")
    return PlainTextResponse(
        report_markdown(p, inc, rep),
        media_type="text/markdown",
        headers={"content-disposition": f'attachment; filename="incident-{inc.id}.md"'},
    )


class IncidentPatch(BaseModel):
    status: Literal["open", "investigating", "mitigated", "resolved", "dismissed"] | None = None
    owner: str | None = Field(None, max_length=320)
    reason: str = Field(min_length=3, max_length=1000)


@router.patch("/incidents/{incident_id}")
def patch_incident(
    incident_id: int,
    body: IncidentPatch,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    inc, p = _incident(db, me, incident_id, "operator")
    changes: dict[str, list[str | None]] = {}
    if body.status:
        changes["status"] = [inc.status, body.status]
        inc.status = body.status
    if body.owner is not None:
        changes["owner"] = [inc.owner, body.owner]
        inc.owner = body.owner
    audit.record(
        db,
        p.workspace_id,
        me.actor,
        "incident.update",
        f"incident:{inc.id}",
        {"changes": changes, "reason": body.reason},
        request_id(request),
    )
    db.commit()
    return {"id": inc.id, "status": inc.status, "owner": inc.owner}


# ---------------- recovery ----------------
def _eval_out(db: Session, ev: CandidateEvaluation) -> schemas.EvaluationOut:
    winner = (ev.selection or {}).get("winner") or "no_change"
    approval: dict[str, Any] = {}
    try:
        for kind in ev.candidates:
            approval[kind] = recovery.approval_status(db, ev, kind)
    except ApiError:
        approval = {}
    decisions = [
        {
            "id": d.id,
            "action": d.action,
            "candidate": d.candidate,
            "reason": d.reason,
            "actor": d.actor,
            "revision_before": d.revision_before,
            "revision_after": d.revision_after,
            "verification": d.verification,
            "clock": d.clock,
            "created_at": d.created_at,
        }
        for d in db.scalars(
            select(ApprovalDecision)
            .where(ApprovalDecision.evaluation_id == ev.id)
            .order_by(ApprovalDecision.id)
        )
    ]
    return schemas.EvaluationOut(
        id=ev.id,
        project_id=ev.project_id,
        incident_id=ev.incident_id,
        status=ev.status,
        decision_time=ev.decision_time,
        forward_end=ev.forward_end,
        policy=ev.policy,
        policy_hash=ev.policy_hash,
        serving_pipeline_version_id=ev.serving_pipeline_version_id,
        serving_revision=ev.serving_revision,
        candidates=ev.candidates,
        validation=ev.validation,
        selection={**(ev.selection or {}), "winner": winner},
        frozen_hash=ev.frozen_hash,
        forward=ev.forward,
        created_at=ev.created_at,
        approval=approval,
        decisions=decisions,
    )


@router.post("/incidents/{incident_id}/evaluations", response_model=schemas.EvaluationOut, status_code=202)
def create_evaluation(
    incident_id: int,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.EvaluationOut:
    """Freeze the current state as decision time and evaluate candidates in the worker."""
    inc, p = _incident(db, me, incident_id, "operator")
    dep = registry.get_deployment(db, p.id)
    t_d = mon.project_now(db, p)
    _, latest = resolve_as_of(db, p, None)
    policy = RecoveryPolicy()
    existing = db.scalar(
        select(CandidateEvaluation).where(
            CandidateEvaluation.incident_id == inc.id, CandidateEvaluation.decision_time == latest
        )
    )
    if existing:
        return _eval_out(db, existing)
    ev = CandidateEvaluation(
        project_id=p.id,
        incident_id=inc.id,
        status="queued",
        decision_time=latest,
        policy=policy.model_dump(),
        policy_hash=policy.policy_hash(),
        serving_pipeline_version_id=dep.pipeline_version_id,
        serving_revision=dep.revision,
    )
    db.add(ev)
    db.flush()
    job = jobs.enqueue(db, "evaluate", {"evaluation_id": ev.id}, f"evaluate:{ev.id}", p.workspace_id)
    ev.job_id = job.id
    if inc.status == "open":
        inc.status = "investigating"
    audit.record(
        db,
        p.workspace_id,
        me.actor,
        "evaluation.create",
        f"incident:{inc.id}",
        {"evaluation": ev.id, "decision_time": latest.isoformat(), "clock": t_d.isoformat()},
        request_id(request),
    )
    db.commit()
    return _eval_out(db, ev)


@router.get("/evaluations/{evaluation_id}", response_model=schemas.EvaluationOut)
def get_evaluation(
    evaluation_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> schemas.EvaluationOut:
    ev = db.get(CandidateEvaluation, evaluation_id)
    if ev is None:
        raise not_found("evaluation")
    project_for(db, me, ev.project_id)
    return _eval_out(db, ev)


@router.get("/projects/{project_id}/evaluations", response_model=list[schemas.EvaluationOut])
def list_evaluations(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.EvaluationOut]:
    p = project_for(db, me, project_id)
    return [
        _eval_out(db, e)
        for e in db.scalars(
            select(CandidateEvaluation)
            .where(CandidateEvaluation.project_id == p.id)
            .order_by(CandidateEvaluation.id.desc())
        )
    ]


@router.post("/evaluations/{evaluation_id}/approve")
def approve(
    evaluation_id: int,
    body: schemas.DecisionIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    ev = db.get(CandidateEvaluation, evaluation_id)
    if ev is None:
        raise not_found("evaluation")
    p = project_for(db, me, ev.project_id, "approver")
    dec = recovery.approve(
        db,
        ev,
        body.candidate,
        body.reason,
        me.actor,
        body.expected_revision,
        mon.project_now(db, p),
        request_id(request),
    )
    db.commit()
    return {"decision_id": dec.id, "revision": dec.revision_after, "verification": dec.verification}


@router.post("/evaluations/{evaluation_id}/reject")
def reject(
    evaluation_id: int,
    body: schemas.DecisionIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    ev = db.get(CandidateEvaluation, evaluation_id)
    if ev is None:
        raise not_found("evaluation")
    p = project_for(db, me, ev.project_id, "approver")
    dec = recovery.reject(
        db, ev, body.candidate, body.reason, me.actor, mon.project_now(db, p), request_id(request)
    )
    db.commit()
    return {"decision_id": dec.id}


@router.post("/projects/{project_id}/rollback")
def rollback(
    project_id: int,
    body: schemas.RollbackIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> dict[str, Any]:
    p = project_for(db, me, project_id, "approver")
    dec = recovery.rollback(
        db, p, body.reason, me.actor, body.expected_revision, mon.project_now(db, p), request_id(request)
    )
    db.commit()
    to = db.get(PipelineVersion, dec.to_pipeline_version_id)
    return {
        "decision_id": dec.id,
        "revision": dec.revision_after,
        "serving": f"p{to.version}" if to else None,
        "verification": dec.verification,
    }


@router.get("/projects/{project_id}/decisions")
def decisions(
    project_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[dict[str, Any]]:
    p = project_for(db, me, project_id)
    out = []
    for d in db.scalars(
        select(ApprovalDecision)
        .where(ApprovalDecision.project_id == p.id)
        .order_by(ApprovalDecision.id.desc())
    ):
        fr = db.get(PipelineVersion, d.from_pipeline_version_id) if d.from_pipeline_version_id else None
        to = db.get(PipelineVersion, d.to_pipeline_version_id) if d.to_pipeline_version_id else None
        out.append(
            {
                "id": d.id,
                "action": d.action,
                "candidate": d.candidate,
                "reason": d.reason,
                "actor": d.actor,
                "from": f"p{fr.version}" if fr else None,
                "to": f"p{to.version}" if to else None,
                "revision_before": d.revision_before,
                "revision_after": d.revision_after,
                "verification": d.verification,
                "clock": d.clock,
                "created_at": d.created_at,
                "evaluation_id": d.evaluation_id,
            }
        )
    return out
