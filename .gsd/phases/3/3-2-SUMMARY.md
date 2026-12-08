---
phase: 3
plan: 2
completed_at: 2026-12-08T06:00:00Z
duration_minutes: 15
---

# Summary: Plan 3.2 — Chat Model Adapter & Standardized Prompt Templates

## Results
- 2/2 tasks completed and committed atomically (`df477eb`, `469bd75`)
- All verifications passed (`test_prompt_construction.py`: `11 passed`; `test_openrouter_service.py` + `test_deterministic_generation.py`: `16 passed`; prompt registry probe `PROMPTS_OK`, model/structured-output probe `MODELS_OK`, LangSmith single-trace & zero-duplicate-span probe `LANGSMITH_E2E_OK`)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Create standardized ChatPromptTemplate registry in `backend/app/ai/prompts.py` | `df477eb` | ✅ |
| 2 | Implement `EduNovaChatModel(BaseChatModel)`, structured output, and `ChatOpenAI` factory in `backend/app/ai/models.py` | `469bd75` | ✅ |

## Deviations Applied
- [Rule 2 - Missing Critical] Added Python 3.11 `typing.TypedDict` compatibility fallback inside `_build_structured_validator` in `backend/app/ai/models.py`: Pydantic `2.9.2` raises `PydanticUserError` on `TypeAdapter(typing.TypedDict)` on Python `< 3.12`, so `models.py` falls back via `convert_to_openai_tool` + `typing_extensions.TypedDict` to validate both `typing.TypedDict` and `typing_extensions.TypedDict` schemas seamlessly.
- [Verification Note] Because this isolated git worktree omits gitignored `.env` and `backend/.venv`, verification commands ran via `E:\Offline First\backend\.venv\Scripts\python.exe` with `PYTHONPATH=backend`, `DATABASE_URL=sqlite+aiosqlite:///:memory:`, and `JWT_SECRET_KEY` set in the test shell environment; no files outside the plan scope were modified.

## Files Changed
- `backend/app/ai/prompts.py` — Exported `SYSTEM_INSTRUCTIONS`, `PASSIVE_EVIDENCE_BOUNDARY_INSTRUCTION`, `ROUTING_SYSTEM_INSTRUCTION`, `build_chat_system_instruction`, `CHAT_PROMPT_TEMPLATE`, `RAG_CHAT_PROMPT_TEMPLATE`, `TITLE_GENERATION_PROMPT`, `ROUTING_PROMPT`, `ADAPTIVE_ASSESSMENT_PROMPT` (escaped JSON braces), `CURRICULUM_BLUEPRINT_PROMPT`, `CURRICULUM_NODE_ENRICHMENT_PROMPT`, `CURRICULUM_REPAIR_PROMPT`, and `messages_to_openrouter_dicts`.
- `backend/app/ai/models.py` — Exported `extract_json_dict`, `extract_json_any`, `EduNovaChatModel(BaseChatModel)` (`_agenerate`, `_generate`, `_astream`, `with_structured_output` supporting Pydantic `BaseModel`, JSON schema `dict`, and `TypedDict` with `include_raw` and `OutputParserException`), and `create_openrouter_chat_openai` (explicit `stream_usage=True`, OpenRouter headers, conditional `extra_body["provider"]` omitted on `openrouter/free` / `*:free`).

## Verification
- Prompt template formatting, role isolation, and `messages_to_openrouter_dicts` probe (`PROMPTS_OK`): ✅ Passed.
- `pytest tests/test_prompt_construction.py -v`: ✅ `11 passed, 1 warning in 2.01s`.
- `EduNovaChatModel` (`None` coercion, sync/async invoke, `with_structured_output` Pydantic/`dict`/`TypedDict`/`include_raw`/`OutputParserException`, `inject_schema_instruction=None`, streaming + `stop` + `UsageMetadata`/`openrouter_usage`, `OpenRouterPaymentError` propagation, `create_openrouter_chat_openai`) probe (`MODELS_OK`): ✅ Passed.
- `pytest tests/test_openrouter_service.py tests/test_deterministic_generation.py -v`: ✅ `16 passed, 1 warning in 11.67s`.
- End-to-end LangSmith recording probe (`CHAT_PROMPT_TEMPLATE | EduNovaChatModel` inside `safe_trace("EduNova AI Request")` with `LANGSMITH_CAPTURE_CONTENT=false`): ✅ Passed (`LANGSMITH_E2E_OK ['EduNova AI Request', 'RunnableSequence', 'ChatPromptTemplate', 'EduNovaChatModel']`, zero duplicate `OpenRouterService.generate_response` spans, zero leaked prompt/answer strings, `usage_metadata.total_tokens == 20`).
