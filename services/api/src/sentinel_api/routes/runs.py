from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sentinel_api import presenters, schemas
from sentinel_api.db import get_db, session_factory
from sentinel_api.errors import ApiError, not_found
from sentinel_api.models import ExperimentRun, Job, Project, Workspace
from sentinel_api.routes.common import request_id
from sentinel_api.security import Principal, current_principal
from sentinel_api.services import audit, jobs
from sentinel_api.services.scenarios import PRESETS, RunConfig

router = APIRouter(prefix="/v1", tags=["runs"])


def _demo_ws(db: Session) -> Workspace:
    ws = db.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if ws is None:
        ws = Workspace(slug="demo", name="Demo workspace", kind="demo")
        db.add(ws)
        db.flush()
    return ws


@router.get("/scenarios")
def scenarios() -> list[dict[str, Any]]:
    from sentinel_core.sim.faults import DEFAULT_SEVERITY

    return [{"id": k, **v, "default_severity": DEFAULT_SEVERITY.get(v["kind"])} for k, v in PRESETS.items()]


@router.post("/runs/preview")
def preview(body: RunConfig) -> dict[str, Any]:
    """Validate and resolve a configuration without running it."""
    r = body.resolved()
    end = r["onset_event"] + r["duration_events"]
    return {
        "resolved": r,
        "config_hash": body.config_hash(),
        "timeline": {
            "events": r["n_replay"],
            "onset_event": r["onset_event"],
            "end_event": min(end, r["n_replay"] + 1),
            "label_lag_events": r["label_lag_events"],
            "event_interval_s": 36,
            "estimated_wall_seconds": None if body.speed == 0 else round(r["n_replay"] / body.speed, 1),
        },
        "excluded": [] if r["onset_event"] < r["n_replay"] else ["onset is after the end of the stream"],
    }


