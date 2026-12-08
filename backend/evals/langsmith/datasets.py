"""Dataset loaders and optional LangSmith dataset synchronization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.observability.redaction import redact_secrets

_EVALS_DIR = Path(__file__).resolve().parents[1]
_RAG_GOLDEN_SET = _EVALS_DIR / "rag" / "golden_set.jsonl"
_GENERATION_SET = _EVALS_DIR / "generation" / "generation_eval_set.jsonl"


def _load_jsonl(path: Path, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            rows.append(json.loads(stripped))
            if limit is not None and len(rows) >= limit:
                break
    return rows


def load_rag_examples(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Load sanitized RAG evaluation examples from golden_set.jsonl."""
    examples: List[Dict[str, Any]] = []
    for row in _load_jsonl(_RAG_GOLDEN_SET, limit=limit):
        examples.append(
            {
                "inputs": {
                    "case_id": row["case_id"],
                    "question": redact_secrets(row["question"]),
                    "curriculum": row.get("curriculum", {}),
                    "language": row.get("language", "en"),
                    "explanation_mode": "teacher",
                },
                "outputs": {
                    "expected_chunk_ids": row.get("expected_chunk_ids", []),
                    "expected_facts": row.get("expected_facts", []),
                    "expected_behavior": row.get("expected_behavior", "SUFFICIENT"),
                    "expected_document_title": row.get("expected_document_title"),
                },
                "metadata": {
                    "case_id": row["case_id"],
                    "category": row.get("category"),
                    "difficulty": row.get("difficulty"),
                    "dataset_version": row.get("dataset_version"),
                    "source": "rag_golden_set",
                },
            }
        )
    return examples


def load_generation_examples(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Load sanitized generation evaluation examples from generation_eval_set.jsonl."""
    examples: List[Dict[str, Any]] = []
    for row in _load_jsonl(_GENERATION_SET, limit=limit):
        examples.append(
            {
                "inputs": {
                    "case_id": row["case_id"],
                    "question": redact_secrets(row["question"]),
                    "evidence": [redact_secrets(str(c)) for c in row.get("evidence", [])],
                    "explanation_mode": row.get("explanation_mode", "teacher"),
                },
                "outputs": {
                    "reference_facts": row.get("reference_facts", []),
                    "expected_behavior": row.get("expected_behavior", "SUFFICIENT"),
                },
                "metadata": {
                    "case_id": row["case_id"],
                    "category": row.get("category"),
                    "dataset_version": row.get("dataset_version"),
                    "source": "generation_eval_set",
                },
            }
        )
    return examples


def sync_dataset_to_langsmith(
    dataset_name: str,
    examples: List[Dict[str, Any]],
    *,
    description: str = "EduNova sanitized evaluation dataset",
    client: Optional[Any] = None,
) -> Optional[str]:
    """Create or update a LangSmith dataset when tracing/client is available."""
    if client is None:
        from app.observability.langsmith_config import configure_langsmith

        client = configure_langsmith()
    if client is None:
        return None

    try:
        dataset = client.read_dataset(dataset_name=dataset_name)
    except Exception:
        dataset = client.create_dataset(dataset_name=dataset_name, description=description)

    client.create_examples(
        inputs=[ex["inputs"] for ex in examples],
        outputs=[ex["outputs"] for ex in examples],
        metadata=[ex.get("metadata", {}) for ex in examples],
        dataset_id=dataset.id,
    )
    return str(dataset.id)
