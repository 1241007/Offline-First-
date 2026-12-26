"""Compare table row counts and schema inventory between monolith DB and 4 domain DBs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings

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
        "static_roadmap_catalog",
        "static_roadmap_tracks",
        "roadmap_assessment_sessions",
        "roadmap_generation_jobs",
        "outbox_events",
        "inbox_events",
    ),
}


def _normalize_url(url: str) -> str:
    return Settings._normalize_async_database_url(url)


def _pg_connect_args(norm_url: str) -> Dict[str, Any]:
    if "asyncpg" in norm_url:
        return {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid.uuid4().hex}__",
        }
    return {"statement_cache_size": 0} if "postgresql" in norm_url else {}


async def _table_count(engine, table: str) -> int:
    async with engine.connect() as conn:
        res = await conn.execute(text(f"SELECT COUNT(*) FROM {table}"))
        return int(res.scalar() or 0)


async def compare_databases(
    source_url: Optional[str],
    domain_urls: Dict[str, str],
    *,
    baseline_counts: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    src_engine = None
    if source_url:
        norm_src = _normalize_url(source_url)
        src_engine = create_async_engine(
            norm_src,
            pool_pre_ping=True,
            connect_args=_pg_connect_args(norm_src),
        )
    dst_engines = {}
    for domain, url in domain_urls.items():
        norm_dst = _normalize_url(url)
        dst_engines[domain] = create_async_engine(
            norm_dst,
            pool_pre_ping=True,
            connect_args=_pg_connect_args(norm_dst),
        )

    report: Dict[str, Any] = {"domains": {}, "all_match": True}
    try:
        for domain, tables in DOMAIN_TABLES.items():
            dom_report: Dict[str, Any] = {}
            dst_eng = dst_engines[domain]
            for tbl in tables:
                try:
                    dst_cnt = await _table_count(dst_eng, tbl)
                    if src_engine is not None:
                        src_cnt = await _table_count(src_engine, tbl)
                    elif baseline_counts is not None:
                        if tbl == "learner_context_projections":
                            src_cnt = int(baseline_counts.get("user_profiles", 0))
                        else:
                            src_cnt = int(baseline_counts.get(tbl, 0))
                    else:
                        raise RuntimeError("Neither source_url nor baseline_counts provided")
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
        if src_engine is not None:
            await src_engine.dispose()
        for eng in dst_engines.values():
            await eng.dispose()

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare migrated domain database row counts against monolith source or verified baseline export."
    )
    parser.add_argument(
        "--baseline-json",
        default=os.environ.get("SOURCE_BASELINE_JSON"),
        help="Optional path to verified export JSON containing baseline counts (e.g. when legacy DB is paused).",
    )
    args = parser.parse_args()

    src_url = os.environ.get("SOURCE_DATABASE_URL") or os.environ.get("DATABASE_URL")
    baseline_counts: Optional[Dict[str, int]] = None
    if args.baseline_json:
        baseline_payload = json.loads(Path(args.baseline_json).read_text(encoding="utf-8"))
        baseline_counts = {
            k: int(v) for k, v in (baseline_payload.get("counts") or {}).items()
        }
        if not baseline_counts and "tables" in baseline_payload:
            baseline_counts = {
                k: len(v) for k, v in baseline_payload["tables"].items()
            }
        # Baseline covers migrated data tables; fresh domain outbox/inbox start at 0
        src_url = None
    elif not src_url:
        print("SOURCE_DATABASE_URL, DATABASE_URL, or --baseline-json is required.", file=sys.stderr)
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
    report = asyncio.run(
        compare_databases(src_url, domain_urls, baseline_counts=baseline_counts)
    )
    print(json.dumps(report, indent=2))
    if not report["all_match"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
