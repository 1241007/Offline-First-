---
phase: 2
plan: 4
wave: 3
depends_on: ["2-2", "2-3"]
files_modified:
  - backend/app/services/chat_service.py
autonomous: true
gap_closure: false
must_haves:
  truths:
    - "ChatService.send_message and ChatService.stream_message each produce exactly one root LangSmith trace named EduNova AI Request with nested child spans"
    - "ChatService.stream_message handles GeneratorExit and asyncio.CancelledError cleanly by persisting partial text, finalizing the root trace, and suppressing the final done yield so RuntimeError is never raised"
    - "ChatService reads finish_reason, model_used, provider, and usage_metadata from concurrency-safe per-call llm_call_telemetry_scope before falling back to openrouter_service.last_finish_reason"
    - "All SSE event types and JSON schemas (metadata, route, citations, token, error, done) are strictly preserved"
  artifacts:
    - "backend/app/services/chat_service.py"
  key_links:
    - "ChatService wraps OpenRouterService.generate_response_stream in contextlib.aclosing and tracing.llm_call_telemetry_scope"
    - "ChatService nests RoutingService, SupabaseRetrievalService, EmbeddingService, and OpenRouterService under a single EduNova AI Request root trace"
---

# Plan 2.4: ChatService Root Trace & SSE Streaming Lifecycle Instrumentation

