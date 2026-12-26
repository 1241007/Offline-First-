"""Tests verifying origin Cache-Control headers and CacheControlSecurityMiddleware across routes & services."""

from __future__ import annotations

import uuid
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache_control import (
    PRIVATE_NO_STORE_CACHE_CONTROL,
    PUBLIC_CATALOG_CACHE_CONTROL,
    PUBLIC_JWKS_CACHE_CONTROL,
    is_never_public_path,
)
from app.core.database import (
    get_ai_db,
    get_auth_db,
    get_learning_db,
    get_roadmap_db,
)
from app.core.deps import get_current_user_id
from app.middleware.cache_guard import CacheControlSecurityMiddleware
from app.models import (
    Course,
    CourseCategory,
    CourseModule,
    LearnerContextProjection,
    Lesson,
    Roadmap,
    RoadmapItem,
    UserProfile,
)
from app.services_entrypoints.ai_api import app as ai_app
from app.services_entrypoints.auth_api import app as auth_app
from app.services_entrypoints.learning_api import app as learning_app
from app.services_entrypoints.roadmap_api import app as roadmap_app


@pytest.fixture(autouse=True)
async def _cleanup_cache_test_rows(db_session: AsyncSession):
    for table in (
        "user_saved_roadmaps",
        "user_saved_courses",
        "roadmap_items",
        "roadmaps",
        "lessons",
        "course_modules",
        "courses",
        "course_categories",
        "learner_context_projections",
        "user_profiles",
    ):
        await db_session.execute(text(f"DELETE FROM {table}"))
    await db_session.commit()
    yield
    for table in (
        "user_saved_roadmaps",
        "user_saved_courses",
        "roadmap_items",
        "roadmaps",
        "lessons",
        "course_modules",
        "courses",
        "course_categories",
        "learner_context_projections",
        "user_profiles",
    ):
        await db_session.execute(text(f"DELETE FROM {table}"))
    await db_session.commit()


@pytest.mark.asyncio
async def test_courses_cache_control_public_and_saved_not_public(
    client: AsyncClient, db_session: AsyncSession
):
    cat = CourseCategory(
        id="cat-cache-1",
        name="Systems",
        slug="systems",
        description="Systems courses",
        display_order=0,
    )
    course = Course(
        id="course-cache-1",
        category_id=cat.id,
        name="Distributed Systems",
        slug="distributed-systems",
        description="Core distributed concepts",
        icon="code",
        level="Intermediate",
        duration_hours=20,
        accent_color="blue",
        is_featured=True,
        status="active",
    )
    mod = CourseModule(id="mod-cache-1", course_id=course.id, title="Intro", display_order=1)
    les = Lesson(
        id="les-cache-1",
        module_id=mod.id,
        title="Clocks",
        content_type="article",
        duration_minutes=15,
        display_order=1,
    )
    profile = UserProfile(
        user_id="test-user-id",
        full_name="Cache Tester",
        email="cache@example.com",
        level="Beginner",
        account_status="active",
    )
    db_session.add_all([cat, course, mod, les, profile])
    await db_session.commit()

    list_resp = await client.get("/api/v1/courses")
    assert list_resp.status_code == 200
    assert list_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

    detail_resp = await client.get(f"/api/v1/courses/{course.id}")
    assert detail_resp.status_code == 200
    assert detail_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

    missing_resp = await client.get("/api/v1/courses/does-not-exist")
    assert missing_resp.status_code == 404
    assert "public" not in (missing_resp.headers.get("cache-control") or "").lower()

    saved_resp = await client.get("/api/v1/courses/saved")
    assert saved_resp.status_code == 200
    saved_cc = (saved_resp.headers.get("cache-control") or "").lower()
    assert "public" not in saved_cc
    assert saved_cc == PRIVATE_NO_STORE_CACHE_CONTROL


