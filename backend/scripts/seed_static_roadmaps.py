"""Idempotent seed script populating static_roadmap_catalog, static_roadmap_tracks, and bookmarkable system rows."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings, settings  # noqa: E402
from app.core.database import build_async_engine  # noqa: E402
from app.models.roadmap import (  # noqa: E402
    Roadmap,
    StaticRoadmapCatalog,
    StaticRoadmapTrack,
)

DEFAULT_SEED_FILE = BACKEND_ROOT / "app" / "data" / "static_roadmaps_seed.json"

BOOKMARKABLE_SYSTEM_TRACKS: list[dict[str, Any]] = [
    {
        "id": "python-developer",
        "title": "Python Programming",
        "slug": "python-developer",
        "category": "Skill-based",
        "description": "Master Python from variables and data structures to OOP, concurrency, and testing.",
        "level": "All Levels",
        "duration": "12 weeks",
        "icon": "code",
        "accent_theme": "primary",
    },
    {
        "id": "java-developer",
        "title": "Java",
        "slug": "java-developer",
        "category": "Skill-based",
        "description": "Complete Java Developer roadmap from JVM basics and OOP to Spring Boot and microservices.",
        "level": "All Levels",
        "duration": "14 weeks",
        "icon": "terminal",
        "accent_theme": "secondary",
    },
    {
        "id": "machine-learning",
        "title": "Machine Learning",
        "slug": "machine-learning",
        "category": "Skill-based",
        "description": "End-to-end Machine Learning Engineer roadmap from math foundations to transformers and MLOps.",
        "level": "All Levels",
        "duration": "16 weeks",
        "icon": "psychology",
        "accent_theme": "primary",
    },
    {
        "id": "sql-databases",
        "title": "SQL",
        "slug": "sql-databases",
        "category": "Skill-based",
        "description": "Relational database mastery from DDL/DML and joins to indexing, transactions, and query optimization.",
        "level": "All Levels",
        "duration": "6 weeks",
        "icon": "storage",
        "accent_theme": "secondary",
    },
    {
        "id": "web-development",
        "title": "Frontend Development",
        "slug": "web-development",
        "category": "Role-based",
        "description": "Frontend & Web Development interactive roadmap covering Internet, HTML, CSS, JavaScript, React, and TypeScript.",
        "level": "All Levels",
        "duration": "16 weeks",
        "icon": "web",
        "accent_theme": "primary",
    },
]


def load_seed_data(seed_file: Path = DEFAULT_SEED_FILE) -> dict[str, Any]:
    return json.loads(seed_file.read_text(encoding="utf-8"))


async def seed_static_roadmaps_into_session(
    session: AsyncSession,
    seed_data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Upsert static catalog, static tracks, and bookmarkable system roadmap metadata without disturbing existing rows."""
    payload = seed_data or load_seed_data()
    now = datetime.now(timezone.utc)

    catalog_data = payload["catalog"]
    catalog_row = (
        await session.execute(select(StaticRoadmapCatalog).where(StaticRoadmapCatalog.id == "default"))
    ).scalar_one_or_none()
    if catalog_row is None:
        catalog_row = StaticRoadmapCatalog(
            id="default",
            role_based_courses=catalog_data.get("role_based_courses", []),
            skill_based_courses=catalog_data.get("skill_based_courses", []),
            learning_paths=catalog_data.get("learning_paths", []),
            lesson_packs=catalog_data.get("lesson_packs", []),
            projects=catalog_data.get("projects", []),
            updated_at=now,
        )
        session.add(catalog_row)
    else:
        catalog_row.role_based_courses = catalog_data.get("role_based_courses", [])
        catalog_row.skill_based_courses = catalog_data.get("skill_based_courses", [])
        catalog_row.learning_paths = catalog_data.get("learning_paths", [])
        catalog_row.lesson_packs = catalog_data.get("lesson_packs", [])
        catalog_row.projects = catalog_data.get("projects", [])
        catalog_row.updated_at = now

    tracks_data: dict[str, dict[str, Any]] = payload["tracks"]
    seeded_slugs: list[str] = []
    for slug, track in tracks_data.items():
        track_row = (
            await session.execute(select(StaticRoadmapTrack).where(StaticRoadmapTrack.slug == slug))
        ).scalar_one_or_none()
        if track_row is None:
            track_row = StaticRoadmapTrack(
                slug=slug,
                title=track["title"],
                description=track.get("description", ""),
                category=track.get("category", "Skill-based"),
                visual_nodes=track.get("visual_nodes", []),
                staging_modules=track.get("staging_modules", []),
                study_modules=track.get("study_modules", []),
                webdev_nodes=track.get("webdev_nodes", []),
                faqs=track.get("faqs", []),
                projects=track.get("projects", []),
                updated_at=now,
            )
            session.add(track_row)
        else:
            track_row.title = track["title"]
            track_row.description = track.get("description", "")
            track_row.category = track.get("category", "Skill-based")
            track_row.visual_nodes = track.get("visual_nodes", [])
            track_row.staging_modules = track.get("staging_modules", [])
            track_row.study_modules = track.get("study_modules", [])
            track_row.webdev_nodes = track.get("webdev_nodes", [])
            track_row.faqs = track.get("faqs", [])
            track_row.projects = track.get("projects", [])
            track_row.updated_at = now
        seeded_slugs.append(slug)

    # Ensure static bookmarkable IDs exist in `roadmaps` without modifying existing system rows
    existing_slugs_result = await session.execute(select(Roadmap.slug))
    existing_slugs = set(existing_slugs_result.scalars().all())
    added_system_ids: list[str] = []
    for entry in BOOKMARKABLE_SYSTEM_TRACKS:
        existing_row = (
            await session.execute(select(Roadmap).where(Roadmap.id == entry["id"]))
        ).scalar_one_or_none()
        if existing_row is not None:
            continue
        candidate_slug = entry["slug"]
        if candidate_slug in existing_slugs:
            candidate_slug = f"static-{entry['slug']}"
        existing_slugs.add(candidate_slug)
        session.add(
            Roadmap(
                id=entry["id"],
                title=entry["title"],
                slug=candidate_slug,
                category=entry["category"],
                description=entry["description"],
                level=entry["level"],
                duration=entry["duration"],
                icon=entry["icon"],
                accent_theme=entry["accent_theme"],
                is_system=True,
                user_id=None,
                structure=None,
                created_at=now,
                updated_at=now,
            )
        )
        added_system_ids.append(entry["id"])

    await session.flush()
    return {
        "catalog_id": "default",
        "tracks": seeded_slugs,
        "added_system_roadmap_ids": added_system_ids,
    }


async def _run(database_url: Optional[str]) -> None:
    import os

    if not database_url:
        database_url = os.environ.get("ROADMAP_DATABASE_URL")
    if not database_url:
        database_url = settings.get_domain_database_url("roadmap", direct=True)
    async_url = Settings._normalize_async_database_url(database_url)
    engine = build_async_engine(async_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            summary = await seed_static_roadmaps_into_session(session)
            await session.commit()
            print("Seeded static roadmaps:", summary)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed static roadmap catalog and tracks into edunova_roadmap DB")
    parser.add_argument("--database-url", default=None, help="Override target database URL (never printed)")
    args = parser.parse_args()
    asyncio.run(_run(args.database_url))


if __name__ == "__main__":
    main()
