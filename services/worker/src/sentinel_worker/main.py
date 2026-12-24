"""Worker process: bounded concurrency over the PostgreSQL job queue.

Kinds: ``replay`` (experiment run), ``evaluate`` (recovery evaluation, validation phase).
A worker that dies leaves its lease to expire; another worker resumes the job.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import socket
import threading
import traceback
import uuid
from datetime import UTC, datetime
from typing import Any

from sentinel_api.db import session_factory
from sentinel_api.models import CandidateEvaluation, ExperimentRun, WorkerHeartbeat
from sentinel_api.services import jobs
from sentinel_api.settings import get_settings
from sqlalchemy.dialects.postgresql import insert

log = logging.getLogger("sentinel.worker")
STOP = threading.Event()


def _beat(worker_id: str, info: dict[str, Any]) -> None:
    db = session_factory()()
    try:
        db.execute(
            insert(WorkerHeartbeat)
            .values(worker_id=worker_id, seen_at=datetime.now(UTC), info=info)
            .on_conflict_do_update(
                index_elements=["worker_id"], set_={"seen_at": datetime.now(UTC), "info": info}
            )
        )
        db.commit()
    finally:
        db.close()


def handle(job_id: int, kind: str, payload: dict[str, Any], owner: str) -> dict[str, Any]:
    from sentinel_worker.replay import run_replay_job

    s = get_settings()
    db = session_factory()()
    hb_db = session_factory()()
    try:

        def heartbeat(progress: dict[str, Any] | None = None) -> bool:
            return jobs.heartbeat(hb_db, job_id, owner, s.worker_lease_s, progress)

        def cancelled() -> bool:
            return jobs.is_cancel_requested(hb_db, job_id)

        if kind == "replay":
            return run_replay_job(db, payload["run_id"], heartbeat, cancelled)
        if kind == "evaluate":
            from sentinel_api.services.recovery import run_evaluation

            ev = db.get(CandidateEvaluation, payload["evaluation_id"])
            if ev is None:
                return {"error": "evaluation not found"}
            if ev.status in ("forward_pending", "complete"):
                return {"status": ev.status}  # idempotent on duplicate delivery
            # 'running' here means a previous worker died mid-evaluation; its uncommitted work was
            # rolled back, so re-running is safe.
            ev.status = "running"
            db.commit()
            heartbeat({"phase": "training candidates"})
            run_evaluation(db, ev)
            db.commit()
            return {"status": ev.status, "winner": ev.selection.get("winner")}
        raise ValueError(f"unknown job kind {kind}")
    except Exception:
        db.rollback()
        if kind == "replay":
            run = db.get(ExperimentRun, payload.get("run_id"))
            if run is not None:
                run.error = traceback.format_exc()[-2000:]
                db.commit()
        if kind == "evaluate":
            ev = db.get(CandidateEvaluation, payload.get("evaluation_id"))
            if ev is not None:
                ev.status = "failed"
                db.commit()
        raise
    finally:
        db.close()
        hb_db.close()


def slot(worker_id: str, n: int) -> None:
    s = get_settings()
    owner = f"{worker_id}/{n}"
    while not STOP.is_set():
        db = session_factory()()
        try:
            job = jobs.claim(db, owner, s.worker_lease_s)
            if job is None:
                db.close()
                STOP.wait(0.5)
                continue
            log.info("claimed job %s kind=%s attempt=%s", job.id, job.kind, job.attempts)
            try:
                result = handle(job.id, job.kind, job.payload, owner)
                if result.get("status") == "cancelled":
                    jobs.cancelled(db, job.id, owner)
                else:
                    jobs.complete(db, job.id, owner, result)
                log.info("job %s done: %s", job.id, result)
            except Exception as e:
                outcome = jobs.fail(db, job.id, owner, traceback.format_exc())
                log.error("job %s failed (%s): %s", job.id, outcome, e)
                if job.kind == "replay" and outcome == "failed":
                    run = db.get(ExperimentRun, job.payload.get("run_id"))
                    if run is not None:
                        run.status = "failed"
                        db.commit()
        finally:
            db.close()


def run() -> None:
    logging.basicConfig(
        level=os.environ.get("SENTINEL_LOG_LEVEL", "INFO"),
        format='{"t":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    s = get_settings()
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    log.info("worker %s starting with %d slots", worker_id, s.worker_concurrency)
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(ValueError):  # not on the main thread (tests)
            signal.signal(sig, lambda *_: STOP.set())
    threads = [
        threading.Thread(target=slot, args=(worker_id, i), daemon=True) for i in range(s.worker_concurrency)
    ]
    for t in threads:
        t.start()
    while not STOP.is_set():
        try:
            _beat(worker_id, {"slots": s.worker_concurrency, "pid": os.getpid()})
        except Exception as e:  # database briefly unavailable
            log.warning("heartbeat failed: %s", e)
        STOP.wait(5)
    log.info("worker %s stopping", worker_id)
    for t in threads:
        t.join(timeout=10)


if __name__ == "__main__":
    run()
