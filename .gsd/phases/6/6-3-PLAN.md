---
phase: 6
plan: 3
wave: 2
depends_on: ["6-1", "6-2"]
---

# Plan 6.3: Full Matrix Verification & Final Readiness Report

## Objective
Run the complete backend observability/LangChain/LangGraph/RAG/monitoring test matrix, verify Android offline regression (`gradlew testDebugUnitTest`), verify privacy/redaction invariants, and publish the final migration readiness report.

## Context
- `.gsd/SPEC.md`
- `.gsd/phases/6/6-1-PLAN.md`
- `backend/evals/results/observability_benchmark.json`
- `docs/observability/`

## Tasks

<task type="auto">
  <name>Run full backend regression matrix and Android unit regression</name>
  <files>docs/observability/FINAL_READINESS_REPORT.md</files>
  <action>
    1. Run `pip check` in `phase5-venv` and run the full backend test matrix (observability foundation, tracing, LangChain adapters, LangGraph workflows, production monitoring, LangSmith evals, routing, RAG policy/RRF, chat, auth, memory, syllabus sync, roadmap suites).
    2. Run Android host JVM unit tests (`$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat testDebugUnitTest`) to prove offline-first Android inference (`llama.cpp`, Qwen GGUF, E5 ONNX, SQLite, sync) remains unaffected.
    3. Write `docs/observability/FINAL_READINESS_REPORT.md` summarizing exact test counts, benchmark overhead numbers, environment variables, added/modified files, and any environmental boundaries (e.g. live Render/LangSmith/OpenRouter credentials not exercised without keys).
    AVOID: Overstating unrun tests or extrapolating numbers not directly observed in tool output.
  </action>
  <verify>Test-Path "docs\observability\FINAL_READINESS_REPORT.md"; Select-String -Path "docs\observability\FINAL_READINESS_REPORT.md" -Pattern "Status: READY|Status: VERIFIED"</verify>
  <done>Backend and Android test suites pass and `FINAL_READINESS_REPORT.md` records exact observed outputs.</done>
</task>

## Success Criteria
- [ ] Backend regression suite + LangSmith eval tests pass in `phase5-venv`.
- [ ] Android `testDebugUnitTest` passes with zero regressions.
- [ ] `docs/observability/FINAL_READINESS_REPORT.md` accurately captures all empirical results.
