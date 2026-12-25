"""Framework-free JSON extraction helpers for structured LLM output parsing."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL | re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r"(\{.*\})", re.DOTALL)
_JSON_ARRAY_RE = re.compile(r"(\[.*\])", re.DOTALL)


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
