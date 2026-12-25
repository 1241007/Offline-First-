"""Idempotent backfill of AI `learner_context_projections` from Learning `user_profiles`.

Respects monotonic `context_version` and disabled/deleted tombstones so live
projections created by newer outbox events are never overwritten by older snapshots.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings, settings
from app.core.database import build_async_engine
from app.services.ai_event_consumer import upsert_learner_context_projection

DEFAULT_DOCKER_LEARNING_URL = (
    "postgresql+asyncpg://edunova_learning_migrator:"
    "edunova_learning_migrator_dev@localhost:5434/edunova_learning"
)
DEFAULT_DOCKER_AI_URL = (
    "postgresql+asyncpg://edunova_ai_migrator:"
    "edunova_ai_migrator_dev@localhost:5435/edunova_ai"
)


async def backfill_ai_context_projections(
    learning_db: AsyncSession,
    ai_db: AsyncSession,
    *,
    dry_run: bool = False,
    batch_size: int = 500,
) -> Dict[str, int]:
    """Read Learning `user_profiles` and monotonically upsert AI `learner_context_projections`."""
    stats = {"scanned": 0, "upserted": 0, "skipped_stale_or_deleted": 0}
    offset = 0
    while True:
        rows = (
            await learning_db.execute(
                text(
                    """
                    SELECT user_id, context_version, education_mode, board, class_grade,
                           subject, preferred_language, account_status, updated_at
                    FROM user_profiles
                    ORDER BY user_id ASC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"limit": batch_size, "offset": offset},
            )
        ).mappings().all()
        if not rows:
            break

        for row in rows:
            stats["scanned"] += 1
            if dry_run:
                continue
            applied = await upsert_learner_context_projection(
                ai_db,
                user_id=str(row["user_id"]),
                context_version=int(row["context_version"] or 1),
                education_mode=str(row["education_mode"] or "general"),
                board=row["board"],
                class_grade=row["class_grade"],
                subject=row["subject"],
                preferred_language=row["preferred_language"] or "en",
                account_status=str(row["account_status"] or "active"),
                updated_at=row["updated_at"],
            )
            if applied:
                stats["upserted"] += 1
            else:
                stats["skipped_stale_or_deleted"] += 1

        if not dry_run:
            await ai_db.commit()

        if len(rows) < batch_size:
            break
        offset += len(rows)

    return stats


async def _run_cli(args: argparse.Namespace) -> Dict[str, Any]:
    if args.docker_defaults:
        learning_url = DEFAULT_DOCKER_LEARNING_URL
        ai_url = DEFAULT_DOCKER_AI_URL
    else:
        learning_url = (
            args.learning_database_url
            or os.getenv("LEARNING_DIRECT_DATABASE_URL")
            or settings.get_domain_database_url("learning", direct=True)
        )
        ai_url = (
            args.ai_database_url
            or os.getenv("AI_DIRECT_DATABASE_URL")
            or settings.get_domain_database_url("ai", direct=True)
        )

    learning_engine = build_async_engine(Settings._normalize_async_database_url(learning_url))
    ai_engine = build_async_engine(Settings._normalize_async_database_url(ai_url))
    try:
        learning_factory = async_sessionmaker(learning_engine, expire_on_commit=False)
        ai_factory = async_sessionmaker(ai_engine, expire_on_commit=False)
        async with learning_factory() as l_db, ai_factory() as a_db:
            stats = await backfill_ai_context_projections(
                l_db,
                a_db,
                dry_run=bool(args.dry_run),
                batch_size=int(args.batch_size),
            )
        return {"dry_run": bool(args.dry_run), **stats}
    finally:
        await learning_engine.dispose()
        await ai_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Idempotently backfill AI learner_context_projections from Learning user_profiles."
    )
    parser.add_argument("--learning-database-url", default=None)
    parser.add_argument("--ai-database-url", default=None)
    parser.add_argument(
        "--docker-defaults",
        action="store_true",
        help="Use default local Docker 4-DB migrator URLs on ports 5434/5435.",
    )
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    result = asyncio.run(_run_cli(args))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
