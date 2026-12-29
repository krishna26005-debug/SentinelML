"""Audit outcomes: an independent second labelling, stored beside the primary outcomes and never a correction."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytestmark = pytest.mark.db


def _pred(i: int, t: datetime, score: float) -> dict[str, Any]:
    return {
        "prediction_id": f"p-{i:05d}",
        "event_time": t.isoformat(),
        "observed_at": t.isoformat(),
        "features": {"income": 40000.0 + i, "debt_ratio": 0.3, "region": "north"},
        "score": score,
        "decision": int(score >= 0.5),
        "threshold": 0.5,
        "model_version": "m1",
    }


def test_audit_outcome_is_stored_beside_the_primary_one(client: Any, make_project: Any) -> None:
    p = make_project("audit-store")
    t = datetime.now(UTC)
    client.post(f"/v1/projects/{p['id']}/predictions", json={"records": [_pred(1, t, 0.7)]})
    url = f"/v1/projects/{p['id']}/outcomes"
    same = (t + timedelta(hours=1)).isoformat()
    res = client.post(
        url,
        json={
            "records": [
                {"prediction_id": "p-00001", "label": 1, "arrived_at": same},
                {"prediction_id": "p-00001", "label": 0, "arrived_at": same, "source": "audit"},
            ]
        },
    ).json()
    assert res["accepted"] == 2  # same instant, different source: both kept
    again = client.post(
        url,
        json={"records": [{"prediction_id": "p-00001", "label": 0, "arrived_at": same, "source": "audit"}]},
    ).json()
    assert again["accepted"] == 0 and again["duplicates"] == 1
    bad = client.post(url, json={"records": [{"prediction_id": "p-00001", "label": 0, "source": "guess"}]})
    assert bad.status_code == 422


def test_audit_outcomes_are_compared_not_used_as_labels(client: Any, make_project: Any) -> None:
    """Audit labels that contradict the primary ones raise a disagreement alert and leave every primary
    metric unchanged."""
    p = make_project("audit-compare")
    rng = random.Random(5)
    now = datetime.now(UTC)
    n = 600
    recs, primary, audit = [], [], []
    for i in range(n):
        t = now - timedelta(hours=8) + timedelta(seconds=i * 8 * 3600 / n)
        s = rng.random()
        y = int(rng.random() < s)
        recs.append(_pred(i, t, s))
        primary.append({"prediction_id": f"p-{i:05d}", "label": y})
        if i % 3 == 0:  # a third audited; the reviewer disagrees on 40% of them
            audit.append(
                {
                    "prediction_id": f"p-{i:05d}",
                    "label": 1 - y if rng.random() < 0.4 else y,
                    "source": "audit",
                }
            )
    mv = client.post(
        f"/v1/projects/{p['id']}/models",
        json={"name": "loans", "features": ["income", "debt_ratio", "region"], "threshold": 0.5},
    ).json()
    ref_rows = []
    for _ in range(600):
        s = rng.random()
        ref_rows.append(
            {
                "income": 40000.0,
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
    assert client.post(f"/v1/projects/{p['id']}/outcomes", json={"records": primary}).json()["accepted"] == n
    client.post(f"/v1/projects/{p['id']}/monitor")
    before = client.get(f"/v1/projects/{p['id']}/overview").json()

    assert client.post(f"/v1/projects/{p['id']}/outcomes", json={"records": audit}).json()["accepted"] == len(
        audit
    )
    client.post(f"/v1/projects/{p['id']}/monitor")
    after = client.get(f"/v1/projects/{p['id']}/overview").json()

    def strip(ov: dict[str, Any], key: str) -> Any:
        return next(x for x in ov["strip"] if x["key"] == key)["value"]

    # audit labels are not corrections: coverage and the performance number are what the primary labels give
    assert strip(after, "coverage") == strip(before, "coverage") == 1.0
    assert strip(after, "primary_metric") == strip(before, "primary_metric")
    # audit coverage is shown only once audit outcomes exist; the one segment (north) has 200 pairs
    assert "audit_coverage" not in {x["key"] for x in before["strip"]}
    cov = next(x for x in after["strip"] if x["key"] == "audit_coverage")
    assert (cov["display"], cov["status"]) == ("1/1", "ok")

    incidents = client.get(f"/v1/projects/{p['id']}/incidents").json()
    alerts = [a for i in incidents for a in client.get(f"/v1/incidents/{i['id']}").json()["alerts"]]
    dis = [a for a in alerts if a["type"] == "label_disagreement"]
    assert dis, [a["key"] for a in alerts]
    ev = dis[0]["evidence"]
    assert ev["n"] == len(audit) and ev["ci_low"] > ev["reference"] == 0.05


def test_models_match_the_migrations(database: str) -> None:
    """The ORM models and the Alembic head describe the same schema."""
    import sentinel_api.models  # noqa: F401  (registers the tables)
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sentinel_api.db import Base
    from sqlalchemy import create_engine

    eng = create_engine(database)
    with eng.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata)
    eng.dispose()
    assert diff == [], diff


def test_replay_sends_audit_outcomes_only_when_asked() -> None:
    from sentinel_api.models import ExperimentRun
    from sentinel_api.services.scenarios import RunConfig
    from sentinel_worker.replay import _worlds, build_world

    plain = RunConfig(scenario="label_noise", n_replay=3000)
    audited = RunConfig(scenario="label_noise", n_replay=3000, audit_fraction=0.1)
    assert "audit_fraction" not in plain.resolved()  # configurations without an audit keep their hash
    try:
        w0 = build_world(ExperimentRun(id=-901, config=plain.resolved()))
        w1 = build_world(ExperimentRun(id=-902, config=audited.resolved()))
    finally:
        _worlds.pop(-901, None)
        _worlds.pop(-902, None)
    assert set(w0.labels["source"]) == {"primary"}
    assert set(w1.labels["source"]) == {"primary", "audit"}
    prim = w1.labels[w1.labels["source"] == "primary"].drop(columns="source").reset_index(drop=True)
    assert prim.equals(w0.labels.drop(columns="source").reset_index(drop=True))
    assert 0.08 < (w1.labels["source"] == "audit").sum() / len(prim) < 0.12


def test_replay_can_split_the_audit_equally_by_source() -> None:
    from sentinel_api.models import ExperimentRun
    from sentinel_api.services.scenarios import RunConfig
    from sentinel_worker.replay import _worlds, build_world

    uni = RunConfig(scenario="label_noise", n_replay=6000, audit_fraction=0.1)
    seg = RunConfig(scenario="label_noise", n_replay=6000, audit_fraction=0.1, audit_allocation="by_segment")
    # the default is not recorded, so uniform runs keep the hash they had before the option existed
    assert "audit_allocation" not in uni.resolved() and seg.resolved()["audit_allocation"] == "by_segment"
    assert (
        "audit_allocation" not in RunConfig(scenario="label_noise", audit_allocation="by_segment").resolved()
    )
    try:
        w = {r: build_world(ExperimentRun(id=r, config=c.resolved())) for r, c in ((-903, uni), (-904, seg))}
    finally:
        _worlds.pop(-903, None)
        _worlds.pop(-904, None)

    def per_source(world: object) -> dict[str, int]:
        lab, ev = world.labels, world.events  # type: ignore[attr-defined]
        aud = lab[lab["source"] == "audit"].merge(ev[["prediction_id", "source"]], on="prediction_id")
        return aud["source_y"].value_counts().to_dict()  # type: ignore[no-any-return]

    u, s = per_source(w[-903]), per_source(w[-904])
    assert u["src_e"] < 0.6 * u["src_a"]  # in proportion to traffic: src_e is the smallest source
    total = sum(s.values())
    assert 0.08 < total / 6000 < 0.12 and all(abs(c / total - 0.2) < 0.04 for c in s.values())