@pytest.mark.asyncio
async def test_roadmaps_cache_control_respects_is_system_flag(
    client: AsyncClient, db_session: AsyncSession
):
    sys_rm = Roadmap(
        id="rm-system-1",
        title="System Backend Roadmap",
        slug="system-backend-roadmap",
        category="Backend",
        description="Public system roadmap",
        level="Beginner",
        duration="8 weeks",
        icon="server",
        accent_theme="primary",
        is_system=True,
        user_id=None,
    )
    sys_item = RoadmapItem(
        id="rm-item-sys-1",
        roadmap_id=sys_rm.id,
        title="HTTP Basics",
        display_order=1,
    )
    pers_rm = Roadmap(
        id="rm-pers-1",
        title="Private User Roadmap",
        slug=f"pers-{uuid.uuid4().hex[:8]}",
        category="Backend",
        description="Personalized private roadmap",
        level="Intermediate",
        duration="6 weeks",
        icon="school",
        accent_theme="primary",
        is_system=False,
        user_id="test-user-id",
    )
    profile = UserProfile(
        user_id="test-user-id",
        full_name="Roadmap Tester",
        email="roadmap@example.com",
        level="Beginner",
        account_status="active",
    )
    db_session.add_all([sys_rm, sys_item, pers_rm, profile])
    await db_session.commit()

    list_resp = await client.get("/api/v1/roadmaps")
    assert list_resp.status_code == 200
    assert list_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

    cat_resp = await client.get("/api/v1/roadmaps/categories")
    assert cat_resp.status_code == 200
    assert cat_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

    sys_detail = await client.get(f"/api/v1/roadmaps/{sys_rm.id}")
    assert sys_detail.status_code == 200
    assert sys_detail.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

    pers_detail = await client.get(f"/api/v1/roadmaps/{pers_rm.id}")
    assert pers_detail.status_code == 200
    assert pers_detail.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

    missing_rm = await client.get("/api/v1/roadmaps/non-existent-roadmap")
    assert missing_rm.status_code == 404
    assert "public" not in (missing_rm.headers.get("cache-control") or "").lower()

    saved_resp = await client.get("/api/v1/roadmaps/saved")
    assert saved_resp.status_code == 200
    saved_cc = (saved_resp.headers.get("cache-control") or "").lower()
    assert "public" not in saved_cc
    assert saved_cc == PRIVATE_NO_STORE_CACHE_CONTROL

    pers_list = await client.get("/api/v1/roadmaps/personalized/my-roadmaps")
    assert pers_list.status_code == 200
    pers_list_cc = (pers_list.headers.get("cache-control") or "").lower()
    assert "public" not in pers_list_cc
    assert pers_list_cc == PRIVATE_NO_STORE_CACHE_CONTROL


@pytest.mark.asyncio
async def test_jwks_and_private_endpoints_cache_headers(
    client: AsyncClient, db_session: AsyncSession
):
    profile = UserProfile(
        user_id="test-user-id",
        full_name="Security Tester",
        email="sec@example.com",
        level="Beginner",
        education_mode="general",
        account_status="active",
    )
    projection = LearnerContextProjection(
        user_id="test-user-id",
        context_version=1,
        education_mode="general",
        preferred_language="en",
        account_status="active",
    )
    db_session.add_all([profile, projection])
    await db_session.commit()

    jwks_resp = await client.get("/.well-known/jwks.json")
    assert jwks_resp.status_code == 200
    assert jwks_resp.headers.get("cache-control") == PUBLIC_JWKS_CACHE_CONTROL
    assert "public" in jwks_resp.headers["cache-control"]
    assert "max-age=300" in jwks_resp.headers["cache-control"]

    # Sensitive / user-scoped routes must NEVER emit public Cache-Control
    sensitive_gets = [
        "/api/v1/syllabus/packs",
        "/api/v1/courses/saved",
        "/api/v1/roadmaps/saved",
        "/api/v1/roadmaps/personalized/active",
        "/api/v1/profile",
        "/api/v1/learning/courses/in-progress",
        "/api/v1/chat/conversations",
        "/api/v1/memory",
        "/api/v1/auth/me",
    ]
    for path in sensitive_gets:
        resp = await client.get(path)
        cc = (resp.headers.get("cache-control") or "").lower()
        assert "public" not in cc, f"Sensitive route {path} leaked public Cache-Control: {cc!r}"

    # Verify /api/v1/syllabus/packs returns 200 and non-public
    syl_resp = await client.get("/api/v1/syllabus/packs")
    assert syl_resp.status_code == 200
    assert "public" not in (syl_resp.headers.get("cache-control") or "").lower()
    assert syl_resp.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL


