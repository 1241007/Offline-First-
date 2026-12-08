"""LangSmith-compatible evaluators reusing EduNova RAG and generation metrics."""

from __future__ import annotations

from typing import Any, Dict, List

from evals.generation.answer_eval_metrics import (
    compute_citation_validity,
    compute_factual_correctness,
    compute_instruction_adherence,
    compute_unsupported_claim_rate,
    evaluate_abstention,
)
from evals.rag.answer_metrics import compute_citation_correctness
from evals.rag.retrieval_metrics import compute_ndcg_at_k, compute_recall_at_k


def _get(obj: Any, attr: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def evaluate_answer_correctness(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    expected = _get(example, "outputs", {}) or {}
    answer = str(outputs.get("answer", "") or "")
    facts = expected.get("reference_facts") or expected.get("expected_facts") or []
    if not facts:
        abst = evaluate_abstention(answer, expected.get("expected_behavior", "MISSING"))
        score = 1.0 if abst.get("abstention_correct") else 0.0
        return {"key": "answer_correctness", "score": score, "comment": "Abstention check"}
    score, matched, missing = compute_factual_correctness(answer, list(facts))
    return {
        "key": "answer_correctness",
        "score": round(float(score), 4),
        "comment": f"matched={len(matched)} missing={len(missing)}",
    }


def evaluate_groundedness(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    inputs = _get(example, "inputs", {}) or {}
    answer = str(outputs.get("answer", "") or "")
    evidence = outputs.get("evidence_texts") or inputs.get("evidence") or []
    if not evidence:
        expected = _get(example, "outputs", {}) or {}
        if expected.get("expected_behavior") == "MISSING":
            abst = evaluate_abstention(answer, "MISSING")
            return {
                "key": "groundedness",
                "score": 1.0 if abst.get("abstention_correct") else 0.0,
                "comment": "No evidence abstention check",
            }
        return {"key": "groundedness", "score": 0.0, "comment": "No evidence provided"}
    unsupp_rate, unsupported = compute_unsupported_claim_rate(answer, [str(e) for e in evidence])
    score = max(0.0, 1.0 - float(unsupp_rate))
    return {
        "key": "groundedness",
        "score": round(score, 4),
        "comment": f"unsupported_sentences={len(unsupported)}",
    }


def evaluate_retrieval_relevance(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    expected = _get(example, "outputs", {}) or {}
    retrieved_ids = [str(cid) for cid in (outputs.get("retrieved_chunk_ids") or [])]
    expected_ids = [str(cid) for cid in (expected.get("expected_chunk_ids") or [])]
    if not expected_ids:
        score = 1.0 if not retrieved_ids else 0.0
        return {"key": "retrieval_relevance", "score": score, "comment": "Empty-corpus expectation"}
    recall = compute_recall_at_k(retrieved_ids, expected_ids, k=5)
    graded = {cid: 1.0 for cid in expected_ids}
    ndcg = compute_ndcg_at_k(retrieved_ids, graded, k=10)
    score = float(recall or 0.0) * 0.5 + float(ndcg or 0.0) * 0.5
    return {
        "key": "retrieval_relevance",
        "score": round(score, 4),
        "comment": f"recall@5={recall} ndcg@10={ndcg}",
    }


def evaluate_context_relevance(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    inputs = _get(example, "inputs", {}) or {}
    expected = _get(example, "outputs", {}) or {}
    evidence = outputs.get("evidence_texts") or inputs.get("evidence") or []
    facts = expected.get("reference_facts") or expected.get("expected_facts") or []
    if not evidence:
        return {
            "key": "context_relevance",
            "score": 1.0 if expected.get("expected_behavior") == "MISSING" else 0.0,
            "comment": "No retrieved context",
        }
    if not facts:
        return {"key": "context_relevance", "score": 1.0, "comment": "Context present"}
    joined = " ".join(str(e) for e in evidence)
    score, _, _ = compute_factual_correctness(joined, list(facts), overlap_threshold=0.4)
    return {"key": "context_relevance", "score": round(float(score), 4), "comment": "Fact-context overlap"}


def evaluate_citation_correctness(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    expected = _get(example, "outputs", {}) or {}
    citations = outputs.get("citations") or []
    retrieved_ids = [str(cid) for cid in (outputs.get("retrieved_chunk_ids") or [])]
    expected_ids = [str(cid) for cid in (expected.get("expected_chunk_ids") or [])]
    cited_ids = [str(c.get("chunk_id")) for c in citations if isinstance(c, dict) and c.get("chunk_id")]

    if not expected_ids and not retrieved_ids:
        score = 1.0 if not cited_ids else 0.0
        return {"key": "citation_correctness", "score": score, "comment": "No citations expected"}

    validity, valid_cnt, total_cnt = compute_citation_validity(
        citations, set(retrieved_ids or expected_ids)
    )
    if expected_ids and retrieved_ids:
        metrics = compute_citation_correctness(cited_ids, retrieved_ids, expected_ids)
        score = (float(metrics.get("citation_validity", 0.0)) + float(metrics.get("citation_precision", 0.0))) / 2.0
    else:
        score = float(validity)
    return {
        "key": "citation_correctness",
        "score": round(score, 4),
        "comment": f"valid={valid_cnt}/{total_cnt}",
    }


def evaluate_hallucination_detection(run: Any, example: Any) -> Dict[str, Any]:
    """Returns 1.0 when zero hallucinated/unsupported claims are detected, 0.0 when fully hallucinated."""
    outputs = _get(run, "outputs", {}) or {}
    inputs = _get(example, "inputs", {}) or {}
    expected = _get(example, "outputs", {}) or {}
    answer = str(outputs.get("answer", "") or "")
    expected_behavior = expected.get("expected_behavior", "SUFFICIENT")
    if expected_behavior == "MISSING":
        abst = evaluate_abstention(answer, "MISSING")
        score = 1.0 if abst.get("abstention_correct") else 0.0
        return {"key": "hallucination_detection", "score": score, "comment": "Abstention hallucination check"}
    evidence = outputs.get("evidence_texts") or inputs.get("evidence") or []
    unsupp_rate, unsupported = compute_unsupported_claim_rate(answer, [str(e) for e in evidence])
    score = max(0.0, 1.0 - float(unsupp_rate))
    return {
        "key": "hallucination_detection",
        "score": round(score, 4),
        "comment": f"hallucination_rate={round(float(unsupp_rate), 4)} flagged={len(unsupported)}",
    }


def evaluate_educational_quality(run: Any, example: Any) -> Dict[str, Any]:
    outputs = _get(run, "outputs", {}) or {}
    inputs = _get(example, "inputs", {}) or {}
    answer = str(outputs.get("answer", "") or "")
    mode = str(inputs.get("explanation_mode", "teacher") or "teacher")
    adherence = compute_instruction_adherence(answer, mode)
    return {
        "key": "educational_quality",
        "score": round(float(adherence.get("adherence_score", 0.0)), 4),
        "comment": f"mode={mode}",
    }


ALL_EVALUATORS: List[Any] = [
    evaluate_answer_correctness,
    evaluate_groundedness,
    evaluate_retrieval_relevance,
    evaluate_context_relevance,
    evaluate_citation_correctness,
    evaluate_hallucination_detection,
    evaluate_educational_quality,
]
