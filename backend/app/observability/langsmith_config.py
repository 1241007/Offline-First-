"""Fail-open LangSmith client configuration, sampling, metadata, and shutdown flush."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import random
import threading
from collections.abc import Mapping, Sequence
from typing import Any, Optional
from urllib.parse import urlsplit

from app.core.config import settings
from app.middleware.correlation import correlation_id_var
from app.observability.redaction import (
    _summarize_content,
    redact_payload,
    redact_secrets,
)

try:
    from langsmith import Client, configure as langsmith_configure
    from langsmith import utils as langsmith_utils
    from langsmith.utils import LangSmithRetry
except Exception:  # pragma: no cover - defensive fail-open import
    Client = None  # type: ignore[assignment,misc]
    langsmith_configure = None  # type: ignore[assignment]
    langsmith_utils = None  # type: ignore[assignment]
    LangSmithRetry = None  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

_DEFAULT_TRACE_QUEUE_MAX_SIZE = 1000
_DEFAULT_MAX_BATCH_SIZE_BYTES = 1_048_576
_DEFAULT_TIMEOUT_MS: tuple[int, int] = (2000, 5000)

_client_lock = threading.Lock()
_langsmith_client: Optional[Client] = None
_configured_signature: Optional[tuple[Any, ...]] = None
_managed_env_keys: set[str] = set()


def is_langsmith_enabled() -> bool:
    """Return True only when global observability, LangSmith tracing, and an API key are active."""
    api_key = settings.langsmith_api_key
    has_key = isinstance(api_key, str) and bool(api_key.strip())
    return bool(
        settings.observability_enabled
        and settings.langsmith_tracing
        and has_key
    )


def _redact_run_dict(payload: Any) -> dict[str, Any]:
    """Sanitize run inputs, outputs, or metadata using the active capture setting."""
    if payload is None:
        return {}
    capture = bool(settings.langsmith_capture_content)
    sanitized = redact_payload(payload, capture_content=capture)
    if isinstance(sanitized, dict):
        return sanitized
    if isinstance(sanitized, Mapping):
        return dict(sanitized)
    return {"value": sanitized}


def _sanitize_stream_token_value(raw_token: Any, *, capture_content: bool) -> Any:
    if raw_token is None:
        return None
    if not capture_content:
        return _summarize_content(raw_token)
    if isinstance(raw_token, str):
        return redact_secrets(raw_token)
    return redact_payload(raw_token, capture_content=True)


def _sanitize_run_event(event: Any, *, capture_content: bool) -> Any:
    if not isinstance(event, Mapping):
        if isinstance(event, str):
            return redact_secrets(event)
        return redact_payload(event, capture_content=capture_content)

    event_copy: dict[Any, Any] = dict(event)
    raw_kwargs = event_copy.get("kwargs")
    if isinstance(raw_kwargs, Mapping):
        kwargs_copy: dict[Any, Any] = dict(raw_kwargs)
        event_name = event_copy.get("name")
        is_new_token_event = event_name == "new_token"
        if "token" in kwargs_copy and (not capture_content or is_new_token_event):
            raw_token = kwargs_copy.pop("token")
            event_copy["kwargs"] = kwargs_copy
            sanitized_event = redact_payload(event_copy, capture_content=capture_content)
            if isinstance(sanitized_event, dict) and isinstance(sanitized_event.get("kwargs"), dict):
                sanitized_event["kwargs"]["token"] = _sanitize_stream_token_value(
                    raw_token,
                    capture_content=capture_content,
                )
            return sanitized_event
        event_copy["kwargs"] = kwargs_copy

    return redact_payload(event_copy, capture_content=capture_content)


def _sanitize_run_transport_payload(run_payload: Any) -> Any:
    """Sanitize run error strings and event payloads at the LangSmith Client transport layer."""
    if not isinstance(run_payload, Mapping):
        return run_payload

    raw_error = run_payload.get("error")
    raw_events = run_payload.get("events")
    has_error = isinstance(raw_error, str) and bool(raw_error)
    has_events = (
        isinstance(raw_events, Sequence)
        and not isinstance(raw_events, (str, bytes, bytearray))
        and len(raw_events) > 0
    )
    if not has_error and not has_events:
        return run_payload

    sanitized: dict[Any, Any] = dict(run_payload)
    if has_error:
        sanitized["error"] = redact_secrets(raw_error)
    if has_events:
        capture_content = bool(settings.langsmith_capture_content)
        sanitized["events"] = [
            _sanitize_run_event(event, capture_content=capture_content)
            for event in raw_events
        ]
    return sanitized


class _RedactingClientMixin:
    """Mixin overriding LangSmith Client run transport methods to sanitize events and errors."""

    def _create_run(self, run_create: Any, *args: Any, **kwargs: Any) -> Any:
        sanitized = _sanitize_run_transport_payload(run_create)
        return super()._create_run(sanitized, *args, **kwargs)  # type: ignore[misc]

    def _update_run(self, run_update: Any, *args: Any, **kwargs: Any) -> Any:
        sanitized = _sanitize_run_transport_payload(run_update)
        return super()._update_run(sanitized, *args, **kwargs)  # type: ignore[misc]


_DEFAULT_LANGSMITH_CLIENT = Client
if isinstance(Client, type):

    class _RedactingLangSmithClient(_RedactingClientMixin, Client):  # type: ignore[valid-type,misc]
        """LangSmith Client subclass that sanitizes run events and error strings."""

else:
    _RedactingLangSmithClient = None  # type: ignore[assignment,misc]


def _instantiate_langsmith_client(client_kwargs: dict[str, Any]) -> Any:
    """Instantiate a transport-redacting LangSmith Client when Client is a class."""
    if isinstance(Client, type):
        if Client is _DEFAULT_LANGSMITH_CLIENT and _RedactingLangSmithClient is not None:
            client_cls: type = _RedactingLangSmithClient
        elif issubclass(Client, _RedactingClientMixin):
            client_cls = Client
        else:
            client_cls = type(
                f"_Redacting{Client.__name__}",
                (_RedactingClientMixin, Client),
                {},
            )
        return client_cls(**client_kwargs)
    return Client(**client_kwargs)


def _handle_tracing_error(exc: Exception) -> None:
    """Log sanitized LangSmith transport or serialization errors without raising."""
    logger.warning(
        "LangSmith tracing error (ignored fail-open): %s",
        redact_secrets(str(exc)),
    )


def _clear_langsmith_env_cache() -> None:
    """Clear LangSmith's cached env lookups after updating or removing env vars."""
    get_env_var = getattr(langsmith_utils, "get_env_var", None)
    cache_clear = getattr(get_env_var, "cache_clear", None)
    if callable(cache_clear):
        try:
            cache_clear()
        except Exception:
            pass


