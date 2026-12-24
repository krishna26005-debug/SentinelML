from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sentinel_api.models import Checkpoint, Project
from sentinel_api.services import monitoring as mon


def request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def resolve_as_of(db: Session, project: Project, as_of: datetime | None) -> tuple[datetime, datetime]:
    """Clamp the cursor to [.., latest checkpoint]. Returns (as_of, latest). Scrubbing is read-only and
    can never look past what the system knew at its latest checkpoint."""
    latest = db.scalar(select(func.max(Checkpoint.as_of)).where(Checkpoint.project_id == project.id))
    if latest is None:
        latest = mon.project_now(db, project) if project.clock == "replay" else datetime.now(UTC)
    if as_of is None:
        return latest, latest
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=UTC)
    return min(as_of, latest), latest