## Objective
Instrument `ChatService.send_message` and `ChatService.stream_message` with a single root `"EduNova AI Request"` LangSmith trace per request, nested memory/policy/routing/RAG/context-construction/LLM/persistence spans, `ContextVar`-isolated per-call LLM telemetry, and crash-free `GeneratorExit` / `CancelledError` SSE disconnect handling.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/2/RESEARCH.md`
- `backend/app/observability/tracing.py`
- `backend/app/services/chat_service.py`
- `backend/tests/test_routing_contract.py`
- `backend/tests/test_domain_policy_routing.py`

## Tasks

<task type="auto">
  <name>Instrument ChatService.send_message with single root trace and nested pipeline spans</name>
  <files>backend/app/services/chat_service.py</files>
  <action>
    Update `backend/app/services/chat_service.py`:
    1. Import `asyncio` and `aclosing` from `contextlib`, plus `llm_call_telemetry_scope`, `safe_set_usage_metadata`, `safe_trace`, and `safe_update_run` from `app.observability.tracing`.
    2. Wrap the entire `send_message` execution (`lines 134-246`) inside:
       `async with safe_trace("EduNova AI Request", run_type="chain", inputs={"conversation_id": conversation_id, "user_id": user_id, "content": content, "explanation_mode": explanation_mode}, user_id=user_id, surface="chat_send", route="DIRECT", metadata={"conversation_id": conversation_id, "explanation_mode": explanation_mode}) as root_run:`
       - Wrap `extract_and_save_memories`, `normalize_query`, `get_relevant_memory_context`, and `save_message(user)` in child span `safe_trace("ChatService.context_and_memory", run_type="chain", ...)`, recording `memory_found=bool(memory_context)`.
       - Wrap `domain_policy_service.classify_prompt` in child span `safe_trace("ChatService.domain_policy", run_type="chain", ...)` recording `domain_intent=domain_res.intent.value` and `is_prohibited=domain_res.is_prohibited`. When short-circuited by refusal or clarification, call `safe_update_run(root_run, outputs={"output": assistant_msg.content, "assistant_message_id": assistant_msg.id}, metadata={"route": "DIRECT", "short_circuited": True, "domain_intent": domain_res.intent.value}, end=True)` before returning.
       - Wrap `openrouter_service.generate_response(...)` inside `with llm_call_telemetry_scope() as llm_telemetry:` so the `llm` child run nests under `root_run` and populates `llm_telemetry` concurrently without reading singleton state.
       - Wrap saving assistant message + `_generate_title` + `update_conversation` in child span `safe_trace("ChatService.persistence", run_type="chain", ...)`.
       - Before returning, call `safe_set_usage_metadata(root_run, llm_telemetry.get("usage_metadata"))` and `safe_update_run(root_run, outputs={"output": ai_text, "assistant_message_id": assistant_msg.id}, metadata={"route": "DIRECT", "model_used": llm_telemetry.get("model_used"), "provider": llm_telemetry.get("provider"), "finish_reason": llm_telemetry.get("finish_reason"), "fallback_used": llm_telemetry.get("fallback_used")}, end=True)`.
    AVOID: Altering `HTTPException` error responses (401, 402, 403, 404, 502), module-level imports (`openrouter_service`, `routing_service`, `SupabaseRetrievalService`), or DB persistence semantics.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from unittest.mock import AsyncMock, patch; from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker; from sqlalchemy.ext.compiler import compiles; from sqlalchemy.dialects.postgresql import JSONB; compiles(JSONB, 'sqlite')(lambda t, c, **kw: 'JSON'); import app.models; from app.core.database import Base; from app.services.chat_service import ChatService;\nasync def main():\n  eng = create_async_engine('sqlite+aiosqlite:///:memory:');\n  async with eng.begin() as conn: await conn.run_sync(Base.metadata.create_all)\n  async with async_sessionmaker(eng, expire_on_commit=False)() as db:\n    svc = ChatService(db); conv = await svc.create_conversation('u1');\n    with patch('app.services.chat_service.openrouter_service.generate_response', new=AsyncMock(return_value='Ohm law reply')):\n      u_msg, a_msg = await svc.send_message(conv.id, 'u1', 'What is Ohm law?')\n      assert u_msg.content == 'What is Ohm law?' and a_msg.content == 'Ohm law reply'\n  await eng.dispose()\nasyncio.run(main()); print('OK')"</verify>
  <done>`ChatService.send_message` produces a single root `"EduNova AI Request"` trace with nested context/memory, domain policy, LLM, and persistence spans and redacted payloads.</done>
</task>

<task type="auto">
  <name>Instrument ChatService.stream_message with full SSE trace lifecycle and GeneratorExit disconnect safety</name>
  <files>backend/app/services/chat_service.py</files>
  <action>
    Update `ChatService.stream_message` (`lines 248-518`) in `backend/app/services/chat_service.py`:
    1. Wrap the ENTIRE async generator body (from `get_or_create_conversation` through `finally:`) inside:
       `async with safe_trace("EduNova AI Request", run_type="chain", inputs={"conversation_id": conversation_id, "user_id": user_id, "content": content, "explanation_mode": explanation_mode, "app_mode": app_mode, "board": board, "class_grade": class_grade, "subject": subject, "selected_chapter": selected_chapter}, user_id=user_id, surface="chat_stream", metadata={"conversation_id": conversation_id, "explanation_mode": explanation_mode, "app_mode": app_mode, "board": board, "class_grade": class_grade, "subject": subject}, exceptions_to_handle=(GeneratorExit,)) as root_run:`
    2. Wrap profile resolution, memory extraction/retrieval, `normalize_query`, and saving `user_msg` in a child span `safe_trace("ChatService.context_and_memory", run_type="chain", ...)` (recording `eff_app_mode`, `board=eff_board`, `class_grade=eff_class`, `subject=eff_subject`, `memory_found=bool(memory_context)`).
    3. Initialize stream lifecycle variables (`accumulated_chunks = []`, `stream_interrupted = False`, `client_disconnected = False`, `disconnect_reason = None`, `error_code = None`, `error_summary = None`, `recent = []`, `route_decision = None`, `standalone_query = None`, `evidence_outcome = None`, `citation_count = 0`, `llm_telemetry: dict = {}`, `new_title = None`) BEFORE an inner `try:` that wraps **all SSE yields** — including `yield metadata` (`line 322`), `routing_service.route_query` + `yield route` (`line 349`), domain policy shortcuts, `ChatService.query_normalization` child span (`safe_trace` wrapping `normalize_query(standalone_query)` when RAG runs), RAG retrieval (`SupabaseRetrievalService(self.db).retrieve(...)`), `ChatService.context_construction` child span (`safe_trace` wrapping citation list & `grounded_context` assembly with `evidence_outcome`, `citation_count`, `grounded_context_chars`), and LLM streaming!
    4. Consume `openrouter_service.generate_response_stream(...)` (in both RAG and DIRECT branches) inside `with llm_call_telemetry_scope() as call_slot:` (assigning `llm_telemetry = call_slot`) AND `async with aclosing(openrouter_service.generate_response_stream(...)) as token_stream:` so early stops or disconnects immediately close the inner generator and its `llm` child span!
    5. Handle disconnects and errors cleanly:
       - Keep `OpenRouterPaymentError`, `OpenRouterAuthError`, `OpenRouterRateLimitError`, and `Exception` handlers with exact existing SSE `error` payloads, additionally recording `error_code` and `error_summary`.
       - Add `except (GeneratorExit, asyncio.CancelledError) as cancel_exc:` BEFORE `except Exception as exc:`, setting `stream_interrupted = True`, `client_disconnected = True`, `disconnect_reason = "client_disconnect" if isinstance(cancel_exc, GeneratorExit) else "cancelled"`, and `raise`.
    6. In `finally:`:
       - Persist partial/final `final_text = "".join(accumulated_chunks).strip()` if `user_msg is not None and final_text` (wrapping `save_message` in `asyncio.shield(...)` when `client_disconnected` is True, catching `Exception` safely so teardown never fails).
       - Generate title if `initial_title == "New Conversation" and len(recent) <= 1`: use `clean_fallback_title(content)` when `client_disconnected` is True (avoiding an external LLM call during disconnect teardown); otherwise call `await _generate_title(content)` inside a `ChatService.persistence` child span. Update conversation when `not client_disconnected or final_text`.
       - Resolve `finish_reason` from `"error"` (if `stream_interrupted and not client_disconnected`), `"client_disconnect"` (if `client_disconnected`), or `llm_telemetry.get("finish_reason") or getattr(openrouter_service, "last_finish_reason", "stop")`.
       - Call `safe_set_usage_metadata(root_run, llm_telemetry.get("usage_metadata"))` and `safe_update_run(root_run, outputs={"output": final_text, "assistant_message_id": assistant_id}, metadata={"route": route_decision.value if route_decision else None, "evidence_outcome": evidence_outcome, "citation_count": citation_count, "finish_reason": finish_reason, "truncated": finish_reason in ("length", "error", "client_disconnect") or stream_interrupted, "stream_interrupted": stream_interrupted, "client_disconnected": client_disconnected, "disconnect_reason": disconnect_reason, "partial": bool(client_disconnected or stream_interrupted), "accumulated_chars": len(final_text), "error_code": error_code, "model_used": llm_telemetry.get("model_used"), "provider": llm_telemetry.get("provider"), "fallback_used": llm_telemetry.get("fallback_used")}, error=error_summary if (stream_interrupted and not client_disconnected) else None, end=True)`.
       - **CRITICAL**: Only execute `yield f"data: {json.dumps({'type': 'done', ...})}\n\n"` when `not client_disconnected`! Never `yield` during `GeneratorExit` or `CancelledError`.
    AVOID: Yielding `done` when `client_disconnected` is True (raises `RuntimeError: async generator ignored GeneratorExit`).
    AVOID: Altering SSE JSON keys (`metadata`, `route`, `citations`, `token`, `error`, `done`) or breaking `patch("app.services.chat_service....")` test targets.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py -v</verify>
  <done>`ChatService.stream_message` emits a single root trace with complete nested hierarchy across routing, RAG, context construction, LLM, and persistence; closes cleanly on `GeneratorExit`/`CancelledError` with partial DB save; and passes all routing & domain policy SSE tests.</done>
</task>

## Must-Haves
- [ ] `ChatService.send_message` and `ChatService.stream_message` each create exactly one root `"EduNova AI Request"` trace with nested child spans.
- [ ] `ChatService.stream_message` saves partial output and closes `root_run` cleanly on `aclose()` / `GeneratorExit` / `CancelledError` without raising `RuntimeError`.
- [ ] Per-call `llm_call_telemetry_scope()` provides concurrency-isolated `finish_reason`, `model_used`, `provider`, and `usage_metadata`.
- [ ] Existing SSE event contracts and `ChatService` module-level patch targets remain intact.

## Success Criteria
- [ ] `test_routing_contract.py` and `test_domain_policy_routing.py` pass with 0 failures.
