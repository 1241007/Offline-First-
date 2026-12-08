"""Correlation ID middleware — generates a UUID per request and propagates it."""
import contextvars
import re
import uuid

from opentelemetry import trace
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

# ContextVar so log calls anywhere in the request chain can access it
correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id", default=""
)

HEADER_NAME = "X-Correlation-ID"
SPAN_ATTRIBUTE = "edunova.correlation_id"
_SPAN_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def attach_correlation_id_to_span() -> None:
    correlation_id = correlation_id_var.get()
    span = trace.get_current_span()
    if _SPAN_CORRELATION_ID_RE.fullmatch(correlation_id) and span.is_recording():
        span.set_attribute(SPAN_ATTRIBUTE, correlation_id)


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        # Use client-supplied ID if present; otherwise generate a new one
        raw_cid = (request.headers.get(HEADER_NAME) or "").strip()
        cid = (
            raw_cid
            if raw_cid and "\r" not in raw_cid and "\n" not in raw_cid
            else str(uuid.uuid4())
        )
        token = correlation_id_var.set(cid)
        request.state.correlation_id = cid
        attach_correlation_id_to_span()

        try:
            response: Response = await call_next(request)
            response.headers[HEADER_NAME] = cid
            return response
        finally:
            correlation_id_var.reset(token)
