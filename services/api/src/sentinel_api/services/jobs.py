"""PostgreSQL-backed durable job queue.

* enqueue: idempotent by ``idempotency_key`` (INSERT ... ON CONFLICT DO NOTHING).
* claim: ``FOR UPDATE SKIP LOCKED`` on the oldest runnable job. A job is runnable when
  queued and due, or running with an expired lease (its worker died).
* lease: the owner extends ``lease_expires_at`` while working (heartbeat).
* retry: failures re-queue with exponential backoff until ``max_attempts``; then failed.
* cancel: cooperative; handlers check ``cancel_requested`` between steps.

Handlers must be idempotent; the replay handler resumes from its persisted clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sentinel_api.models import Job


def now() -> datetime:
    return datetime.now(UTC)


def enqueue(
    db: Session,
    kind: str,
    payload: dict[str, Any],
    idempotency_key: str,
    workspace_id: int | None = None,
    max_attempts: int = 3,
) -> Job:
    stmt = insert(Job).values(
        kind=kind,
        payload=payload,
        idempotency_key=idempotency_key,
        workspace_id=workspace_id,
        max_attempts=max_attempts,
        status="queued",
        attempts=0,
        progress={},
        run_after=now(),
        created_at=now(),
        updated_at=now(),
        cancel_requested=False,
    )
    db.execute(stmt.on_conflict_do_nothing(index_elements=["idempotency_key"]))
    db.flush()
    job = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
    assert job is not None
    return job


CLAIM_SQL = text("""
UPDATE jobs SET status='running', lease_owner=:owner, lease_expires_at=now() + make_interval(secs => :lease),
       attempts = attempts + 1, started_at = coalesce(started_at, now()), updated_at = now()
WHERE id = (
  SELECT id FROM jobs
  WHERE ((status = 'queued' AND run_after <= now())
      OR (status = 'running' AND lease_expires_at < now()))
    AND cancel_requested = false
  ORDER BY created_at
  FOR UPDATE SKIP LOCKED
  LIMIT 1)
RETURNING id
""")


def claim(db: Session, owner: str, lease_s: int) -> Job | None:
    # expired + exhausted jobs become failed instead of being re-run forever
    db.execute(
        text("""UPDATE jobs SET status='failed', error=coalesce(error,'') || 'lease expired after final attempt',
                       finished_at=now(), updated_at=now()
                       WHERE status='running' AND lease_expires_at < now() AND attempts >= max_attempts""")
    )
    db.execute(
        text("""UPDATE jobs SET status='cancelled', finished_at=now(), updated_at=now()
                       WHERE cancel_requested AND status IN ('queued') """)
    )
    row = db.execute(CLAIM_SQL, {"owner": owner, "lease": lease_s}).first()
    db.commit()
    if row is None:
        return None
    job = db.get(Job, row[0], populate_existing=True)
    # End the read transaction: callers keep this session for the whole job, and an open
    # transaction would pin now() (lease checks) and a snapshot for the job's duration.
    db.commit()
    return job


def heartbeat(
    db: Session, job_id: int, owner: str, lease_s: int, progress: dict[str, Any] | None = None
) -> bool:
    """Extend the lease. Returns False if the lease was lost (another worker took over)."""
    values: dict[str, Any] = {"lease_expires_at": now() + timedelta(seconds=lease_s), "updated_at": now()}
    if progress is not None:
        values["progress"] = progress
    res = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.lease_owner == owner, Job.status == "running")
        .values(**values)
    )
    db.commit()
    return bool(res.rowcount)  # type: ignore[attr-defined]


def is_cancel_requested(db: Session, job_id: int) -> bool:
    return bool(db.scalar(select(Job.cancel_requested).where(Job.id == job_id)))


def complete(db: Session, job_id: int, owner: str, result: dict[str, Any] | None = None) -> None:
    db.execute(
        update(Job)
        .where(Job.id == job_id, Job.lease_owner == owner)
        .values(
            status="succeeded",
            result=result or {},
            finished_at=now(),
            updated_at=now(),
            lease_expires_at=None,
        )
    )
    db.commit()


def cancelled(db: Session, job_id: int, owner: str) -> None:
    db.execute(
        update(Job)
        .where(Job.id == job_id, Job.lease_owner == owner)
        .values(status="cancelled", finished_at=now(), updated_at=now(), lease_expires_at=None)
    )
    db.commit()


def fail(db: Session, job_id: int, owner: str, error: str) -> str:
    # fresh row, locked: the cached object may predate a lease takeover by another worker
    job = db.get(Job, job_id, populate_existing=True, with_for_update=True)
    if job is None or job.lease_owner != owner or job.status != "running":
        db.rollback()
        return "lost"
    if job.attempts >= job.max_attempts:
        job.status, job.finished_at = "failed", now()
        outcome = "failed"
    else:
        job.status = "queued"
        job.run_after = now() + timedelta(seconds=min(60, 2**job.attempts))
        outcome = "retry"
    job.error = error[-4000:]
    job.lease_owner, job.lease_expires_at, job.updated_at = None, None, now()
    db.commit()
    return outcome


def request_cancel(db: Session, job_id: int) -> Job | None:
    # locked fresh read so a concurrent claim cannot turn 'queued' into 'running' underneath us
    job = db.get(Job, job_id, populate_existing=True, with_for_update=True)
    if job is None:
        return None
    if job.status in ("queued", "running"):
        job.cancel_requested = True
        if job.status == "queued":
            job.status, job.finished_at = "cancelled", now()
        job.updated_at = now()
        db.commit()
    return job
