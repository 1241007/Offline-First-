"""CLI runner for LangSmith evaluation suites.

Supports three strictly separated modes:
- `local`: Deterministic offline stub over fixture evidence (not a live model quality benchmark).
- `live`: Real EduNova retrieval (`SupabaseRetrievalService`) + LLM (`EduNovaChatModel`) evaluation.
- `langsmith`: Remote LangSmith dataset sync + experiment upload.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from evals.langsmith.datasets import (
    load_generation_examples,
    load_rag_examples,
    sync_dataset_to_langsmith,
)
from evals.langsmith.evaluators import ALL_EVALUATORS

_RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"


def _deterministic_target(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic local target synthesizing grounded outputs from fixture evidence."""
    evidence = inputs.get("evidence") or []
    if evidence:
        answer = " ".join(str(e) for e in evidence)
        return {
            "answer": f"Step by step explanation: {answer}",
            "evidence_texts": [str(e) for e in evidence],
            "retrieved_chunk_ids": [],
            "citations": [],
        }
    return {
        "answer": "I could not find official curriculum evidence for this topic in the configured corpus.",
        "evidence_texts": [],
        "retrieved_chunk_ids": [],
        "citations": [],
    }


async def _live_target(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Execute actual EduNova hybrid retrieval + EduNovaChatModel generation."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from app.ai.models import EduNovaChatModel
    from app.core.database import get_session_factory
    from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext
    from app.services.openrouter_service import openrouter_service
    from app.services.supabase_retrieval_service import SupabaseRetrievalService

    if not openrouter_service.is_configured:
        raise RuntimeError("OPENROUTER_API_KEY is required for --mode live")

    question = str(inputs["question"])
    curriculum = inputs.get("curriculum") or {}
    mode = str(inputs.get("explanation_mode", "teacher"))
    rag_ctx = RAGRequestContext(
        execution_mode="ONLINE",
        app_mode=AppMode.STUDENT if curriculum else AppMode.GENERAL,
        board=curriculum.get("board"),
        class_grade=curriculum.get("class_grade"),
        subject=curriculum.get("subject"),
        language=inputs.get("language", "en"),
        explanation_mode=mode,
        selected_chapter=curriculum.get("chapter"),
    )

    retrieved_ids: List[str] = []
    evidence_texts: List[str] = []
    citations: List[Dict[str, Any]] = []
    evidence_outcome = EvidenceOutcome.SUFFICIENT

    if curriculum:
        async with get_session_factory()() as db:
            retrieval_resp = await SupabaseRetrievalService(db).retrieve(
                query=question,
                context=rag_ctx,
                top_k=5,
            )
        evidence_outcome = retrieval_resp.evidence_outcome
        retrieved_ids = [str(c.chunk_id) for c in retrieval_resp.chunks]
        evidence_texts = [c.content for c in retrieval_resp.chunks]
        citations = [
            {
                "chunk_id": str(c.chunk_id),
                "textbook_title": c.textbook_title,
                "chapter": c.chapter,
                "score": c.normalized_score,
            }
            for c in retrieval_resp.chunks
        ]
        if evidence_outcome in (
            EvidenceOutcome.MISSING,
            EvidenceOutcome.CORPUS_NOT_CONFIGURED,
            EvidenceOutcome.RETRIEVAL_ERROR,
            EvidenceOutcome.CROSS_CURRICULUM_MATCH,
        ):
            return {
                "answer": "This topic was not found in the official curriculum corpus.",
                "evidence_texts": [],
                "retrieved_chunk_ids": retrieved_ids,
                "citations": [],
                "evidence_outcome": evidence_outcome.value,
            }

    model = EduNovaChatModel(explanation_mode=mode)
    context_block = "\n\n".join(evidence_texts) if evidence_texts else ""
    sys_msg = (
        f"You are an educational tutor in {mode} mode. "
        + (f"Use ONLY these curriculum references:\n{context_block}" if context_block else "")
    )
    ai_msg = await model.ainvoke([SystemMessage(content=sys_msg), HumanMessage(content=question)])
    return {
        "answer": str(ai_msg.content or ""),
        "evidence_texts": evidence_texts,
        "retrieved_chunk_ids": retrieved_ids,
        "citations": citations,
        "evidence_outcome": evidence_outcome.value,
    }


def _score_examples(
    examples: List[Dict[str, Any]],
    outputs_by_idx: List[Optional[Dict[str, Any]]],
    errors_by_idx: List[Optional[str]],
) -> Dict[str, Any]:
    case_scores: Dict[str, List[float]] = {}
    failures: List[Dict[str, Any]] = []
    evaluated_count = 0

    for idx, ex in enumerate(examples):
        err = errors_by_idx[idx]
        out = outputs_by_idx[idx]
        if err is not None or out is None:
            failures.append({"case_id": ex["inputs"].get("case_id"), "error": err or "empty_output"})
            continue
        evaluated_count += 1
        run_obj = {"inputs": ex["inputs"], "outputs": out}
        for evaluator in ALL_EVALUATORS:
            res = evaluator(run_obj, ex)
            case_scores.setdefault(res["key"], []).append(float(res["score"]))

    return {
        "dataset_size": len(examples),
        "sample_coverage": evaluated_count,
        "failure_count": len(failures),
        "failures": failures,
        "metrics": {
            key: round(sum(vals) / len(vals), 4) if vals else 0.0
            for key, vals in case_scores.items()
        },
    }


def run_evaluation(
    mode: str = "local",
    limit: Optional[int] = None,
    dataset_name: str = "edunova-eval-suite",
    dataset_kind: str = "generation",
) -> Dict[str, Any]:
    examples = (
        load_rag_examples(limit=limit)
        if dataset_kind == "rag"
        else load_generation_examples(limit=limit)
    )

    if mode == "langsmith":
        sync_dataset_to_langsmith(dataset_name, examples)
        from langsmith.evaluation import evaluate
        from app.observability.langsmith_config import configure_langsmith

        client = configure_langsmith()
        if client is None:
            raise RuntimeError("LANGSMITH_API_KEY and LANGSMITH_TRACING=true are required for --mode langsmith")
        results = evaluate(
            _deterministic_target,
            data=dataset_name,
            evaluators=ALL_EVALUATORS,
            experiment_prefix="edunova-phase6",
            client=client,
            upload_results=True,
        )
        summary: Dict[str, Any] = {
            "mode": mode,
            "dataset": dataset_name,
            "dataset_size": len(examples),
            "experiment": getattr(results, "experiment_name", dataset_name),
        }
    elif mode == "live":
        async def _exec_live() -> tuple[List[Optional[Dict[str, Any]]], List[Optional[str]]]:
            outs: List[Optional[Dict[str, Any]]] = []
            errs: List[Optional[str]] = []
            for ex in examples:
                try:
                    outs.append(await _live_target(ex["inputs"]))
                    errs.append(None)
                except Exception as exc:
                    outs.append(None)
                    errs.append(f"{type(exc).__name__}: {str(exc)[:180]}")
            return outs, errs

        outs, errs = asyncio.run(_exec_live())
        scored = _score_examples(examples, outs, errs)
        summary = {
            "mode": "live",
            "dataset_kind": dataset_kind,
            "case_count": scored["sample_coverage"],
            **scored,
            "limitations": "Live evaluation against configured OpenRouter model and Supabase corpus.",
        }
    else:
        outs = [_deterministic_target(ex["inputs"]) for ex in examples]
        errs = [None for _ in examples]
        scored = _score_examples(examples, outs, errs)
        summary = {
            "mode": "local",
            "dataset_kind": dataset_kind,
            "case_count": scored["sample_coverage"],
            **scored,
            "limitations": (
                "Deterministic local fixture stub (_deterministic_target); does NOT exercise live "
                "LLM generation or Supabase retrieval and does not represent live model quality."
            ),
        }

    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = _RESULTS_DIR / f"langsmith_eval_{mode}_report.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run EduNova LangSmith evaluation suite.")
    parser.add_argument("--mode", choices=("local", "live", "langsmith"), default="local")
    parser.add_argument("--dataset-kind", choices=("generation", "rag"), default="generation")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dataset", default="edunova-eval-suite")
    args = parser.parse_args()
    report = run_evaluation(
        mode=args.mode,
        limit=args.limit,
        dataset_name=args.dataset,
        dataset_kind=args.dataset_kind,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
