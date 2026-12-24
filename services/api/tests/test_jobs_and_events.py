"""Durable job queue (leases, crash recovery, SKIP LOCKED) and server-sent run events."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def fresh_queue(database: str):  # type: ignore[no-untyped-def]
    """Isolate queue tests from jobs left by other tests (e.g. queued replay runs)."""
    from sentinel_api.db import session_scope
    from sqlalchemy import text

    with session_scope() as db:
        db.execute(
            text(
                "UPDATE jobs SET status='cancelled', cancel_requested=true WHERE status IN ('queued','running')"
            )
        )
    yield


def _db():  # type: ignore[no-untyped-def]
    from sentinel_api.db import session_factory

    return session_factory()()


def _enqueue(n: int = 1, max_attempts: int = 3) -> list[int]:
    from sentinel_api.services import jobs

    db = _db()
    try:
        ids = [
            jobs.enqueue(db, "test", {"i": i}, f"test:{uuid.uuid4().hex}", None, max_attempts).id
            for i in range(n)
        ]
        db.commit()
        return ids
    finally:
        db.close()


def _job(job_id: int) -> Any:
    from sentinel_api.models import Job

    db = _db()
    try:
        return db.get(Job, job_id)
    finally:
        db.close()


def test_enqueue_is_idempotent(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    db = _db()
    try:
        a = jobs.enqueue(db, "test", {"x": 1}, "same-key-" + uuid.uuid4().hex[:6])
        b = jobs.enqueue(db, "test", {"x": 2}, a.idempotency_key)
        db.commit()
        assert a.id == b.id and b.payload == {"x": 1}
    finally:
        db.close()


def test_crashed_worker_lease_expires_and_another_worker_resumes(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    (jid,) = _enqueue()
    a, b = _db(), _db()
    try:
        got = jobs.claim(a, "worker-a", lease_s=1)
        assert got is not None and got.id == jid and got.attempts == 1
        assert jobs.claim(b, "worker-b", lease_s=30) is None  # leased: not visible to others
        time.sleep(1.5)  # worker-a "crashes": no heartbeat, lease runs out
        again = jobs.claim(b, "worker-b", lease_s=30)
        assert (
            again is not None and again.id == jid and again.attempts == 2 and again.lease_owner == "worker-b"
        )
        # the old owner wakes up: it has lost the lease and cannot finish or extend the job
        assert jobs.heartbeat(a, jid, "worker-a", 30) is False
        jobs.complete(a, jid, "worker-a", {"by": "a"})
        assert _job(jid).status == "running"
        assert jobs.fail(a, jid, "worker-a", "late error") == "lost"
        jobs.complete(b, jid, "worker-b", {"by": "b"})
        done = _job(jid)
        assert done.status == "succeeded" and done.result == {"by": "b"}
    finally:
        a.close()
        b.close()


def test_lease_expiry_after_the_final_attempt_fails_the_job(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    (jid,) = _enqueue(max_attempts=1)
    db = _db()
    try:
        assert jobs.claim(db, "w", lease_s=1) is not None
        time.sleep(1.5)
        assert jobs.claim(db, "w2", lease_s=30) is None
        j = _job(jid)
        assert j.status == "failed" and "lease expired" in (j.error or "")
    finally:
        db.close()


def test_failure_retries_with_backoff_then_fails(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    (jid,) = _enqueue(max_attempts=2)
    db = _db()
    try:
        assert jobs.claim(db, "w", 30) is not None
        assert jobs.fail(db, jid, "w", "boom 1") == "retry"
        j = _job(jid)
        assert j.status == "queued" and j.run_after is not None
        assert jobs.claim(db, "w", 30) is None  # backoff: not runnable yet
        from sentinel_api.models import Job
        from sqlalchemy import update

        db.execute(update(Job).where(Job.id == jid).values(run_after=jobs.now()))
        db.commit()
        assert jobs.claim(db, "w", 30) is not None
        assert jobs.fail(db, jid, "w", "boom 2") == "failed"
        assert _job(jid).status == "failed"
    finally:
        db.close()


def test_concurrent_claims_never_hand_out_the_same_job(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    ids = set(_enqueue(8))
    claimed: list[int] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker(n: int) -> None:
        db = _db()
        try:
            barrier.wait()
            while True:
                j = jobs.claim(db, f"w{n}", 30)
                if j is None:
                    return
                with lock:
                    claimed.append(j.id)
        finally:
            db.close()

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert len(claimed) == len(set(claimed)) == 8
    assert set(claimed) == ids


def test_cancel_before_claim(fresh_queue: None) -> None:
    from sentinel_api.services import jobs

    (jid,) = _enqueue()
    db = _db()
    try:
        jobs.request_cancel(db, jid)
        db.commit()
        assert _job(jid).status == "cancelled"
        assert jobs.claim(db, "w", 30) is None
    finally:
        db.close()


def _sse(client: Any, run_id: int, headers: dict[str, str] | None = None) -> list[str]:
    with client.stream("GET", f"/v1/runs/{run_id}/events", headers=headers or {}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        return [line for line in r.iter_lines()]


def test_run_events_stream_and_resume_with_last_event_id(client: Any, fresh_queue: None) -> None:
    run = client.post("/v1/runs", json={"scenario": "unit_fault", "seed": 11}).json()
    assert client.post(f"/v1/runs/{run['id']}/control", json={"action": "cancel"}).status_code == 200
    lines = _sse(client, run["id"])
    assert lines[0] == "retry: 2000"
    assert "id: 0" in lines and "event: run" in lines
    data = next(x for x in lines if x.startswith("data: "))
    assert '"status":"cancelled"' in data.replace(" ", "")
    # a reconnecting client continues the id sequence after the last id it saw
    resumed = _sse(client, run["id"], {"last-event-id": "41"})
    assert "id: 42" in resumed and "id: 0" not in resumed


def test_run_events_for_unknown_run_is_not_found(client: Any) -> None:
    r = client.get("/v1/runs/999999/events")
    assert r.status_code == 404
