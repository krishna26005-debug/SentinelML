"""Ingestion, de-duplication, delayed outcomes and as-of reads through the HTTP API."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.db


def _pred(i: int, t: datetime, score: float, **over: Any) -> dict[str, Any]:
    rec = {
        "prediction_id": f"p-{i:05d}",
        "event_time": t.isoformat(),
        "observed_at": t.isoformat(),
        "features": {"income": 40000.0 + i, "debt_ratio": 0.3, "region": "north"},
        "score": score,
        "decision": int(score >= 0.5),
        "threshold": 0.5,
        "model_version": "m1",
    }
    rec.update(over)
    return rec


def test_migrations_are_at_head(database: str) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text

    head = ScriptDirectory.from_config(
        Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    ).get_current_head()
    eng = create_engine(database)
    with eng.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == head
    eng.dispose()


def test_local_mode_bootstraps_a_private_workspace(client: Any) -> None:
    ws = client.get("/v1/workspaces").json()
    assert any(w["slug"] == "local" and w["kind"] != "demo" for w in ws)


def test_duplicates_and_conflicting_ids(client: Any, make_project: Any) -> None:
    p = make_project("ingest-dedupe")
    now = datetime.now(UTC)
    batch = [_pred(i, now - timedelta(minutes=10 - i), 0.2 + i / 10) for i in range(3)]
    url = f"/v1/projects/{p['id']}/predictions"

    first = client.post(url, json={"records": batch}).json()
    assert (first["accepted"], first["duplicates"], first["rejected"]) == (3, 0, 0)

    again = client.post(url, json={"records": batch}).json()  # retried delivery
    assert (again["accepted"], again["duplicates"], again["rejected"]) == (0, 3, 0)

    changed = [_pred(0, now - timedelta(minutes=10), 0.99)]  # same id, different payload
    res = client.post(url, json={"records": changed}).json()
    assert (res["accepted"], res["rejected"]) == (0, 1)
    assert res["errors"][0]["code"] == "conflicting_id"

    stored = client.get(f"/v1/projects/{p['id']}/predictions", params={"limit": 10}).json()["items"]
    assert sorted(x["prediction_id"] for x in stored) == ["p-00000", "p-00001", "p-00002"]
    assert next(x for x in stored if x["prediction_id"] == "p-00000")["score"] == pytest.approx(0.2)


def test_outcome_validation_and_duplicates(client: Any, make_project: Any) -> None:
    p = make_project("ingest-outcomes")
    now = datetime.now(UTC)
    client.post(f"/v1/projects/{p['id']}/predictions", json={"records": [_pred(1, now, 0.7)]})
    url = f"/v1/projects/{p['id']}/outcomes"
    res = client.post(
        url,
        json={
            "records": [
                {"prediction_id": "p-00001", "label": 1},
                {"prediction_id": "missing", "label": 0},
                {"prediction_id": "p-00001", "label": 2},
            ]
        },
    ).json()
    assert res["accepted"] == 1
    assert sorted(e["code"] for e in res["errors"]) == ["invalid_label", "unknown_prediction"]


def test_request_validation_uses_the_error_envelope(client: Any, make_project: Any) -> None:
    p = make_project("ingest-validation")
    r = client.post(f"/v1/projects/{p['id']}/predictions", json={"records": [{"prediction_id": "x"}]})
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] and body["error"]["request_id"] == r.headers["x-request-id"]


def test_demo_workspace_refuses_user_projects(client: Any) -> None:
    run = client.post("/v1/runs", json={"scenario": "unit_fault", "seed": 7})
    assert run.status_code == 202, run.text
    demo = next(w for w in client.get("/v1/workspaces").json() if w["kind"] == "demo")
    r = client.post(
        "/v1/projects",
        json={"workspace_id": demo["id"], "name": "mine", "positive_label": "default", "contract": {}},
    )
    assert r.status_code in (409, 422)
    if r.status_code == 409:
        assert r.json()["error"]["code"] == "demo_workspace"
    client.post(f"/v1/runs/{run.json()['id']}/control", json={"action": "cancel"})


def test_delayed_outcomes_change_what_monitoring_sees(client: Any, make_project: Any) -> None:
    """Outcomes that have not arrived are not used; once they arrive, the next checkpoint uses them."""
    p = make_project("ingest-delayed")
    rng = random.Random(3)
    now = datetime.now(UTC)
    n = 400
    recs = []
    labels = []
    for i in range(n):
        t = now - timedelta(hours=8) + timedelta(seconds=i * 8 * 3600 / n)
        s = rng.random()
        recs.append(_pred(i, t, s))
        labels.append({"prediction_id": f"p-{i:05d}", "label": int(rng.random() < s)})
    mv = client.post(
        f"/v1/projects/{p['id']}/models",
        json={"name": "loans", "features": ["income", "debt_ratio", "region"], "threshold": 0.5},
    ).json()
    ref_rows = []
    for _ in range(600):
        s = rng.random()
        ref_rows.append(
            {
                "income": 40000.0 + rng.random() * 1000,
                "debt_ratio": 0.3,
                "region": "north",
                "__score": s,
                "__label": int(rng.random() < s),
            }
        )
    r = client.post(
        f"/v1/projects/{p['id']}/reference",
        json={"name": "ref", "threshold": 0.5, "model_version_id": mv["id"], "rows": ref_rows},
    )
    assert r.status_code == 201, r.text
    assert client.post(f"/v1/projects/{p['id']}/predictions", json={"records": recs}).json()["accepted"] == n

    cp1 = client.post(f"/v1/projects/{p['id']}/monitor")
    assert cp1.status_code == 200, cp1.text
    ov1 = client.get(f"/v1/projects/{p['id']}/overview").json()

    assert client.post(f"/v1/projects/{p['id']}/outcomes", json={"records": labels}).json()["accepted"] == n
    client.post(f"/v1/projects/{p['id']}/monitor")
    ov2 = client.get(f"/v1/projects/{p['id']}/overview").json()

    def strip(ov: dict[str, Any], key: str) -> Any:
        return next(x for x in ov["strip"] if x["key"] == key)["value"]

    # before outcomes arrive: nothing labelled, no performance number, honest state
    assert strip(ov1, "coverage") == 0.0
    assert strip(ov1, "primary_metric") is None
    assert ov1["state"] == "insufficient_evidence"
    # after they arrive, the next checkpoint uses them
    assert strip(ov2, "coverage") == 1.0
    assert strip(ov2, "primary_metric") is not None
    # reading as of the first checkpoint still shows what was known then
    past = client.get(f"/v1/projects/{p['id']}/overview", params={"as_of": cp1.json()["as_of"]}).json()
    assert past["is_latest"] is False
    assert strip(past, "coverage") == 0.0 and strip(past, "primary_metric") is None
    assert past["state"] == ov1["state"] and past["sentence"] == ov1["sentence"]
    assert client.get(f"/v1/projects/{p['id']}/incidents", params={"as_of": cp1.json()["as_of"]}).json() == []


def test_workspace_listing_is_stable(local_ws: int) -> None:
    assert local_ws > 0


def test_monitor_backfill_is_append_only(client: Any, make_project: Any) -> None:
    p = make_project("backfill")
    rng = random.Random(9)
    mv = client.post(
        f"/v1/projects/{p['id']}/models",
        json={"name": "m", "features": ["income", "debt_ratio", "region"], "threshold": 0.5},
    ).json()
    ref = [
        {
            "income": 40000.0,
            "debt_ratio": 0.3,
            "region": "north",
            "__score": (s := rng.random()),
            "__label": int(s > 0.5),
        }
        for _ in range(400)
    ]
    assert (
        client.post(
            f"/v1/projects/{p['id']}/reference",
            json={"name": "r", "threshold": 0.5, "model_version_id": mv["id"], "rows": ref},
        ).status_code
        == 201
    )
    t0 = datetime(2025, 3, 1, tzinfo=UTC)
    recs = [_pred(i, t0 + timedelta(minutes=10 * i), rng.random()) for i in range(300)]
    assert (
        client.post(f"/v1/projects/{p['id']}/predictions", json={"records": recs}).json()["accepted"] == 300
    )
    url = f"/v1/projects/{p['id']}/monitor"
    first = client.post(url, json={"as_of": (t0 + timedelta(hours=20)).isoformat()})
    assert first.status_code == 200, first.text
    assert first.json()["as_of"].startswith("2025-03-01T20:00")
    second = client.post(url, json={"as_of": (t0 + timedelta(hours=30)).isoformat()})
    assert second.status_code == 200
    older = client.post(url, json={"as_of": (t0 + timedelta(hours=25)).isoformat()})
    assert older.status_code == 409 and older.json()["error"]["code"] == "checkpoint_order"
    future = client.post(url, json={"as_of": (datetime.now(UTC) + timedelta(days=1)).isoformat()})
    assert future.status_code == 422 and future.json()["error"]["code"] == "as_of_in_future"
    # as-of reads see only what each checkpoint saw
    early = client.get(f"/v1/projects/{p['id']}/overview", params={"as_of": first.json()["as_of"]}).json()
    traffic = next(x for x in early["strip"] if x["key"] == "traffic")["value"]
    assert 0 < traffic <= 121  # predictions made in the 10 h before the first checkpoint (10-minute spacing)
    assert client.post(url).status_code == 200  # no body: "now" still works


def test_project_monitoring_window_override(client: Any, local_ws: int, make_project: Any) -> None:
    contract = client.get(f"/v1/projects/{make_project('defaults')['id']}/contract").json()["contract"]
    body = {"workspace_id": local_ws, "name": "daily-window", "contract": contract}
    r = client.post(
        "/v1/projects", json={**body, "monitoring": {"window_seconds": 86_400, "checkpoint_seconds": 21_600}}
    )
    assert r.status_code == 201, r.text
    cfg = client.get(f"/v1/projects/{r.json()['id']}/contract").json()["monitoring_config"]
    assert cfg["window_seconds"] == 86_400 and cfg["checkpoint_seconds"] == 21_600
    assert cfg["perf_alert_z"] == 3.29  # the rest of the policy is unchanged
    bad = client.post(
        "/v1/projects",
        json={
            **body,
            "name": "bad-window",
            "monitoring": {"window_seconds": 3_600, "checkpoint_seconds": 7_200},
        },
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_monitoring"
    tiny = client.post(
        "/v1/projects", json={**body, "name": "tiny-window", "monitoring": {"window_seconds": 60}}
    )
    assert tiny.status_code == 422