@router.post("/runs", response_model=schemas.RunOut, status_code=202)
def create_run(
    body: RunConfig,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.RunOut:
    ws = _demo_ws(db)
    db.commit()
    if me.via == "local":  # the demo workspace may have been created by this request
        me.roles.setdefault(ws.id, "approver")
    me.require(ws.id, "operator")
    r = body.resolved()
    run = ExperimentRun(
        workspace_id=ws.id,
        scenario=body.scenario,
        label=r["label"],
        seed=body.seed,
        config=r,
        config_hash=body.config_hash(),
        status="queued",
        speed=body.speed,
        progress={"phase": "queued"},
    )
    db.add(run)
    db.flush()
    job = jobs.enqueue(db, "replay", {"run_id": run.id}, f"replay:{run.id}", ws.id, max_attempts=5)
    run.job_id = job.id
    audit.record(db, ws.id, me.actor, "run.create", f"run:{run.id}", {"config": r}, request_id(request))
    db.commit()
    return presenters.run_out(db, run)


@router.get("/runs", response_model=list[schemas.RunOut])
def list_runs(
    db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> list[schemas.RunOut]:
    return [
        presenters.run_out(db, r)
        for r in db.scalars(select(ExperimentRun).order_by(ExperimentRun.id.desc()).limit(100))
        if me.role_in(r.workspace_id)
    ]


def _run(db: Session, me: Principal, run_id: int, role: str = "viewer") -> ExperimentRun:
    r = db.get(ExperimentRun, run_id)
    if r is None:
        raise not_found("run")
    me.require(r.workspace_id, role)
    return r


@router.get("/runs/{run_id}", response_model=schemas.RunOut)
def get_run(
    run_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> schemas.RunOut:
    return presenters.run_out(db, _run(db, me, run_id))


class ControlIn(BaseModel):
    action: Literal["pause", "resume", "speed", "cancel"]
    speed: float | None = Field(None, ge=0, le=100_000)


@router.post("/runs/{run_id}/control", response_model=schemas.RunOut)
def control(
    run_id: int,
    body: ControlIn,
    request: Request,
    db: Session = Depends(get_db),
    me: Principal = Depends(current_principal),
) -> schemas.RunOut:
    r = _run(db, me, run_id, "operator")
    if r.status in ("finished", "failed", "cancelled"):
        raise ApiError(409, "run_not_active", f"run is {r.status}")
    if body.action == "pause":
        r.status = "paused"
    elif body.action == "resume":
        r.status = "running" if r.status in ("paused", "running") else r.status
    elif body.action == "speed":
        if body.speed is None:
            raise ApiError(422, "speed_required", "speed is required")
        r.speed = body.speed
    elif body.action == "cancel":
        r.status = "cancelled"
        if r.job_id:
            jobs.request_cancel(db, r.job_id)
    audit.record(
        db,
        r.workspace_id,
        me.actor,
        f"run.{body.action}",
        f"run:{r.id}",
        {"speed": body.speed},
        request_id(request),
    )
    db.commit()
    return presenters.run_out(db, r)


@router.get("/runs/{run_id}/review")
def review(
    run_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> dict[str, Any]:
    """Experiment review: reveals sealed generator truth and the clean twin. Available after the run finishes."""
    r = _run(db, me, run_id)
    if r.status != "finished":
        raise ApiError(
            409,
            "review_unavailable",
            "experiment review opens after the run finishes, so truth cannot "
            "leak into the live investigation",
        )
    truth = dict(r.truth or {})
    truth.pop("affected_ids", None)
    return {"run": presenters.run_out(db, r).model_dump(mode="json"), "truth": truth, "review": r.review}


@router.get("/runs/{run_id}/events")
async def run_events(
    run_id: int, request: Request, me: Principal = Depends(current_principal)
) -> StreamingResponse:
    """Server-sent events with run progress. Reconnect with Last-Event-ID; clients fall back to polling."""
    db0 = session_factory()()
    try:
        _run(db0, me, run_id)
    finally:
        db0.close()
    last = request.headers.get("last-event-id")
    start = int(last) + 1 if last and last.isdigit() else 0

    async def gen():  # type: ignore[no-untyped-def]
        seq = start
        prev = None
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                break
            db = session_factory()()
            try:
                r = db.get(ExperimentRun, run_id)
                payload = presenters.run_out(db, r).model_dump(mode="json") if r else {"deleted": True}
            finally:
                db.close()
            body = json.dumps(payload)
            if body != prev:
                yield f"id: {seq}\nevent: run\ndata: {body}\n\n"
                seq += 1
                prev = body
            else:
                yield ": keep-alive\n\n"
            if not r or payload.get("status") in ("finished", "failed", "cancelled"):
                break
            await asyncio.sleep(1.0)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no", "connection": "keep-alive"},
    )


@router.get("/jobs/{job_id}", response_model=schemas.JobOut)
def get_job(
    job_id: int, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> schemas.JobOut:
    j = db.get(Job, job_id)
    if j is None or (j.workspace_id is not None and me.role_in(j.workspace_id) is None):
        raise not_found("job")
    return schemas.JobOut(
        id=j.id,
        kind=j.kind,
        status=j.status,
        attempts=j.attempts,
        max_attempts=j.max_attempts,
        progress=j.progress or {},
        error=j.error,
        created_at=j.created_at,
        finished_at=j.finished_at,
    )


@router.post("/workspaces/demo/reset")
def reset_demo(
    request: Request, db: Session = Depends(get_db), me: Principal = Depends(current_principal)
) -> dict[str, Any]:
    """Explicit reset limited to the demo workspace: cancels its runs and deletes its projects."""
    ws = db.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if ws is None:
        return {"deleted_projects": 0}
    me.require(ws.id, "operator")
    for r in db.scalars(select(ExperimentRun).where(ExperimentRun.workspace_id == ws.id)):
        if r.job_id:
            jobs.request_cancel(db, r.job_id)
    n = db.execute(delete(Project).where(Project.workspace_id == ws.id)).rowcount  # type: ignore[attr-defined]
    db.execute(delete(ExperimentRun).where(ExperimentRun.workspace_id == ws.id))
    audit.record(db, ws.id, me.actor, "demo.reset", "workspace:demo", {"projects": n}, request_id(request))
    db.commit()
    return {"deleted_projects": n, "at": datetime.now(UTC).isoformat()}
