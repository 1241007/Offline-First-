import anyio
import asyncio
import json
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from unittest.mock import patch

from app.models.chat_generation_request import ChatGenerationRequest
from app.models.learner_context_projection import LearnerContextProjection
from app.models.message import Message
from app.services import chat_service as chat_service_module
from app.services.chat_service import ChatService

@pytest.mark.asyncio
async def test_stream_message_sse(client: AsyncClient, db_session):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    # 1. Create a conversation
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    # Mock generator for OpenRouter streaming
    async def mock_stream_tokens(*args, **kwargs):
        yield "Hello"
        yield " "
        yield "world!"

    with patch(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        side_effect=mock_stream_tokens
    ):
        response = await client.post(
            f"/api/v1/chat/conversations/{conv_id}/messages/stream",
            json={
                "content": "Say hello world",
                "explanation_mode": "general",
                "client_message_id": "test-client-msg-123"
            }
        )

    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get("content-type", "")

    # Parse SSE events from response text
    body = response.text
    assert "data: " in body
    assert "metadata" in body
    assert "token" in body
    assert "world!" in body
    assert "done" in body

    # Verify message was saved to database
    conv_resp = await client.get(f"/api/v1/chat/conversations/{conv_id}")
    assert conv_resp.status_code == 200
    detail = conv_resp.json()
    messages = detail["messages"]
    assert len(messages) == 2
    assert messages[0]["content"] == "Say hello world"
    assert len(messages[0]["id"]) == 36  # decoupled stable UUID user_message_id
    assert messages[1]["content"] == "Hello world!"
    assert messages[1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_stream_message_interrupted_persists_partial(client: AsyncClient, db_session):
    """Verifies Stop Generation saves partial output."""
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    async def mock_failing_stream(*args, **kwargs):
        yield "Partial"
        yield " response"
        raise RuntimeError("Client aborted / Stop generation")

    with patch(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        side_effect=mock_failing_stream
    ):
        response = await client.post(
            f"/api/v1/chat/conversations/{conv_id}/messages/stream",
            json={
                "content": "Tell me a story",
                "explanation_mode": "general",
                "client_message_id": "test-interrupted-msg-456",
            }
        )

    assert response.status_code == 200
    body = response.text
    assert "error" in body

    # Check that partial content was saved to DB in finally block
    conv_resp = await client.get(f"/api/v1/chat/conversations/{conv_id}")
    messages = conv_resp.json()["messages"]
    assert len(messages) == 2
    assert messages[1]["content"] == "Partial response"
    assert messages[1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_request_lifetime_primary_skips_tail_polling_and_emits_keepalive(
    client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    monkeypatch.setattr(chat_service_module, "STREAM_KEEPALIVE_SECONDS", 0.05)

    tail_calls = 0
    real_tail = ChatService._tail_generation_events

    async def _spy_tail(self, prep):
        nonlocal tail_calls
        tail_calls += 1
        async for frame in real_tail(self, prep):
            yield frame

    monkeypatch.setattr(ChatService, "_tail_generation_events", _spy_tail)

    async def _delayed_tokens(*args, **kwargs):
        await asyncio.sleep(0.14)
        yield "Delayed "
        yield "answer"

    svc = ChatService(db_session)
    frames: list[str] = []
    with patch(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        side_effect=_delayed_tokens,
    ):
        async for frame in svc.stream_message(
            conversation_id=conv_id,
            user_id="test-user-id",
            content="Test keepalive without polling",
            explanation_mode="general",
            client_message_id="phase5-keepalive-1",
        ):
            frames.append(frame)

    assert tail_calls == 0
    assert any(f == ": keepalive\n\n" for f in frames)
    events = [json.loads(f.replace("data: ", "", 1).strip()) for f in frames if f.startswith("data: ")]
    assert "".join(e.get("content", "") for e in events if e.get("type") == "token") == "Delayed answer"
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_client_disconnect_aclose_persists_partial_and_allows_retry_reclaim(
    client: AsyncClient,
    db_session,
):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    stream_closed = False

    async def _hanging_after_partial(*args, **kwargs):
        nonlocal stream_closed
        try:
            yield "Partial "
            await asyncio.sleep(10.0)
            yield "unreachable"
        finally:
            stream_closed = True

    svc = ChatService(db_session)
    yielded: list[dict] = []
    with patch(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        side_effect=_hanging_after_partial,
    ):
        gen = svc.stream_message(
            conversation_id=conv_id,
            user_id="test-user-id",
            content="Disconnect mid stream",
            explanation_mode="general",
            client_message_id="phase5-disconnect-retry-1",
        )
        try:
            async for frame in gen:
                if frame.startswith("data: "):
                    evt = json.loads(frame.replace("data: ", "", 1).strip())
                    yielded.append(evt)
                    if evt.get("type") == "token":
                        break
        finally:
            # Must clean up background graph/persistence cleanly without raising RuntimeError
            await gen.aclose()

    assert stream_closed is True
    assert not any(e.get("type") == "done" for e in yielded)

    req_row = (
        await db_session.execute(
            select(ChatGenerationRequest).where(
                ChatGenerationRequest.conversation_id == conv_id,
                ChatGenerationRequest.client_message_id == "phase5-disconnect-retry-1",
            )
        )
    ).scalar_one()
    assert req_row.status == "FAILED"
    assert req_row.retryable is True
    assert req_row.lease_owner is None
    assert req_row.lease_expires_at is None
    assert req_row.attempt_count == 1
    assert (req_row.response_metadata or {}).get("error_code") == "CLIENT_DISCONNECTED"

    saved_msgs = (
        await db_session.execute(
            select(Message).where(Message.conversation_id == conv_id).order_by(Message.created_at)
        )
    ).scalars().all()
    assert len(saved_msgs) == 2
    assert saved_msgs[1].role == "assistant"
    assert saved_msgs[1].content == "Partial"

    # Reclaim with the same client_message_id must bump attempt_count and succeed
    async def _recovered_tokens(*args, **kwargs):
        yield "Recovered answer"

    recovered_frames: list[str] = []
    with patch(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        side_effect=_recovered_tokens,
    ):
        async for frame in svc.stream_message(
            conversation_id=conv_id,
            user_id="test-user-id",
            content="Disconnect mid stream",
            explanation_mode="general",
            client_message_id="phase5-disconnect-retry-1",
        ):
            recovered_frames.append(frame)

    recovered_events = [
        json.loads(f.replace("data: ", "", 1).strip())
        for f in recovered_frames
        if f.startswith("data: ")
    ]
    assert recovered_events[-1]["type"] == "done"
    assert recovered_events[-1]["attempt_count"] == 2

    await db_session.refresh(req_row)
    assert req_row.status == "COMPLETED"
    assert req_row.attempt_count == 2
    assert req_row.partial_content == "Recovered answer"


@pytest.mark.asyncio
async def test_outer_task_cancellation_persists_partial_without_leaking_tasks(
    client: AsyncClient,
    db_session,
):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    stream_exited = False
    got_first_token = asyncio.Event()

    async def _stalled_stream(*args, **kwargs):
        nonlocal stream_exited
        try:
            yield "Cancel partial "
            await asyncio.sleep(10.0)
            yield "never"
        finally:
            stream_exited = True

    svc = ChatService(db_session)

    async def _consume() -> None:
        with patch(
            "app.services.chat_service.openrouter_service.generate_response_stream",
            side_effect=_stalled_stream,
        ):
            async for frame in svc.stream_message(
                conversation_id=conv_id,
                user_id="test-user-id",
                content="Cancel task mid stream",
                explanation_mode="general",
                client_message_id="phase5-cancel-task-1",
            ):
                if frame.startswith("data: "):
                    evt = json.loads(frame.replace("data: ", "", 1).strip())
                    if evt.get("type") == "token":
                        got_first_token.set()

    consumer_task = asyncio.create_task(_consume())
    await asyncio.wait_for(got_first_token.wait(), timeout=5.0)
    consumer_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer_task

    assert stream_exited is True
    req_row = (
        await db_session.execute(
            select(ChatGenerationRequest).where(
                ChatGenerationRequest.conversation_id == conv_id,
                ChatGenerationRequest.client_message_id == "phase5-cancel-task-1",
            )
        )
    ).scalar_one()
    assert req_row.status == "FAILED"
    assert req_row.retryable is True
    assert req_row.lease_owner is None
    assert req_row.partial_content == "Cancel partial"

    saved_msgs = (
        await db_session.execute(
            select(Message).where(Message.conversation_id == conv_id).order_by(Message.created_at)
        )
    ).scalars().all()
    assert len(saved_msgs) == 2
    assert saved_msgs[1].content == "Cancel partial"


@pytest.mark.asyncio
async def test_anyio_task_group_cancellation_persists_partial_output(
    client: AsyncClient,
    db_session,
):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    create_resp = await client.post("/api/v1/chat/conversations")
    assert create_resp.status_code == 201
    conv_id = create_resp.json()["id"]

    stream_exited = False
    got_first_token = asyncio.Event()

    async def _stalled_stream(*args, **kwargs):
        nonlocal stream_exited
        try:
            yield "AnyIO partial "
            await asyncio.sleep(10.0)
            yield "never"
        finally:
            stream_exited = True

    svc = ChatService(db_session)

    async def _consume_in_tg() -> None:
        with patch(
            "app.services.chat_service.openrouter_service.generate_response_stream",
            side_effect=_stalled_stream,
        ):
            async for frame in svc.stream_message(
                conversation_id=conv_id,
                user_id="test-user-id",
                content="Cancel AnyIO task group mid stream",
                explanation_mode="general",
                client_message_id="phase5-anyio-cancel-1",
            ):
                if frame.startswith("data: "):
                    evt = json.loads(frame.replace("data: ", "", 1).strip())
                    if evt.get("type") == "token":
                        got_first_token.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(_consume_in_tg)
        await asyncio.wait_for(got_first_token.wait(), timeout=5.0)
        tg.cancel_scope.cancel()

    assert stream_exited is True
    req_row = (
        await db_session.execute(
            select(ChatGenerationRequest).where(
                ChatGenerationRequest.conversation_id == conv_id,
                ChatGenerationRequest.client_message_id == "phase5-anyio-cancel-1",
            )
        )
    ).scalar_one()
    assert req_row.status == "FAILED"
    assert req_row.retryable is True
    assert req_row.lease_owner is None
    assert (req_row.response_metadata or {}).get("error_code") == "CLIENT_DISCONNECTED"
    assert req_row.partial_content == "AnyIO partial"

    saved_msgs = (
        await db_session.execute(
            select(Message).where(Message.conversation_id == conv_id).order_by(Message.created_at)
        )
    ).scalars().all()
    assert len(saved_msgs) == 2
    assert saved_msgs[1].content == "AnyIO partial"
