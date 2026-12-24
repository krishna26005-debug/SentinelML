"""API integration tests against a real PostgreSQL.

Set SENTINEL_TEST_DATABASE_URL to a dedicated, disposable database whose name contains
"test" (its public schema is dropped and re-created). Without it these tests are skipped.

    docker compose -f infra/docker-compose.yml exec -T db psql -U sentinel -d postgres -c "create database sentinel_test"
    $env:SENTINEL_TEST_DATABASE_URL = "postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test"
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

URL = os.environ.get("SENTINEL_TEST_DATABASE_URL")
if URL:
    # must happen before sentinel_api.settings is first read (it is cached)
    os.environ["SENTINEL_DATABASE_URL"] = URL
    os.environ["SENTINEL_MODE"] = "local"
    os.environ["SENTINEL_ARTIFACT_DIR"] = tempfile.mkdtemp(prefix="sentinel-test-artifacts-")
    os.environ["SENTINEL_SECRET_KEY"] = "test-only-secret"

API_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def database() -> str:
    if not URL:
        pytest.skip("SENTINEL_TEST_DATABASE_URL not set")
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    name = make_url(URL).database or ""
    if "test" not in name:
        pytest.exit(f"refusing to reset database {name!r}: its name must contain 'test'", returncode=2)
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    eng.dispose()
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", URL.replace("%", "%%"))
    command.upgrade(cfg, "head")
    from sentinel_api.db import get_engine
    from sentinel_api.settings import get_settings

    get_settings.cache_clear()
    get_engine.cache_clear()
    return URL


@pytest.fixture(scope="session")
def client(database: str) -> Iterator[Any]:
    from fastapi.testclient import TestClient
    from sentinel_api.main import app

    with TestClient(app) as c:  # runs the lifespan: creates the 'local' workspace
        yield c


@pytest.fixture
def mode(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Switch the server mode for one test: mode('showcase')."""
    from sentinel_api.settings import get_settings

    def set_mode(m: str) -> None:
        monkeypatch.setattr(get_settings(), "mode", m)

    return set_mode


CONTRACT = {
    "name": "loan_applications",
    "version": 1,
    "positive_label": "default",
    "segment_field": "region",
    "fields": [
        {"name": "income", "type": "number", "min": 0, "max": 1e7},
        {"name": "debt_ratio", "type": "number", "min": 0, "max": 10},
        {"name": "region", "type": "category", "categories": ["north", "south", "east", "west"]},
    ],
}


@pytest.fixture
def local_ws(client: Any) -> int:
    return next(w["id"] for w in client.get("/v1/workspaces").json() if w["slug"] == "local")  # type: ignore[no-any-return]


@pytest.fixture
def make_project(client: Any, local_ws: int):  # type: ignore[no-untyped-def]
    """Factory: make_project(name, workspace_id=None, client=None) -> project JSON."""

    def make(name: str, workspace_id: int | None = None, as_client: Any = None) -> dict[str, Any]:
        c = as_client or client
        body = {
            "workspace_id": workspace_id or local_ws,
            "name": name,
            "positive_label": "default",
            "contract": CONTRACT,
        }
        r = c.post("/v1/projects", json=body)
        assert r.status_code == 201, r.text
        return r.json()  # type: ignore[no-any-return]

    return make
