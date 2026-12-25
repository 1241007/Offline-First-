import hashlib
import math
import os
from typing import Optional
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit
from typing import Any, Optional, Union
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Root .env is three directories above backend/app/core/config.py
_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"
_BACKEND_ENV = Path(__file__).resolve().parents[2] / ".env"

_DEV_PLACEHOLDER = "edunova-dev-secret-key-32bytes-long-change-in-production!"


class Settings(BaseSettings):
    environment: str = "development"
    database_url: str
    openrouter_api_key: str = ""
    # OpenRouter LLM configuration
    # Note on OpenRouter rate limits for accounts without qualifying purchased credits:
    # - Free tier models (openrouter/free or *:free): 20 requests/minute, 50 requests/day (resets daily at 00:00 UTC).
    # - Paid models: require purchased credits; 0-credit accounts return HTTP 402 PAYMENT_REQUIRED.
    # - HTTP 429 represents rate limit / quota exhaustion, distinguished from HTTP 402 credit exhaustion.
    openrouter_model: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    openrouter_fallback_models: list[str] = [
        "google/gemini-2.5-flash",
        "openrouter/free",
    ]
    openrouter_free_model: str = "openrouter/free"
    allow_free_fallback_on_payment_error: bool = False
    openrouter_roadmap_model: str = "anthropic/claude-sonnet-4.5"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_max_tokens: int = 2048
    openrouter_temperature: float = 0.0
    openrouter_seed: int = 42
    openrouter_provider_order: list[str] = ["Google"]
    openrouter_provider_allow_fallbacks: bool = True
    openrouter_require_parameters: bool = False
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-3.5-flash"
    chat_context_messages: int = 12
    gemini_max_output_tokens: int = 2048
    db_pool_size: int = 2
    db_max_overflow: int = 1
    db_statement_cache_size: int = 0
    auth_database_url: Optional[str] = None
    learning_database_url: Optional[str] = None
    ai_database_url: Optional[str] = None
    roadmap_database_url: Optional[str] = None
    direct_database_url: Optional[str] = None
    auth_direct_database_url: Optional[str] = None
    learning_direct_database_url: Optional[str] = None
    ai_direct_database_url: Optional[str] = None
    roadmap_direct_database_url: Optional[str] = None
    service_domain: Optional[str] = None
    allow_dev_user_id: bool = False  # DEVELOPMENT ONLY: Allow user_id query parameter
    jwt_secret_key: str  # No default — must be set via environment
    jwt_algorithm: str = "HS256"
    jwt_signing_algorithm: str = "RS256"  # RS256 | ES256 | HS256 (transitional)
    jwt_key_id: str = "edunova-key-1"
    jwt_private_key_pem: Optional[str] = None
    jwt_public_key_pem: Optional[str] = None
    jwt_additional_public_keys_json: Optional[str] = None
    jwt_jwks_url: Optional[str] = None
    jwt_jwks_cooldown_seconds: float = Field(default=5.0, ge=0.0, le=300.0)
    jwt_issuer: str = "edunova-auth"
    jwt_audience: str = "edunova-api"
    jwt_accept_legacy_hs256: bool = True
    internal_service_token: Optional[str] = None
    internal_oidc_audience: Optional[str] = None
    outbox_dispatch_mode: str = "inprocess"  # inprocess | http | cloud_tasks
    outbox_inline_dispatch: bool = True
    outbox_sweep_interval_minutes: int = Field(default=15, ge=5, le=120)
    outbox_max_attempts: int = Field(default=5, ge=1, le=50)
    learning_service_internal_url: Optional[str] = None
    ai_service_internal_url: Optional[str] = None
    roadmap_service_internal_url: Optional[str] = None
    roadmap_worker_internal_url: Optional[str] = None
    roadmap_worker_async_execute: bool = False
    internal_http_timeout_seconds: float = Field(default=5.0, ge=0.5, le=120.0)
    cloud_tasks_enabled: bool = False
    cloud_tasks_queue_path: Optional[str] = None
    cloud_tasks_api_base_url: str = "https://cloudtasks.googleapis.com/v2"
    cloud_tasks_service_account_email: Optional[str] = None
    cloud_tasks_bearer_token: Optional[str] = None
    cloud_tasks_timeout_seconds: float = 5.0
    cloud_run_origin_auth_mode: str = "disabled"  # disabled | origin_verify | oidc | oidc_or_origin_verify
    origin_verify_secret: Optional[str] = None
    cloud_run_oidc_audience: Optional[str] = None
    cloud_run_oidc_issuers: list[str] = ["https://accounts.google.com", "accounts.google.com"]
    cloud_run_oidc_jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"
    cloud_run_oidc_allowed_emails: list[str] = []
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    reset_token_expire_minutes: int = 15
    redis_url: Optional[str] = None  # Optional: Redis for distributed rate limiting
    cors_origins: Union[list[str], str] = [
        "http://10.0.2.2:8000",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    email_provider: str = "dev"  # "resend", "smtp", or "dev"
    email_api_key: Optional[str] = None  # Resend API key
    email_from: str = "EduNova <onboarding@resend.dev>"
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_use_tls: bool = True
    backend_public_url: str = "http://localhost:8000"

    # Embedding and RAG configuration (default to local_e5 per project architecture)
    embedding_provider: str = "local_e5"  # "local_e5", "openai", "openrouter", "custom"
    embedding_api_key: Optional[str] = None
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_dimensions: int = 384
    embedding_timeout_seconds: float = 8.0
    embedding_query_prefix: str = "query: "
    embedding_passage_prefix: str = "passage: "
    router_timeout_seconds: float = 2.0
    retrieval_timeout_seconds: float = 12.0

    # Observability, LangSmith, OpenTelemetry, and Prometheus settings
    app_version: str = "2.0.0"
    observability_enabled: bool = True
    langsmith_tracing: bool = False
    langsmith_api_key: Optional[str] = None
    langsmith_workspace_id: Optional[str] = None
    langsmith_project: str = "edunova-development"
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    langsmith_capture_content: bool = False
    langgraph_recursion_limit: int = Field(default=12, ge=2, le=100)
    otel_service_name: str = "edunova-backend"
    otel_exporter_otlp_endpoint: Optional[str] = None
    prometheus_metrics_enabled: bool = False
    metrics_auth_token: Optional[str] = None

    @field_validator(
        "langsmith_api_key",
        "langsmith_workspace_id",
        "otel_exporter_otlp_endpoint",
        "metrics_auth_token",
        mode="before",
    )
    @classmethod
    def clean_optional_observability_str(cls, v: Any) -> Optional[str]:
        if isinstance(v, str):
            cleaned = v.strip().strip('"').strip("'").strip()
            return cleaned if cleaned else None
        return v

    @field_validator("langsmith_sample_rate", mode="after")
    @classmethod
    def validate_langsmith_sample_rate(cls, v: float) -> float:
        if not math.isfinite(v) or not (0.0 <= v <= 1.0):
            raise ValueError("langsmith_sample_rate must be a finite number in [0.0, 1.0]")
        return v

    @field_validator("openrouter_api_key", mode="before")
    @classmethod
    def clean_openrouter_api_key(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.strip().strip('"').strip("'")
        return ""

    @field_validator("embedding_api_key", mode="before")
    @classmethod
    def clean_embedding_api_key(cls, v: Any) -> Optional[str]:
        if isinstance(v, str):
            cleaned = v.strip().strip('"').strip("'")
            return cleaned if cleaned else None
        return v

    @field_validator("cors_origins", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            if v.strip().startswith("["):
                import json
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, list):
            return v
        return [str(v)]

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV), str(_BACKEND_ENV)),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @model_validator(mode="after")
    def validate_secrets(self) -> "Settings":
        domain_norm = (self.service_domain or "").strip().lower()
        allowed_domains = {
            "",
            "auth",
            "learning",
            "ai",
            "roadmap",
            "roadmap-worker",
            "roadmap_worker",
            "worker",
            "core",
        }
        if domain_norm not in allowed_domains:
            raise ValueError(f"Unsupported SERVICE_DOMAIN: {self.service_domain!r}")

        signing_alg = (self.jwt_signing_algorithm or "RS256").strip().upper()
        if signing_alg == "HS256" and not self.jwt_accept_legacy_hs256:
            raise ValueError(
                "jwt_accept_legacy_hs256 cannot be False while jwt_signing_algorithm is HS256"
            )

        origin_mode = (self.cloud_run_origin_auth_mode or "disabled").strip().lower()
        if origin_mode not in {"disabled", "origin_verify", "oidc", "oidc_or_origin_verify"}:
            raise ValueError(
                f"Unsupported cloud_run_origin_auth_mode: {self.cloud_run_origin_auth_mode!r}"
            )
        if "origin_verify" in origin_mode and not (
            self.origin_verify_secret and self.origin_verify_secret.strip()
        ):
            raise ValueError(
                "ORIGIN_VERIFY_SECRET must be set when cloud_run_origin_auth_mode includes origin_verify"
            )
        if "oidc" in origin_mode and not (
            (self.cloud_run_oidc_audience and self.cloud_run_oidc_audience.strip())
            or (self.internal_oidc_audience and self.internal_oidc_audience.strip())
        ):
            raise ValueError(
                "CLOUD_RUN_OIDC_AUDIENCE or INTERNAL_OIDC_AUDIENCE must be set when cloud_run_origin_auth_mode includes oidc"
            )

        if self.environment != "development":
            if self.jwt_secret_key == _DEV_PLACEHOLDER:
                raise ValueError(
                    "JWT_SECRET_KEY must be changed from the development placeholder "
                    "before running in production"
                )
            if signing_alg in ("RS256", "ES256"):
                is_worker_only = domain_norm in ("worker", "roadmap-worker", "roadmap_worker")
                is_non_auth_domain = is_worker_only or domain_norm in ("learning", "ai", "roadmap")
                requires_signing = domain_norm in ("", "auth", "core")
                has_private = bool(self.jwt_private_key_pem and self.jwt_private_key_pem.strip())
                has_verify_key = bool(
                    has_private
                    or (self.jwt_public_key_pem and self.jwt_public_key_pem.strip())
                    or (self.jwt_additional_public_keys_json and self.jwt_additional_public_keys_json.strip())
                    or (self.jwt_jwks_url and self.jwt_jwks_url.strip())
                )
                if requires_signing and not has_private:
                    raise ValueError(
                        "JWT_PRIVATE_KEY_PEM must be set in non-development environments "
                        "for asymmetric token signing"
                    )
                if is_non_auth_domain and has_private:
                    raise ValueError(
                        f"SERVICE_DOMAIN={domain_norm!r} must not hold JWT_PRIVATE_KEY_PEM in "
                        "non-development environments; only auth may hold signing keys"
                    )
                if not requires_signing and not is_worker_only and not has_verify_key:
                    raise ValueError(
                        "One of JWT_PUBLIC_KEY_PEM, JWT_ADDITIONAL_PUBLIC_KEYS_JSON, or "
                        "JWT_JWKS_URL must be set in non-development environments"
                    )
        return self

    @staticmethod
    def _normalize_async_database_url(raw_url: str) -> str:
        if raw_url.startswith("sqlite://") or raw_url.startswith("sqlite+aiosqlite://"):
            if not raw_url.startswith("sqlite+aiosqlite://"):
                return raw_url.replace("sqlite://", "sqlite+aiosqlite://", 1)
            return raw_url

        if raw_url.startswith("postgresql://") and "+asyncpg" not in raw_url:
            raw_url = raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)

        # Robustly parse scheme, user, password, host, port, database, and query
        # Handles passwords with '@' character safely
        parsed = urlsplit(raw_url)
        netloc = parsed.netloc

        if "@" in netloc:
            # The host is after the last '@', credentials before it
            userpass, hostport = netloc.rsplit("@", 1)
            if ":" in userpass:
                user, password = userpass.split(":", 1)
                # URL-encode user and password to prevent parsing ambiguity
                encoded_userpass = f"{quote_plus(user)}:{quote_plus(password)}"
            else:
                encoded_userpass = quote_plus(userpass)
            netloc = f"{encoded_userpass}@{hostport}"

        query = parsed.query
        if "+asyncpg" in parsed.scheme and query:
            query_pairs = parse_qsl(query, keep_blank_values=True)
            has_ssl = any(k.lower() == "ssl" for k, _ in query_pairs)
            normalized_pairs: list[tuple[str, str]] = []
            for key, value in query_pairs:
                lowered = key.lower()
                if lowered in {"channel_binding", "gssencmode", "target_session_attrs"}:
                    continue
                if lowered == "sslmode":
                    if not has_ssl and value:
                        normalized_pairs.append(("ssl", value))
                        has_ssl = True
                    continue
                normalized_pairs.append((key, value))
            query = urlencode(normalized_pairs)

        return urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))

    @property
    def async_database_url(self) -> str:
        return self._normalize_async_database_url(self.database_url)

    def get_domain_database_url(self, domain: str, *, direct: bool = False) -> str:
        """Resolve the async database URL for a domain, falling back to database_url."""
        norm_domain = (domain or "").strip().lower()
        if direct:
            direct_map = {
                "auth": self.auth_direct_database_url,
                "learning": self.learning_direct_database_url,
                "ai": self.ai_direct_database_url,
                "roadmap": self.roadmap_direct_database_url,
            }
            candidate = direct_map.get(norm_domain)
            if candidate and candidate.strip():
                return self._normalize_async_database_url(candidate.strip())

        pooled_map = {
            "auth": self.auth_database_url,
            "learning": self.learning_database_url,
            "ai": self.ai_database_url,
            "roadmap": self.roadmap_database_url,
        }
        candidate = pooled_map.get(norm_domain)
        if candidate and candidate.strip():
            return self._normalize_async_database_url(candidate.strip())

        if direct and self.direct_database_url and self.direct_database_url.strip():
            return self._normalize_async_database_url(self.direct_database_url.strip())

        return self.async_database_url

    def get_internal_service_token(self) -> Optional[str]:
        """Return explicit internal service token, or deterministic dev-only token."""
        if self.internal_service_token and self.internal_service_token.strip():
            return self.internal_service_token.strip()
        if self.environment == "development":
            digest = hashlib.sha256(
                f"edunova-internal:{self.jwt_secret_key}".encode("utf-8")
            ).hexdigest()[:32]
            return f"dev-internal-{digest}"
        return None


settings = Settings()
