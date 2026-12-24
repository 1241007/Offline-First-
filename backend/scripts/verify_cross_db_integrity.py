"""Audit cross-domain referential integrity before removing database foreign keys."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))


async def check_monolith_integrity(database_url: str) -> Dict[str, Any]:
    if database_url.startswith("postgresql://") and "+asyncpg" not in database_url:
        database_url = database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif database_url.startswith("sqlite://") and "+aiosqlite" not in database_url:
        database_url = database_url.replace("sqlite://", "sqlite+aiosqlite://", 1)

    engine = create_async_engine(database_url)
    queries = {
        "orphan_user_profiles": """
            SELECT COUNT(*) FROM user_profiles p
            LEFT JOIN users u ON p.user_id = u.id
            WHERE u.id IS NULL
        """,
        "orphan_chat_generation_requests": """
            SELECT COUNT(*) FROM chat_generation_requests c
            LEFT JOIN users u ON c.user_id = u.id
            WHERE u.id IS NULL
        """,
        "orphan_roadmap_assessment_sessions": """
            SELECT COUNT(*) FROM roadmap_assessment_sessions s
            LEFT JOIN users u ON s.user_id = u.id
            WHERE u.id IS NULL
        """,
        "orphan_roadmap_generation_jobs": """
            SELECT COUNT(*) FROM roadmap_generation_jobs j
            LEFT JOIN users u ON j.user_id = u.id
            WHERE u.id IS NULL
        """,
        "orphan_roadmap_items_course_id": """
            SELECT COUNT(*) FROM roadmap_items ri
            LEFT JOIN courses c ON ri.course_id = c.id
            WHERE ri.course_id IS NOT NULL AND c.id IS NULL
        """,
    }

    report: Dict[str, Any] = {"checks": {}, "passed": True}
    async with engine.connect() as conn:
        for name, sql in queries.items():
            try:
                cnt = int((await conn.execute(text(sql))).scalar() or 0)
                report["checks"][name] = {"orphan_count": cnt, "ok": cnt == 0}
                if cnt > 0:
                    report["passed"] = False
            except Exception as exc:
                report["checks"][name] = {"error": str(exc), "ok": False}
                report["passed"] = False
    await engine.dispose()
    return report


def main() -> None:
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        from app.core.config import settings

        db_url = settings.async_database_url
    result = asyncio.run(check_monolith_integrity(db_url))
    print(json.dumps(result, indent=2))
    if not result["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
