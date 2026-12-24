"""A worker dies mid-replay; another worker resumes the run after the lease expires.

The resumed run must finish with every replay event ingested exactly once (12,000 for the
default stream, including the event at exactly start_time).
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

pytestmark = [pytest.mark.db, pytest.mark.slow]


def test_replay_survives_a_worker_crash(client: Any) -> None:
    from sentinel_api.db import session_factory
    from sentinel_api.models import ExperimentRun, Job, PredictionEvent
    from sentinel_api.services import jobs
    from sentinel_worker import main as wm
    from sentinel_worker.replay import setup, step
    from sqlalchemy import func, select, text

    db = session_factory()()
    try:
        db.execute(
            text(
                "UPDATE jobs SET status='cancelled', cancel_requested=true WHERE status IN ('queued','running')"
            )
        )
        db.commit()
        run_id = client.post("/v1/runs", json={"scenario": "unit_fault", "seed": 5, "speed": 0}).json()["id"]
        run = db.get(ExperimentRun, run_id)
        assert run is not None

        # the doomed worker claims the job and replays a few steps, committing progress like the real loop
        job = jobs.claim(db, "doomed-worker", lease_s=2)
        assert job is not None and job.id == run.job_id
        project = setup(db, run)
        run.status = "running"
        db.commit()
        for _ in range(4):
            step(db, run, project)
            db.commit()
        clock_at_crash = run.clock
        partial = db.scalar(
            select(func.count()).select_from(PredictionEvent).where(PredictionEvent.project_id == project.id)
        )
        assert partial and partial < 12_000
        # ...and dies: no heartbeat, no completion.
    finally:
        db.close()

    wm.STOP.clear()
    t = threading.Thread(target=wm.slot, args=("rescue-worker", 0), daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            r = client.get(f"/v1/runs/{run_id}").json()
            if r["status"] in ("finished", "failed", "cancelled"):
                break
            time.sleep(1)
    finally:
        wm.STOP.set()
        t.join(60)

    assert r["status"] == "finished", r
    db = session_factory()()
    try:
        j = db.get(Job, run.job_id)
        assert j is not None and j.status == "succeeded" and j.attempts == 2
        assert j.lease_owner is not None and j.lease_owner.startswith("rescue-worker")
        n, distinct = db.execute(
            select(func.count(), func.count(func.distinct(PredictionEvent.prediction_id))).where(
                PredictionEvent.project_id == project.id
            )
        ).one()
        assert n == distinct == 12_000
        assert clock_at_crash is not None
    finally:
        db.close()
