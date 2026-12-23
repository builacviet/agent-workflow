"""Layer: Interfaces/WebAPI
Responsibility: Enforce fail-closed HTTP Basic Authentication using constant-time comparison.
Dependencies: Python standard library hmac/base64 and Starlette.
"""

from __future__ import annotations

import base64
import hmac
import os
from collections.abc import Mapping

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

_EXEMPT_PATHS = frozenset({"/healthz", "/metrics"})
_WWW_AUTHENTICATE = 'Basic realm="Agent Workflow Admin"'


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        {"detail": "Unauthorized"},
        status_code=401,
        headers={
            "WWW-Authenticate": _WWW_AUTHENTICATE,
            "Cache-Control": "no-store",
        },
    )


def verify_basic_auth_header(
    authorization: str | None,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Verify HTTP Basic Auth header against ADMIN_UI_USER and ADMIN_UI_PASSWORD.

    Fail-closed: returns False if env variables are missing/blank or header is invalid.
    """
    source = os.environ if environ is None else environ
    expected_user = source.get("ADMIN_UI_USER")
    expected_password = source.get("ADMIN_UI_PASSWORD")
    if (
        not isinstance(expected_user, str)
        or not isinstance(expected_password, str)
        or not expected_user.strip()
        or not expected_password
    ):
        return False

    if not isinstance(authorization, str) or not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return False

    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False

    if ":" not in decoded:
        return False
    provided_user, provided_password = decoded.split(":", 1)

    user_ok = hmac.compare_digest(
        provided_user.encode("utf-8"),
        expected_user.encode("utf-8"),
    )
    password_ok = hmac.compare_digest(
        provided_password.encode("utf-8"),
        expected_password.encode("utf-8"),
    )
    return user_ok and password_ok


class AdminBasicAuthMiddleware(BaseHTTPMiddleware):
    """Protect all Web Admin API endpoints except /healthz and /metrics with HTTP Basic Auth."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(app)
        self._environ = environ

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if request.url.path in _EXEMPT_PATHS:
            return await call_next(request)
        if not verify_basic_auth_header(
            request.headers.get("authorization"),
            environ=self._environ,
        ):
            return _unauthorized_response()
        return await call_next(request)
