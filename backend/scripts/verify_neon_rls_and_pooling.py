"""Verify Neon/PostgreSQL runtime role RLS, partitioned chunk triggers, and asyncpg statement_cache_size=0 pooling."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

DEFAULT_AI_RUNTIME_URL = (
    "postgresql+asyncpg://edunova_ai_runtime:edunova_ai_runtime_dev@localhost:5435/edunova_ai"
)
DEFAULT_PROBE_URL = (
    "postgresql+asyncpg://edunova_restricted_probe:edunova_restricted_probe_dev@localhost:5435/edunova_ai"
)


async def verify_ai_runtime_rls_and_pooling(
    runtime_url: str, probe_url: str
) -> dict:
    runtime_engine = create_async_engine(
        runtime_url,
        pool_size=2,
        max_overflow=1,
        pool_pre_ping=True,
        connect_args={"statement_cache_size": 0},
    )
    probe_engine = create_async_engine(
        probe_url,
        pool_size=1,
        max_overflow=0,
        connect_args={"statement_cache_size": 0},
    )

    doc_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())
    results: dict = {"passed": True}

    try:
        async with runtime_engine.begin() as conn:
            role_info = (
                await conn.execute(
                    text(
                        "SELECT current_user, rolsuper, rolbypassrls "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).fetchone()
            results["runtime_role"] = {
                "user": role_info[0],
                "rolsuper": bool(role_info[1]),
                "rolbypassrls": bool(role_info[2]),
            }
            if role_info[1] or role_info[2]:
                raise RuntimeError("Runtime role must be non-superuser and NOBYPASSRLS.")

            # Insert syllabus document + chunk (fires partition routing & registry trigger)
            await conn.execute(
                text(
                    """
                    INSERT INTO syllabus_documents (id, title, board, class_grade, subject, source_url, ingestion_status)
                    VALUES (:id, 'Verify CBSE Class 10 Science', 'CBSE', '10', 'Science', 'https://cbseacademic.nic.in/verify.pdf', 'completed')
                    """
                ),
                {"id": doc_id},
            )
            vec_literal = "[" + ",".join(["0.0"] * 384) + "]"
            await conn.execute(
                text(
                    """
                    INSERT INTO syllabus_chunks (id, document_id, content, chunk_index, board, class_grade, subject, embedding)
                    VALUES (:id, :doc_id, 'Refraction of light through a glass prism.', 0, 'CBSE', '10', 'Science', CAST(:emb AS vector))
                    """
                ),
                {"id": chunk_id, "doc_id": doc_id, "emb": vec_literal},
            )
            reg_row = (
                await conn.execute(
                    text("SELECT id, class_grade FROM syllabus_chunk_id_registry WHERE id = :id"),
                    {"id": chunk_id},
                )
            ).fetchone()
            part_count = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM syllabus_chunks_class_10 WHERE id = :id"),
                    {"id": chunk_id},
                )
            ).scalar()
            results["runtime_partition_and_registry"] = {
                "registry_synced": bool(reg_row and reg_row[1] == "10"),
                "partition_routed": int(part_count or 0) == 1,
            }

            # Verify repeated parameterized queries under statement_cache_size=0
            for _ in range(3):
                q_res = (
                    await conn.execute(
                        text(
                            "SELECT id FROM syllabus_chunks "
                            "WHERE class_grade = :cg "
                            "AND to_tsvector('english', content) @@ plainto_tsquery('english', :q)"
                        ),
                        {"cg": "10", "q": "refraction prism"},
                    )
                ).fetchall()
            results["fts_repeat_ok"] = len(q_res) >= 1

            # Clean up probe row inside transaction or explicitly
            await conn.execute(text("DELETE FROM syllabus_chunks WHERE id = :id"), {"id": chunk_id})
            await conn.execute(text("DELETE FROM syllabus_documents WHERE id = :id"), {"id": doc_id})

        # Verify unprivileged role is blocked from reading syllabus tables
        blocked = {}
        for tbl in (
            "syllabus_documents",
            "syllabus_chunks",
            "syllabus_chunks_class_10",
            "syllabus_chunk_id_registry",
        ):
            try:
                async with probe_engine.connect() as pconn:
                    await pconn.execute(text(f"SELECT COUNT(*) FROM {tbl}"))
                blocked[tbl] = {"denied": False}
                results["passed"] = False
            except Exception as exc:
                blocked[tbl] = {"denied": True, "error_type": type(exc).__name__}
        results["restricted_probe_denied"] = blocked
    finally:
        await runtime_engine.dispose()
        await probe_engine.dispose()

    return results


def main() -> None:
    runtime_url = os.environ.get("AI_RUNTIME_DATABASE_URL", DEFAULT_AI_RUNTIME_URL)
    probe_url = os.environ.get("AI_PROBE_DATABASE_URL", DEFAULT_PROBE_URL)
    report = asyncio.run(verify_ai_runtime_rls_and_pooling(runtime_url, probe_url))
    print(json.dumps(report, indent=2))
    if not report["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
