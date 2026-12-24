from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sentinel_api import __version__, schemas
from sentinel_api.db import get_db
from sentinel_api.models import Job, WorkerHeartbeat
from sentinel_api.settings import get_settings

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up. Does not touch dependencies."""
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness: database reachable and migrated."""
    try:
        rev = db.execute(text("select version_num from alembic_version")).scalar()
        return JSONResponse({"status": "ready", "migration": rev})
    except Exception as e:
        return JSONResponse({"status": "not_ready", "detail": type(e).__name__}, status_code=503)


@router.get("/v1/status", response_model=schemas.StatusOut)
def status(db: Session = Depends(get_db)) -> schemas.StatusOut:
    now = datetime.now(UTC)
    services = [
        schemas.ServiceState(name="api", status="ok", detail=f"mode={get_settings().mode}", checked_at=now)
    ]
    rev = None
    queue: dict[str, int] = {}
    try:
        rev = db.execute(text("select version_num from alembic_version")).scalar()
        services.append(
            schemas.ServiceState(name="database", status="ok", detail=f"migration {rev}", checked_at=now)
        )
        beats = list(
            db.scalars(select(WorkerHeartbeat).where(WorkerHeartbeat.seen_at > now - timedelta(seconds=20)))
        )
        services.append(
            schemas.ServiceState(
                name="worker",
                status="ok" if beats else "down",
                detail=f"{len(beats)} live worker(s)" if beats else "no worker heartbeat in the last 20 s",
                checked_at=now,
            )
        )
        for st, n in db.execute(select(Job.status, func.count()).group_by(Job.status)).all():
            queue[st] = n
    except Exception as e:
        services.append(
            schemas.ServiceState(name="database", status="down", detail=type(e).__name__, checked_at=now)
        )
    return schemas.StatusOut(
        mode=get_settings().mode, version=__version__, services=services, migration_revision=rev, queue=queue
    )
