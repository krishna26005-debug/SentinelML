from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from sentinel_api.models import AuditEvent

log = logging.getLogger("sentinel.audit")
REDACT = {"password", "secret", "token", "api_key", "key"}


def redact(d: dict[str, Any]) -> dict[str, Any]:
    return {k: ("[redacted]" if k.lower() in REDACT else v) for k, v in d.items()}


def record(
    db: Session,
    workspace_id: int | None,
    actor: str,
    action: str,
    target: str,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> AuditEvent:
    ev = AuditEvent(
        workspace_id=workspace_id,
        actor=actor,
        action=action,
        target=target,
        details=redact(details or {}),
        request_id=request_id,
    )
    db.add(ev)
    log.info("audit action=%s target=%s actor=%s", action, target, actor)
    return ev