def test_is_never_public_path_normalizes_case_and_duplicate_slashes():
    assert is_never_public_path("//API//V1//Syllabus//Packs") is True
    assert is_never_public_path("/api/v1/Courses/Saved/") is True
    assert is_never_public_path("/api/v1/roadmaps/SAVED") is True
    assert is_never_public_path("/api/v1/roadmaps/Personalized/abc") is True
    assert is_never_public_path("/api/v1/Profile") is True
    assert is_never_public_path("/api/v1/Learning/courses/in-progress") is True
    assert is_never_public_path("/api/v1/Chat/conversations") is True
    assert is_never_public_path("/api/v1/Retrieve") is True
    assert is_never_public_path("/api/v1/Memory") is True
    assert is_never_public_path("/api/v1/Auth/login") is True
    assert is_never_public_path("/api/v1/courses") is False
    assert is_never_public_path("/api/v1/roadmaps") is False
    assert is_never_public_path("/.well-known/jwks.json") is False


@pytest.mark.asyncio
async def test_cache_guard_middleware_strips_accidental_public_headers():
    guard_app = FastAPI()
    guard_app.add_middleware(CacheControlSecurityMiddleware)

    @guard_app.get("/api/v1/syllabus/leak")
    @guard_app.get("/api//v1//Syllabus/leak")
    async def leak_syllabus(response: Response):
        response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
        return {"ok": True}

    @guard_app.get("/api/v1/chat/stream")
    async def chat_stream(response: Response):
        response.headers["Cache-Control"] = "no-cache"
        return {"stream": True}

    @guard_app.get("/api/v1/courses")
    async def public_courses(response: Response):
        response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
        return []

    @guard_app.get("/api/v1/courses/broken")
    async def error_course(response: Response):
        response.status_code = 500
        response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
        return {"error": True}

    async with AsyncClient(transport=ASGITransport(app=guard_app), base_url="http://guard") as c:
        r_leak = await c.get("/api/v1/syllabus/leak")
        assert r_leak.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

        r_dup = await c.get("/api//v1//Syllabus/leak")
        assert r_dup.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

        r_stream = await c.get("/api/v1/chat/stream")
        assert r_stream.headers.get("cache-control") == "no-cache"

        r_pub = await c.get("/api/v1/courses")
        assert r_pub.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

        r_err = await c.get("/api/v1/courses/broken")
        assert r_err.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL


@pytest.mark.asyncio
async def test_service_entrypoints_emit_expected_cache_headers(db_session: AsyncSession):
    async def _override_db():
        yield db_session

    async def _override_user():
        return "test-user-id"

    sys_rm = Roadmap(
        id="svc-rm-sys",
        title="Svc System Roadmap",
        slug="svc-system-roadmap",
        category="AI",
        description="System",
        level="Beginner",
        duration="4 weeks",
        icon="ai",
        accent_theme="primary",
        is_system=True,
    )
    pers_rm = Roadmap(
        id="svc-rm-pers",
        title="Svc Private Roadmap",
        slug="svc-private-roadmap",
        category="AI",
        description="Private",
        level="Beginner",
        duration="4 weeks",
        icon="ai",
        accent_theme="primary",
        is_system=False,
        user_id="test-user-id",
    )
    db_session.add_all([sys_rm, pers_rm])
    await db_session.commit()

    auth_app.dependency_overrides[get_auth_db] = _override_db
    learning_app.dependency_overrides[get_learning_db] = _override_db
    learning_app.dependency_overrides[get_current_user_id] = _override_user
    roadmap_app.dependency_overrides[get_roadmap_db] = _override_db
    roadmap_app.dependency_overrides[get_current_user_id] = _override_user
    ai_app.dependency_overrides[get_ai_db] = _override_db
    ai_app.dependency_overrides[get_current_user_id] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            r_jwks = await ac.get("/.well-known/jwks.json")
            assert r_jwks.status_code == 200
            assert r_jwks.headers.get("cache-control") == PUBLIC_JWKS_CACHE_CONTROL

        async with AsyncClient(transport=ASGITransport(app=learning_app), base_url="http://learn") as lc:
            r_courses = await lc.get("/api/v1/courses")
            assert r_courses.status_code == 200
            assert r_courses.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

            r_saved = await lc.get("/api/v1/courses/saved")
            assert r_saved.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

        async with AsyncClient(transport=ASGITransport(app=roadmap_app), base_url="http://rm") as rc:
            r_sys = await rc.get("/api/v1/roadmaps/svc-rm-sys")
            assert r_sys.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL

            r_pers = await rc.get("/api/v1/roadmaps/svc-rm-pers")
            assert r_pers.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

        async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://ai") as aic:
            r_packs = await aic.get("/api/v1/syllabus/packs")
            assert "public" not in (r_packs.headers.get("cache-control") or "").lower()
    finally:
        auth_app.dependency_overrides.clear()
        learning_app.dependency_overrides.clear()
        roadmap_app.dependency_overrides.clear()
        ai_app.dependency_overrides.clear()


