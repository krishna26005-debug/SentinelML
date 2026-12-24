from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel_api import schemas
from sentinel_api.db import get_db
from sentinel_api.errors import ApiError, not_found
from sentinel_api.models import ApiKey, AuditEvent, Membership, Project, User, Workspace
from sentinel_api.routes.common import request_id
from sentinel_api.security import (
    Principal,
    current_principal,
    make_session_token,
    new_api_key,
    verify_password,
)
from sentinel_api.services import audit
from sentinel_api.settings import get_settings

router = APIRouter(prefix="/v1", tags=["admin"])


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=500)


@router.post("/auth/login")
def login(
    body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, Any]:
    s = get_settings()
    if s.mode != "private":
        raise ApiError(409, "auth_not_enabled", f"sign-in is only used in private mode (current: {s.mode})")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or user.disabled or not verify_password(user.password_hash, body.password):
        audit.record(db, None, body.email.lower(), "auth.login_failed", "user", {}, request_id(request))
        db.commit()
        raise ApiError(401, "invalid_credentials", "Email or password is incorrect")
    response.set_cookie(
        s.session_cookie,
        make_session_token(user.id),
        max_age=s.session_max_age_s,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https",
        path="/",
    )
    audit.record(db, None, user.email, "auth.login", f"user:{user.id}", {}, request_id(request))
    db.commit()
    return {"email": user.email}


@router.post("/auth/logout")
def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(get_settings().session_cookie, path="/")
    return {"status": "signed_out"}


@router.get("/auth/me")
def me(db: Session = Depends(get_db), principal: Principal = Depends(current_principal)) -> dict[str, Any]:
    names = {w.id: w.slug for w in db.scalars(select(Workspace))}
    return {
        "actor": principal.actor,
        "via": principal.via,
        "mode": get_settings().mode,
        "roles": {names.get(k, str(k)): v for k, v in principal.roles.items()},
        "read_only": get_settings().mode == "showcase",
    }


# ---------- API keys ----------
class KeyIn(BaseModel):
    workspace_id: int
    name: str = Field(min_length=2, max_length=120)
    scopes: list[Literal["ingest", "read"]] = ["ingest"]
    project_id: int | None = None


@router.get("/api-keys")
def list_keys(
    workspace_id: int, db: Session = Depends(get_db), principal: Principal = Depends(current_principal)
) -> list[dict[str, Any]]:
    principal.require(workspace_id, "operator")
    return [
        {
            "id": k.id,
            "name": k.name,
            "prefix": k.prefix,
            "scopes": k.scopes,
            "project_id": k.project_id,
            "created_by": k.created_by,
            "created_at": k.created_at,
            "revoked_at": k.revoked_at,
            "last_used_at": k.last_used_at,
        }
        for k in db.scalars(
            select(ApiKey).where(ApiKey.workspace_id == workspace_id).order_by(ApiKey.id.desc())
        )
    ]


@router.post("/api-keys", status_code=201)
def create_key(
    body: KeyIn,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
) -> dict[str, Any]:
    principal.require(body.workspace_id, "approver")
    if body.project_id is not None:
        p = db.get(Project, body.project_id)
        if p is None or p.workspace_id != body.workspace_id:
            raise not_found("project")
    full, prefix, h = new_api_key()
    k = ApiKey(
        workspace_id=body.workspace_id,
        name=body.name,
        prefix=prefix,
        key_hash=h,
        scopes=list(body.scopes),
        project_id=body.project_id,
        created_by=principal.actor,
    )
    db.add(k)
    audit.record(
        db,
        body.workspace_id,
        principal.actor,
        "api_key.create",
        f"api_key:{prefix}",
        {"scopes": body.scopes, "project_id": body.project_id},
        request_id(request),
    )
    db.commit()
    return {"id": k.id, "prefix": prefix, "key": full, "note": "Shown once. Store it in a secret manager."}


@router.post("/api-keys/{key_id}/revoke")
def revoke_key(
    key_id: int,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
) -> dict[str, Any]:
    k = db.get(ApiKey, key_id)
    if k is None:
        raise not_found("api key")
    principal.require(k.workspace_id, "approver")
    k.revoked_at = datetime.now(UTC)
    audit.record(
        db, k.workspace_id, principal.actor, "api_key.revoke", f"api_key:{k.prefix}", {}, request_id(request)
    )
    db.commit()
    return {"id": k.id, "revoked_at": k.revoked_at}


