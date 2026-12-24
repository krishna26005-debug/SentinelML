"""A real worker OS process is hard-killed mid-replay; a second worker process finishes the run.

Unlike test_worker_takeover.py (same process, a thread that simply stops), this kills the process tree
with no chance to clean up: no lease release, no rollback hook, no final heartbeat. The run must still
finish with every replay event ingested exactly once.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Any

import pytest

pytestmark = [pytest.mark.db, pytest.mark.slow]

LEASE_S = 5


def _start_worker() -> subprocess.Popen[bytes]:
    env = {**os.environ, "SENTINEL_WORKER_LEASE_S": str(LEASE_S), "SENTINEL_WORKER_CONCURRENCY": "1"}
    kw: dict[str, Any] = {"start_new_session": True} if os.name != "nt" else {}
    return subprocess.Popen(
        [sys.executable, "-m", "sentinel_worker.main"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **kw,
    )


def _kill_tree(p: subprocess.Popen[bytes]) -> None:
    # A venv python.exe on Windows is a launcher with the interpreter as a child: kill the whole tree.
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.killpg(p.pid, signal.SIGKILL)
    p.wait(30)


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_replay_survives_a_killed_worker_process(client: Any) -> None:
    from sentinel_api.db import session_factory
    from sentinel_api.models import ExperimentRun, Job, PredictionEvent, WorkerHeartbeat
    from sqlalchemy import func, select, text

    db = session_factory()()
    try:
        db.execute(
            text(
                "UPDATE jobs SET status='cancelled', cancel_requested=true WHERE status IN ('queued','running')"
            )
        )
        db.commit()
    finally:
        db.close()
    run_id = client.post("/v1/runs", json={"scenario": "unit_fault", "seed": 6, "speed": 0}).json()["id"]

    def counts() -> tuple[int, int | None, int | None]:
        s = session_factory()()
        try:
            run = s.get(ExperimentRun, run_id)
            assert run is not None
            n = 0
            if run.project_id is not None:
                n = (
                    s.scalar(
                        select(func.count())
                        .select_from(PredictionEvent)
                        .where(PredictionEvent.project_id == run.project_id)
                    )
                    or 0
                )
            return n, run.job_id, run.project_id
        finally:
            s.close()

    doomed = _start_worker()
    rescue: subprocess.Popen[bytes] | None = None
    try:
        # let the first worker get partway through the replay
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            n, _, _ = counts()
            if n >= 2_000:
                break
            assert doomed.poll() is None, "worker exited on its own"
            time.sleep(0.5)
        assert 2_000 <= n < 12_000, n

        s = session_factory()()
        try:
            job_id = counts()[1]
            job = s.get(Job, job_id)
            assert job is not None and job.status == "running"
            doomed_owner = job.lease_owner
            assert doomed_owner
            hb = s.get(WorkerHeartbeat, doomed_owner.split("/")[0])
            assert hb is not None, "the worker never reported its interpreter pid"
            interpreter_pid = int(hb.info["pid"])
        finally:
            s.close()

        _kill_tree(doomed)
        assert not _pid_alive(interpreter_pid), "the worker interpreter survived the kill"
        at_kill, _, _ = counts()

        # nothing released the lease: the job still belongs to the dead worker until it expires
        s = session_factory()()
        try:
            job = s.get(Job, job_id)
            assert job is not None and job.status == "running" and job.lease_owner == doomed_owner
        finally:
            s.close()

        rescue = _start_worker()
        deadline = time.monotonic() + 900
        status = None
        while time.monotonic() < deadline:
            status = client.get(f"/v1/runs/{run_id}").json()["status"]
            if status in ("finished", "failed", "cancelled"):
                break
            assert rescue.poll() is None, "rescue worker exited on its own"
            time.sleep(1)
        assert status == "finished", status
    finally:
        for p in (doomed, rescue):
            if p is not None and p.poll() is None:
                _kill_tree(p)

    s = session_factory()()
    try:
        job = s.get(Job, job_id)
        assert job is not None and job.status == "succeeded" and job.attempts == 2
        assert job.lease_owner is not None and job.lease_owner != doomed_owner
        _, _, project_id = counts()
        n, distinct = s.execute(
            select(func.count(), func.count(func.distinct(PredictionEvent.prediction_id))).where(
                PredictionEvent.project_id == project_id
            )
        ).one()
        assert n == distinct == 12_000
        assert 0 < at_kill < 12_000
    finally:
        s.close()