async def test_static_roadmap_catalog_and_tracks_endpoints_emit_public_cdn_headers(
    db_session: AsyncSession,
):
    """Static roadmap catalog + tracks come strictly from DB and emit CDN-only public headers."""
    from scripts.seed_static_roadmaps import seed_static_roadmaps_into_session

    await seed_static_roadmaps_into_session(db_session)
    await db_session.commit()

    async def _override_roadmap_db():
        yield db_session

    async def _override_user():
        return "static-test-user"

    roadmap_app.dependency_overrides[get_roadmap_db] = _override_roadmap_db
    roadmap_app.dependency_overrides[get_current_user_id] = _override_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=roadmap_app),
            base_url="http://rm",
        ) as rc:
            cat_resp = await rc.get("/api/v1/roadmaps/static-catalog")
            assert cat_resp.status_code == 200
            assert cat_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL
            cat_json = cat_resp.json()
            assert len(cat_json["roleBasedCourses"]) == 18
            assert len(cat_json["skillBasedCourses"]) == 21
            assert len(cat_json["learningPaths"]) == 7
            assert len(cat_json["lessonPacks"]) == 4
            assert len(cat_json["projects"]) == 6

            expected_slugs = {
                "python": ("visualNodes", 87),
                "java": ("visualNodes", 100),
                "machine-learning": ("visualNodes", 90),
                "sql": ("visualNodes", 59),
                "web-development": ("webdevNodes", 47),
            }
            for slug, (field, count) in expected_slugs.items():
                track_resp = await rc.get(f"/api/v1/roadmaps/static/{slug}")
                assert track_resp.status_code == 200
                assert track_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL
                payload = track_resp.json()
                assert payload["slug"] == slug
                assert len(payload[field]) == count
                if slug == "python":
                    assert len(payload["stagingModules"]) == 6
                    assert len(payload["studyModules"]) == 8

            # Alias resolution works cleanly with CDN-only public headers
            alias_resp = await rc.get("/api/v1/roadmaps/static/python-developer")
            assert alias_resp.status_code == 200
            assert alias_resp.headers.get("cache-control") == PUBLIC_CATALOG_CACHE_CONTROL
            assert alias_resp.json()["slug"] == "python"

            # Unknown slug returns 404 without public Cache-Control
            missing_resp = await rc.get("/api/v1/roadmaps/static/does-not-exist")
            assert missing_resp.status_code == 404
            assert "public" not in (missing_resp.headers.get("cache-control") or "").lower()

            # Private user/personalized/saved routes remain strictly non-public
            saved_resp = await rc.get("/api/v1/roadmaps/saved")
            assert saved_resp.status_code == 200
            assert saved_resp.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

            pers_resp = await rc.get("/api/v1/roadmaps/personalized/my-roadmaps")
            assert pers_resp.status_code == 200
            assert pers_resp.headers.get("cache-control") == PRIVATE_NO_STORE_CACHE_CONTROL

            # Bookmarking static track ID works cleanly via existing save endpoint
            save_resp = await rc.post("/api/v1/roadmaps/python-developer/save")
            assert save_resp.status_code == 200
            assert save_resp.json()["roadmapId"] == "python-developer"

            unsave_resp = await rc.delete("/api/v1/roadmaps/python-developer/save")
            assert unsave_resp.status_code == 200
            assert unsave_resp.json()["isSaved"] is False
    finally:
        for table in ("user_saved_roadmaps", "static_roadmap_tracks", "static_roadmap_catalog"):
            await db_session.execute(text(f"DELETE FROM {table}"))
        await db_session.execute(
            text(
                "DELETE FROM roadmaps WHERE id IN "
                "('python-developer', 'java-developer', 'machine-learning', 'sql-databases', 'web-development')"
            )
        )
        await db_session.commit()
        roadmap_app.dependency_overrides.clear()
