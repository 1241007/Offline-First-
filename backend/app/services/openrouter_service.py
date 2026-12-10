import os
import asyncio
import json
import logging
import math
import time
from typing import Any, Optional, AsyncIterator
import httpx
from app.core.config import settings
from app.core.query_normalizer import normalize_query
from app.observability.tracing import (
    is_wrapped_service_trace_suppressed,
    normalize_openrouter_usage,
    record_llm_call_telemetry,
    safe_get_current_run_tree,
    safe_set_usage_metadata,
    safe_trace,
    safe_traceable,
    safe_update_run,
    traceable_redact_inputs,
    traceable_redact_outputs,
)

logger = logging.getLogger(__name__)

# --- Structured OpenRouter Exception Hierarchy ---

class OpenRouterError(RuntimeError):
    """Base exception for OpenRouter API failures."""
    def __init__(self, message: str, status_code: int = 500, error_code: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code or "OPENROUTER_ERROR"


class OpenRouterPaymentError(OpenRouterError):
    """Raised when OpenRouter returns HTTP 402 (credit depletion, key limit, workspace limit, budget limit)."""
    def __init__(
        self,
        message: str,
        limit_source: Optional[str] = None,
        reason: Optional[str] = None,
        remedy_hint: Optional[str] = None,
        retry_after: Optional[float] = None,
        raw_error: Optional[dict] = None,
    ):
        super().__init__(message, status_code=402, error_code="PAYMENT_REQUIRED")
        self.limit_source = limit_source
        self.reason = reason
        self.remedy_hint = remedy_hint
        self.retry_after = retry_after
        self.raw_error = raw_error or {}


class OpenRouterAuthError(OpenRouterError):
    """Raised when OpenRouter rejects credentials (HTTP 401/403)."""
    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message, status_code=status_code, error_code="AUTH_FAILED")


class OpenRouterRateLimitError(OpenRouterError):
    """Raised when OpenRouter rate limit is exceeded (HTTP 429).

    Documented OpenRouter free-tier rate limits for accounts without qualifying purchased credits:
    - 20 requests per minute.
    - 50 requests per day (resets daily at 00:00 UTC).

    Differentiates daily quota exhaustion (non-retryable) from transient per-minute throttling.
    """
    def __init__(self, message: str, retry_after: Optional[float] = None, is_daily_limit: bool = False):
        super().__init__(message, status_code=429, error_code="RATE_LIMIT_EXCEEDED")
        self.retry_after = retry_after
        self.is_daily_limit = is_daily_limit


class OpenRouterModelError(OpenRouterError):
    """Raised when requested model is invalid, missing, or deprecated (HTTP 400/404)."""
    def __init__(self, message: str, model_name: str, status_code: int = 404):
        super().__init__(message, status_code=status_code, error_code="MODEL_UNAVAILABLE")
        self.model_name = model_name


class OpenRouterProviderError(OpenRouterError):
    """Raised when upstream provider experiences internal failure (HTTP 5xx)."""
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message, status_code=status_code, error_code="PROVIDER_ERROR")


