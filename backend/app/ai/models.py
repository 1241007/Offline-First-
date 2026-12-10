"""LangChain BaseChatModel adapter, structured output extraction, and ChatOpenAI factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
import inspect
import json
import re
from typing import Any, Callable, Optional

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import LanguageModelInput
from langchain_core.language_models.chat_models import BaseChatModel, LangSmithParams
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, SystemMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from typing_extensions import TypedDict as ExtTypedDict, is_typeddict

from app.ai.prompts import _extract_message_text, messages_to_openrouter_dicts
from app.core.config import settings
from app.observability.tracing import (
    llm_call_telemetry_scope,
    suppress_wrapped_service_trace,
)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL | re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r"(\{.*\})", re.DOTALL)
_JSON_ARRAY_RE = re.compile(r"(\[.*\])", re.DOTALL)

_JSON_TYPE_CHECKS: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def _strip_code_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if not text:
        return ""
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def extract_json_any(raw_text: str) -> Optional[Any]:
    """Extract JSON (object, array, or scalar) from raw or markdown-fenced LLM output."""
    text = _strip_code_fences(raw_text)
    if not text:
        return None

    try:
        return json.loads(text)
    except Exception:
        pass

    for fence_match in _CODE_FENCE_RE.finditer(raw_text or ""):
        candidate = fence_match.group(1).strip()
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except Exception:
            continue

    obj_match = _JSON_OBJECT_RE.search(text)
    if obj_match:
        try:
            return json.loads(obj_match.group(1))
        except Exception:
            pass

    arr_match = _JSON_ARRAY_RE.search(text)
    if arr_match:
        try:
            return json.loads(arr_match.group(1))
        except Exception:
            pass

    return None


def extract_json_dict(raw_text: str) -> Optional[dict[str, Any]]:
    """Extract a JSON object dict from raw or markdown-fenced LLM output."""
    parsed = extract_json_any(raw_text)
    return parsed if isinstance(parsed, dict) else None


def _normalize_model_name(model_name: Optional[str]) -> str:
    name = (model_name or "").strip()
    if not name:
        return "nvidia/nemotron-3-ultra-550b-a55b:free"
    if "/" not in name and name.startswith("gemini"):
        return f"google/{name}"
    return name


def _apply_stop_sequences(text: str, stop: Optional[list[str]]) -> tuple[str, bool]:
    if not stop or not text:
        return text, False
    earliest: Optional[int] = None
    for seq in stop:
        if not seq:
            continue
        idx = text.find(seq)
        if idx != -1 and (earliest is None or idx < earliest):
            earliest = idx
    if earliest is not None:
        return text[:earliest], True
    return text, False


def _to_lc_usage_metadata(raw_usage: Any) -> Optional[UsageMetadata]:
    if not isinstance(raw_usage, Mapping):
        return None
    inp = raw_usage.get("input_tokens")
    out = raw_usage.get("output_tokens")
    tot = raw_usage.get("total_tokens")
    has_inp = isinstance(inp, int) and not isinstance(inp, bool)
    has_out = isinstance(out, int) and not isinstance(out, bool)
    has_tot = isinstance(tot, int) and not isinstance(tot, bool)
    if not (has_inp or has_out or has_tot):
        return None

    in_val = inp if has_inp else 0
    out_val = out if has_out else 0
    tot_val = tot if has_tot else (in_val + out_val)

    usage: dict[str, Any] = {
        "input_tokens": in_val,
        "output_tokens": out_val,
        "total_tokens": tot_val,
    }
    if isinstance(raw_usage.get("input_token_details"), Mapping):
        usage["input_token_details"] = dict(raw_usage["input_token_details"])
    if isinstance(raw_usage.get("output_token_details"), Mapping):
        usage["output_token_details"] = dict(raw_usage["output_token_details"])
    return usage  # type: ignore[return-value]


def _build_telemetry_metadata(
    call_slot: Mapping[str, Any],
    svc: Any,
    *,
    default_model: str,
    stopped_by_sequence: bool = False,
) -> tuple[dict[str, Any], Optional[UsageMetadata]]:
    raw_usage = call_slot.get("usage_metadata")
    lc_usage = _to_lc_usage_metadata(raw_usage)
    model_used = (
        call_slot.get("model_used")
        or getattr(svc, "last_model_used", None)
        or default_model
    )
    provider = call_slot.get("provider") or getattr(svc, "last_provider", None)
    finish_reason = (
        "stop"
        if stopped_by_sequence
        else (
            call_slot.get("finish_reason")
            or getattr(svc, "last_finish_reason", None)
            or "stop"
        )
    )
    metadata: dict[str, Any] = {
        "model_used": model_used,
        "provider": provider,
        "finish_reason": finish_reason,
        "attempted_models": list(call_slot.get("attempted_models") or []),
        "fallback_used": bool(call_slot.get("fallback_used", False)),
        "retry_count": int(call_slot.get("retry_count", 0) or 0),
        "error_codes": list(call_slot.get("error_codes") or []),
    }
    if isinstance(raw_usage, Mapping):
        metadata["openrouter_usage"] = dict(raw_usage)
    return metadata, lc_usage


def _matches_json_type(value: Any, json_type: Any) -> bool:
    if isinstance(json_type, list):
        return any(_matches_json_type(value, item) for item in json_type)
    if json_type == "null":
        return value is None
    if json_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    expected = _JSON_TYPE_CHECKS.get(str(json_type))
    if expected is None:
        return True
    return isinstance(value, expected)


def _validate_json_schema_dict(data: Any, json_schema: Mapping[str, Any]) -> Any:
    expected_type = json_schema.get("type", "object")
    if expected_type == "array":
        if not isinstance(data, list):
            raise ValueError(f"Expected JSON array, got {type(data).__name__}")
        return data

    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object, got {type(data).__name__}")

    required = json_schema.get("required") or []
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError(f"Missing required field(s): {', '.join(str(m) for m in missing)}")

    properties = json_schema.get("properties")
    if isinstance(properties, Mapping):
        for prop_name, prop_schema in properties.items():
            if prop_name not in data or not isinstance(prop_schema, Mapping):
                continue
            prop_type = prop_schema.get("type")
            if prop_type is not None and data[prop_name] is not None:
                if not _matches_json_type(data[prop_name], prop_type):
                    raise ValueError(
                        f"Field '{prop_name}' expected {prop_type}, got {type(data[prop_name]).__name__}"
                    )
    return data


def _build_structured_validator(schema: dict[str, Any] | type) -> tuple[dict[str, Any], Callable[[Any], Any], bool]:
    """Build JSON schema description, validator callback, and object-expectation flag."""
    if schema is None:
        raise ValueError("Structured output schema must not be None")

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return schema.model_json_schema(), schema.model_validate, True

    if isinstance(schema, Mapping):
        schema_dict = dict(schema)
        expects_obj = schema_dict.get("type", "object") != "array"
        return schema_dict, lambda data: _validate_json_schema_dict(data, schema_dict), expects_obj

    if is_typeddict(schema):
        try:
            adapter = TypeAdapter(schema)
            return adapter.json_schema(), adapter.validate_python, True
        except Exception:
            # Python 3.11 + typing.TypedDict fallback for Pydantic v2
            annotations = getattr(schema, "__annotations__", {})
            schema_dict = convert_to_openai_tool(schema)["function"]["parameters"]
            td_name = getattr(schema, "__name__", "TypedDictSchema")
            total = bool(getattr(schema, "__total__", True))
            ext_td = ExtTypedDict(td_name, annotations, total=total)  # type: ignore[misc]
            adapter = TypeAdapter(ext_td)
            return schema_dict, adapter.validate_python, True

    adapter = TypeAdapter(schema)
    json_schema = adapter.json_schema()
    expects_obj = json_schema.get("type") == "object"
    return json_schema, adapter.validate_python, expects_obj


def _prompt_specifies_json(messages: Sequence[BaseMessage]) -> bool:
    combined = "\n".join(
        _extract_message_text(getattr(msg, "content", "")) for msg in messages
    ).lower()
    if "json" not in combined:
        return False
    markers = (
        "valid json",
        "json only",
        "only json",
        "only valid json",
        "return json",
        "output json",
        "respond in json",
        "respond with json",
        "json format",
        "json schema",
        "json object",
        "json array",
        "return only",
    )
    return any(marker in combined for marker in markers)


def _inject_schema_instruction_messages(
    messages: list[BaseMessage],
    json_schema: Mapping[str, Any],
) -> list[BaseMessage]:
    schema_text = json.dumps(dict(json_schema), ensure_ascii=False)
    instruction = (
        "Respond ONLY with valid JSON matching this JSON schema "
        "(no prose or markdown commentary outside the JSON):\n"
        f"{schema_text}"
    )
    copied = list(messages)
    if copied and isinstance(copied[0], SystemMessage):
        existing_text = _extract_message_text(copied[0].content)
        merged = f"{existing_text}\n\n{instruction}".strip() if existing_text else instruction
        copied[0] = SystemMessage(content=merged)
        return copied
    return [SystemMessage(content=instruction), *copied]


class EduNovaChatModel(BaseChatModel):
    """LangChain BaseChatModel adapter delegating dynamically to OpenRouterService."""

    model_name: Optional[str] = None
    temperature: Optional[float] = None
    seed: Optional[int] = None
    max_tokens: Optional[int] = None
    explanation_mode: str = "general"
    service: Optional[Any] = Field(default=None, exclude=True, repr=False)

    def _resolve_service(self) -> Any:
        if self.service is not None:
            return self.service
        import app.services.openrouter_service as openrouter_service_module

        return openrouter_service_module.openrouter_service

    @property
    def _llm_type(self) -> str:
        return "edunova-openrouter"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        svc = self._resolve_service()
        return {
            "model_name": self.model_name
            or getattr(svc, "_model_name", None)
            or getattr(settings, "openrouter_model", "nvidia/nemotron-3-ultra-550b-a55b:free"),
            "temperature": (
                self.temperature
                if self.temperature is not None
                else getattr(svc, "_temperature", getattr(settings, "openrouter_temperature", 0.0))
            ),
            "seed": (
                self.seed
                if self.seed is not None
                else getattr(svc, "_seed", getattr(settings, "openrouter_seed", 42))
            ),
            "max_tokens": (
                self.max_tokens
                if self.max_tokens is not None
                else getattr(svc, "_max_tokens", getattr(settings, "openrouter_max_tokens", 2048))
            ),
            "explanation_mode": self.explanation_mode,
        }

    def _get_ls_params(
        self,
        stop: Optional[list[str]] = None,
        **kwargs: Any,
    ) -> LangSmithParams:
        ident = self._identifying_params
        temperature = kwargs.get("temperature", ident["temperature"])
        max_tokens = kwargs.get("max_tokens", ident["max_tokens"])
        params: LangSmithParams = {
            "ls_provider": "openrouter",
            "ls_model_name": str(ident["model_name"]),
            "ls_model_type": "chat",
        }
        if temperature is not None:
            params["ls_temperature"] = float(temperature)
        if max_tokens is not None:
            params["ls_max_tokens"] = int(max_tokens)
        if stop:
            params["ls_stop"] = list(stop)
        return params

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        svc = self._resolve_service()
        openrouter_msgs = messages_to_openrouter_dicts(messages)
        explanation_mode = kwargs.get("explanation_mode", self.explanation_mode)
        temperature = kwargs.get("temperature", self.temperature)
        seed = kwargs.get("seed", self.seed)
        max_tokens = kwargs.get("max_tokens", self.max_tokens)

        with llm_call_telemetry_scope() as call_slot, suppress_wrapped_service_trace("llm"):
            raw_output = await svc.generate_response(
                messages=openrouter_msgs,
                explanation_mode=explanation_mode,
                temperature=temperature,
                seed=seed,
                max_tokens=max_tokens,
            )

        content = "" if raw_output is None else str(raw_output)
        content, stopped_by_sequence = _apply_stop_sequences(content, stop)
        default_model = (
            self.model_name
            or getattr(svc, "_model_name", None)
            or getattr(settings, "openrouter_model", "nvidia/nemotron-3-ultra-550b-a55b:free")
        )
        telemetry_meta, lc_usage = _build_telemetry_metadata(
            call_slot,
            svc,
            default_model=default_model,
            stopped_by_sequence=stopped_by_sequence,
        )

        ai_message = AIMessage(
            content=content,
            usage_metadata=lc_usage,
            response_metadata=telemetry_meta,
        )
        generation = ChatGeneration(
            message=ai_message,
            generation_info={
                "finish_reason": telemetry_meta["finish_reason"],
                "model_name": telemetry_meta["model_used"],
            },
        )
        return ChatResult(
            generations=[generation],
            llm_output=dict(telemetry_meta),
        )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        coro = self._agenerate(messages, stop=stop, run_manager=None, **kwargs)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)

        ctx = contextvars.copy_context()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(ctx.run, asyncio.run, coro)
            return future.result()

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        svc = self._resolve_service()
        openrouter_msgs = messages_to_openrouter_dicts(messages)
        explanation_mode = kwargs.get("explanation_mode", self.explanation_mode)
        temperature = kwargs.get("temperature", self.temperature)
        seed = kwargs.get("seed", self.seed)
        max_tokens = kwargs.get("max_tokens", self.max_tokens)

        active_stops = [seq for seq in (stop or []) if seq]
        tail_len = max((len(seq) for seq in active_stops), default=0) - 1
        pending = ""
        yielded_any = False
        stopped_by_sequence = False

        with llm_call_telemetry_scope() as call_slot, suppress_wrapped_service_trace("llm"):
            stream = svc.generate_response_stream(
                messages=openrouter_msgs,
                explanation_mode=explanation_mode,
                temperature=temperature,
                seed=seed,
                max_tokens=max_tokens,
            )
            if inspect.isawaitable(stream):
                stream = await stream

            cm = (
                contextlib.aclosing(stream)
                if hasattr(stream, "aclose")
                else contextlib.nullcontext(stream)
            )
            async with cm:
                async for token in stream:
                    if token is None:
                        continue
                    token_str = str(token)
                    if not token_str:
                        continue

                    if not active_stops:
                        yielded_any = True
                        yield ChatGenerationChunk(
                            message=AIMessageChunk(content=token_str)
                        )
                        continue

                    pending += token_str
                    trimmed, matched_stop = _apply_stop_sequences(pending, active_stops)
                    if matched_stop:
                        stopped_by_sequence = True
                        if trimmed:
                            yielded_any = True
                            yield ChatGenerationChunk(
                                message=AIMessageChunk(content=trimmed)
                            )
                        pending = ""
                        break

                    if tail_len == 0:
                        emit = pending
                        pending = ""
                    elif len(pending) > tail_len:
                        emit = pending[:-tail_len]
                        pending = pending[-tail_len:]
                    else:
                        emit = ""

                    if emit:
                        yielded_any = True
                        yield ChatGenerationChunk(
                            message=AIMessageChunk(content=emit)
                        )

            if active_stops and pending and not stopped_by_sequence:
                yielded_any = True
                yield ChatGenerationChunk(
                    message=AIMessageChunk(content=pending)
                )

            default_model = (
                self.model_name
                or getattr(svc, "_model_name", None)
                or getattr(settings, "openrouter_model", "nvidia/nemotron-3-ultra-550b-a55b:free")
            )
            telemetry_meta, lc_usage = _build_telemetry_metadata(
                call_slot,
                svc,
                default_model=default_model,
                stopped_by_sequence=stopped_by_sequence,
            )
            if call_slot or not yielded_any:
                yield ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="",
                        chunk_position="last",
                        usage_metadata=lc_usage,
                        response_metadata=telemetry_meta,
                    ),
                    generation_info={
                        "finish_reason": telemetry_meta["finish_reason"],
                        "model_name": telemetry_meta["model_used"],
                    },
                )

    def with_structured_output(
        self,
        schema: dict[str, Any] | type,
        *,
        include_raw: bool = False,
        method: str = "json_extraction",
        inject_schema_instruction: Optional[bool] = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, Any]:
        del method, kwargs
        json_schema, validator, expects_obj = _build_structured_validator(schema)

        def _prepare_messages(input_val: LanguageModelInput) -> list[BaseMessage]:
            messages = self._convert_input(input_val).to_messages()
            should_inject = (
                not _prompt_specifies_json(messages)
                if inject_schema_instruction is None
                else bool(inject_schema_instruction)
            )
            if should_inject:
                return _inject_schema_instruction_messages(messages, json_schema)
            return messages

        def _parse_ai_message(ai_msg: AIMessage) -> Any:
            raw_text = _extract_message_text(getattr(ai_msg, "content", ""))
            try:
                extracted = (
                    extract_json_dict(raw_text)
                    if expects_obj
                    else extract_json_any(raw_text)
                )
                if extracted is None and not expects_obj:
                    extracted = extract_json_any(raw_text)
                if extracted is None:
                    raise OutputParserException(
                        "Failed to extract valid JSON from model response.",
                        llm_output=raw_text,
                    )
                parsed = validator(extracted)
            except OutputParserException as parse_exc:
                if include_raw:
                    return {
                        "raw": ai_msg,
                        "parsed": None,
                        "parsing_error": parse_exc,
                    }
                raise
            except (ValidationError, ValueError, TypeError) as val_exc:
                parse_exc = OutputParserException(
                    f"Structured output validation failed: {val_exc}",
                    llm_output=raw_text,
                )
                if include_raw:
                    return {
                        "raw": ai_msg,
                        "parsed": None,
                        "parsing_error": parse_exc,
                    }
                raise parse_exc from val_exc

            if include_raw:
                return {
                    "raw": ai_msg,
                    "parsed": parsed,
                    "parsing_error": None,
                }
            return parsed

        async def _async_invoke(
            input_val: LanguageModelInput,
            config: RunnableConfig,
            **call_kwargs: Any,
        ) -> Any:
            prepared = _prepare_messages(input_val)
            ai_msg = await self.ainvoke(prepared, config=config, **call_kwargs)
            return _parse_ai_message(ai_msg)

        def _sync_invoke(
            input_val: LanguageModelInput,
            config: RunnableConfig,
            **call_kwargs: Any,
        ) -> Any:
            prepared = _prepare_messages(input_val)
            ai_msg = self.invoke(prepared, config=config, **call_kwargs)
            return _parse_ai_message(ai_msg)

        return RunnableLambda(_sync_invoke, afunc=_async_invoke)


def create_openrouter_chat_openai(
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    *,
    base_url: Optional[str] = None,
    temperature: Optional[float] = None,
    seed: Optional[int] = None,
    max_tokens: Optional[int] = None,
    provider_order: Optional[Sequence[str]] = None,
    provider_allow_fallbacks: Optional[bool] = None,
    require_parameters: Optional[bool] = None,
    default_headers: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> ChatOpenAI:
    """Create a ChatOpenAI instance configured for OpenRouter tool-calling usage."""
    resolved_model = _normalize_model_name(
        model or getattr(settings, "openrouter_model", None) or "nvidia/nemotron-3-ultra-550b-a55b:free"
    )
    raw_key = (
        api_key
        if api_key is not None
        else (getattr(settings, "openrouter_api_key", None) or getattr(settings, "gemini_api_key", "") or "")
    )
    resolved_api_key = str(raw_key).strip().strip('"').strip("'")
    resolved_base_url = (
        base_url
        or getattr(settings, "openrouter_base_url", None)
        or "https://openrouter.ai/api/v1"
    ).rstrip("/")

    headers: dict[str, str] = {
        "HTTP-Referer": "https://edunova.app",
        "X-Title": "EduNova",
    }
    if default_headers:
        headers.update({str(k): str(v) for k, v in default_headers.items()})

    resolved_order = list(
        provider_order
        if provider_order is not None
        else (getattr(settings, "openrouter_provider_order", None) or [])
    )
    resolved_allow_fallbacks = (
        bool(provider_allow_fallbacks)
        if provider_allow_fallbacks is not None
        else bool(getattr(settings, "openrouter_provider_allow_fallbacks", True))
    )
    resolved_require_parameters = (
        bool(require_parameters)
        if require_parameters is not None
        else bool(getattr(settings, "openrouter_require_parameters", False))
    )

    is_free_model = resolved_model == "openrouter/free" or resolved_model.endswith(":free")
    extra_body = kwargs.pop("extra_body", None)
    if resolved_order and not is_free_model:
        provider_cfg = {
            "order": resolved_order,
            "allow_fallbacks": resolved_allow_fallbacks,
            "require_parameters": resolved_require_parameters,
        }
        if isinstance(extra_body, Mapping):
            extra_body = {**dict(extra_body), "provider": provider_cfg}
        else:
            extra_body = {"provider": provider_cfg}

    stream_usage = kwargs.pop("stream_usage", True)
    if stream_usage is None:
        stream_usage = True

    return ChatOpenAI(
        model=resolved_model,
        api_key=resolved_api_key or None,
        base_url=resolved_base_url,
        stream_usage=bool(stream_usage),
        default_headers=headers,
        temperature=(
            temperature
            if temperature is not None
            else getattr(settings, "openrouter_temperature", 0.0)
        ),
        seed=seed if seed is not None else getattr(settings, "openrouter_seed", 42),
        max_tokens=(
            max_tokens
            if max_tokens is not None
            else getattr(settings, "openrouter_max_tokens", 2048)
        ),
        extra_body=extra_body,
        **kwargs,
    )


__all__ = [
    "EduNovaChatModel",
    "create_openrouter_chat_openai",
    "extract_json_any",
    "extract_json_dict",
]
