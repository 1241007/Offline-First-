"""Shared HTTP Cache-Control policy constants and path normalization helpers."""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import unquote

# CDN-only caching for public courses and system roadmaps:
# clients never store stale copies locally (max-age=0), while Cloudflare edge caches
# for 10 minutes (s-maxage=600) with 24-hour stale-while-revalidate.
PUBLIC_CATALOG_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=600, stale-while-revalidate=86400"
)
PUBLIC_JWKS_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=3600"
PRIVATE_NO_STORE_CACHE_CONTROL = "private, no-store"

_NEVER_PUBLIC_PREFIXES = (
    "/api/v1/syllabus",
    "/api/v1/courses/saved",
    "/api/v1/roadmaps/saved",
    "/api/v1/roadmaps/personalized",
    "/api/v1/profile",
    "/api/v1/learning",
    "/api/v1/chat",
    "/api/v1/retrieve",
    "/api/v1/memory",
    "/api/v1/auth",
    "/internal",
    "/metrics",
)

_PUBLIC_TOKEN_RE = re.compile(r"\bpublic\b", re.IGNORECASE)


def normalize_cache_path(raw_path: str) -> str:
    """Decode, collapse duplicate slashes, trim trailing slash, and lowercase path."""
    path = raw_path or "/"
    try:
        path = unquote(path)
    except Exception:
        pass
    collapsed = re.sub(r"/{2,}", "/", path).strip()
    if len(collapsed) > 1:
        collapsed = collapsed.rstrip("/")
    return (collapsed or "/").lower()


def _matches_prefix(norm_path: str, prefix: str) -> bool:
    return norm_path == prefix or norm_path.startswith(f"{prefix}/")


def is_never_public_path(raw_path: str) -> bool:
    """Return True for user-scoped, authenticated, internal, or operational routes."""
    norm = normalize_cache_path(raw_path)
    if any(_matches_prefix(norm, prefix) for prefix in _NEVER_PUBLIC_PREFIXES):
        return True
    if (norm.startswith("/api/v1/courses/") or norm.startswith("/api/v1/roadmaps/")) and norm.endswith("/save"):
        return True
    return False


def has_public_directive(cache_control: Optional[str]) -> bool:
    """Return True if a Cache-Control header value contains the `public` directive."""
    if not cache_control:
        return False
    return bool(_PUBLIC_TOKEN_RE.search(cache_control))