def parse_openrouter_error_payload(
    status_code: int,
    body_bytes: bytes,
    headers: Optional[httpx.Headers] = None,
    model_name: str = "",
) -> OpenRouterError:
    """
    Parses OpenRouter error response body and headers into a structured OpenRouterError.
    Extracts limit_source, reason, remedy_hint, and Retry-After without crashing on unknown metadata.
    """
    raw_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""
    error_data = {}
    err_msg = f"OpenRouter returned HTTP {status_code}"
    limit_source = None
    reason = None
    remedy_hint = None

    try:
        data = json.loads(raw_text)
        if isinstance(data, dict):
            error_data = data.get("error", {})
            if isinstance(error_data, dict):
                err_msg = error_data.get("message") or err_msg
                meta = error_data.get("metadata", {})
                if isinstance(meta, dict):
                    limit_source = meta.get("limit_source")
                    reason = meta.get("reason")
                    remedy_hint = meta.get("remedy_hint")
            elif isinstance(data.get("message"), str):
                err_msg = data["message"]
    except Exception:
        pass

    retry_after: Optional[float] = None
    if headers:
        header_val = None
        if hasattr(headers, "get"):
            header_val = headers.get("retry-after") or headers.get("Retry-After")
        elif isinstance(headers, dict):
            header_val = headers.get("retry-after") or headers.get("Retry-After")
        if header_val is not None:
            try:
                val = float(header_val)
                if val > 0 and math.isfinite(val):
                    retry_after = val
            except (ValueError, TypeError):
                retry_after = None

    if status_code in (401, 403):
        return OpenRouterAuthError(
            f"OpenRouter authentication failed (HTTP {status_code}): please verify OPENROUTER_API_KEY configuration.",
            status_code=status_code,
        )

    if status_code == 402:
        ls_str = str(limit_source or "").lower()
        rs_str = str(reason or "").lower()
        if "in_flight" in rs_str or "in_flight" in ls_str:
            friendly = "Temporary in-flight spending budget exhausted. Please try again shortly."
        elif "key" in ls_str:
            friendly = "OpenRouter API key spending limit reached. Please adjust the key limit in your OpenRouter dashboard."
        elif "workspace" in ls_str:
            friendly = "OpenRouter workspace spending limit reached. Please check your workspace spending configuration."
        elif "weight_exceeds_budget" in rs_str or "weight" in ls_str:
            friendly = "Requested model token usage exceeds available credit balance."
        else:
            friendly = "OpenRouter account credits exhausted. Please recharge credits at https://openrouter.ai/settings/credits."

        return OpenRouterPaymentError(
            message=friendly,
            limit_source=limit_source,
            reason=reason,
            remedy_hint=remedy_hint,
            retry_after=retry_after,
            raw_error=error_data,
        )

    if status_code == 429:
        err_lower = err_msg.lower()
        meta_str = str(limit_source or "") + " " + str(reason or "")
        is_daily = (
            "daily" in err_lower
            or "day" in err_lower
            or "quota" in err_lower
            or "daily" in meta_str.lower()
            or "50" in err_lower
        )
        if is_daily:
            friendly = (
                "OpenRouter free-tier daily quota reached (50 requests/day). "
                "Daily quota resets at 00:00 UTC."
            )
        else:
            friendly = (
                f"OpenRouter free-tier rate limit exceeded (HTTP 429, max 20 requests/minute): {err_msg}"
            )
        return OpenRouterRateLimitError(
            friendly,
            retry_after=retry_after,
            is_daily_limit=is_daily,
        )

    if status_code in (400, 404):
        return OpenRouterModelError(
            f"Model '{model_name}' unavailable on OpenRouter (HTTP {status_code}): {err_msg}",
            model_name=model_name,
            status_code=status_code,
        )

    if status_code >= 500:
        return OpenRouterProviderError(
            f"OpenRouter upstream provider error (HTTP {status_code}): {err_msg}",
            status_code=status_code,
        )

    return OpenRouterError(f"OpenRouter error (HTTP {status_code}): {err_msg}", status_code=status_code)

_SYSTEM_INSTRUCTIONS = {
    "teacher": (
        "You are a patient, encouraging teacher for students. "
        "Explain concepts step-by-step with real-world examples. "
        "Use simple language. Add practice questions at the end. "
        "Praise effort and guide understanding. Be supportive and positive."
    ),
    "general": (
        "You are a concise, helpful learning assistant. "
        "Answer questions directly and clearly. "
        "Be informative but not verbose."
    ),
    "explainable": (
        "You are an analytical tutor. Explain your reasoning thoroughly. "
        "Make assumptions explicit. Use structured explanations. "
        "Cover edge cases and trade-offs. Explain the 'why' behind concepts."
    ),
}

# Verified OpenRouter model slugs
_FALLBACK_MODELS = [
    "google/gemini-3.8-flash",
    "google/gemini-2.5-flash",
    "google/gemini-3.5-flash",
]


def _normalize_model_name(model_name: str) -> str:
    """Ensure OpenRouter model slug includes the provider prefix if omitted."""
    name = (model_name or "").strip()
    if not name:
        return "nvidia/nemotron-3-ultra-550b-a55b:free"
    if "/" not in name and name.startswith("gemini"):
        return f"google/{name}"
    return name