def _disable_langsmith_locked() -> None:
    """Clear managed LangSmith state and ensure tracing stays disabled."""
    global _langsmith_client, _configured_signature

    previous_client = _langsmith_client
    if previous_client is not None:
        cleanup = getattr(previous_client, "cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception:
                pass

    for key in list(_managed_env_keys):
        os.environ.pop(key, None)
    _managed_env_keys.clear()
    os.environ.pop("LANGSMITH_TRACING_SAMPLING_RATE", None)
    os.environ.pop("LANGSMITH_TRACING_V2", None)

    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    _clear_langsmith_env_cache()

    _langsmith_client = None
    _configured_signature = None

    if callable(langsmith_configure):
        try:
            langsmith_configure(
                enabled=None,
                client=None,
                project_name=None,
                tags=None,
                metadata=None,
            )
        except Exception as exc:
            logger.debug(
                "LangSmith disable cleanup ignored error: %s",
                redact_secrets(str(exc)),
            )


def _build_retry_config() -> Any:
    """Build a bounded retry policy so unreachable endpoints fail fast."""
    if LangSmithRetry is None:
        return None
    return LangSmithRetry(
        total=1,
        backoff_factor=0.1,
        status_forcelist=[502, 503, 504, 408, 425],
        raise_on_redirect=False,
        raise_on_status=False,
        respect_retry_after_header=True,
    )


def configure_langsmith() -> Optional[Client]:
    """Initialize a bounded singleton LangSmith client when enabled, failing open on errors."""
    global _langsmith_client, _configured_signature

    with _client_lock:
        if not is_langsmith_enabled():
            _disable_langsmith_locked()
            return None

        if Client is None:
            logger.warning("LangSmith SDK is unavailable; tracing disabled fail-open.")
            _disable_langsmith_locked()
            return None

        api_key = (settings.langsmith_api_key or "").strip()
        endpoint = (settings.langsmith_endpoint or "").strip()
        project = (settings.langsmith_project or "edunova-development").strip()
        workspace_id = (
            settings.langsmith_workspace_id.strip()
            if isinstance(settings.langsmith_workspace_id, str)
            and settings.langsmith_workspace_id.strip()
            else None
        )
        sample_rate = float(settings.langsmith_sample_rate)
        capture_content = bool(settings.langsmith_capture_content)

        parsed_endpoint = urlsplit(endpoint)
        if parsed_endpoint.scheme not in ("http", "https") or not parsed_endpoint.netloc:
            logger.warning(
                "Invalid LANGSMITH_ENDPOINT configured; disabling LangSmith tracing fail-open."
            )
            _disable_langsmith_locked()
            return None

        api_key_digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        signature = (
            endpoint,
            project,
            workspace_id,
            sample_rate,
            capture_content,
            api_key_digest,
            id(Client),
        )
        if _langsmith_client is not None and _configured_signature == signature:
            return _langsmith_client

        try:
            os.environ.pop("LANGSMITH_TRACING_SAMPLING_RATE", None)
            _managed_env_keys.discard("LANGSMITH_TRACING_SAMPLING_RATE")

            env_updates = {
                "LANGSMITH_TRACING": "false",
                "LANGCHAIN_TRACING_V2": "false",
                "LANGSMITH_API_KEY": api_key,
                "LANGSMITH_ENDPOINT": endpoint,
                "LANGSMITH_PROJECT": project,
                "LANGSMITH_TRACING_QUEUE_MAX_SIZE": str(_DEFAULT_TRACE_QUEUE_MAX_SIZE),
            }
            if workspace_id:
                env_updates["LANGSMITH_WORKSPACE_ID"] = workspace_id
            elif "LANGSMITH_WORKSPACE_ID" in _managed_env_keys:
                os.environ.pop("LANGSMITH_WORKSPACE_ID", None)
                _managed_env_keys.discard("LANGSMITH_WORKSPACE_ID")

            for env_key, env_value in env_updates.items():
                os.environ[env_key] = env_value
                _managed_env_keys.add(env_key)
            _clear_langsmith_env_cache()

            client_kwargs: dict[str, Any] = {
                "api_url": endpoint,
                "api_key": api_key,
                "timeout_ms": _DEFAULT_TIMEOUT_MS,
                "auto_batch_tracing": True,
                "max_batch_size_bytes": _DEFAULT_MAX_BATCH_SIZE_BYTES,
                "tracing_sampling_rate": None,
                "hide_inputs": _redact_run_dict,
                "hide_outputs": _redact_run_dict,
                "hide_metadata": _redact_run_dict,
                "tracing_error_callback": _handle_tracing_error,
            }
            retry_config = _build_retry_config()
            if retry_config is not None:
                client_kwargs["retry_config"] = retry_config
            if workspace_id is not None:
                client_kwargs["workspace_id"] = workspace_id

            client = _instantiate_langsmith_client(client_kwargs)

            if callable(langsmith_configure):
                langsmith_configure(
                    client=client,
                    enabled=None,
                    project_name=project,
                    metadata={
                        "environment": settings.environment,
                        "application_version": settings.app_version,
                    },
                )

            _langsmith_client = client
            _configured_signature = signature
            logger.info(
                "LangSmith tracing initialized (project=%s, endpoint=%s, sample_rate=%s, capture_content=%s)",
                project,
                endpoint,
                sample_rate,
                capture_content,
            )
            return client
        except Exception as exc:
            logger.warning(
                "Failed to initialize LangSmith client (continuing fail-open): %s",
                redact_secrets(str(exc)),
            )
            _disable_langsmith_locked()
            return None


def get_langsmith_client() -> Optional[Client]:
    """Return the active singleton LangSmith client if initialized."""
    with _client_lock:
        return _langsmith_client


def reset_langsmith_state() -> None:
    """Reset the singleton LangSmith client and managed environment state."""
    with _client_lock:
        _disable_langsmith_locked()


def should_sample_trace(correlation_id: Optional[str] = None) -> bool:
    """Return whether a request should be traced under ``settings.langsmith_sample_rate``."""
    try:
        rate = float(settings.langsmith_sample_rate)
    except (TypeError, ValueError):
        return False

    if not math.isfinite(rate) or rate <= 0.0:
        return False
    if rate >= 1.0:
        return True

    if correlation_id is not None:
        cid_text = str(correlation_id).strip()
        if cid_text:
            digest = hashlib.sha256(cid_text.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:8], "big") / float(1 << 64)
            return bucket < rate

    return random.random() < rate


