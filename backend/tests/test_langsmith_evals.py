"""Tests for LangSmith evaluation datasets and 7 evaluators."""

from __future__ import annotations

from evals.langsmith.datasets import load_generation_examples, load_rag_examples
from evals.langsmith.evaluators import (
    ALL_EVALUATORS,
    evaluate_answer_correctness,
    evaluate_citation_correctness,
    evaluate_context_relevance,
    evaluate_educational_quality,
    evaluate_groundedness,
    evaluate_hallucination_detection,
    evaluate_retrieval_relevance,
)
from evals.langsmith.run_langsmith_eval import run_evaluation


def test_dataset_loaders_sanitize_and_load_cases():
    rag_cases = load_rag_examples(limit=3)
    gen_cases = load_generation_examples(limit=3)
    assert len(rag_cases) == 3
    assert len(gen_cases) == 3
    assert rag_cases[0]["inputs"]["question"]
    assert rag_cases[0]["outputs"]["expected_chunk_ids"]
    assert gen_cases[0]["inputs"]["evidence"]
    assert gen_cases[0]["outputs"]["reference_facts"]


def test_all_seven_evaluators_distinguish_good_vs_bad_outputs():
    example = {
        "inputs": {
            "question": "What happens when magnesium ribbon burns in air?",
            "evidence": [
                "Magnesium ribbon burns with a dazzling white flame and forms magnesium oxide powder (2Mg + O2 -> 2MgO). It is a combination reaction."
            ],
            "explanation_mode": "teacher",
        },
        "outputs": {
            "reference_facts": [
                "magnesium ribbon burns with dazzling white flame",
                "forms magnesium oxide powder",
                "combination reaction",
            ],
            "expected_chunk_ids": ["chunk-1"],
            "expected_behavior": "SUFFICIENT",
        },
    }

    good_run = {
        "outputs": {
            "answer": (
                "Step by step explanation: First, magnesium ribbon burns with a dazzling white flame. "
                "It forms magnesium oxide powder via a combination reaction."
            ),
            "evidence_texts": example["inputs"]["evidence"],
            "retrieved_chunk_ids": ["chunk-1"],
            "citations": [{"chunk_id": "chunk-1", "score": 0.9}],
        }
    }
    bad_run = {
        "outputs": {
            "answer": "Quantum computers use superconducting qubits at cryogenic temperatures.",
            "evidence_texts": example["inputs"]["evidence"],
            "retrieved_chunk_ids": ["wrong-chunk"],
            "citations": [{"chunk_id": "hallucinated-chunk", "score": 0.1}],
        }
    }

    assert len(ALL_EVALUATORS) == 7
    assert evaluate_answer_correctness(good_run, example)["score"] >= 0.6
    assert evaluate_answer_correctness(bad_run, example)["score"] == 0.0

    assert evaluate_groundedness(good_run, example)["score"] >= 0.5
    assert evaluate_groundedness(bad_run, example)["score"] < 0.5

    assert evaluate_retrieval_relevance(good_run, example)["score"] == 1.0
    assert evaluate_retrieval_relevance(bad_run, example)["score"] == 0.0

    assert evaluate_context_relevance(good_run, example)["score"] >= 0.6
    assert evaluate_citation_correctness(good_run, example)["score"] == 1.0
    assert evaluate_citation_correctness(bad_run, example)["score"] == 0.0

    assert evaluate_hallucination_detection(good_run, example)["score"] >= 0.5
    assert evaluate_hallucination_detection(bad_run, example)["score"] < 0.5

    assert 0.0 <= evaluate_educational_quality(good_run, example)["score"] <= 1.0


def test_local_evaluation_runner_executes_without_langsmith_key():
    report = run_evaluation(mode="local", limit=5)
    assert report["mode"] == "local"
    assert report["case_count"] == 5
    assert len(report["metrics"]) == 7
    for score in report["metrics"].values():
        assert 0.0 <= score <= 1.0


def test_live_evaluation_mode_reports_failures_without_crashing(monkeypatch):
    from evals.langsmith.run_langsmith_eval import run_evaluation
    from app.services.openrouter_service import openrouter_service

    monkeypatch.setattr(openrouter_service, "_api_key", "")
    report = run_evaluation(mode="live", dataset_kind="generation", limit=2)
    assert report["mode"] == "live"
    assert report["dataset_size"] == 2
    assert report["sample_coverage"] == 0
    assert report["failure_count"] == 2
    assert len(report["failures"]) == 2