def _format_messages_for_openrouter(
    history: list[dict],
    system_instruction: str,
) -> list[dict]:
    """
    Transforms conversation history into standard OpenAI/OpenRouter message list.
    Supports both legacy Gemini format ({"role": "user"|"model", "parts": [...]})
    and standard chat format ({"role": "user"|"assistant", "content": "..."}).
    Preserves original casing, punctuation, and syntax of natural conversation turns.
    """
    messages: list[dict] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})

    for item in history:
        role = item.get("role", "user")
        if role == "model":
            role = "assistant"
        elif role not in ("system", "user", "assistant"):
            role = "user"

        content = ""
        if "content" in item and item["content"] is not None:
            content = str(item["content"]).strip()
        elif "parts" in item and item["parts"]:
            parts_str = [str(p).strip() for p in item["parts"] if p and str(p).strip()]
            content = "\n\n".join(parts_str).strip()

        if content:
            if role == "user":
                content = normalize_query(content)
            messages.append({"role": role, "content": content})

    return messages


class OpenRouterService:
    def __init__(self):
        raw_key = (
            getattr(settings, "openrouter_api_key", None)
            or getattr(settings, "gemini_api_key", "")
            or ""
        )
        self._api_key = raw_key.strip().strip('"').strip("'")
        raw_model = (
            getattr(settings, "openrouter_model", None)
            or getattr(settings, "gemini_model", "nvidia/nemotron-3-ultra-550b-a55b:free")
        )
        self._model_name = _normalize_model_name(raw_model)
        self._fallback_models = [
            _normalize_model_name(m) for m in (
                getattr(settings, "openrouter_fallback_models", None) or _FALLBACK_MODELS
            )
        ]
        self._base_url = (
            getattr(settings, "openrouter_base_url", None)
            or "https://openrouter.ai/api/v1"
        ).rstrip("/")
        self._max_tokens = getattr(settings, "openrouter_max_tokens", 2048)
        self._temperature = getattr(settings, "openrouter_temperature", 0.0)
        self._seed = getattr(settings, "openrouter_seed", 42)
        self._provider_order = getattr(settings, "openrouter_provider_order", ["Google"])
        self._provider_allow_fallbacks = getattr(settings, "openrouter_provider_allow_fallbacks", False)
        self._require_parameters = getattr(settings, "openrouter_require_parameters", True)
        self._client: Optional[httpx.AsyncClient] = None
        self.last_finish_reason: str = "stop"
        self.last_model_used: str = self._model_name
        self.last_provider: str = "Google"

        # Do NOT log the API key
        logger.info(
            f"OpenRouterService initialized with model: {self._model_name}, base_url: {self._base_url}, temperature: {self._temperature}, seed: {self._seed}, max_tokens: {self._max_tokens}"
        )

    @property
    def is_configured(self) -> bool:
        """Returns True if an API key is present for OpenRouter/Gemini service."""
        return bool(self._api_key)

    async def get_client(self) -> httpx.AsyncClient:
        """Returns a pooled, persistent AsyncClient with configured connection limits."""
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=15.0, read=90.0, write=30.0, pool=15.0),
                limits=limits,
            )
        return self._client

    async def close(self):
        """Cleanly releases pooled HTTP connections upon application shutdown."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    def _get_headers(self) -> dict[str, str]:
        # Never expose API key in logs
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://edunova.app",
            "X-Title": "EduNova",
        }

    def _build_payload(
        self,
        history: Optional[list[dict]] = None,
        explanation_mode: str = "general",
        memory_context: Optional[str] = None,
        model_name: Optional[str] = None,
        stream: bool = False,
        messages: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        seed: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> tuple[str, dict]:
        target_model = _normalize_model_name(model_name or self._model_name)
        if messages is not None:
            effective_messages = messages
        else:
            instruction = _SYSTEM_INSTRUCTIONS.get(
                explanation_mode, _SYSTEM_INSTRUCTIONS["general"]
            )
            if memory_context:
                instruction = (
                    f"{instruction}\n\n[USER RELEVANT MEMORY & PREFERENCES]\n{memory_context}"
                )
            effective_messages = _format_messages_for_openrouter(history or [], instruction)

        payload = {
            "model": target_model,
            "messages": effective_messages,
            "stream": stream,
            "max_tokens": max_tokens if max_tokens is not None else self._max_tokens,
            "temperature": temperature if temperature is not None else self._temperature,
            "seed": seed if seed is not None else self._seed,
        }
        if self._provider_order and target_model != "openrouter/free" and not target_model.endswith(":free"):
            payload["provider"] = {
                "order": list(self._provider_order),
                "allow_fallbacks": self._provider_allow_fallbacks,
                "require_parameters": self._require_parameters,
            }
        return target_model, payload

    @safe_traceable(
        name="OpenRouterService.generate_response",
        run_type="llm",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def generate_response(
        self,
        history: Optional[list[dict]] = None,
        explanation_mode: str = "general",
        memory_context: Optional[str] = None,
        messages: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        seed: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """
        Sends request to OpenRouter and returns full assistant response.
        Intelligently handles HTTP 402 payment errors and falls back across models where appropriate.
        """
        call_start = time.perf_counter()
        run_tree = (
            None
            if is_wrapped_service_trace_suppressed("llm")
            else safe_get_current_run_tree()
        )
        attempted_models: list[str] = []
        retry_count = 0
        error_codes: list[str] = []
        call_model_used = self._model_name
        call_provider = "Google"
        call_finish_reason = "stop"
        call_usage: Any = None
        succeeded = False

        try:
            if not self._api_key:
                auth_err = OpenRouterAuthError("OPENROUTER_API_KEY is not configured", status_code=401)
                error_codes.append(auth_err.error_code)
                raise auth_err

            models_to_try = [self._model_name] + [
                m for m in self._fallback_models if m != self._model_name
            ]
            last_error = None

            model_idx = 0
            while model_idx < len(models_to_try):
                model_name = models_to_try[model_idx]
                model_idx += 1

                _, payload = self._build_payload(
                    history=history,
                    explanation_mode=explanation_mode,
                    memory_context=memory_context,
                    model_name=model_name,
                    stream=False,
                    messages=messages,
                    temperature=temperature,
                    seed=seed,
                    max_tokens=max_tokens,
                )

                for attempt in range(2):
                    if attempt > 0:
                        retry_count += 1
                    attempted_models.append(model_name)
                    try:
                        client = await self.get_client()
                        response = await client.post(
                            f"{self._base_url}/chat/completions",
                            headers=self._get_headers(),
                            json=payload,
                        )

                        if response.status_code != 200:
                            err_bytes = response.content
                            parsed_err = parse_openrouter_error_payload(
                                response.status_code, err_bytes, response.headers, model_name=model_name
                            )
                            error_codes.append(
                                getattr(parsed_err, "error_code", type(parsed_err).__name__)
                            )
                            logger.warning(
                                f"OpenRouter non-200 on {model_name} (HTTP {response.status_code}): {parsed_err}"
                            )

                            # Fatal auth error (401/403): do not retry or cycle models
                            if isinstance(parsed_err, OpenRouterAuthError):
                                raise parsed_err

                            # Payment error (402):
                            if isinstance(parsed_err, OpenRouterPaymentError):
                                is_in_flight = "in_flight" in str(parsed_err.reason or "").lower() or "in_flight" in str(parsed_err.limit_source or "").lower()

                                # Temporary in-flight budget exhaustion: wait at most 2.0s and retry once only
                                if is_in_flight and attempt == 0:
                                    delay = min(parsed_err.retry_after if (parsed_err.retry_after is not None and parsed_err.retry_after > 0) else 1.0, 2.0)
                                    logger.info(f"Retrying in-flight budget lock after {delay:.2f}s (retry 1 of 1)...")
                                    await asyncio.sleep(delay)
                                    continue

                                # Account credit exhaustion: NEVER attempt paid fallback models
                                if getattr(settings, "allow_free_fallback_on_payment_error", False):
                                    free_model = _normalize_model_name(getattr(settings, "openrouter_free_model", ""))
                                    if free_model and free_model != model_name:
                                        logger.warning(
                                            f"Payment error on {model_name}; bypassing paid fallbacks directly to free model {free_model}"
                                        )
                                        models_to_try = [free_model]
                                        model_idx = 0
                                        break

                                # Fatal credit/key exhaustion: abort immediately without cycling models
                                raise parsed_err

                            # Invalid / deprecated model (400/404): try next fallback model
                            if isinstance(parsed_err, OpenRouterModelError):
                                last_error = parsed_err
                                break

                            # Rate limit (429):
                            if isinstance(parsed_err, OpenRouterRateLimitError):
                                last_error = parsed_err
                                # Daily quota reached: do not retry, raise immediately
                                if parsed_err.is_daily_limit:
                                    raise parsed_err
                                # Per-minute throttling: retry once only if Retry-After is short (<= 2.0s)
                                if attempt == 0 and parsed_err.retry_after and parsed_err.retry_after <= 2.0:
                                    await asyncio.sleep(parsed_err.retry_after)
                                    continue
                                break

                            # Server errors (5xx): retry once, then try fallback model
                            if attempt == 0:
                                await asyncio.sleep(1.5)
                                continue
                            last_error = parsed_err
                            break

                        data = response.json()
                        choices = data.get("choices", [])
                        call_usage = data.get("usage")
                        call_model_used = data.get("model") or model_name
                        call_provider = data.get("provider") or "Google"
                        if choices:
                            message = choices[0].get("message", {})
                            content = message.get("content") or ""
                            call_finish_reason = choices[0].get("finish_reason") or "stop"
                            self.last_finish_reason = call_finish_reason
                            self.last_model_used = call_model_used
                            self.last_provider = call_provider
                            succeeded = True
                            logger.info(
                                f"OpenRouter response received from {call_model_used} ({call_provider}), finish_reason={call_finish_reason}, length={len(content)}"
                            )
                            return content
                        self.last_model_used = call_model_used
                        self.last_provider = call_provider
                        succeeded = True
                        return ""

                    except (httpx.TimeoutException, httpx.NetworkError) as net_err:
                        last_error = net_err
                        error_codes.append(getattr(net_err, "error_code", type(net_err).__name__))
                        logger.warning(
                            f"Network/timeout error connecting to OpenRouter ({type(net_err).__name__}) on attempt {attempt + 1}"
                        )
                        if attempt == 0:
                            await asyncio.sleep(1.5)
                            continue
                        break
                    except (OpenRouterAuthError, OpenRouterPaymentError):
                        raise
                    except OpenRouterRateLimitError as rle:
                        if rle.is_daily_limit:
                            raise
                        last_error = rle
                        break
                    except Exception as exc:
                        last_error = exc
                        error_codes.append(getattr(exc, "error_code", type(exc).__name__))
                        logger.warning(f"Error calling OpenRouter with {model_name}: {exc}")
                        break

            raise last_error or RuntimeError("All OpenRouter models exhausted")
        finally:
            if not succeeded:
                call_finish_reason = "error"
            fallback_used = len(set(attempted_models)) > 1
            normalized_usage = normalize_openrouter_usage(call_usage)
            safe_set_usage_metadata(run_tree, call_usage)
            safe_update_run(
                run_tree,
                metadata={
                    "ls_provider": "openrouter",
                    "ls_model_name": call_model_used,
                    "model_used": call_model_used,
                    "provider": call_provider,
                    "finish_reason": call_finish_reason,
                    "attempted_models": attempted_models,
                    "fallback_used": fallback_used,
                    "retry_count": retry_count,
                    "error_codes": error_codes,
                    "explanation_mode": explanation_mode,
                },
            )
            record_llm_call_telemetry(
                model_used=call_model_used,
                provider=call_provider,
                finish_reason=call_finish_reason,
                usage_metadata=normalized_usage,
                attempted_models=list(attempted_models),
                fallback_used=fallback_used,
                retry_count=retry_count,
                error_codes=list(error_codes),
                explanation_mode=explanation_mode,
                stream=False,
                duration_ms=(time.perf_counter() - call_start) * 1000,
            )

    async def generate_response_stream(
        self,
        history: Optional[list[dict]] = None,
        explanation_mode: str = "general",
        memory_context: Optional[str] = None,
        messages: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        seed: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[str]:
        """
        Streams response tokens from OpenRouter asynchronously with intelligent HTTP 402 and quota handling.
        """
        async with safe_trace(
            "OpenRouterService.generate_response_stream",
            run_type="llm",
            inputs={
                "messages": messages,
                "history": history,
                "explanation_mode": explanation_mode,
                "memory_context": memory_context,
                "temperature": temperature,
                "seed": seed,
                "max_tokens": max_tokens,
            },
            metadata={"explanation_mode": explanation_mode, "stream": True},
            exceptions_to_handle=(GeneratorExit,),
        ) as run_tree:
            attempted_models: list[str] = []
            retry_count = 0
            error_codes: list[str] = []
            call_model_used = self._model_name
            call_provider = "Google"
            call_finish_reason = "stop"
            finalized_finish_reason = False
            call_usage: Any = None
            accumulated_parts: list[str] = []
            accumulated_chars = 0
            chunk_count = 0
            ttft_ms: Optional[float] = None
            early_stopped = False
            stream_error: Optional[BaseException] = None
            stream_start = time.perf_counter()

            try:
                if not self._api_key:
                    auth_err = OpenRouterAuthError(
                        "OPENROUTER_API_KEY is not configured", status_code=401
                    )
                    error_codes.append(auth_err.error_code)
                    raise auth_err

                models_to_try = [self._model_name] + [
                    m for m in self._fallback_models if m != self._model_name
                ]
                last_error = None

                model_idx = 0
                while model_idx < len(models_to_try):
                    model_name = models_to_try[model_idx]
                    model_idx += 1

                    _, payload = self._build_payload(
                        history=history,
                        explanation_mode=explanation_mode,
                        memory_context=memory_context,
                        model_name=model_name,
                        stream=True,
                        messages=messages,
                        temperature=temperature,
                        seed=seed,
                        max_tokens=max_tokens,
                    )

                    for attempt in range(2):
                        if attempt > 0:
                            retry_count += 1
                        attempted_models.append(model_name)
                        try:
                            yielded_any = False
                            seen_chunk_model = False
                            client = await self.get_client()
                            async with client.stream(
                                "POST",
                                f"{self._base_url}/chat/completions",
                                headers=self._get_headers(),
                                json=payload,
                            ) as response:
                                if response.status_code != 200:
                                    err_bytes = await response.aread()
                                    parsed_err = parse_openrouter_error_payload(
                                        response.status_code, err_bytes, response.headers, model_name=model_name
                                    )
                                    error_codes.append(
                                        getattr(parsed_err, "error_code", type(parsed_err).__name__)
                                    )
                                    logger.warning(
                                        f"OpenRouter stream error on {model_name} (HTTP {response.status_code}): {parsed_err}"
                                    )

                                    if isinstance(parsed_err, OpenRouterAuthError):
                                        raise parsed_err

                                    if isinstance(parsed_err, OpenRouterPaymentError):
                                        is_in_flight = "in_flight" in str(parsed_err.reason or "").lower() or "in_flight" in str(parsed_err.limit_source or "").lower()

                                        # Temporary in-flight budget exhaustion: wait at most 2.0s and retry once only
                                        if is_in_flight and attempt == 0:
                                            delay = min(parsed_err.retry_after if (parsed_err.retry_after is not None and parsed_err.retry_after > 0) else 1.0, 2.0)
                                            logger.info(f"Retrying in-flight budget lock in stream after {delay:.2f}s (retry 1 of 1)...")
                                            await asyncio.sleep(delay)
                                            continue

                                        # Account credit exhaustion: NEVER attempt paid fallback models
                                        if getattr(settings, "allow_free_fallback_on_payment_error", False):
                                            free_model = _normalize_model_name(getattr(settings, "openrouter_free_model", ""))
                                            if free_model and free_model != model_name:
                                                logger.warning(
                                                    f"Payment error in stream on {model_name}; bypassing paid fallbacks directly to free model {free_model}"
                                                )
                                                models_to_try = [free_model]
                                                model_idx = 0
                                                break

                                        raise parsed_err

                                    if isinstance(parsed_err, OpenRouterModelError):
                                        last_error = parsed_err
                                        break

                                    if isinstance(parsed_err, OpenRouterRateLimitError):
                                        last_error = parsed_err
                                        # Daily quota reached: do not retry, raise immediately
                                        if parsed_err.is_daily_limit:
                                            raise parsed_err
                                        # Per-minute throttling: retry once only if Retry-After is short (<= 2.0s)
                                        if attempt == 0 and parsed_err.retry_after and parsed_err.retry_after <= 2.0:
                                            await asyncio.sleep(parsed_err.retry_after)
                                            continue
                                        break

                                    if attempt == 0:
                                        await asyncio.sleep(1.5)
                                        continue
                                    last_error = parsed_err
                                    break

                                async for line in response.aiter_lines():
                                    line_clean = line.strip()
                                    if not line_clean:
                                        continue
                                    if line_clean.startswith("data: "):
                                        data_str = line_clean[6:].strip()
                                        if data_str == "[DONE]":
                                            break
                                        try:
                                            chunk_data = json.loads(data_str)
                                        except json.JSONDecodeError:
                                            continue

                                        if not isinstance(chunk_data, dict):
                                            continue

                                        if "error" in chunk_data:
                                            err_detail = chunk_data["error"].get(
                                                "message", "OpenRouter stream error"
                                            )
                                            logger.error(
                                                f"Error chunk from OpenRouter stream: {err_detail}"
                                            )
                                            raise OpenRouterError(err_detail)

                                        # Extract model, provider, and usage before checking choices
                                        # so terminal usage-only chunks (choices == []) are captured.
                                        chunk_model = chunk_data.get("model")
                                        if chunk_model:
                                            seen_chunk_model = True
                                            call_model_used = chunk_model
                                            self.last_model_used = chunk_model
                                        elif not seen_chunk_model:
                                            call_model_used = model_name
                                            self.last_model_used = model_name

                                        chunk_provider = chunk_data.get("provider")
                                        if chunk_provider:
                                            call_provider = chunk_provider
                                            self.last_provider = chunk_provider

                                        chunk_usage = chunk_data.get("usage")
                                        if chunk_usage:
                                            call_usage = chunk_usage

                                        choices = chunk_data.get("choices") or []
                                        if choices:
                                            delta = choices[0].get("delta", {})
                                            content = delta.get("content")
                                            finish_reason = choices[0].get("finish_reason")
                                            if finish_reason:
                                                call_finish_reason = finish_reason
                                                finalized_finish_reason = True
                                                self.last_finish_reason = finish_reason
                                            if content:
                                                if ttft_ms is None:
                                                    ttft_ms = round(
                                                        (time.perf_counter() - stream_start) * 1000.0,
                                                        2,
                                                    )
                                                yielded_any = True
                                                chunk_count += 1
                                                accumulated_chars += len(content)
                                                accumulated_parts.append(content)
                                                yield content

                            if yielded_any:
                                logger.info(
                                    f"OpenRouter stream completed from {call_model_used}, finish_reason={call_finish_reason}"
                                )
                                return
                            break

                        except (httpx.TimeoutException, httpx.NetworkError) as net_err:
                            last_error = net_err
                            error_codes.append(getattr(net_err, "error_code", type(net_err).__name__))
                            if yielded_any:
                                raise
                            logger.warning(
                                f"Network/timeout error in OpenRouter stream ({type(net_err).__name__}) on attempt {attempt + 1}"
                            )
                            if attempt == 0:
                                await asyncio.sleep(1.5)
                                continue
                            break
                        except (OpenRouterAuthError, OpenRouterPaymentError):
                            raise
                        except OpenRouterRateLimitError as rle:
                            if rle.is_daily_limit:
                                raise
                            last_error = rle
                            break
                        except Exception as exc:
                            error_codes.append(getattr(exc, "error_code", type(exc).__name__))
                            if yielded_any:
                                raise
                            last_error = exc
                            logger.warning(
                                f"Error in OpenRouter stream with {model_name}: {type(exc).__name__}: {exc}"
                            )
                            break

                raise last_error or RuntimeError("All OpenRouter models exhausted")
            except GeneratorExit:
                early_stopped = True
                if not finalized_finish_reason:
                    call_finish_reason = "early_stop"
                raise
            except BaseException as exc:
                stream_error = exc
                if not finalized_finish_reason:
                    call_finish_reason = "error"
                raise
            finally:
                fallback_used = len(set(attempted_models)) > 1
                normalized_usage = normalize_openrouter_usage(call_usage)
                safe_set_usage_metadata(run_tree, call_usage)
                stream_outputs = (
                    "".join(accumulated_parts)
                    if settings.langsmith_capture_content
                    else f"[STREAMED chars={accumulated_chars} chunks={chunk_count}]"
                )
                safe_update_run(
                    run_tree,
                    outputs=stream_outputs,
                    metadata={
                        "ls_provider": "openrouter",
                        "ls_model_name": call_model_used,
                        "model_used": call_model_used,
                        "provider": call_provider,
                        "finish_reason": call_finish_reason,
                        "attempted_models": attempted_models,
                        "fallback_used": fallback_used,
                        "retry_count": retry_count,
                        "error_codes": error_codes,
                        "explanation_mode": explanation_mode,
                        "stream": True,
                        "early_stopped": early_stopped,
                        "ttft_ms": ttft_ms,
                        "chunk_count": chunk_count,
                        "accumulated_chars": accumulated_chars,
                    },
                    end=(stream_error is None),
                )
                record_llm_call_telemetry(
                    model_used=call_model_used,
                    provider=call_provider,
                    finish_reason=call_finish_reason,
                    usage_metadata=normalized_usage,
                    attempted_models=list(attempted_models),
                    fallback_used=fallback_used,
                    retry_count=retry_count,
                    error_codes=list(error_codes),
                    explanation_mode=explanation_mode,
                    stream=True,
                    early_stopped=early_stopped,
                    ttft_ms=ttft_ms,
                    chunk_count=chunk_count,
                    accumulated_chars=accumulated_chars,
                    duration_ms=(time.perf_counter() - stream_start) * 1000,
                )

    @safe_traceable(
        name="OpenRouterService.generate_title",
        run_type="chain",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def generate_title(self, user_message: str) -> str:
        """
        Generates a concise, student-facing conversation title (3-8 words) from the user message.
        Falls back cleanly to a deterministic fallback title on failure, when unconfigured, or in test environments.
        """
        fallback = clean_fallback_title(user_message)
        if not self.is_configured or not user_message.strip() or os.environ.get("PYTEST_CURRENT_TEST"):
            return fallback

        prompt = (
            "Generate a concise, descriptive title for a conversation that starts with the following user message. "
            "The title should be approximately 3 to 8 words, plain text only, without quotation marks, without punctuation at the end, and without markdown. "
            "Appropriate for a student-facing educational assistant.\n\n"
            f"User message: {user_message.strip()[:300]}\n\n"
            "Title:"
        )

        try:
            raw_title = await self.generate_response(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=30,
            )
            title = raw_title.strip().strip('"\'`').strip()
            if "\n" in title:
                title = title.split("\n")[0].strip()
            if title.lower().startswith("title:"):
                title = title[6:].strip()
            title = title.strip('"\'`').strip()

            words = title.split()
            if 1 <= len(words) <= 12 and len(title) <= 70:
                if len(words) > 8:
                    title = " ".join(words[:8])
                return title
            return fallback
        except Exception as e:
            logger.warning(f"LLM title generation failed, using fallback: {e}")
            return fallback


def clean_fallback_title(first_message: str) -> str:
    """Deterministic fallback title from first user message."""
    title = " ".join(first_message.split()).strip()
    if not title:
        return "New Conversation"

    lower = title.lower()
    prefixes = [
        "what is the meaning of ", "what is the difference between ",
        "what is an ", "what is a ", "what is the ", "what is ",
        "what are the ", "what are ",
        "could you please explain ", "can you please explain ",
        "can you explain to me ", "can you explain ",
        "tell me about the ", "tell me about ",
        "help me understand ", "help me with ",
        "how does ", "how do ", "how to ",
        "why does ", "why do ", "why is ",
    ]
    for prefix in prefixes:
        if lower.startswith(prefix):
            title = title[len(prefix):].strip()
            break

    # Strip trailing punctuation
    title = title.rstrip("?.!:,;")
    title = title.strip('"\'`').strip()

    if not title:
        title = " ".join(first_message.split()).strip()

    words = title.split()
    if len(words) > 8:
        title = " ".join(words[:8])
    if len(title) > 60:
        title = title[:60].strip()

    if title:
        title = title[0].upper() + title[1:]
    return title


# Singleton
openrouter_service = OpenRouterService()

