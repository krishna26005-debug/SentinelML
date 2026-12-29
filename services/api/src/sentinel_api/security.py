"""Authentication, roles and workspace scoping.

* Passwords: argon2id via ``argon2-cffi``.
* Browser sessions: signed, timestamped cookie via ``itsdangerous`` (HttpOnly, SameSite=Lax,
  Secure when served over HTTPS). Mutating requests from browsers must carry an allowed
  ``Origin`` (CSRF defence in addition to SameSite).
* Ingestion keys: ``sk_<prefix>_<secret>``; only a SHA-256 hash is stored; revocable;
  scoped to a workspace (optionally one project) and to scopes such as ``ingest``.

Roles are ordered viewer < operator < approver. In ``local`` mode the single local
user acts as approver (loopback-only demo). In ``showcase`` mode every mutation is
refused, regardless of identity.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, Request
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner
from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel_api.db import get_db
from sentinel_api.errors import ApiError
from sentinel_api.models import ApiKey, Membership, Project, User, Workspace
from sentinel_api.settings import get_settings

ROLE_RANK = {"viewer": 0, "operator": 1, "approver": 2}
_ph = PasswordHasher()


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(h: str, pw: str) -> bool:
    try:
        return _ph.verify(h, pw)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _signer() -> TimestampSigner:
    return TimestampSigner(get_settings().secret_key, salt="sentinel-session")


def make_session_token(user_id: int) -> str:
    return _signer().sign(str(user_id)).decode()


def read_session_token(token: str) -> int | None:
    try:
        raw = _signer().unsign(token, max_age=get_settings().session_max_age_s)
        return int(raw)
    except (BadSignature, SignatureExpired, ValueError):
        return None


def new_api_key() -> tuple[str, str, str]:
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(24)
    full = f"sk_{prefix}_{secret}"
    return full, prefix, hashlib.sha256(full.encode()).hexdigest()


@dataclass
class Principal:
    actor: str
    user_id: int | None
    roles: dict[int, str]  # workspace_id -> role
    via: str  # local | session | api_key | anonymous
    key_scopes: list[str] | None = None
    key_project_id: int | None = None

    def role_in(self, workspace_id: int) -> str | None:
        return self.roles.get(workspace_id)

    def require(self, workspace_id: int, role: str) -> None:
        settings = get_settings()
        if settings.mode == "showcase" and role != "viewer":
            raise ApiError(
                403, "read_only_showcase", "This is a public read-only showcase; mutations are disabled."
            )
        have = self.role_in(workspace_id)
        if have is None:
            # Do not reveal whether the object exists in another workspace.
            raise ApiError(404, "not_found", "Not found")
        if ROLE_RANK[have] < ROLE_RANK[role]:
            raise ApiError(403, "forbidden", f"Requires role {role}; you have {have}")


def _all_workspace_ids(db: Session) -> list[int]:
    return list(db.scalars(select(Workspace.id)))


def current_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    settings = get_settings()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer sk_"):
        token = auth.split(" ", 1)[1].strip()
        parts = token.split("_")
        if len(parts) < 3:
            raise ApiError(401, "invalid_api_key", "Malformed API key")
        key = db.scalar(select(ApiKey).where(ApiKey.prefix == parts[1]))
        if (
            key is None
            or key.revoked_at is not None
            or not secrets.compare_digest(key.key_hash, hashlib.sha256(token.encode()).hexdigest())
        ):
            raise ApiError(401, "invalid_api_key", "API key is invalid or revoked")
        key.last_used_at = datetime.now(UTC)
        db.commit()
        role = "operator" if "ingest" in key.scopes else "viewer"
        if settings.mode == "showcase":
            role = "viewer"
        return Principal(
            actor=f"api_key:{key.prefix}",
            user_id=None,
            roles={key.workspace_id: role},
            via="api_key",
            key_scopes=list(key.scopes),
            key_project_id=key.project_id,
        )
    if settings.mode == "local":
        return Principal(
            actor="local-operator",
            user_id=None,
            roles=dict.fromkeys(_all_workspace_ids(db), "approver"),
            via="local",
        )
    if settings.mode == "showcase":
        return Principal(
            actor="anonymous",
            user_id=None,
            roles=dict.fromkeys(_all_workspace_ids(db), "viewer"),
            via="anonymous",
        )
    cookie = request.cookies.get(settings.session_cookie)
    uid = read_session_token(cookie) if cookie else None
    if uid is None:
        raise ApiError(401, "unauthenticated", "Sign in required")
    user = db.get(User, uid)
    if user is None or user.disabled:
        raise ApiError(401, "unauthenticated", "Sign in required")
    roles = {m.workspace_id: m.role for m in db.scalars(select(Membership).where(Membership.user_id == uid))}
    return Principal(actor=user.email, user_id=uid, roles=roles, via="session")


# Writes a showcase server still accepts: they validate input and store nothing.
SHOWCASE_ALLOWED_WRITES = frozenset({"/v1/runs/preview"})


def check_showcase(request: Request) -> None:
    """In showcase mode refuse every state-changing request before any route runs.

    Routes also check roles (anonymous visitors are viewers); this is the second layer, so a route that forgets
    its role check is still read-only on a public server."""
    if get_settings().mode != "showcase" or request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.url.path not in SHOWCASE_ALLOWED_WRITES:
        raise ApiError(
            403, "read_only_showcase", "This is a public read-only showcase; mutations are disabled."
        )


def check_origin(request: Request) -> None:
    """Reject cross-origin browser mutations (state-changing requests carrying an Origin)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin = request.headers.get("origin")
    if origin is None:
        return  # non-browser clients (SDK, curl) do not send Origin; they authenticate with keys
    allowed = set(get_settings().origins)
    host = request.headers.get("host")
    if origin not in allowed and not (host and origin.split("://", 1)[-1] == host):
        raise ApiError(403, "origin_rejected", f"Origin {origin} is not allowed")


def project_for(db: Session, principal: Principal, project_id: int, role: str = "viewer") -> Project:
    p = db.get(Project, project_id)
    if p is None:
        raise ApiError(404, "not_found", "Project not found")
    principal.require(p.workspace_id, role)
    if principal.key_project_id is not None and principal.key_project_id != p.id:
        raise ApiError(404, "not_found", "Project not found")
    return p
