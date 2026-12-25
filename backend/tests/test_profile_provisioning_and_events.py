"""Phase 2 tests: 202 PROFILE_PROVISIONING, idempotent Learning inbox consumer, events, and /internal/v1/learners APIs."""

from __future__ import annotations

from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.rate_limit import limiter
from app.core.security import create_access_token
from app.main import app
from app.models.course import Course, CourseCategory, CourseModule, Lesson
from app.models.outbox import InboxEvent, OutboxEvent
from app.models.profile import UserProfile
from app.models.user import User


@pytest.fixture(autouse=True)
def _disable_limiter():
    limiter.enabled = False
    yield
    limiter.enabled = True


@pytest_asyncio.fixture
async def isolated_db() -> AsyncSession:
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False)
    async with factory() as session:
        yield session
    await eng.dispose()


@pytest.mark.asyncio
async def test_profile_202_pending_then_outbox_sweep_provisions_idempotently(
    isolated_db: AsyncSession,
):
    db_session = isolated_db
    async def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    internal_token = settings.get_internal_service_token()
    assert internal_token is not None

    try:
        with patch.object(settings, "outbox_inline_dispatch", False):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "fullName": "Ishaan Rao",
                        "email": "ishaan_202@example.com",
                        "mobile": "+919111222333",
                        "password": "Password123!",
                    },
                )
                assert reg.status_code == 201
                user_id = reg.json()["user"]["id"]
                token = reg.json()["accessToken"]

                # Before outbox delivery completes: GET /api/v1/profile returns 202 PROFILE_PROVISIONING
                pending_resp = await client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert pending_resp.status_code == 202
                assert pending_resp.headers.get("Retry-After") == "1"
                pending_body = pending_resp.json()
                assert pending_body["code"] == "PROFILE_PROVISIONING"
                assert pending_body["retryAfterSeconds"] == 1

                # Internal curriculum-context also returns 202 when pending (never permissive default)
                unauth_internal = await client.get(
                    f"/internal/v1/learners/{user_id}/curriculum-context"
                )
                assert unauth_internal.status_code == 403

                ctx_pending = await client.get(
                    f"/internal/v1/learners/{user_id}/curriculum-context",
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert ctx_pending.status_code == 202
                assert ctx_pending.json()["code"] == "PROFILE_PROVISIONING"

                # Run outbox sweep to deliver IDENTITY_USER_CREATED -> Learning inbox
                sweep_resp = await client.post(
                    "/internal/v1/outbox/sweep",
                    json={"domain": "auth", "limit": 50},
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert sweep_resp.status_code == 200
                assert sweep_resp.json()["published"] >= 1

                # Re-delivering the exact same envelope is idempotent (duplicate=True)
                outbox_created = await db_session.scalar(
                    select(OutboxEvent).where(
                        OutboxEvent.aggregate_id == user_id,
                        OutboxEvent.event_type == "IDENTITY_USER_CREATED",
                    )
                )
                assert outbox_created is not None and outbox_created.status == "PUBLISHED"

                dup_resp = await client.post(
                    "/internal/v1/events/deliver",
                    json={
                        "target_domain": "learning",
                        "envelope": outbox_created.payload_json,
                    },
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert dup_resp.status_code == 200
                assert dup_resp.json()["processed"] is False
                assert dup_resp.json()["duplicate"] is True

                # GET /api/v1/profile now succeeds with HTTP 200
                ready_resp = await client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert ready_resp.status_code == 200
                assert ready_resp.json()["fullName"] == "Ishaan Rao"
                assert ready_resp.json()["educationMode"] == "general"

                # Provisioning emitted LEARNER_PROFILE_UPDATED v1 atomically
                prof_updated_evt = await db_session.scalar(
                    select(OutboxEvent).where(
                        OutboxEvent.aggregate_id == user_id,
                        OutboxEvent.event_type == "LEARNER_PROFILE_UPDATED",
                    )
                )
                assert prof_updated_evt is not None
                assert prof_updated_evt.payload_json["payload"]["context_version"] == 1
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_profile_update_emits_monotonic_events_and_does_not_mutate_auth_mobile(
    isolated_db: AsyncSession,
):
    db_session = isolated_db
    async def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    internal_token = settings.get_internal_service_token()
    assert internal_token is not None

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "fullName": "Diya Nair",
                    "email": "diya_mono@example.com",
                    "mobile": "+919222333444",
                    "password": "Password123!",
                },
            )
            assert reg.status_code == 201
            user_id = reg.json()["user"]["id"]
            token = reg.json()["accessToken"]

            # Update profile mobile, school mode, and non-ISO language label
            put_resp = await client.put(
                "/api/v1/profile",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "fullName": "Diya Nair",
                    "email": "diya_mono@example.com",
                    "mobile": "+919555666777",
                    "interests": "Optics, Electromagnetism",
                    "level": "Class 12",
                    "educationMode": "school",
                    "board": "CBSE",
                    "classGrade": "12",
                    "subject": "Physics",
                    "preferredLanguage": "English",
                },
            )
            assert put_resp.status_code == 200
            assert put_resp.json()["preferredLanguage"] == "en"
            assert put_resp.json()["mobile"] == "+919555666777"

            # Auth users.mobile must remain unchanged (Auth owns login identifiers)
            auth_user = await db_session.scalar(select(User).where(User.id == user_id))
            assert auth_user is not None and auth_user.mobile == "+919222333444"

            # Monotonic context_version incremented to 2 and normalized ISO language stored
            profile_row = await db_session.scalar(
                select(UserProfile).where(UserProfile.user_id == user_id)
            )
            assert profile_row is not None
            assert profile_row.context_version == 2
            assert profile_row.preferred_language == "en"

            # Internal Learning endpoints expose context, curriculum-context, progress, and courses
            ctx_resp = await client.get(
                f"/internal/v1/learners/{user_id}/curriculum-context",
                headers={"X-Internal-Service-Token": internal_token},
            )
            assert ctx_resp.status_code == 200
            assert ctx_resp.json()["context_version"] == 2
            assert ctx_resp.json()["board"] == "CBSE"
            assert ctx_resp.json()["class_grade"] == "12"
            assert ctx_resp.json()["preferred_language"] == "en"

            # Seed course for internal course + progress verification
            cat = CourseCategory(id="cat-p2", name="Physics", slug="physics-p2", description="Physics")
            db_session.add(cat)
            course = Course(
                id="course-p2-1",
                name="Physics Core",
                slug="physics-core-p2",
                category_id="cat-p2",
                description="Mechanics & Optics",
                level="Intermediate",
                icon="atom",
                accent_color="primary",
            )
            db_session.add(course)
            mod = CourseModule(id="mod-p2-1", course_id="course-p2-1", title="Optics", display_order=0)
            db_session.add(mod)
            les = Lesson(
                id="les-p2-1",
                module_id="mod-p2-1",
                title="Snells Law",
                content_type="article",
                display_order=0,
            )
            db_session.add(les)
            await db_session.commit()

            assert (
                await client.post(
                    "/api/v1/learning/lessons/les-p2-1/complete",
                    headers={"Authorization": f"Bearer {token}"},
                )
            ).status_code == 200

            internal_ctx = await client.get(
                f"/internal/v1/learners/{user_id}/context?target_domain=Physics",
                headers={"X-Internal-Service-Token": internal_token},
            )
            assert internal_ctx.status_code == 200
            assert internal_ctx.json()["completed_lessons_total"] == 1
            assert len(internal_ctx.json()["course_completion_evidence"]) == 1

            internal_course = await client.get(
                "/internal/v1/courses/course-p2-1",
                headers={"X-Internal-Service-Token": internal_token},
            )
            assert internal_course.status_code == 200
            assert internal_course.json()["modules"][0]["lessons"][0]["title"] == "Snells Law"

            # Deliver IDENTITY_USER_DISABLED -> profile returns 403 ACCOUNT_DISABLED
            disable_evt = {
                "event_id": "evt-dis-1",
                "event_type": "IDENTITY_USER_DISABLED",
                "schema_version": 1,
                "aggregate_id": user_id,
                "correlation_id": "cid-dis-1",
                "payload": {"user_id": user_id, "reason": "test_disable"},
            }
            assert (
                await client.post(
                    "/internal/v1/events/deliver",
                    json={"target_domain": "learning", "envelope": disable_evt},
                    headers={"X-Internal-Service-Token": internal_token},
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/internal/v1/learners/{user_id}/curriculum-context",
                    headers={"X-Internal-Service-Token": internal_token},
                )
            ).status_code == 403

            # Deliver IDENTITY_USER_DELETED -> removes Learning data and returns 404 (not 202!)
            delete_evt = {
                "event_id": "evt-del-1",
                "event_type": "IDENTITY_USER_DELETED",
                "schema_version": 1,
                "aggregate_id": user_id,
                "correlation_id": "cid-del-1",
                "payload": {"user_id": user_id},
            }
            assert (
                await client.post(
                    "/internal/v1/events/deliver",
                    json={"target_domain": "learning", "envelope": delete_evt},
                    headers={"X-Internal-Service-Token": internal_token},
                )
            ).status_code == 200
            assert (
                await db_session.scalar(
                    select(InboxEvent).where(InboxEvent.event_id == "evt-del-1")
                )
            ) is not None
            assert (
                await client.get(
                    "/api/v1/profile",
                    headers={
                        "Authorization": f"Bearer {create_access_token(user_id=user_id, email='diya_mono@example.com')}"
                    },
                )
            ).status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_domain_db_routing_uses_domain_urls_without_get_db_override(tmp_path):
    """Verify HTTP routes and /internal/v1/outbox/sweep target distinct auth/learning DBs."""
    from app.core.database import dispose_all_domain_engines
    from app.services_entrypoints.core_api import app as core_app
    from scripts.run_domain_migrations import run_domain_command

    auth_db_path = tmp_path / "split_auth.db"
    learn_db_path = tmp_path / "split_learning.db"
    auth_url = f"sqlite:///{auth_db_path.as_posix()}"
    learn_url = f"sqlite:///{learn_db_path.as_posix()}"

    run_domain_command("auth", "upgrade", "head", url=auth_url)
    run_domain_command("learning", "upgrade", "head", url=learn_url)

    await dispose_all_domain_engines()
    internal_token = settings.get_internal_service_token()
    assert internal_token is not None
    core_app.dependency_overrides.clear()

    with (
        patch.object(settings, "auth_database_url", f"sqlite+aiosqlite:///{auth_db_path.as_posix()}"),
        patch.object(settings, "learning_database_url", f"sqlite+aiosqlite:///{learn_db_path.as_posix()}"),
        patch.object(settings, "outbox_inline_dispatch", False),
    ):
        try:
            async with AsyncClient(
                transport=ASGITransport(app=core_app), base_url="http://test"
            ) as client:
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "fullName": "Split Route User",
                        "email": "split_route@example.com",
                        "password": "Password123!",
                    },
                )
                assert reg.status_code == 201, reg.text
                token = reg.json()["accessToken"]
                user_id = reg.json()["user"]["id"]

                # Auth /me reads Auth DB directly -> succeeds immediately
                me_resp = await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert me_resp.status_code == 200
                assert me_resp.json()["fullName"] == "Split Route User"

                # Learning /profile reads separate Learning DB -> 202 before sweep
                p_pending = await client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert p_pending.status_code == 202

                # Sweep Auth DB outbox -> delivers IDENTITY_USER_CREATED into Learning DB
                sweep_resp = await client.post(
                    "/internal/v1/outbox/sweep",
                    json={"domain": "auth", "limit": 20},
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert sweep_resp.status_code == 200
                assert sweep_resp.json()["domain"] == "auth"
                assert sweep_resp.json()["published"] >= 1

                # Learning /profile now reads created row from Learning DB -> 200
                p_ready = await client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert p_ready.status_code == 200
                assert p_ready.json()["fullName"] == "Split Route User"
                assert p_ready.json()["email"] == "split_route@example.com"

                # Internal Learning endpoint reads Learning DB directly
                ctx_resp = await client.get(
                    f"/internal/v1/learners/{user_id}/curriculum-context",
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert ctx_resp.status_code == 200
                assert ctx_resp.json()["context_version"] == 1
        finally:
            await dispose_all_domain_engines()
