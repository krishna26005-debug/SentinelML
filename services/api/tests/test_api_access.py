"""Modes and permissions: showcase is read-only, private mode isolates workspaces, keys are scoped."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

pytestmark = pytest.mark.db

CONTRACT = {
    "name": "c",
    "version": 1,
    "positive_label": "d",
    "fields": [
        {"name": "income", "type": "number"},
        {"name": "debt_ratio", "type": "number"},
        {"name": "region", "type": "category"},
    ],
}


def _pred(pid: str) -> dict[str, Any]:
    t = datetime.now(UTC).isoformat()
    return {
        "prediction_id": pid,
        "event_time": t,
        "features": {"income": 1.0, "debt_ratio": 0.1, "region": "east"},
        "score": 0.4,
        "threshold": 0.5,
        "model_version": "m1",
    }


@pytest.fixture
def private_world(client: Any, make_project: Any, mode: Any) -> dict[str, Any]:
    """Two workspaces; alice approves in A, bob is a viewer in B only."""
    from sentinel_api.db import session_scope
    from sentinel_api.models import Membership, User, Workspace
    from sentinel_api.security import hash_password

    tag = uuid.uuid4().hex[:6]
    with session_scope() as db:
        a = Workspace(slug=f"a-{tag}", name="A", kind="private")
        b = Workspace(slug=f"b-{tag}", name="B", kind="private")
        db.add_all([a, b])
        db.flush()
        alice = User(email=f"alice-{tag}@example.test", password_hash=hash_password("alice-pass-1"))
        bob = User(email=f"bob-{tag}@example.test", password_hash=hash_password("bob-pass-1"))
        db.add_all([alice, bob])
        db.flush()
        db.add_all(
            [
                Membership(user_id=alice.id, workspace_id=a.id, role="approver"),
                Membership(user_id=bob.id, workspace_id=b.id, role="viewer"),
            ]
        )
        ids = {"a": a.id, "b": b.id, "alice": alice.email, "bob": bob.email}
    pa = make_project(f"proj-a-{tag}", ids["a"])  # created in local mode, before switching
    pb = make_project(f"proj-b-{tag}", ids["b"])
    mode("private")
    client.cookies.clear()
    return {**ids, "pa": pa, "pb": pb}


def _login(client: Any, email: str, pw: str) -> None:
    client.cookies.clear()
    r = client.post("/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text


def test_showcase_refuses_every_mutation(client: Any, make_project: Any, mode: Any, local_ws: int) -> None:
    p = make_project(f"showcase-{uuid.uuid4().hex[:6]}")
    mode("showcase")
    assert client.get(f"/v1/projects/{p['id']}").status_code == 200
    for method, path, body in [
        (
            "post",
            "/v1/projects",
            {"workspace_id": local_ws, "name": "xx", "positive_label": "y", "contract": CONTRACT},
        ),
        ("post", f"/v1/projects/{p['id']}/predictions", {"records": [_pred("s1")]}),
        ("post", f"/v1/projects/{p['id']}/monitor", None),
        ("post", "/v1/runs", {"scenario": "unit_fault", "seed": 1}),
        ("post", "/v1/workspaces/demo/reset", None),
        ("post", "/v1/api-keys", {"workspace_id": local_ws, "name": "key-1", "scopes": ["ingest"]}),
    ]:
        r = getattr(client, method)(path, json=body) if body is not None else getattr(client, method)(path)
        assert r.status_code == 403, (path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "read_only_showcase", path


def test_private_mode_requires_sign_in(client: Any, private_world: dict[str, Any]) -> None:
    r = client.get("/v1/projects")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthenticated"
    bad = client.post("/v1/auth/login", json={"email": private_world["bob"], "password": "wrong"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "invalid_credentials"


def test_cross_workspace_reads_look_like_not_found(client: Any, private_world: dict[str, Any]) -> None:
    w = private_world
    _login(client, w["bob"], "bob-pass-1")
    assert client.get(f"/v1/projects/{w['pb']['id']}").status_code == 200
    r = client.get(f"/v1/projects/{w['pa']['id']}")
    assert r.status_code == 404  # existence in another workspace is not revealed
    assert w["pa"]["id"] not in [p["id"] for p in client.get("/v1/projects").json()]
    assert client.get(f"/v1/projects/{w['pa']['id']}/incidents").status_code == 404


def test_viewer_cannot_mutate_own_workspace(client: Any, private_world: dict[str, Any]) -> None:
    w = private_world
    _login(client, w["bob"], "bob-pass-1")
    r = client.post(f"/v1/projects/{w['pb']['id']}/predictions", json={"records": [_pred("v1")]})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = client.post("/v1/api-keys", json={"workspace_id": w["b"], "name": "key-1", "scopes": ["ingest"]})
    assert r.status_code == 403


def test_api_keys_are_scoped_and_revocable(
    client: Any, private_world: dict[str, Any], make_project: Any
) -> None:
    w = private_world
    _login(client, w["alice"], "alice-pass-1")
    other = client.post(
        "/v1/projects",
        json={
            "workspace_id": w["a"],
            "name": f"other-{uuid.uuid4().hex[:6]}",
            "positive_label": "d",
            "contract": CONTRACT,
        },
    )
    created = client.post(
        "/v1/api-keys",
        json={"workspace_id": w["a"], "name": "ingest-a", "scopes": ["ingest"], "project_id": w["pa"]["id"]},
    )
    assert created.status_code == 201, created.text
    key = created.json()["key"]
    assert key.startswith("sk_")
    client.cookies.clear()
    h = {"authorization": f"Bearer {key}"}

    ok = client.post(f"/v1/projects/{w['pa']['id']}/predictions", json={"records": [_pred("k1")]}, headers=h)
    assert ok.status_code == 200 and ok.json()["accepted"] == 1, ok.text
    # other workspace, and another project of the same workspace: not visible to this key
    assert (
        client.post(
            f"/v1/projects/{w['pb']['id']}/predictions", json={"records": [_pred("k2")]}, headers=h
        ).status_code
        == 404
    )
    assert other.status_code == 201, other.text
    if other.status_code == 201:
        r = client.post(
            f"/v1/projects/{other.json()['id']}/predictions", json={"records": [_pred("k3")]}, headers=h
        )
        assert r.status_code == 404
    # malformed and wrong keys
    assert client.get("/v1/projects", headers={"authorization": "Bearer sk_nope"}).status_code == 401
    tampered = key[:-1] + ("A" if key[-1] != "A" else "B")
    assert client.get("/v1/projects", headers={"authorization": f"Bearer {tampered}"}).status_code == 401

    _login(client, w["alice"], "alice-pass-1")
    assert client.post(f"/v1/api-keys/{created.json()['id']}/revoke").status_code == 200
    client.cookies.clear()
    r = client.post(f"/v1/projects/{w['pa']['id']}/predictions", json={"records": [_pred("k4")]}, headers=h)
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"


def test_key_hash_only_is_stored(client: Any, private_world: dict[str, Any]) -> None:
    from sentinel_api.db import session_scope
    from sentinel_api.models import ApiKey
    from sqlalchemy import select

    w = private_world
    _login(client, w["alice"], "alice-pass-1")
    key = client.post(
        "/v1/api-keys", json={"workspace_id": w["a"], "name": "hash-check", "scopes": ["read"]}
    ).json()
    with session_scope() as db:
        row = db.scalar(select(ApiKey).where(ApiKey.id == key["id"]))
        assert row is not None and key["key"] not in (row.key_hash, row.prefix, row.name)
    listed = client.get("/v1/api-keys").text
    assert key["key"] not in listed


def test_cross_origin_browser_mutation_is_rejected(client: Any, make_project: Any) -> None:
    p = make_project(f"origin-{uuid.uuid4().hex[:6]}")
    r = client.post(
        f"/v1/projects/{p['id']}/predictions",
        json={"records": [_pred("o1")]},
        headers={"origin": "https://evil.example"},
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_rejected"
    ok = client.post(
        f"/v1/projects/{p['id']}/predictions",
        json={"records": [_pred("o2")]},
        headers={"origin": "http://127.0.0.1:3000"},
    )
    assert ok.status_code == 200


def test_oversized_body_is_refused_before_parsing(client: Any, make_project: Any) -> None:
    from sentinel_api.settings import get_settings

    p = make_project(f"big-{uuid.uuid4().hex[:6]}")
    r = client.post(
        f"/v1/projects/{p['id']}/predictions",
        content=b"x" * (get_settings().max_body_bytes + 1),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_showcase_refuses_every_write_route_in_the_schema(client: Any, mode: Any) -> None:
    """Every state-changing route the API publishes is refused in showcase mode, before its own checks run (an
    empty body would otherwise get 422). A route added later is covered without editing this test."""
    import re

    from sentinel_api.main import app
    from sentinel_api.security import SHOWCASE_ALLOWED_WRITES

    mode("showcase")
    writes = [
        (m, re.sub(r"\{[^}]+\}", "1", p))
        for p, ops in app.openapi()["paths"].items()
        for m in ops
        if m not in ("get", "head", "options") and p not in SHOWCASE_ALLOWED_WRITES
    ]
    assert len(writes) >= 20  # the schema lists the write routes; an empty list would make this test vacuous
    for method, path in writes:
        r = client.request(method.upper(), path, json={})
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "read_only_showcase", (method, path)
    # the one allowed write validates a lab form and stores nothing
    assert client.post("/v1/runs/preview", json={"scenario": "unit_fault", "seed": 1}).status_code == 200


def test_settings_refuse_the_placeholder_secret_outside_local_mode() -> None:
    from pydantic import ValidationError
    from sentinel_api.settings import DEFAULT_SECRET, Settings

    assert Settings(mode="local", secret_key=DEFAULT_SECRET).mode == "local"
    for m in ("private", "showcase"):
        for bad in (DEFAULT_SECRET, "short"):
            with pytest.raises(ValidationError, match="SENTINEL_SECRET_KEY"):
                Settings(mode=m, secret_key=bad)
        assert Settings(mode=m, secret_key="x" * 32).mode == m
