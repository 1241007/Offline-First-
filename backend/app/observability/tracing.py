"""Fail-open LangSmith tracing helpers, usage normalization, and per-call LLM telemetry."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
import math
import traceback
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from enum import Enum
from typing import Any, Optional, TypeVar

from app.core.config import settings
from app.middleware.correlation import correlation_id_var
from app.observability.langsmith_config import (
    _handle_tracing_error,
    _redact_run_dict,
    configure_langsmith,
    get_langsmith_client,
    is_langsmith_enabled,
    should_sample_trace,
)
from app.observability.redaction import redact_secrets
from app.observability.metrics import record_llm_metrics

try:
    from langsmith.run_helpers import (
        get_current_run_tree,
        get_tracing_context,
        trace,
        traceable,
        tracing_context,
    )
except Exception:  # pragma: no cover - defensive fail-open import
    get_current_run_tree = None  # type: ignore[assignment]
    get_tracing_context = None  # type: ignore[assignment]
    trace = None  # type: ignore[assignment,misc]
    traceable = None  # type: ignore[assignment]
    tracing_context = None  # type: ignore[assignment]

F = TypeVar("F", bound=Callable[..., Any])

_llm_telemetry_var: contextvars.ContextVar[Optional[dict[str, Any]]] = (
    contextvars.ContextVar("llm_call_telemetry", default=None)
)
_suppressed_adapter_kinds_var: contextvars.ContextVar[frozenset[str]] = (
    contextvars.ContextVar("suppressed_adapter_kinds", default=frozenset())
)


@contextmanager
def suppress_wrapped_service_trace(*kinds: str) -> Iterator[None]:
    """Suppress redundant inner service spans when invoked inside a LangChain adapter."""
    normalized = frozenset(
        str(kind).strip().lower()
        for kind in kinds
        if kind is not None and str(kind).strip()
    )
    if not normalized:
        yield
        return
    current = _suppressed_adapter_kinds_var.get()
    token = _suppressed_adapter_kinds_var.set(current | normalized)
    try:
        yield
    finally:
        _suppressed_adapter_kinds_var.reset(token)


def is_wrapped_service_trace_suppressed(run_type: Optional[str] = None) -> bool:
    """Return True when inner service spans of ``run_type`` are suppressed by an active adapter."""
    active = _suppressed_adapter_kinds_var.get()
    if not active:
        return False
    if run_type is None:
        return True
    rt = str(run_type).strip().lower()
    if rt in active:
        return True
    if "retriever" in active and rt in ("retriever", "embedding", "chain"):
        return True
    return False


def _safe_get_tracing_context() -> dict[str, Any]:
    if not callable(get_tracing_context):
        return {}
    try:
        ctx = get_tracing_context()
        return dict(ctx) if isinstance(ctx, Mapping) else {}
    except Exception as exc:
        _handle_tracing_error(exc)
        return {}


def safe_get_current_run_tree() -> Any:
    """Return the active LangSmith RunTree if available, failing open on SDK errors."""
    if not callable(get_current_run_tree):
        return None
    try:
        return get_current_run_tree()
    except Exception as exc:
        _handle_tracing_error(exc)
        return None


def resolve_trace_client() -> Any:
    """Resolve the active LangSmith client from context or singleton config, failing open."""
    try:
        ctx_client = _safe_get_tracing_context().get("client")
        if ctx_client is not None:
            return ctx_client
        client = get_langsmith_client()
        if client is not None:
            return client
        if is_langsmith_enabled():
            return configure_langsmith()
    except Exception as exc:
        _handle_tracing_error(exc)
    return None


def is_request_tracing_active(correlation_id: Optional[str] = None) -> bool:
    """Evaluate dynamically whether tracing is active for the current execution context."""
    try:
        ctx = _safe_get_tracing_context()
        if ctx.get("enabled") is False:
            return False
        if safe_get_current_run_tree() is not None:
            return True
        resolved_cid = (
            correlation_id.strip()
            if isinstance(correlation_id, str) and correlation_id.strip()
            else (correlation_id_var.get() or None)
        )
        return bool(
            is_langsmith_enabled()
            and should_sample_trace(resolved_cid)
            and resolve_trace_client() is not None
        )
    except Exception as exc:
        _handle_tracing_error(exc)
        return False


def _is_numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_vector(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) > 0
        and all(_is_numeric(item) for item in value)
    )


def _is_batch_vectors(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) > 0
        and all(
            isinstance(row, (list, tuple)) and all(_is_numeric(item) for item in row)
            for row in value
        )
    )


def _prepare_redaction_value(value: Any, *, _depth: int = 0) -> Any:
    if _depth > 16 or value is None or isinstance(value, (bool, int, float, bytes, bytearray)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return model_dump(mode="json")
        except Exception:
            return value
    if isinstance(value, Mapping):
        return {
            key: _prepare_redaction_value(val, _depth=_depth + 1)
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [_prepare_redaction_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_prepare_redaction_value(item, _depth=_depth + 1) for item in value)
    return value


def traceable_redact_inputs(inputs: Any) -> dict[str, Any]:
    """Strip self/cls and sanitize trace inputs using active redaction settings."""
    if inputs is None:
        return {}
    if isinstance(inputs, Mapping):
        filtered = {
            key: _prepare_redaction_value(val)
            for key, val in inputs.items()
            if key not in ("self", "cls")
        }
        return _redact_run_dict(filtered)
    return _redact_run_dict(_prepare_redaction_value(inputs))


def traceable_redact_outputs(outputs: Any) -> dict[str, Any]:
    """Summarize embedding vectors, strip RetrieveResponse chunks when disabled, and redact outputs."""
    if outputs is None:
        return {}
    if _is_vector(outputs):
        return {"embedding_dim": len(outputs)}
    if _is_batch_vectors(outputs):
        return {
            "embedding_count": len(outputs),
            "embedding_dim": len(outputs[0]) if outputs else 0,
        }

    prepared = _prepare_redaction_value(outputs)
    if isinstance(prepared, Mapping):
        payload: dict[Any, Any] = dict(prepared)
        if (
            "evidence_outcome" in payload
            and "chunks" in payload
            and not bool(settings.langsmith_capture_content)
        ):
            chunks = payload.get("chunks")
            if isinstance(chunks, Sequence) and not isinstance(
                chunks, (str, bytes, bytearray)
            ):
                payload["chunks"] = {
                    "result_count": len(chunks),
                    "chunk_ids": [
                        c.get("chunk_id")
                        for c in chunks
                        if isinstance(c, Mapping)
                    ],
                }
        return _redact_run_dict(payload)

    return _redact_run_dict({"output": prepared})


def _valid_int(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _valid_cost(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def normalize_openrouter_usage(raw_usage: Any) -> Optional[dict[str, Any]]:
    """Map raw OpenRouter or pre-normalized usage payloads into LangSmith ExtractedUsageMetadata."""
    if raw_usage is None:
        return None
    if not isinstance(raw_usage, Mapping):
        model_dump = getattr(raw_usage, "model_dump", None)
        if callable(model_dump):
            try:
                raw_usage = model_dump(mode="json")
            except Exception:
                return None
        else:
            return None
    if not isinstance(raw_usage, Mapping):
        return None

    input_tokens = _valid_int(raw_usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _valid_int(raw_usage.get("prompt_tokens"))

    output_tokens = _valid_int(raw_usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _valid_int(raw_usage.get("completion_tokens"))

    total_tokens = _valid_int(raw_usage.get("total_tokens"))
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens

    if input_tokens is None and output_tokens is None and total_tokens is None:
        return None

    normalized: dict[str, Any] = {}
    if input_tokens is not None:
        normalized["input_tokens"] = input_tokens
    if output_tokens is not None:
        normalized["output_tokens"] = output_tokens
    if total_tokens is not None:
        normalized["total_tokens"] = total_tokens

    total_cost = _valid_cost(raw_usage.get("total_cost"))
    if total_cost is None:
        total_cost = _valid_cost(raw_usage.get("cost"))
    if total_cost is not None:
        normalized["total_cost"] = total_cost

    input_cost = _valid_cost(raw_usage.get("input_cost"))
    if input_cost is not None:
        normalized["input_cost"] = input_cost

    output_cost = _valid_cost(raw_usage.get("output_cost"))
    if output_cost is not None:
        normalized["output_cost"] = output_cost

    input_details: dict[str, int] = {}
    raw_prompt_details = raw_usage.get("prompt_tokens_details")
    if isinstance(raw_prompt_details, Mapping):
        cached = _valid_int(raw_prompt_details.get("cached_tokens"))
        if cached is not None:
            input_details["cache_read"] = cached
        cache_creation = _valid_int(raw_prompt_details.get("cache_creation_tokens"))
        if cache_creation is not None:
            input_details["cache_creation"] = cache_creation
        audio_in = _valid_int(raw_prompt_details.get("audio_tokens"))
        if audio_in is not None:
            input_details["audio"] = audio_in

    raw_input_details = raw_usage.get("input_token_details")
    if isinstance(raw_input_details, Mapping):
        for key in (
            "audio",
            "cache_creation",
            "cache_read",
            "cache_read_over_200k",
            "ephemeral_5m_input_tokens",
            "ephemeral_1h_input_tokens",
        ):
            val = _valid_int(raw_input_details.get(key))
            if val is not None:
                input_details[key] = val
    if input_details:
        normalized["input_token_details"] = input_details

    output_details: dict[str, int] = {}
    raw_completion_details = raw_usage.get("completion_tokens_details")
    if isinstance(raw_completion_details, Mapping):
        audio_out = _valid_int(raw_completion_details.get("audio_tokens"))
        if audio_out is not None:
            output_details["audio"] = audio_out
        reasoning = _valid_int(raw_completion_details.get("reasoning_tokens"))
        if reasoning is not None:
            output_details["reasoning"] = reasoning

    raw_output_details = raw_usage.get("output_token_details")
    if isinstance(raw_output_details, Mapping):
        for key in ("audio", "reasoning"):
            val = _valid_int(raw_output_details.get(key))
            if val is not None:
                output_details[key] = val
    if output_details:
        normalized["output_token_details"] = output_details

    return normalized


def safe_set_usage_metadata(run_tree: Any, raw_usage: Any) -> None:
    """Validate and attach normalized usage_metadata to a RunTree without raising."""
    if run_tree is None:
        return
    try:
        normalized = normalize_openrouter_usage(raw_usage)
        if not normalized:
            return
        set_fn = getattr(run_tree, "set", None)
        if callable(set_fn):
            set_fn(usage_metadata=normalized)
    except Exception as exc:
        _handle_tracing_error(exc)


def safe_update_run(
    run_tree: Any,
    *,
    outputs: Any = None,
    metadata: Optional[Mapping[str, Any]] = None,
    error: Optional[str] = None,
    tags: Optional[Sequence[str] | str] = None,
    end: bool = False,
) -> None:
    """Safely merge redacted metadata, outputs, tags, and error onto a RunTree."""
    if run_tree is None:
        return
    try:
        if metadata is not None:
            sanitized_meta = _redact_run_dict(_prepare_redaction_value(metadata))
            if isinstance(sanitized_meta, Mapping):
                meta_dict = dict(sanitized_meta)
                existing_extra = getattr(run_tree, "extra", None)
                existing_meta = (
                    existing_extra.get("metadata")
                    if isinstance(existing_extra, Mapping)
                    else None
                )
                if (
                    isinstance(existing_meta, Mapping)
                    and "usage_metadata" in existing_meta
                    and meta_dict.get("usage_metadata") is None
                ):
                    meta_dict["usage_metadata"] = existing_meta["usage_metadata"]

                add_metadata = getattr(run_tree, "add_metadata", None)
                if callable(add_metadata):
                    add_metadata(meta_dict)
                elif isinstance(existing_extra, dict):
                    existing_extra.setdefault("metadata", {}).update(meta_dict)

        if tags is not None:
            raw_tags = [tags] if isinstance(tags, str) else list(tags)
            existing_tags = set(getattr(run_tree, "tags", None) or [])
            new_tags = [
                str(t) for t in raw_tags if t is not None and str(t) and str(t) not in existing_tags
            ]
            if new_tags:
                add_tags = getattr(run_tree, "add_tags", None)
                if callable(add_tags):
                    add_tags(new_tags)
                else:
                    current_tags = getattr(run_tree, "tags", None)
                    if isinstance(current_tags, list):
                        current_tags.extend(new_tags)

        sanitized_outputs = (
            traceable_redact_outputs(outputs) if outputs is not None else None
        )
        sanitized_error = redact_secrets(str(error)) if error is not None else None

        if end:
            end_fn = getattr(run_tree, "end", None)
            if callable(end_fn):
                end_fn(outputs=sanitized_outputs, error=sanitized_error)
        else:
            if sanitized_outputs is not None:
                current_outputs = getattr(run_tree, "outputs", None)
                if isinstance(current_outputs, dict):
                    current_outputs.update(sanitized_outputs)
                else:
                    run_tree.outputs = dict(sanitized_outputs)
            if sanitized_error is not None:
                run_tree.error = sanitized_error
    except Exception as exc:
        _handle_tracing_error(exc)


@asynccontextmanager
async def safe_trace(
    name: str,
    run_type: str = "chain",
    *,
    inputs: Optional[dict[str, Any]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
    tags: Optional[Sequence[str]] = None,
    client: Any = None,
    project_name: Optional[str] = None,
    correlation_id: Optional[str] = None,
    exceptions_to_handle: Optional[tuple[type[BaseException], ...]] = None,
) -> AsyncIterator[Any]:
    """Fail-open async trace context manager honoring deterministic sampling and context isolation."""
    if trace is None or tracing_context is None:
        yield None
        return

    if is_wrapped_service_trace_suppressed(run_type):
        yield None
        return

    outer_ctx = _safe_get_tracing_context()
    if outer_ctx.get("enabled") is False:
        yield None
        return

    current_run = safe_get_current_run_tree()
    resolved_cid = (
        correlation_id.strip()
        if isinstance(correlation_id, str) and correlation_id.strip()
        else (correlation_id_var.get() or None)
    )

    if current_run is None:
        effective_client = client or resolve_trace_client()
        if (
            not is_langsmith_enabled()
            or not should_sample_trace(resolved_cid)
            or effective_client is None
        ):
            with tracing_context(enabled=False):
                yield None
            return
        effective_project = (
            project_name
            or (settings.langsmith_project or "edunova-development").strip()
        )
        ctx_kwargs: dict[str, Any] = {
            "enabled": True,
            "client": effective_client,
            "project_name": effective_project,
        }
    else:
        effective_client = (
            client
            or outer_ctx.get("client")
            or getattr(current_run, "client", None)
            or resolve_trace_client()
        )
        effective_project = (
            project_name
            or outer_ctx.get("project_name")
            or getattr(current_run, "session_name", None)
            or (settings.langsmith_project or "edunova-development").strip()
        )
        ctx_kwargs = {
            "enabled": True,
            "client": effective_client,
            "project_name": effective_project,
            "parent": current_run,
            "tags": outer_ctx.get("tags"),
            "metadata": outer_ctx.get("metadata"),
        }

    sanitized_inputs = traceable_redact_inputs(inputs) if inputs is not None else None
    sanitized_metadata = (
        _redact_run_dict(_prepare_redaction_value(metadata))
        if metadata is not None
        else None
    )
    tag_list = [str(t) for t in tags if t] if tags else None

    with tracing_context(**ctx_kwargs):
        trace_cm: Any = None
        run_tree: Any = None
        entered = False
        try:
            trace_cm = trace(
                name,
                run_type=run_type,  # type: ignore[arg-type]
                inputs=sanitized_inputs,
                metadata=sanitized_metadata,
                tags=tag_list,
                client=effective_client,
                project_name=effective_project,
                exceptions_to_handle=exceptions_to_handle,
            )
            run_tree = await trace_cm.__aenter__()
            entered = True
        except Exception as exc:
            _handle_tracing_error(exc)
            trace_cm = None
            run_tree = None
            entered = False

        exc_info: tuple[Any, Any, Any] = (None, None, None)
        try:
            yield run_tree
        except BaseException as app_exc:
            exc_info = (type(app_exc), app_exc, app_exc.__traceback__)
            raise
        finally:
            if trace_cm is not None and entered:
                try:
                    if run_tree is not None:
                        already_ended = getattr(run_tree, "end_time", None) is not None
                        is_handled = bool(exceptions_to_handle) and (
                            exc_info[1] is not None
                            and isinstance(exc_info[1], exceptions_to_handle)
                        )
                        if exc_info[0] is None or already_ended or is_handled:
                            if not already_ended and hasattr(run_tree, "end") and callable(run_tree.end):
                                run_tree.end()
                            if exc_info[0] is not None:
                                await asyncio.shield(trace_cm.__aexit__(None, None, None))
                            else:
                                await trace_cm.__aexit__(None, None, None)
                        else:
                            formatted_tb = "".join(
                                traceback.format_exception(
                                    exc_info[0], exc_info[1], exc_info[2]
                                )
                            )
                            sanitized_error = redact_secrets(
                                f"{repr(exc_info[1])}\n\n{formatted_tb}"
                            )
                            if hasattr(run_tree, "end") and callable(run_tree.end):
                                run_tree.end(error=sanitized_error)
                            await asyncio.shield(trace_cm.__aexit__(None, None, None))
                    else:
                        if exc_info[0] is not None:
                            await asyncio.shield(trace_cm.__aexit__(*exc_info))
                        else:
                            await trace_cm.__aexit__(None, None, None)
                except Exception as exit_exc:
                    _handle_tracing_error(exit_exc)


def _compose_inputs_processor(
    custom: Optional[Callable[[dict[str, Any]], dict[str, Any]]],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    if custom is None:
        return traceable_redact_inputs

    def _process(inputs: dict[str, Any]) -> dict[str, Any]:
        return traceable_redact_inputs(custom(inputs))

    return _process


def _compose_outputs_processor(
    custom: Optional[Callable[[Any], Any]],
) -> Callable[[Any], dict[str, Any]]:
    if custom is None:
        return traceable_redact_outputs

    def _process(outputs: Any) -> dict[str, Any]:
        return traceable_redact_outputs(custom(outputs))

    return _process


def safe_traceable(
    name: Optional[str] = None,
    run_type: str = "chain",
    *,
    metadata: Optional[Mapping[str, Any]] = None,
    tags: Optional[Sequence[str]] = None,
    process_inputs: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    process_outputs: Optional[Callable[[Any], Any]] = None,
    reduce_fn: Optional[Callable[[list[Any]], Any]] = None,
    process_chunk: Optional[Callable[[Any], Any]] = None,
    exceptions_to_handle: Optional[tuple[type[BaseException], ...]] = None,
) -> Callable[[F], F]:
    """Decorator delegating to LangSmith @traceable when active, with zero-overhead disabled bypass."""
    direct_func: Optional[Callable[..., Any]] = None
    resolved_name = name
    if callable(name):
        direct_func = name
        resolved_name = None

    def decorator(func: F) -> F:
        if traceable is None:
            return func

        func_params = inspect.signature(func).parameters
        accepts_langsmith_extra = "langsmith_extra" in func_params
        accepts_config = "config" in func_params

        sanitized_meta = (
            _redact_run_dict(_prepare_redaction_value(metadata))
            if metadata is not None
            else None
        )
        tag_list = [str(t) for t in tags if t] if tags else None

        traced_func = traceable(
            run_type=run_type,  # type: ignore[arg-type]
            name=resolved_name,
            metadata=sanitized_meta,
            tags=tag_list,
            process_inputs=_compose_inputs_processor(process_inputs),
            process_outputs=_compose_outputs_processor(process_outputs),
            reduce_fn=reduce_fn,
            process_chunk=process_chunk,
            exceptions_to_handle=exceptions_to_handle,
        )(func)

        def _strip_bypass_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
            if not kwargs:
                return kwargs
            if (
                (not accepts_langsmith_extra and "langsmith_extra" in kwargs)
                or (not accepts_config and "config" in kwargs)
            ):
                cleaned = dict(kwargs)
                if not accepts_langsmith_extra:
                    cleaned.pop("langsmith_extra", None)
                if not accepts_config:
                    cleaned.pop("config", None)
                return cleaned
            return kwargs

        def _should_disable_nested() -> bool:
            return bool(
                callable(tracing_context)
                and _safe_get_tracing_context().get("enabled") is not False
                and is_langsmith_enabled()
            )

        def _root_tracing_context() -> Any:
            if not callable(tracing_context) or safe_get_current_run_tree() is not None:
                return contextlib.nullcontext()
            effective_client = resolve_trace_client()
            if effective_client is None:
                return contextlib.nullcontext()
            effective_project = (
                settings.langsmith_project or "edunova-development"
            ).strip()
            return tracing_context(
                enabled=True,
                client=effective_client,
                project_name=effective_project,
            )

        if inspect.isasyncgenfunction(func):

            @functools.wraps(func)
            async def _async_gen_wrapper(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
                if is_wrapped_service_trace_suppressed(run_type):
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    gen = func(*args, **call_kwargs)
                    async with contextlib.aclosing(gen):
                        async for item in gen:
                            yield item
                    return

                if not is_request_tracing_active():
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    if _should_disable_nested():
                        with tracing_context(enabled=False):
                            gen = func(*args, **call_kwargs)
                            async with contextlib.aclosing(gen):
                                async for item in gen:
                                    yield item
                        return
                    gen = func(*args, **call_kwargs)
                    async with contextlib.aclosing(gen):
                        async for item in gen:
                            yield item
                    return

                with _root_tracing_context():
                    gen = traced_func(*args, **kwargs)
                    async with contextlib.aclosing(gen):
                        async for item in gen:
                            yield item

            return _async_gen_wrapper  # type: ignore[return-value]

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
                if is_wrapped_service_trace_suppressed(run_type):
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    return await func(*args, **call_kwargs)
                if not is_request_tracing_active():
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    if _should_disable_nested():
                        with tracing_context(enabled=False):
                            return await func(*args, **call_kwargs)
                    return await func(*args, **call_kwargs)
                with _root_tracing_context():
                    return await traced_func(*args, **kwargs)

            return _async_wrapper  # type: ignore[return-value]

        if inspect.isgeneratorfunction(func):

            @functools.wraps(func)
            def _sync_gen_wrapper(*args: Any, **kwargs: Any) -> Iterator[Any]:
                if is_wrapped_service_trace_suppressed(run_type):
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    yield from func(*args, **call_kwargs)
                    return
                if not is_request_tracing_active():
                    call_kwargs = _strip_bypass_kwargs(kwargs)
                    if _should_disable_nested():
                        with tracing_context(enabled=False):
                            yield from func(*args, **call_kwargs)
                        return
                    yield from func(*args, **call_kwargs)
                    return

                with _root_tracing_context():
                    yield from traced_func(*args, **kwargs)

            return _sync_gen_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def _sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            if is_wrapped_service_trace_suppressed(run_type):
                call_kwargs = _strip_bypass_kwargs(kwargs)
                return func(*args, **call_kwargs)
            if not is_request_tracing_active():
                call_kwargs = _strip_bypass_kwargs(kwargs)
                if _should_disable_nested():
                    with tracing_context(enabled=False):
                        return func(*args, **call_kwargs)
                return func(*args, **call_kwargs)
            with _root_tracing_context():
                return traced_func(*args, **kwargs)

        return _sync_wrapper  # type: ignore[return-value]

    if direct_func is not None:
        return decorator(direct_func)  # type: ignore[arg-type]
    return decorator


@contextmanager
def llm_call_telemetry_scope() -> Iterator[dict[str, Any]]:
    """Bind an isolated per-call dict in ContextVar for concurrent LLM telemetry."""
    slot: dict[str, Any] = {}
    token = _llm_telemetry_var.set(slot)
    try:
        yield slot
    finally:
        _llm_telemetry_var.reset(token)


def record_llm_call_telemetry(**fields: Any) -> None:
    """Record bounded metrics and bind safe telemetry fields to the active call scope."""
    record_llm_metrics(fields)
    slot = _llm_telemetry_var.get()
    if slot is not None:
        slot.update(fields)


def get_llm_call_telemetry() -> Optional[dict[str, Any]]:
    """Return the active per-call LLM telemetry dict if currently inside a scope."""
    return _llm_telemetry_var.get()
