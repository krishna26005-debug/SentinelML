"""End to end through the API and a real worker (in-process threads) on PostgreSQL:
replay -> incident -> evaluation -> forward test -> concurrent approvals -> rollback -> stale approval.

Slow (a full replay at max speed); marked ``slow`` as well as ``db``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

pytestmark = [pytest.mark.db, pytest.mark.slow]


def wait(pred: Callable[[], Any], timeout: float, what: str, every: float = 0.5) -> Any:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(every)
    raise AssertionError(f"timeout waiting for {what}")


@pytest.fixture(scope="module")
def worker(database: str) -> Iterator[None]:
    from sentinel_worker import main as wm

    wm.STOP.clear()
    threads = [threading.Thread(target=wm.slot, args=("pytest-worker", i), daemon=True) for i in range(2)]
    for t in threads:
        t.start()
    yield
    wm.STOP.set()
    for t in threads:
        t.join(30)


def test_replay_to_rollback(client: Any, worker: None) -> None:
    c = client
    run = c.post("/v1/runs", json={"scenario": "unit_fault", "seed": 42, "speed": 0}).json()
    rid = run["id"]
    run = wait(lambda: (r := c.get(f"/v1/runs/{rid}").json())["project_id"] and r, 180, "project setup")
    pid = run["project_id"]

    # replay projects refuse outside data
    r = c.post(f"/v1/projects/{pid}/predictions", json={"records": []})
    assert r.status_code in (409, 422)

    inc = wait(
        lambda: (x := c.get(f"/v1/projects/{pid}/incidents").json()) and x[-1], 900, "first incident", 1
    )
    first = datetime.fromisoformat(inc["first_seen"])
    decision = first + timedelta(seconds=36 * 1500)
    wait(
        lambda: datetime.fromisoformat(c.get(f"/v1/runs/{rid}").json()["clock"]) >= decision,
        900,
        "decision time",
        1,
    )
    assert c.post(f"/v1/runs/{rid}/control", json={"action": "pause"}).status_code == 200

    ev = c.post(f"/v1/incidents/{inc['id']}/evaluations")
    assert ev.status_code == 202, ev.text
    eid = ev.json()["id"]
    ev = wait(
        lambda: (
            (e := c.get(f"/v1/evaluations/{eid}").json())["status"]
            in ("forward_pending", "complete", "failed")
            and e
        ),
        600,
        "validation phase",
        1,
    )
    assert ev["status"] != "failed"
    winner = ev["selection"]["winner"]
    assert winner == "data_correction"
    assert not ev["approval"][winner]["eligible"]  # blocked until the forward test completes

    dep = c.get(f"/v1/projects/{pid}/deployment").json()
    early = c.post(
        f"/v1/evaluations/{eid}/approve",
        json={"candidate": winner, "expected_revision": dep["revision"], "reason": "too early to approve"},
    )
    assert early.status_code == 409

    c.post(f"/v1/runs/{rid}/control", json={"action": "resume"})
    ev = wait(
        lambda: (e := c.get(f"/v1/evaluations/{eid}").json())["status"] == "complete" and e,
        900,
        "forward test",
        1,
    )
    c.post(f"/v1/runs/{rid}/control", json={"action": "pause"})
    assert ev["approval"][winner]["eligible"]

    # two approvers race with the same expected revision: exactly one activation
    results: list[Any] = []

    def approve(i: int) -> None:
        results.append(
            c.post(
                f"/v1/evaluations/{eid}/approve",
                json={
                    "candidate": winner,
                    "expected_revision": dep["revision"],
                    "reason": f"approver {i} confirms",
                },
            )
        )

    ts = [threading.Thread(target=approve, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    dep2 = c.get(f"/v1/projects/{pid}/deployment").json()
    assert dep2["revision"] == dep["revision"] + 1
    assert dep2["pipeline"]["label"] != dep["pipeline"]["label"]

    # rollback with a stale revision is refused; with the live one it restores the previous pipeline
    stale = c.post(
        f"/v1/projects/{pid}/rollback",
        json={"expected_revision": dep["revision"], "reason": "stale rollback"},
    )
    assert stale.status_code == 409
    rb = c.post(
        f"/v1/projects/{pid}/rollback",
        json={"expected_revision": dep2["revision"], "reason": "rehearse rollback"},
    )
    assert rb.status_code == 200, rb.text
    assert rb.json()["serving"] == dep["pipeline"]["label"]

    again = c.post(
        f"/v1/evaluations/{eid}/approve",
        json={"candidate": winner, "expected_revision": dep2["revision"], "reason": "replayed old approval"},
    )
    assert again.status_code == 409
    actions = [d["action"] for d in c.get(f"/v1/projects/{pid}/decisions").json()]
    assert actions[:2] == ["rollback", "approve"]
    ws_id = c.get(f"/v1/projects/{pid}").json()["workspace_id"]
    audit = c.get("/v1/audit", params={"workspace_id": ws_id, "limit": 500}).json()
    mine = [a for a in audit if a["target"] in (f"project:{pid}", f"evaluation:{eid}")]
    acts = [a["action"] for a in mine]
    assert any("approve" in a for a in acts) and any("rollback" in a for a in acts), acts
    assert all(a["actor"] == "local-operator" and a["request_id"] for a in mine)
    c.post(f"/v1/runs/{rid}/control", json={"action": "cancel"})