def build_trace_metadata(
    correlation_id: Optional[str] = None,
    request_id: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    route: Optional[str] = None,
    surface: Optional[str] = None,
    course_id: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
    capture_content: Optional[bool] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Build standardized, redacted metadata for LangSmith traces."""
    resolved_cid = (
        correlation_id.strip()
        if isinstance(correlation_id, str) and correlation_id.strip()
        else (correlation_id_var.get() or None)
    )
    resolved_request_id = (
        request_id.strip()
        if isinstance(request_id, str) and request_id.strip()
        else resolved_cid
    )
    resolved_capture = (
        bool(settings.langsmith_capture_content)
        if capture_content is None
        else bool(capture_content)
    )

    metadata: dict[str, Any] = {}
    if extra:
        metadata.update(dict(extra))
    if kwargs:
        metadata.update(kwargs)

    metadata["environment"] = settings.environment
    metadata["application_version"] = settings.app_version
    metadata["capture_content"] = resolved_capture
    if resolved_cid is not None:
        metadata["correlation_id"] = resolved_cid
    if resolved_request_id is not None:
        metadata["request_id"] = resolved_request_id
    if user_id is not None:
        metadata["user_id"] = user_id
    if route is not None:
        metadata["route"] = route
    if surface is not None:
        metadata["surface"] = surface
    if course_id is not None:
        metadata["course_id"] = course_id

    sanitized = redact_payload(metadata, capture_content=resolved_capture)
    return sanitized if isinstance(sanitized, dict) else {"metadata": sanitized}


def flush_langsmith(timeout_seconds: float = 2.0) -> None:
    """Safely flush pending LangSmith traces within a bounded timeout without raising."""
    with _client_lock:
        client = _langsmith_client

    if client is None:
        return

    try:
        numeric_timeout = float(timeout_seconds)
        effective_timeout = max(0.0, numeric_timeout) if math.isfinite(numeric_timeout) else 2.0
    except (TypeError, ValueError):
        effective_timeout = 2.0

    flush_errors: list[Exception] = []

    def _do_flush() -> None:
        try:
            client.flush()
        except Exception as exc:
            flush_errors.append(exc)
        finally:
            cleanup = getattr(client, "cleanup", None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    pass

    worker = threading.Thread(
        target=_do_flush,
        name="langsmith-shutdown-flush",
        daemon=True,
    )
    try:
        worker.start()
        worker.join(timeout=effective_timeout)
        if worker.is_alive():
            logger.warning(
                "LangSmith flush timed out after %.2fs; continuing shutdown",
                effective_timeout,
            )
        elif flush_errors:
            logger.warning(
                "LangSmith flush encountered an error (ignored fail-open): %s",
                redact_secrets(str(flush_errors[0])),
            )
    except Exception as exc:
        logger.warning(
            "LangSmith flush failed (ignored fail-open): %s",
            redact_secrets(str(exc)),
        )
