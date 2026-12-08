"""Embedding service for generating text embeddings with strict provider consistency."""

import logging
import time
from functools import wraps
from typing import Any, Awaitable, Callable, List, Optional
import httpx

from app.core.config import settings
from app.observability.metrics import record_embedding_metrics
from app.observability.tracing import (
    is_wrapped_service_trace_suppressed,
    safe_get_current_run_tree,
    safe_traceable,
    safe_update_run,
    traceable_redact_inputs,
    traceable_redact_outputs,
)
from app.services.local_e5_service import local_e5_service, EmbeddingUnavailableError

logger = logging.getLogger(__name__)


def _track_embedding_metrics(
    operation: str,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    def decorate(
        method: Callable[..., Awaitable[Any]],
    ) -> Callable[..., Awaitable[Any]]:
        @wraps(method)
        async def wrapped(self: "EmbeddingService", *args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            outcome = "error"
            try:
                result = await method(self, *args, **kwargs)
                outcome = "success"
                return result
            except (TimeoutError, httpx.TimeoutException):
                outcome = "timeout"
                raise
            finally:
                record_embedding_metrics(
                    operation,
                    self.provider,
                    outcome,
                    (time.perf_counter() - started) * 1000,
                )

        return wrapped

    return decorate


class EmbeddingConfigurationError(Exception):
    """Raised when embedding configuration is invalid or inconsistent."""
    pass


class EmbeddingDimensionMismatchError(Exception):
    """Raised when returned embedding dimension does not match configured dimension."""
    pass


class EmbeddingService:
    """
    Provider-consistent embedding service.
    
    Guarantees:
    - Dedicated embedding provider configuration (local_e5, OpenAI, OpenRouter, or Custom).
    - Supports local E5 ONNX model (intfloat/multilingual-e5-small, 384 dimensions).
    - Prevents using OpenRouter API keys at OpenAI endpoints.
    - Validates returned vector dimensions against expected dimension before pgvector insertion/search.
    - Strict HTTP timeout enforcement matching retrieval deadlines.
    - Consistent 'query: ' and 'passage: ' prefix handling for E5 models.
    """

    def __init__(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        dimensions: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ):
        self.provider = (provider or settings.embedding_provider).lower()
        self.model = model or settings.embedding_model
        self.base_url = (base_url or settings.embedding_base_url).rstrip("/")
        self.dimensions = dimensions or settings.embedding_dimensions
        self.timeout_seconds = timeout_seconds or settings.embedding_timeout_seconds

        # Determine API key based on provider
        explicit_key = api_key if api_key is not None else settings.embedding_api_key
        if self.provider == "openrouter":
            self.api_key = explicit_key or settings.openrouter_api_key
            if "api.openai.com" in self.base_url:
                self.base_url = "https://openrouter.ai/api/v1"
        elif self.provider in ["local_e5", "onnx", "local"]:
            self.api_key = explicit_key or "local_e5_engine"
        else:
            self.api_key = explicit_key or ""

        self._validate_configuration()

    def _validate_configuration(self) -> None:
        """Validate provider and credential consistency."""
        if self.provider in ["local_e5", "onnx", "local"]:
            return

        if not self.api_key:
            # Service can be instantiated without key, but embed_query will report not configured
            return

        # STRICT CHECK: Reject OpenRouter key at OpenAI endpoint
        if "api.openai.com" in self.base_url and self.api_key.startswith("sk-or-v1-"):
            raise EmbeddingConfigurationError(
                "OpenRouter API key cannot be used with OpenAI API endpoint (https://api.openai.com). "
                "Provide a valid OpenAI API key in EMBEDDING_API_KEY or configure EMBEDDING_PROVIDER=openrouter."
            )

    @property
    def is_configured(self) -> bool:
        """Check if embedding service has valid credentials or verified local engine."""
        if not self.api_key:
            return False
        if self.provider in ["local_e5", "onnx", "local"]:
            return local_e5_service.is_ready
        if "api.openai.com" in self.base_url and self.api_key.startswith("sk-or-v1-"):
            return False
        return True

    def _record_trace_metadata(self, *, batch_size: Optional[int] = None) -> None:
        """Attach non-PII embedding configuration metadata to the active LangSmith span."""
        if is_wrapped_service_trace_suppressed("embedding"):
            return
        metadata = {
            "provider": self.provider,
            "model": self.model,
            "dimensions": self.dimensions,
            "is_local": self.provider in ["local_e5", "onnx", "local"],
        }
        if batch_size is not None:
            metadata["batch_size"] = batch_size
        safe_update_run(safe_get_current_run_tree(), metadata=metadata)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    @_track_embedding_metrics("query")
    async def embed_query(self, text: str) -> List[float]:
        """
        Generate embedding vector for a single query string.
        Applies 'query: ' prefix for E5 models.
        """
        self._record_trace_metadata()
        if not self.is_configured:
            raise EmbeddingConfigurationError(
                "Embedding service is not configured with a valid API key for provider "
                f"'{self.provider}'. Set EMBEDDING_API_KEY."
            )

        if self.provider in ["local_e5", "onnx", "local"]:
            vec = await local_e5_service.embed_query(text)
            if len(vec) != self.dimensions:
                raise EmbeddingDimensionMismatchError(
                    f"Embedding dimension mismatch: expected {self.dimensions}, got {len(vec)}"
                )
            return vec

        input_text = text.strip()
        if "e5" in self.model.lower() and not input_text.startswith("query: "):
            input_text = f"query: {input_text}"

        return await self._remote_embed(input_text)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    @_track_embedding_metrics("passage")
    async def embed_passage(self, text: str) -> List[float]:
        """
        Generate embedding vector for a document passage.
        Applies 'passage: ' prefix for E5 models.
        """
        self._record_trace_metadata()
        if not self.is_configured:
            raise EmbeddingConfigurationError(
                "Embedding service is not configured with a valid API key for provider "
                f"'{self.provider}'. Set EMBEDDING_API_KEY."
            )

        if self.provider in ["local_e5", "onnx", "local"]:
            vec = await local_e5_service.embed_passage(text)
            if len(vec) != self.dimensions:
                raise EmbeddingDimensionMismatchError(
                    f"Embedding dimension mismatch: expected {self.dimensions}, got {len(vec)}"
                )
            return vec

        input_text = text.strip()
        if "e5" in self.model.lower() and not input_text.startswith("passage: "):
            input_text = f"passage: {input_text}"

        return await self._remote_embed(input_text)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    @_track_embedding_metrics("batch")
    async def embed_passages_batch(self, texts: List[str]) -> List[List[float]]:
        """Batch embed document passages."""
        self._record_trace_metadata(batch_size=len(texts))
        if not self.is_configured:
            raise EmbeddingConfigurationError(
                "Embedding service is not configured with a valid API key for provider "
                f"'{self.provider}'. Set EMBEDDING_API_KEY."
            )

        if self.provider in ["local_e5", "onnx", "local"]:
            return await local_e5_service.embed_passages_batch(texts)
        return [await self.embed_passage(t) for t in texts]

    async def _remote_embed(self, input_text: str) -> List[float]:
        """Internal worker executing remote HTTP embedding request."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "https://edunova.app"
            headers["X-Title"] = "EduNova"

        payload = {
            "model": self.model,
            "input": input_text,
        }

        # Enforce underlying HTTP client timeout <= embedding deadline
        client_timeout = httpx.Timeout(
            timeout=self.timeout_seconds,
            connect=min(1.0, self.timeout_seconds),
            read=self.timeout_seconds,
            write=self.timeout_seconds,
        )

        url = f"{self.base_url}/embeddings"

        try:
            async with httpx.AsyncClient(timeout=client_timeout) as client:
                response = await client.post(url, json=payload, headers=headers)

                if response.status_code == 401:
                    raise EmbeddingConfigurationError(
                        f"Embedding API authentication failed (HTTP 401) at {self.base_url}. "
                        "Check EMBEDDING_API_KEY configuration."
                    )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Embedding API error HTTP {response.status_code}: {response.text[:200]}"
                    )

                data = response.json()
                embedding = data["data"][0]["embedding"]

                if len(embedding) != self.dimensions:
                    raise EmbeddingDimensionMismatchError(
                        f"Embedding dimension mismatch: expected {self.dimensions}, "
                        f"got {len(embedding)} from model '{self.model}'"
                    )

                return embedding

        except httpx.TimeoutException as exc:
            logger.error(f"Embedding request timed out after {self.timeout_seconds}s at {url}")
            raise TimeoutError(f"Embedding request timed out after {self.timeout_seconds}s") from exc
        except (EmbeddingConfigurationError, EmbeddingDimensionMismatchError):
            raise
        except Exception as exc:
            logger.error(f"Failed to generate embedding: {exc}")
            raise


embedding_service = EmbeddingService()
