"""Stable error schema: {"error": {"code", "message", "details", "request_id"}}.

Codes are part of the versioned API contract (docs/api.md). Never reuse a code for a
different meaning.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        self.status, self.code, self.message, self.details = status, code, message, details


def _body(request: Request, code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": getattr(request.state, "request_id", None),
        }
    }


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(_body(request, exc.code, exc.message, exc.details), status_code=exc.status)


async def validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errs = [
        {"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
    ][:50]
    return JSONResponse(
        _body(request, "request_invalid", "Request body or parameters failed validation", errs),
        status_code=422,
    )


async def http_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = {404: "not_found", 405: "method_not_allowed", 401: "unauthenticated", 403: "forbidden"}.get(
        exc.status_code, "http_error"
    )
    return JSONResponse(_body(request, code, str(exc.detail)), status_code=exc.status_code)


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")
