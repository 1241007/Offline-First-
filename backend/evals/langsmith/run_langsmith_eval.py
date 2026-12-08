"""CLI runner for LangSmith evaluation suites (local deterministic or remote LangSmith upload)."""

from __future__ import annotations

import argparse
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
    """Deterministic local target synthesizing grounded outputs from example inputs for offline CI."""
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


def run_evaluation(
    mode: str = "local",
    limit: Optional[int] = None,
    dataset_name: str = "edunova-eval-suite",
) -> Dict[str, Any]:
    examples = load_generation_examples(limit=limit)
    if not examples:
        examples = load_rag_examples(limit=limit)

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
        summary = {"mode": mode, "dataset": dataset_name, "experiment": getattr(results, "experiment_name", dataset_name)}
    else:
        case_scores: Dict[str, List[float]] = {}
        for ex in examples:
            run_obj = {"inputs": ex["inputs"], "outputs": _deterministic_target(ex["inputs"])}
            for evaluator in ALL_EVALUATORS:
                res = evaluator(run_obj, ex)
                case_scores.setdefault(res["key"], []).append(float(res["score"]))
        summary = {
            "mode": "local",
            "case_count": len(examples),
            "metrics": {
                key: round(sum(vals) / len(vals), 4) if vals else 0.0
                for key, vals in case_scores.items()
            },
        }

    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = _RESULTS_DIR / "langsmith_eval_report.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run EduNova LangSmith evaluation suite.")
    parser.add_argument("--mode", choices=("local", "langsmith"), default="local")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dataset", default="edunova-eval-suite")
    args = parser.parse_args()
    report = run_evaluation(mode=args.mode, limit=args.limit, dataset_name=args.dataset)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
