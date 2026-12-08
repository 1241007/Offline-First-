"""Centralized telemetry redaction for logs, LangSmith traces, and error metadata.

IMPORTANT: This module must remain importable without requiring application
settings (DATABASE_URL, JWT_SECRET_KEY) to be initialized at import time.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from collections.abc import Mapping
from enum import Enum
from typing import Any, Optional

_DEFAULT_PSEUDONYM_SALT = "edunova-telemetry-pseudonym-salt"

# Keys whose values are always replaced with "[REDACTED]" (case-insensitive).
SENSITIVE_KEYS: frozenset[str] = frozenset({
    "password",
    "passwd",
    "pwd",
    "hashed_password",
    "password_hash",
    "token",
    "refresh_token",
    "access_token",
    "auth_token",
    "reset_token",
    "id_token",
    "bearer_token",
    "api_key",
    "apikey",
    "x-api-key",
    "authorization",
    "secret",
    "secret_key",
    "client_secret",
    "private_key",
    "jwt",
    "jwt_token",
    "email",
    "email_address",
    "user_email",
    "phone",
    "phone_number",
    "mobile",
})

_SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    "_password",
    "_secret",
    "_api_key",
    "_apikey",
    "_jwt",
    "_email",
    "_phone",
    "_token",
)

# Identifier keys replaced with non-reversible deterministic pseudonyms.
ID_KEYS: frozenset[str] = frozenset({
    "user_id",
    "student_id",
    "learner_id",
})

# Sensitive content keys replaced with length/hash summaries when capture_content=False.
CONTENT_KEYS: frozenset[str] = frozenset({
    "content",
    "prompt",
    "prompts",
    "prompt_value",
    "formatted_messages",
    "messages",
    "history",
    "conversation_history",
    "memory_context",
    "document_text",
    "page_content",
    "system_prompt",
    "user_message",
    "assistant_message",
    "learner_profile",
    "learnerprofile",
    "assessmentsummary",
    "personalizationsummary",
    "curriculumrationale",
    "learningoutcomes",
    "nodes_json",
    "roadmap_summary_json",
    "errors_text",
    "chunk_text",
    "raw_text",
    "output",
    "query",
    "query_used",
    "text",
    "texts",
    "first_message",
    "standalone_query",
    "response",
    "chunk",
    "grounded_context",
    "combined_memory",
    "question",
    "goal",
    "student_answer",
    "answer",
    "transcript",
    "user_ctx",
    "user_prompt",
    "sys_prompt",
    "repair_prompt",
    "enrich_prompt",
    "learner_context",
    "collected_profile",
    "current_prompt",
    "message_text",
    "context",
    "input",
    "tool_input",
    "tool_output",
    "observation",
    "mentor_message",
    "diagnostic_quiz",
    "student_message",
    "normalized_content",
    "retrieval_query",
    "answer_text",
    "partial_text",
    "accumulated_chunks",
    "citations",
    "snippet",
    "evidence_context",
    "retrieved_chunks",
    "retrieved_docs",
    "refusal_message",
    "clarification_prompt",
    "declined_subquery",
    "educational_subquery",
    "mixed_notice",
    "abstention_message",
    "disclaimer_text",
    "roadmap_data",
    "roadmap_struct",
    "topic_assessments",
    "learner_skill_evidence",
    "feedback",
    "revision_guidance",
    "checkpoint_data",
    "new_answer",
    "quiz_feedback_note",
    "correction_note",
    "next_mentor_text",
    "explanation",
    "tutor_turn",
    "tool_result",
    "tool_results",
    "tool_args",
    "tool_calls",
    "pending_tool_call",
    "requested_tools",
    "mastered_skills",
    "weak_skills",
    "validation_errors",
})

# Compiled regex patterns for secret and PII masking in arbitrary strings.
_SK_KEY_RE = re.compile(
    r"\bsk-(?:or-v1-[A-Za-z0-9_-]+|(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,})\b"
)
_LANGSMITH_KEY_RE = re.compile(r"\blsv2_[A-Za-z0-9_-]+\b")
_BEARER_RE = re.compile(r"\bBearer[ \t]+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?")
_KV_SECRET_RE = re.compile(
    r"""(?P<prefix>(?P<quote>["']?)\b(?:password|passwd|pwd|secret|secret_key|client_secret|api_key|apikey|access_token|refresh_token|auth_token|id_token|private_key|jwt|authorization|token|phone|email)\b(?P=quote)\s*[:=]\s*)(?:(?P<vq>["'])(?:Bearer[ \t]+)?[^"'\r\n]*(?P=vq)|(?:Bearer[ \t]+)?(?:\[REDACTED(?:_[A-Z_]+)?\]|[^\s,;}\]\r\n]+))""",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9])"
)
_PHONE_RE = re.compile(
    r"(?<![\w.-])(?:"
    r"\+\d{10,15}"
    r"|\+\d{1,3}[-. \t]?\(?\d{1,5}\)?[-. \t]?\d{3,5}[-. \t]?\d{3,5}"
    r"|\(\d{3}\)[-. \t]?\d{3}[-. \t]?\d{4}"
    r"|\d{3}[-. ]\d{3}[-. ]\d{4}"
    r"|\d{5}[-. ]\d{5}"
    r"|\d{10,12}"
    r")(?![\w-]|\.\d)"
)


_PSEUDONYM_RE = re.compile(r"^uid_[0-9a-f]{16}$")


def _get_pseudonym_secret() -> bytes:
    secret = (
        os.getenv("TELEMETRY_HASH_SALT")
        or os.getenv("JWT_SECRET_KEY")
        or _DEFAULT_PSEUDONYM_SALT
    )
    return secret.encode("utf-8")


def pseudonymize_id(raw_id: Optional[str]) -> Optional[str]:
    """Return a deterministic, non-reversible HMAC-SHA256 prefix hash for a user ID."""
    if raw_id is None:
        return None
    text = str(raw_id).strip()
    if not text:
        return ""
    if _PSEUDONYM_RE.match(text):
        return text
    digest = hmac.new(
        _get_pseudonym_secret(),
        text.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"uid_{digest[:16]}"


def _replace_kv_secret(match: re.Match[str]) -> str:
    prefix = match.group("prefix")
    vq = match.group("vq") or ""
    return f"{prefix}{vq}[REDACTED]{vq}"


def redact_secrets(text: str) -> str:
    """Mask Bearer tokens, JWTs, API keys, emails, phones, and secret key-value pairs."""
    if not isinstance(text, str) or not text:
        return text

    sanitized = _SK_KEY_RE.sub("[REDACTED_API_KEY]", text)
    sanitized = _LANGSMITH_KEY_RE.sub("[REDACTED_API_KEY]", sanitized)
    sanitized = _BEARER_RE.sub("Bearer [REDACTED]", sanitized)
    sanitized = _JWT_RE.sub("[REDACTED_JWT]", sanitized)
    sanitized = _KV_SECRET_RE.sub(_replace_kv_secret, sanitized)
    sanitized = _EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
    sanitized = _PHONE_RE.sub("[REDACTED_PHONE]", sanitized)
    return sanitized


def _summarize_content(value: Any) -> str:
    if isinstance(value, str):
        serialized = value
    else:
        serialized = json.dumps(value, default=str, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:8]
    return f"[REDACTED len={len(serialized)} sha256={digest}]"


def _is_sensitive_key(key_lower: str) -> bool:
    return key_lower in SENSITIVE_KEYS or key_lower.endswith(_SENSITIVE_KEY_SUFFIXES)


def redact_payload(data: Any, capture_content: bool = False, *, _depth: int = 0) -> Any:
    """Recursively sanitize dicts/lists/strings/models without mutating caller-owned objects."""
    if data is None:
        return None

    if _depth > 16:
        if isinstance(data, (bool, int, float)):
            return data
        if isinstance(data, str):
            return redact_secrets(data)
        if isinstance(data, (bytes, bytearray)):
            return f"[REDACTED bytes len={len(data)}]"
        return "[REDACTED depth_limit]"

    if isinstance(data, Enum):
        return redact_payload(
            data.value, capture_content=capture_content, _depth=_depth + 1
        )

    if isinstance(data, (bool, int, float)):
        return data

    if isinstance(data, str):
        return redact_secrets(data)

    if isinstance(data, (bytes, bytearray)):
        return f"[REDACTED bytes len={len(data)}]"

    if not isinstance(data, (Mapping, list, tuple, set)):
        model_dump = getattr(data, "model_dump", None)
        if callable(model_dump):
            try:
                dumped = model_dump(mode="json")
            except Exception:
                return data
            return redact_payload(
                dumped, capture_content=capture_content, _depth=_depth + 1
            )

    if isinstance(data, Mapping):
        sanitized_dict: dict[Any, Any] = {}
        for key, value in data.items():
            key_lower = str(key).lower().strip()
            if _is_sensitive_key(key_lower):
                sanitized_dict[key] = "[REDACTED]"
            elif key_lower in ID_KEYS:
                sanitized_dict[key] = (
                    pseudonymize_id(str(value)) if value is not None else None
                )
            elif not capture_content and key_lower in CONTENT_KEYS:
                sanitized_dict[key] = (
                    None if value is None else _summarize_content(value)
                )
            else:
                sanitized_dict[key] = redact_payload(
                    value, capture_content=capture_content, _depth=_depth + 1
                )
        return sanitized_dict

    if isinstance(data, list):
        return [
            redact_payload(item, capture_content=capture_content, _depth=_depth + 1)
            for item in data
        ]

    if isinstance(data, tuple):
        return tuple(
            redact_payload(item, capture_content=capture_content, _depth=_depth + 1)
            for item in data
        )

    if isinstance(data, set):
        return {
            redact_payload(item, capture_content=capture_content, _depth=_depth + 1)
            for item in data
        }

    return data
