---
phase: 2
plan: 4
completed_at: 2026-12-08T04:27:30Z
duration_minutes: 8
---

# Summary: Plan 2.4 — ChatService Root Trace & SSE Streaming Lifecycle Instrumentation

## Results
- 2 tasks completed atomically (`341658e`, `70aa34a`)
- All existing routing, domain policy, chat REST, SSE stream, and context propagation tests passed (`27/27` + `13/13` + `8/8`)
- Empirical trace, redaction, concurrency telemetry, and `GeneratorExit` / `asyncio.CancelledError` probes verified cleanly with zero `RuntimeError`

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Instrument `ChatService.send_message` with single root trace and nested pipeline spans | `341658e` | ✅ |
| 2 | Instrument `ChatService.stream_message` with full SSE trace lifecycle and `GeneratorExit` disconnect safety | `70aa34a` | ✅ |

## Deviations Applied
- [Rule 1 - Bug] Plan prose passed `user_id`, `surface`, and `route` directly as kwargs to `safe_trace(...)`, which only accepts `metadata`; built `root_metadata` via `build_trace_metadata(user_id=..., surface=..., route=..., extra=...)` (matching `backend/app/api/routes/retrieve.py`) so `safe_trace` receives standardized pseudonymized metadata without raising `TypeError`.
- [Rule 2 - Missing Critical] Wrapped the inner error-handling `try/except` in `ChatService.stream_message` inside an outer `try ... except (GeneratorExit, asyncio.CancelledError)` so a client disconnect occurring even while yielding an SSE `error` event still sets `client_disconnected=True` and suppresses the `finally:` `done` yield, preventing `RuntimeError: async generator ignored GeneratorExit`. Also guarded `normalized_content` input keys under `CONTENT_KEYS`-covered `"content"` / `"query"` keys so `langsmith_capture_content=False` redacts every raw text field.

## Files Changed
- `backend/app/services/chat_service.py` — Instrumented `ChatService.send_message` and `ChatService.stream_message` with single `"EduNova AI Request"` root traces, nested `ChatService.context_and_memory`, `ChatService.domain_policy`, `ChatService.query_normalization`, `ChatService.context_construction`, and `ChatService.persistence` child spans, `llm_call_telemetry_scope()` isolation, `contextlib.aclosing(...)` wrapping of `openrouter_service.generate_response_stream`, `asyncio.shield` partial DB persistence on disconnect, and `done` suppression on `GeneratorExit` / `asyncio.CancelledError`.

## Verification
- Task 1 `<verify>` SQLite in-memory `ChatService.send_message` probe: ✅ Passed (`OK`)
- `pytest backend/tests/test_chat.py -v`: ✅ `8 passed`
- `pytest backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py -v`: ✅ `27 passed`
- `pytest backend/tests/test_chat.py backend/tests/test_chat_stream.py backend/tests/test_context_propagation.py -v`: ✅ `13 passed`
- Empirical LangSmith root trace, RAG span hierarchy, redaction, `llm_call_telemetry_scope`, `GeneratorExit` (`aclose()`), and `asyncio.CancelledError` probe: ✅ Passed (`SEND_MESSAGE_TRACE_OK`, `STREAM_GENERATOR_EXIT_OK`, `STREAM_CANCELLED_ERROR_OK`, `STREAM_RAG_TRACE_OK`)

## Deferred
- Full end-to-end LangSmith batch HTTP export tests and full backend regression run are covered in Plan `2-5-PLAN.md`.
