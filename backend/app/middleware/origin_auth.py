"""Private Cloud Run origin authentication middleware (OIDC / temporary X-Origin-Verify)."""

from __future__ import annotations

import hmac
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.config import settings
from app.core.security import verify_cloud_run_oidc_token
from app.middleware.correlation import correlation_id_var

_EXEMPT_PREFIXES = (
    "/api/v1/health",
    "/internal/v1/",
    "/metrics",
    "/.well-known/jwks.json",
)


class CloudRunOriginAuthMiddleware(BaseHTTPMiddleware):
    """
    Validate private Cloud Run gateway origin credentials without breaking local dev/tests.

    - Public gateway requests carry the user JWT in `Authorization` and the gateway
      Google OIDC ID token in `X-Serverless-Authorization: Bearer <token>` (or temporary
      `X-Origin-Verify` shared header during early bootstrap).
    - `/internal/v1/*` stays guarded by `require_internal_service_auth`.
    - `/api/v1/health*` and `/metrics` remain exempt for platform probes/scrapers.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        mode = (settings.cloud_run_origin_auth_mode or "disabled").strip().lower()
        if mode == "disabled":
            return await call_next(request)

        path = request.url.path
        if path.startswith(_EXEMPT_PREFIXES):
            return await call_next(request)

        oidc_ok = False
        origin_secret_ok = False

        if "oidc" in mode:
            serverless_auth = (
                request.headers.get("X-Serverless-Authorization") or ""
            ).strip()
            scheme, _, token = serverless_auth.partition(" ")
            if scheme.casefold() == "bearer" and token.strip():
                oidc_ok = verify_cloud_run_oidc_token(token.strip()) is not None

        if "origin_verify" in mode:
            expected_secret = (settings.origin_verify_secret or "").strip()
            supplied_secret = (request.headers.get("X-Origin-Verify") or "").strip()
            if expected_secret and supplied_secret:
                origin_secret_ok = hmac.compare_digest(supplied_secret, expected_secret)

        authorized = False
        if mode == "oidc":
            authorized = oidc_ok
        elif mode == "origin_verify":
            authorized = origin_secret_ok
        elif mode == "oidc_or_origin_verify":
            authorized = oidc_ok or origin_secret_ok

        if not authorized:
            cid = (
                getattr(request.state, "correlation_id", None)
                or correlation_id_var.get()
                or str(uuid.uuid4())
            )
            return JSONResponse(
                status_code=403,
                content={
                    "code": "ORIGIN_AUTH_REQUIRED",
                    "message": "Private origin authentication is required",
                },
                headers={"X-Correlation-ID": cid},
            )

        return await call_next(request)
