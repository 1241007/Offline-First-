---
phase: 4
plan: 6
wave: 5
depends_on: ["4-5"]
gap_closure: true
files_modified:
  - .gsd/phases/4/4-6-PLAN.md
  - .gsd/phases/4/4-6-SUMMARY.md
  - .gsd/phases/4/4-VERIFICATION.md
autonomous: true

must_haves:
  truths:
    - "The backend's declared dependency set installs in an isolated Python environment with no pip-check conflicts involving LangChain, LangGraph, or LangSmith."
    - "All Phase 4 regression selectors pass using the isolated environment and existing read-only ONNX model assets."
    - "The initial verifier gap is closed with independent verification evidence and without altering the pre-existing backend dependency pins or shared Python environment."
  artifacts:
    - ".gsd/phases/4/4-6-SUMMARY.md"
    - ".gsd/phases/4/4-VERIFICATION.md"
  key_links:
    - "backend/requirements.txt is the sole dependency input for the isolated verification environment."
    - "The isolated test environment uses the existing E:\\Offline First\\backend\\models\\e5_small_quantized assets read-only."
---

# Plan 4.6: Close LangChain Environment Verification Gap

## Objective

Prove that EduNova's declared backend dependency set is internally compatible without
changing project pins or modifying the shared environment, then rerun the Phase 4 regression
selectors in that clean environment and update the independent verification.

## Context

Load for context:
- `.gsd/phases/4/4-VERIFICATION.md`
- `.gsd/phases/4/4-5-PLAN.md`
- `backend/requirements.txt`
- `backend/tests/test_langgraph_workflows.py`

## Tasks

<task type="auto">
  <name>Establish a clean isolated backend dependency environment</name>
  <files>
    .gsd/phases/4/4-6-PLAN.md
  </files>
  <action>
    Confirm `langchain-community` and `langchain-postgres` are not declared in
    `backend/requirements.txt` and are not imported by the backend application. Create a
    disposable virtual environment outside the repository with system site packages
    disabled; install `backend/requirements.txt` into it, without changing any requirement
    declaration or the shared `backend/.venv`. Add only test-run dependencies absent from
    the backend manifest (currently `jsonschema` for eval collection) when required, and
    document them separately. Run `pip check` in the isolated environment and record the
    actual output. If dependency resolution fails, stop and report the concrete resolver
    conflict instead of loosening existing pins. Pin the already-probed compatibility set
    (`langgraph==1.1.2`, `langgraph-checkpoint==4.0.1`, `langchain-core==1.6.6`,
    `langchain-openai==1.2.1`, and `langsmith==0.7.17`) in the disposable environment,
    because latest-compatible LangSmith changed the LangSmith event shape expected by the
    existing regression tests.
  </action>
  <verify>
    The isolated environment's `python -m pip check` exits 0, and `pip show` confirms the
    installed `langgraph`, `langgraph-checkpoint`, `langchain-core`, `langchain-openai`, and
    `langsmith` versions satisfy `backend/requirements.txt`.
  </verify>
  <done>
    The backend's declared dependency set installs and passes `pip check` without conflicts
    involving required LangChain/LangGraph/LangSmith packages; shared package pins and
    environment are unchanged.
  </done>
</task>

<task type="auto">
  <name>Rerun Phase 4 regressions and close the verification report</name>
  <files>
    .gsd/phases/4/4-6-SUMMARY.md
    .gsd/phases/4/4-VERIFICATION.md
  </files>
  <action>
    Run the three regression selector groups from Plan 4.5 using the clean isolated Python
    executable. Make the existing ONNX model assets available read-only at the path expected
    by the test settings; do not copy, modify, or download model files. Capture actual test
    counts and failures. Update `4-VERIFICATION.md` with the isolated environment evidence,
    retain the original shared-environment `pip check` conflicts as an environment note,
    and change the verdict only if every must-have passes. Create `4-6-SUMMARY.md` recording
    commands/results and deviations. Do not edit application code or Android files.
  </action>
  <verify>
    All three Plan 4.5 regression groups pass in the isolated environment; Android source
    independence remains unchanged; the updated verification report marks the applicable
    must-haves accurately and explains why optional packages present only in the shared
    interpreter do not define EduNova's backend install set.
  </verify>
  <done>
    Phase 4's LangChain dependency verification gap is closed by empirical clean-environment
    install, pip-check, and regression evidence without modifying the shared environment or
    existing direct dependency pins.
  </done>
</task>
