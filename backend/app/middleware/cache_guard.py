"""Pure ASGI middleware preventing sensitive or error responses from emitting `public` Cache-Control."""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.cache_control import (
    PRIVATE_NO_STORE_CACHE_CONTROL,
    has_public_directive,
    is_never_public_path,
)


class CacheControlSecurityMiddleware:
    """
    Defense-in-depth ASGI guard for Cache-Control headers.

    - Ensures non-GET/HEAD requests and >=400 responses never emit `public`.
    - Ensures private/user-scoped routes never emit `public`, defaulting unset
      non-SSE Cache-Control headers to `private, no-store` while preserving
      explicit streaming directives such as `no-cache`.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        never_public = is_never_public_path(path)

        async def guarded_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
                headers = MutableHeaders(scope=message)
                existing = headers.get("cache-control")

                if has_public_directive(existing) and (
                    never_public or method not in ("GET", "HEAD") or status_code >= 400
                ):
                    headers["cache-control"] = PRIVATE_NO_STORE_CACHE_CONTROL
                elif never_public and not existing:
                    headers["cache-control"] = PRIVATE_NO_STORE_CACHE_CONTROL

            await send(message)

        await self.app(scope, receive, guarded_send)
