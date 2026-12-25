"""Compare table row counts and schema inventory between monolith DB and 4 domain DBs."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Dict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

DOMAIN_TABLES: Dict[str, tuple[str, ...]] = {
    "auth": ("users", "refresh_tokens", "password_reset_tokens", "outbox_events", "inbox_events"),
    "learning": (
        "user_profiles",
        "course_categories",
        "courses",
        "course_modules",
        "lessons",
        "user_saved_courses",
        "user_course_progress",
        "user_lesson_progress",
        "user_revision_items",
        "outbox_events",
        "inbox_events",
    ),
    "ai": (
        "conversations",
        "messages",
        "user_memories",
        "chat_generation_requests",
        "syllabus_documents",
        "syllabus_chunks",
        "syllabus_chunk_id_registry",
        "learner_context_projections",
        "ai_generation_jobs",
        "outbox_events",
        "inbox_events",
    ),
    "roadmap": (
        "roadmaps",
        "roadmap_items",
        "user_saved_roadmaps",
        "roadmap_assessment_sessions",
        "roadmap_generation_jobs",
        "outbox_events",
        "inbox_events",
    ),
}


def _normalize_url(url: str) -> str:
    if url.startswith("postgresql://") and "+asyncpg" not in url:
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("sqlite://") and "+aiosqlite" not in url:
        return url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    return url


async def _table_count(engine, table: str) -> int:
    async with engine.connect() as conn:
        res = await conn.execute(text(f"SELECT COUNT(*) FROM {table}"))
        return int(res.scalar() or 0)


async def compare_databases(source_url: str, domain_urls: Dict[str, str]) -> Dict[str, Any]:
    src_engine = create_async_engine(_normalize_url(source_url))
    dst_engines = {
        domain: create_async_engine(
            _normalize_url(url),
            connect_args={"statement_cache_size": 0} if "postgresql" in url else {},
        )
        for domain, url in domain_urls.items()
    }

    report: Dict[str, Any] = {"domains": {}, "all_match": True}
    try:
        for domain, tables in DOMAIN_TABLES.items():
            dom_report: Dict[str, Any] = {}
            dst_eng = dst_engines[domain]
            for tbl in tables:
                try:
                    src_cnt = await _table_count(src_engine, tbl)
                    dst_cnt = await _table_count(dst_eng, tbl)
                    match = src_cnt == dst_cnt
                    dom_report[tbl] = {
                        "source_count": src_cnt,
                        "target_count": dst_cnt,
                        "match": match,
                    }
                    if not match:
                        report["all_match"] = False
                except Exception as exc:
                    dom_report[tbl] = {"error": str(exc), "match": False}
                    report["all_match"] = False
            report["domains"][domain] = dom_report
    finally:
        await src_engine.dispose()
        for eng in dst_engines.values():
            await eng.dispose()

    return report


def main() -> None:
    src_url = os.environ.get("SOURCE_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not src_url:
        print("SOURCE_DATABASE_URL or DATABASE_URL is required.", file=sys.stderr)
        sys.exit(2)
    domain_urls = {
        "auth": os.environ.get(
            "AUTH_DATABASE_URL",
            "postgresql+asyncpg://edunova_auth_runtime:edunova_auth_runtime_dev@localhost:5433/edunova_auth",
        ),
        "learning": os.environ.get(
            "LEARNING_DATABASE_URL",
            "postgresql+asyncpg://edunova_learning_runtime:edunova_learning_runtime_dev@localhost:5434/edunova_learning",
        ),
        "ai": os.environ.get(
            "AI_DATABASE_URL",
            "postgresql+asyncpg://edunova_ai_runtime:edunova_ai_runtime_dev@localhost:5435/edunova_ai",
        ),
        "roadmap": os.environ.get(
            "ROADMAP_DATABASE_URL",
            "postgresql+asyncpg://edunova_roadmap_runtime:edunova_roadmap_runtime_dev@localhost:5436/edunova_roadmap",
        ),
    }
    report = asyncio.run(compare_databases(src_url, domain_urls))
    print(json.dumps(report, indent=2))
    if not report["all_match"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
