from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from sentinel_api import __version__
from sentinel_api.errors import ApiError, api_error_handler, http_handler, validation_handler
from sentinel_api.routes import admin, incidents, projects, runs, system
from sentinel_api.security import check_origin, check_showcase
from sentinel_api.settings import get_settings

log = logging.getLogger("sentinel.api")


def _bootstrap() -> None:
    """Local mode: ensure a ``local`` workspace for the user's own projects, separate from ``demo``
    (which a demo reset empties). Private mode: create the first approver from env if no users exist."""
    s = get_settings()
    if s.mode == "local":
        from sqlalchemy import select

        from sentinel_api.db import session_scope
        from sentinel_api.models import Workspace

        with session_scope() as db:
            if db.scalar(select(Workspace).where(Workspace.slug == "local")) is None:
                db.add(Workspace(slug="local", name="Local workspace", kind="private"))
        return
    if s.mode != "private" or not s.bootstrap_admin_email or not s.bootstrap_admin_password:
        return
    from sqlalchemy import select

    from sentinel_api.db import session_scope
    from sentinel_api.models import Membership, User, Workspace
    from sentinel_api.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).limit(1)) is not None:
            return
        ws = db.scalar(select(Workspace).where(Workspace.slug == "default"))
        if ws is None:
            ws = Workspace(slug="default", name="Default workspace", kind="private")
            db.add(ws)
            db.flush()
        u = User(
            email=s.bootstrap_admin_email.lower(), password_hash=hash_password(s.bootstrap_admin_password)
        )
        db.add(u)
        db.flush()
        db.add(Membership(user_id=u.id, workspace_id=ws.id, role="approver"))
        log.info("bootstrapped approver %s", u.email)


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    logging.basicConfig(
        level=os.environ.get("SENTINEL_LOG_LEVEL", "INFO"),
        format='{"t":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    try:
        _bootstrap()
    except Exception as e:  # database may not be migrated yet; readiness will report it
        log.warning("bootstrap skipped: %s", type(e).__name__)
    yield


app = FastAPI(
    title="SentinelML API",
    version=__version__,
    description="Versioned REST API (v1). Errors use {error: {code, message, details, request_id}}. "
    "Every response carries X-Request-ID.",
    lifespan=lifespan,
)
app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(RequestValidationError, validation_handler)
app.add_exception_handler(StarletteHTTPException, http_handler)


@app.middleware("http")
async def request_context(request: Request, call_next: Any) -> Any:
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    request.state.request_id = rid
    t0 = time.perf_counter()
    try:
        cl = int(request.headers.get("content-length") or 0)
        if cl > get_settings().max_body_bytes:
            return JSONResponse(
                {
                    "error": {
                        "code": "payload_too_large",
                        "message": "request body too large",
                        "details": {"limit_bytes": get_settings().max_body_bytes},
                        "request_id": rid,
                    }
                },
                status_code=413,
                headers={"x-request-id": rid},
            )
        check_origin(request)
        check_showcase(request)
        response = await call_next(request)
    except ApiError as e:
        response = JSONResponse(
            {"error": {"code": e.code, "message": e.message, "details": e.details, "request_id": rid}},
            status_code=e.status,
        )
    response.headers["x-request-id"] = rid
    if not request.url.path.endswith("/events"):
        # path only: query strings may carry identifiers; never log bodies or headers (secrets)
        log.info(
            "request method=%s path=%s status=%s ms=%.1f rid=%s",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - t0) * 1000,
            rid,
        )
    return response


for r in (system.router, projects.router, incidents.router, runs.router, admin.router):
    app.include_router(r)


def run() -> None:
    import uvicorn

    uvicorn.run(
        "sentinel_api.main:app",
        host=os.environ.get("SENTINEL_HOST", "127.0.0.1"),
        port=int(os.environ.get("SENTINEL_PORT", "8000")),
    )
