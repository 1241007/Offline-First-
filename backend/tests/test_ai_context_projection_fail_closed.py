"""Phase 3 fail-closed tests for AI learner context projections, boundaries, and propagation."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool

from app.contracts.events import (
    DomainEventEnvelope,
    EventType,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
    LearnerProfileUpdatedPayload,
)
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models.chat_generation_request import ChatGenerationRequest
from app.models.conversation import Conversation
from app.models.course import Course, CourseCategory, CourseModule, Lesson
from app.models.learner_context_projection import LearnerContextProjection
from app.models.memory import UserMemory
from app.models.message import Message
from app.models.profile import UserProfile
from app.models.syllabus import SyllabusChunk, SyllabusDocument
from app.services.ai_event_consumer import handle_ai_event
from scripts.backfill_ai_context_projections import backfill_ai_context_projections


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


async def _new_sqlite_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_sample_syllabus(db) -> None:
    doc10 = SyllabusDocument(
        id="doc-p3-10",
        title="CBSE Class 10 Science Curriculum 2026-27",
        board="CBSE",
        class_grade="10",
        subject="Science",
        language="en",
        source_url="https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf",
        corpus_version="1.0",
        ingestion_status="completed",
        chunk_count=1,
    )
    doc12 = SyllabusDocument(
        id="doc-p3-12",
        title="CBSE Class 12 Physics Curriculum 2026-27",
        board="CBSE",
        class_grade="12",
        subject="Physics",
        language="en",
        source_url="https://cbseacademic.nic.in/curriculum_2026/sr_physics.pdf",
        corpus_version="1.0",
        ingestion_status="completed",
        chunk_count=1,
    )
    c10 = SyllabusChunk(
        id="chunk-p3-10",
        document_id=doc10.id,
        board="CBSE",
        class_grade="10",
        subject="Science",
        chapter="Chapter 1",
        content="Official CBSE Class 10 Science curriculum content on chemical reactions.",
        content_hash="hash-p3-10",
        corpus_version="1.0",
    )
    c12 = SyllabusChunk(
        id="chunk-p3-12",
        document_id=doc12.id,
        board="CBSE",
        class_grade="12",
        subject="Physics",
        chapter="Chapter 1",
        content="Official CBSE Class 12 Physics electrostatics content.",
        content_hash="hash-p3-12",
        corpus_version="1.0",
    )
    db.add_all([doc10, doc12, c10, c12])
    await db.commit()


def _install_mock_learning_http(
    monkeypatch: pytest.MonkeyPatch,
    *,
    responder,
) -> None:
    """Route LearnerContextResolver httpx requests through a deterministic responder."""
    monkeypatch.setattr(
        settings,
        "learning_service_internal_url",
        "http://learning-internal.test",
    )
    monkeypatch.setattr(settings, "internal_service_token", "test-internal-token")

    original_async_client = httpx.AsyncClient

    class _MockTransportClient:
        def __init__(self, *args, **kwargs):
            self._kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url: str, headers: Dict[str, str] | None = None, **kwargs):
            return await responder(url, headers or {})

    # Keep callable attribute for normal non-patched callers if any inspect it.
    assert original_async_client is not None
    monkeypatch.setattr(
        "app.services.learner_context_resolver.httpx.AsyncClient",
        _MockTransportClient,
    )


@pytest.mark.asyncio
async def test_ai_inbox_monotonic_context_version_and_idempotency():
    engine, factory = await _new_sqlite_factory()
    user_id = f"user-mono-{uuid.uuid4()}"
    try:
        async with factory() as db:
            env_v1 = DomainEventEnvelope(
                event_id="evt-v1",
                event_type=EventType.LEARNER_PROFILE_UPDATED,
                aggregate_id=user_id,
                payload=LearnerProfileUpdatedPayload(
                    user_id=user_id,
                    context_version=1,
                    education_mode="general",
                    preferred_language="en",
                ),
            ).model_dump(mode="json")
            assert await handle_ai_event(db, env_v1) is True

            # Duplicate event_id must be ignored idempotently
            assert await handle_ai_event(db, env_v1) is False

            # Newer version v3 updates projection
            env_v3 = DomainEventEnvelope(
                event_id="evt-v3",
                event_type=EventType.LEARNER_PROFILE_UPDATED,
                aggregate_id=user_id,
                payload=LearnerProfileUpdatedPayload(
                    user_id=user_id,
                    context_version=3,
                    education_mode="school",
                    board="CBSE",
                    class_grade="10",
                    subject="Science",
                    preferred_language="hi",
                ),
            ).model_dump(mode="json")
            assert await handle_ai_event(db, env_v3) is True

            # Stale out-of-order v2 event (distinct event_id) MUST NOT overwrite v3
            env_v2 = DomainEventEnvelope(
                event_id="evt-v2-stale",
                event_type=EventType.LEARNER_PROFILE_UPDATED,
                aggregate_id=user_id,
                payload=LearnerProfileUpdatedPayload(
                    user_id=user_id,
                    context_version=2,
                    education_mode="school",
                    board="ICSE",
                    class_grade="12",
                    subject="Physics",
                    preferred_language="en",
                ),
            ).model_dump(mode="json")
            assert await handle_ai_event(db, env_v2) is True

            proj = await db.scalar(
                select(LearnerContextProjection).where(
                    LearnerContextProjection.user_id == user_id
                )
            )
            assert proj is not None
            assert proj.context_version == 3
            assert proj.board == "CBSE"
            assert proj.class_grade == "10"
            assert proj.subject == "Science"
            assert proj.preferred_language == "hi"
            assert proj.account_status == "active"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_backfill_ai_context_projections_is_idempotent_and_monotonic():
    learning_engine, learning_factory = await _new_sqlite_factory()
    ai_engine, ai_factory = await _new_sqlite_factory()
    try:
        async with learning_factory() as l_db, ai_factory() as a_db:
            l_db.add_all(
                [
                    UserProfile(
                        id=str(uuid.uuid4()),
                        user_id="user-newer-live",
                        full_name="Live Newer User",
                        email="newer@test.edu",
                        level="Grade 9",
                        education_mode="school",
                        board="ICSE",
                        class_grade="9",
                        subject="Math",
                        preferred_language="en",
                        context_version=2,
                        account_status="active",
                    ),
                    UserProfile(
                        id=str(uuid.uuid4()),
                        user_id="user-missing-in-ai",
                        full_name="Missing AI User",
                        email="missing@test.edu",
                        level="Grade 10",
                        education_mode="school",
                        board="CBSE",
                        class_grade="10",
                        subject="Science",
                        preferred_language="hi",
                        context_version=4,
                        account_status="active",
                    ),
                    UserProfile(
                        id=str(uuid.uuid4()),
                        user_id="user-deleted-in-ai",
                        full_name="Deleted AI User",
                        email="deleted@test.edu",
                        level="Grade 10",
                        education_mode="general",
                        context_version=3,
                        account_status="active",
                    ),
                ]
            )
            await l_db.commit()

            # Pre-seed newer live projection for user-newer-live (version=5)
            a_db.add(
                LearnerContextProjection(
                    user_id="user-newer-live",
                    context_version=5,
                    education_mode="school",
                    board="CBSE",
                    class_grade="10",
                    subject="Physics",
                    preferred_language="en",
                    account_status="active",
                )
            )
            await a_db.commit()

            # Deliver deletion tombstone for user-deleted-in-ai to AI inbox
            del_env = DomainEventEnvelope(
                event_id="evt-del-backfill",
                event_type=EventType.IDENTITY_USER_DELETED,
                aggregate_id="user-deleted-in-ai",
                payload=IdentityUserDeletedPayload(user_id="user-deleted-in-ai"),
            ).model_dump(mode="json")
            await handle_ai_event(a_db, del_env)

            # First backfill run
            stats1 = await backfill_ai_context_projections(l_db, a_db)
            assert stats1["scanned"] == 3
            assert stats1["upserted"] == 1  # only user-missing-in-ai
            assert stats1["skipped_stale_or_deleted"] == 2

            # Verify newer live projection NOT overwritten
            live_proj = await a_db.scalar(
                select(LearnerContextProjection).where(
                    LearnerContextProjection.user_id == "user-newer-live"
                )
            )
            assert live_proj is not None
            assert live_proj.context_version == 5
            assert live_proj.board == "CBSE"

            # Verify missing user backfilled accurately
            added_proj = await a_db.scalar(
                select(LearnerContextProjection).where(
                    LearnerContextProjection.user_id == "user-missing-in-ai"
                )
            )
            assert added_proj is not None
            assert added_proj.context_version == 4
            assert added_proj.board == "CBSE"
            assert added_proj.preferred_language == "hi"

            # Verify deleted user NOT resurrected
            deleted_proj = await a_db.scalar(
                select(LearnerContextProjection).where(
                    LearnerContextProjection.user_id == "user-deleted-in-ai"
                )
            )
            assert deleted_proj is None

            # Second backfill run is completely idempotent
            stats2 = await backfill_ai_context_projections(l_db, a_db)
            assert stats2["scanned"] == 3
            assert stats2["upserted"] == 0
            assert stats2["skipped_stale_or_deleted"] == 3
    finally:
        await learning_engine.dispose()
        await ai_engine.dispose()


@pytest.mark.asyncio
async def test_fail_closed_responses_across_syllabus_retrieve_and_chat_stream(
    monkeypatch: pytest.MonkeyPatch,
):
    engine, factory = await _new_sqlite_factory()
    try:
        async with factory() as db:
            await _seed_sample_syllabus(db)

            user_disabled = "user-p3-disabled"
            user_pending = "user-p3-pending"
            user_unavail = "user-p3-unavail"
            user_unconfigured = "user-p3-no-url"
            user_lazy = "user-p3-lazy"

            db.add(
                LearnerContextProjection(
                    user_id=user_disabled,
                    context_version=2,
                    education_mode="school",
                    board="CBSE",
                    class_grade="10",
                    subject="Science",
                    preferred_language="en",
                    account_status="disabled",
                )
            )
            for uid in (user_disabled, user_pending, user_unavail, user_unconfigured, user_lazy):
                db.add(Conversation(id=f"conv-{uid}", user_id=uid, title="Conv"))
            await db.commit()

            async def _override_get_db():
                yield db

            app.dependency_overrides[get_db] = _override_get_db

            async def _exercise_all_endpoints(token: str, conv_id: str, expected_status: int, expected_code: str):
                headers = {"Authorization": f"Bearer {token}"}
                transport = ASGITransport(app=app)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    r_packs = await client.get("/api/v1/syllabus/packs", headers=headers)
                    assert r_packs.status_code == expected_status
                    assert r_packs.json()["code"] == expected_code

                    r_man = await client.get(
                        "/api/v1/syllabus/packs/cbse-10-science/manifest",
                        headers=headers,
                    )
                    assert r_man.status_code == expected_status
                    assert r_man.json()["code"] == expected_code

                    r_chunks = await client.get(
                        "/api/v1/syllabus/packs/cbse-10-science/chunks",
                        headers=headers,
                    )
                    assert r_chunks.status_code == expected_status
                    assert r_chunks.json()["code"] == expected_code

                    r_ret = await client.post(
                        "/api/v1/retrieve",
                        headers=headers,
                        json={"query": "chemical reactions", "context": {"app_mode": "student"}},
                    )
                    assert r_ret.status_code == expected_status
                    assert r_ret.json()["code"] == expected_code

                    r_stream = await client.post(
                        f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                        headers=headers,
                        json={
                            "content": "Explain chemical reactions",
                            "client_message_id": f"cid-{uuid.uuid4()}",
                        },
                    )
                    assert r_stream.status_code == expected_status
                    assert r_stream.json()["code"] == expected_code

            # 1. Disabled user -> 403 ACCOUNT_DISABLED everywhere (plus chat/memory)
            tok_disabled = create_access_token(user_id=user_disabled, email="d@test.edu")
            await _exercise_all_endpoints(
                tok_disabled, f"conv-{user_disabled}", 403, "ACCOUNT_DISABLED"
            )
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                h_dis = {"Authorization": f"Bearer {tok_disabled}"}
                assert (await client.get("/api/v1/memory", headers=h_dis)).status_code == 403
                assert (await client.get("/api/v1/chat/conversations", headers=h_dis)).status_code == 403
                assert (
                    await client.post(
                        f"/api/v1/chat/conversations/conv-{user_disabled}/messages",
                        headers=h_dis,
                        json={"content": "hi", "explanation_mode": "general"},
                    )
                ).status_code == 403

            # 2. Missing Learning URL + missing projection -> 503 LEARNER_CONTEXT_UNAVAILABLE
            monkeypatch.setattr(settings, "learning_service_internal_url", None)
            tok_unconf = create_access_token(user_id=user_unconfigured, email="u@test.edu")
            await _exercise_all_endpoints(
                tok_unconf, f"conv-{user_unconfigured}", 503, "LEARNER_CONTEXT_UNAVAILABLE"
            )

            # 3. Learning HTTP returns 202 PROFILE_PROVISIONING -> 409 PROFILE_CONTEXT_PENDING
            async def _pending_responder(url: str, headers: Dict[str, str]):
                assert "X-Internal-Service-Token" in headers
                return httpx.Response(
                    202,
                    json={"code": "PROFILE_PROVISIONING", "message": "pending"},
                )

            _install_mock_learning_http(monkeypatch, responder=_pending_responder)
            tok_pending = create_access_token(user_id=user_pending, email="p@test.edu")
            await _exercise_all_endpoints(
                tok_pending, f"conv-{user_pending}", 409, "PROFILE_CONTEXT_PENDING"
            )

            # 4. Learning HTTP timeout / 5xx -> 503 LEARNER_CONTEXT_UNAVAILABLE
            async def _timeout_responder(url: str, headers: Dict[str, str]):
                raise httpx.ReadTimeout("simulated learning timeout")

            _install_mock_learning_http(monkeypatch, responder=_timeout_responder)
            tok_unavail = create_access_token(user_id=user_unavail, email="t@test.edu")
            await _exercise_all_endpoints(
                tok_unavail, f"conv-{user_unavail}", 503, "LEARNER_CONTEXT_UNAVAILABLE"
            )

            async def _error_500_responder(url: str, headers: Dict[str, str]):
                return httpx.Response(500, json={"detail": "internal error"})

            _install_mock_learning_http(monkeypatch, responder=_error_500_responder)
            await _exercise_all_endpoints(
                tok_unavail, f"conv-{user_unavail}", 503, "LEARNER_CONTEXT_UNAVAILABLE"
            )

            # 5. Learning HTTP returns 200 -> caches projection locally, enforces CBSE Class 10
            async def _active_responder(url: str, headers: Dict[str, str]):
                return httpx.Response(
                    200,
                    json={
                        "user_id": user_lazy,
                        "context_version": 2,
                        "education_mode": "school",
                        "board": "CBSE",
                        "class_grade": "10",
                        "subject": "Science",
                        "preferred_language": "en",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                )

            _install_mock_learning_http(monkeypatch, responder=_active_responder)
            tok_lazy = create_access_token(user_id=user_lazy, email="lazy@test.edu")
            h_lazy = {"Authorization": f"Bearer {tok_lazy}"}
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r_packs = await client.get("/api/v1/syllabus/packs", headers=h_lazy)
                assert r_packs.status_code == 200
                pack_ids = [p["pack_id"] for p in r_packs.json()["packs"]]
                assert pack_ids == ["cbse-10-science"]

                # Unauthorized pack still returns 403 even after hydration
                r_forbid = await client.get(
                    "/api/v1/syllabus/packs/cbse-12-physics/manifest",
                    headers=h_lazy,
                )
                assert r_forbid.status_code == 403

            # Cached projection survives subsequent Learning outage without HTTP hop
            _install_mock_learning_http(monkeypatch, responder=_timeout_responder)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r_packs_cached = await client.get("/api/v1/syllabus/packs", headers=h_lazy)
                assert r_packs_cached.status_code == 200
                assert [p["pack_id"] for p in r_packs_cached.json()["packs"]] == ["cbse-10-science"]
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_identity_disabled_and_deleted_purge_ai_state_via_internal_delivery(
    monkeypatch: pytest.MonkeyPatch,
):
    engine, factory = await _new_sqlite_factory()
    target_user = f"user-del-{uuid.uuid4()}"
    bystander_user = f"user-keep-{uuid.uuid4()}"
    monkeypatch.setattr(settings, "internal_service_token", "test-internal-token")
    monkeypatch.setattr(settings, "learning_service_internal_url", None)

    try:
        async with factory() as db:
            await _seed_sample_syllabus(db)
            db.add_all(
                [
                    LearnerContextProjection(
                        user_id=target_user,
                        context_version=2,
                        education_mode="school",
                        board="CBSE",
                        class_grade="10",
                        subject="Science",
                        preferred_language="en",
                        account_status="active",
                    ),
                    LearnerContextProjection(
                        user_id=bystander_user,
                        context_version=1,
                        education_mode="general",
                        preferred_language="en",
                        account_status="active",
                    ),
                    Conversation(id="conv-target", user_id=target_user, title="Target Conv"),
                    Conversation(id="conv-keep", user_id=bystander_user, title="Keep Conv"),
                    Message(
                        id="msg-target",
                        conversation_id="conv-target",
                        role="user",
                        content="Target question",
                    ),
                    Message(
                        id="msg-keep",
                        conversation_id="conv-keep",
                        role="user",
                        content="Bystander question",
                    ),
                    UserMemory(
                        id="mem-target",
                        user_id=target_user,
                        category="GOAL",
                        content="Target memory",
                    ),
                    UserMemory(
                        id="mem-keep",
                        user_id=bystander_user,
                        category="GOAL",
                        content="Bystander memory",
                    ),
                    ChatGenerationRequest(
                        id="gen-target",
                        user_id=target_user,
                        conversation_id="conv-target",
                        client_message_id="cmsg-target",
                        user_message_id="msg-target",
                        assistant_message_id="amsg-target",
                        request_fingerprint="fp-target",
                        status="COMPLETED",
                    ),
                    ChatGenerationRequest(
                        id="gen-keep",
                        user_id=bystander_user,
                        conversation_id="conv-keep",
                        client_message_id="cmsg-keep",
                        user_message_id="msg-keep",
                        assistant_message_id="amsg-keep",
                        request_fingerprint="fp-keep",
                        status="COMPLETED",
                    ),
                ]
            )
            await db.commit()

            async def _override_get_db():
                yield db

            app.dependency_overrides[get_db] = _override_get_db
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                internal_headers = {"X-Internal-Service-Token": "test-internal-token"}
                tok_target = create_access_token(user_id=target_user, email="del@test.edu")
                user_headers = {"Authorization": f"Bearer {tok_target}"}

                # 1. Disable account -> marks projection disabled, blocks endpoints
                dis_env = DomainEventEnvelope(
                    event_id="evt-disable-1",
                    event_type=EventType.IDENTITY_USER_DISABLED,
                    aggregate_id=target_user,
                    payload=IdentityUserDisabledPayload(user_id=target_user, reason="suspension"),
                ).model_dump(mode="json")
                r_dis = await client.post(
                    "/internal/v1/events/deliver",
                    headers=internal_headers,
                    json={"target_domain": "ai", "envelope": dis_env},
                )
                assert r_dis.status_code == 200
                assert r_dis.json()["processed"] is True

                assert (await client.get("/api/v1/syllabus/packs", headers=user_headers)).status_code == 403
                assert (await client.get("/api/v1/memory", headers=user_headers)).status_code == 403

                # 2. Delete account -> purges all AI PII + clears projection row
                del_env = DomainEventEnvelope(
                    event_id="evt-delete-1",
                    event_type=EventType.IDENTITY_USER_DELETED,
                    aggregate_id=target_user,
                    payload=IdentityUserDeletedPayload(user_id=target_user),
                ).model_dump(mode="json")
                r_del = await client.post(
                    "/internal/v1/events/deliver",
                    headers=internal_headers,
                    json={"target_domain": "ai", "envelope": del_env},
                )
                assert r_del.status_code == 200
                assert r_del.json()["processed"] is True

                # Target user rows completely deleted
                assert (
                    await db.scalar(
                        select(func.count(Conversation.id)).where(Conversation.user_id == target_user)
                    )
                ) == 0
                assert (
                    await db.scalar(
                        select(func.count(Message.id)).where(Message.conversation_id == "conv-target")
                    )
                ) == 0
                assert (
                    await db.scalar(
                        select(func.count(UserMemory.id)).where(UserMemory.user_id == target_user)
                    )
                ) == 0
                assert (
                    await db.scalar(
                        select(func.count(ChatGenerationRequest.id)).where(
                            ChatGenerationRequest.user_id == target_user
                        )
                    )
                ) == 0
                assert (
                    await db.scalar(
                        select(func.count(LearnerContextProjection.user_id)).where(
                            LearnerContextProjection.user_id == target_user
                        )
                    )
                ) == 0

                # Bystander user data strictly untouched
                assert (
                    await db.scalar(
                        select(func.count(Conversation.id)).where(Conversation.user_id == bystander_user)
                    )
                ) == 1
                assert (
                    await db.scalar(
                        select(func.count(Message.id)).where(Message.conversation_id == "conv-keep")
                    )
                ) == 1
                assert (
                    await db.scalar(
                        select(func.count(UserMemory.id)).where(UserMemory.user_id == bystander_user)
                    )
                ) == 1
                assert (
                    await db.scalar(
                        select(func.count(ChatGenerationRequest.id)).where(
                            ChatGenerationRequest.user_id == bystander_user
                        )
                    )
                ) == 1
                assert (
                    await db.scalar(
                        select(func.count(LearnerContextProjection.user_id)).where(
                            LearnerContextProjection.user_id == bystander_user
                        )
                    )
                ) == 1

                # Late out-of-order LEARNER_PROFILE_UPDATED cannot resurrect deleted user
                late_env = DomainEventEnvelope(
                    event_id="evt-late-prof-1",
                    event_type=EventType.LEARNER_PROFILE_UPDATED,
                    aggregate_id=target_user,
                    payload=LearnerProfileUpdatedPayload(
                        user_id=target_user,
                        context_version=99,
                        education_mode="school",
                        board="CBSE",
                        class_grade="10",
                        subject="Science",
                        preferred_language="en",
                    ),
                ).model_dump(mode="json")
                await client.post(
                    "/internal/v1/events/deliver",
                    headers=internal_headers,
                    json={"target_domain": "ai", "envelope": late_env},
                )
                assert (
                    await db.scalar(
                        select(func.count(LearnerContextProjection.user_id)).where(
                            LearnerContextProjection.user_id == target_user
                        )
                    )
                ) == 0

                # Unexpired token belonging to deleted user still fails closed with 403 ACCOUNT_DISABLED
                r_packs = await client.get("/api/v1/syllabus/packs", headers=user_headers)
                assert r_packs.status_code == 403
                assert r_packs.json()["code"] == "ACCOUNT_DISABLED"
                r_ret = await client.post(
                    "/api/v1/retrieve",
                    headers=user_headers,
                    json={"query": "anything", "context": {"app_mode": "student"}},
                )
                assert r_ret.status_code == 403
                assert r_ret.json()["code"] == "ACCOUNT_DISABLED"
                r_mem = await client.get("/api/v1/memory", headers=user_headers)
                assert r_mem.status_code == 403
                assert r_mem.json()["code"] == "ACCOUNT_DISABLED"
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_learning_courses_save_and_progress_reject_disabled_user():
    engine, factory = await _new_sqlite_factory()
    user_disabled = f"learner-dis-{uuid.uuid4()}"
    try:
        async with factory() as db:
            cat = CourseCategory(id="cat-dis", name="CS", slug="cs-dis")
            course = Course(
                id="course-dis",
                name="Python 101",
                slug="python-101-dis",
                description="Intro",
                icon="code",
                category_id="cat-dis",
                level="Beginner",
                duration_hours=5,
            )
        mod = CourseModule(
            id="mod-dis",
            course_id="course-dis",
            title="Basics",
            display_order=1,
        )
        lesson = Lesson(
            id="lesson-dis",
            module_id="mod-dis",
            title="Variables",
            content_type="article",
            duration_minutes=10,
            display_order=1,
        )
        profile = UserProfile(
            id=str(uuid.uuid4()),
            user_id=user_disabled,
            full_name="Disabled Learner",
            email="disabled-learner@test.edu",
            level="Beginner",
            education_mode="general",
            account_status="disabled",
        )
        db.add_all([cat, course, mod, lesson, profile])
        await db.commit()

        async def _override_get_db():
            yield db

        app.dependency_overrides[get_db] = _override_get_db
        headers = {
            "Authorization": f"Bearer {create_access_token(user_id=user_disabled, email=profile.email)}"
        }
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for method, url in (
                ("GET", "/api/v1/courses/saved"),
                ("POST", "/api/v1/courses/course-dis/save"),
                ("DELETE", "/api/v1/courses/course-dis/save"),
                ("GET", "/api/v1/learning/courses/in-progress"),
                ("GET", "/api/v1/learning/courses/completed"),
                ("POST", "/api/v1/learning/courses/course-dis/enroll"),
                ("POST", "/api/v1/learning/lessons/lesson-dis/complete"),
            ):
                resp = await client.request(method, url, headers=headers)
                assert resp.status_code == 403, f"Expected 403 on {method} {url}, got {resp.status_code}"
                assert resp.json()["code"] == "ACCOUNT_DISABLED"
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