# ---------- audit ----------
@router.get("/audit", response_model=list[schemas.AuditOut])
def audit_log(
    workspace_id: int,
    before_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
) -> list[schemas.AuditOut]:
    principal.require(workspace_id, "viewer")
    q = select(AuditEvent).where(AuditEvent.workspace_id == workspace_id)
    if before_id:
        q = q.where(AuditEvent.id < before_id)
    rows = db.scalars(q.order_by(AuditEvent.id.desc()).limit(min(max(limit, 1), 500)))
    return [
        schemas.AuditOut(
            id=a.id,
            actor=a.actor,
            action=a.action,
            target=a.target,
            details=a.details,
            created_at=a.created_at,
            request_id=a.request_id,
        )
        for a in rows
    ]


@router.get("/workspaces/{workspace_id}/members")
def members(
    workspace_id: int, db: Session = Depends(get_db), principal: Principal = Depends(current_principal)
) -> list[dict[str, Any]]:
    principal.require(workspace_id, "viewer")
    rows = db.execute(
        select(User.email, Membership.role)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == workspace_id)
    ).all()
    return [{"email": e, "role": r} for e, r in rows]


# ---------- benchmarks (read the generated results directory) ----------
def _results_dir() -> Path:
    return Path(get_settings().results_dir)


@router.get("/benchmarks")
def benchmarks() -> dict[str, Any]:
    root = _results_dir()
    suites = []
    if root.exists():
        for d in sorted(root.glob("bench-*"), reverse=True):
            man = d / "manifest.json"
            if man.exists():
                m = json.loads(man.read_text())
                suites.append(
                    {
                        "id": d.name,
                        **{
                            k: m.get(k)
                            for k in (
                                "profile",
                                "started_at",
                                "finished_at",
                                "n_runs",
                                "n_failed",
                                "code_revision",
                                "dirty",
                                "hardware",
                                "command",
                                "config_hash",
                            )
                        },
                    }
                )
    return {"suites": suites, "results_dir": str(root)}


@router.get("/benchmarks/{suite_id}")
def benchmark_suite(suite_id: str) -> dict[str, Any]:
    d = _results_dir() / suite_id
    if not suite_id.startswith("bench-") or "/" in suite_id or "\\" in suite_id or not d.is_dir():
        raise not_found("benchmark suite")
    out: dict[str, Any] = {"id": suite_id}
    for name in ("manifest.json", "summary.json"):
        f = d / name
        out[name.removesuffix(".json")] = json.loads(f.read_text()) if f.exists() else None
    raw = d / "runs.jsonl"
    out["runs"] = (
        [json.loads(line) for line in raw.read_text().splitlines() if line.strip()] if raw.exists() else []
    )
    return out


@router.get("/benchmarks/{suite_id}/download")
def benchmark_download(suite_id: str, format: Literal["csv", "json"] = "csv") -> Any:
    data = benchmark_suite(suite_id)
    if format == "json":
        return data
    buf = io.StringIO()
    cols = [
        "seed",
        "scenario",
        "strategy",
        "status",
        "detected",
        "delay_events",
        "false_alerts",
        "duplicates",
        "diagnosis_correct",
        "abstained",
        "winner",
        "forward_ap_delta",
        "forward_ci_low",
        "forward_ci_high",
        "recovery_pct",
        "error",
    ]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in data["runs"]:
        w.writerow(r)
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv",
        headers={"content-disposition": f'attachment; filename="{suite_id}.csv"'},
    )


@router.get("/config/monitoring")
def monitoring_config() -> dict[str, Any]:
    from sentinel_core.monitoring.config import MonitoringConfig
    from sentinel_core.repair.candidates import RecoveryPolicy

    p = Path(get_settings().configs_dir) / "monitoring" / "monitor-v3.json"
    mc = MonitoringConfig.load(p) if p.exists() else MonitoringConfig()
    rp = RecoveryPolicy()
    return {
        "monitoring": mc.model_dump(),
        "monitoring_hash": mc.config_hash(),
        "recovery": rp.model_dump(),
        "recovery_hash": rp.policy_hash(),
        "source": str(p),
        "note": "Thresholds are versioned in Git. A change requires a new version and re-running the null-stream "
        "calibration (docs/detection.md).",
    }
