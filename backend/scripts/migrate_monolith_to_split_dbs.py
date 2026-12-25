"""Export legacy monolith database and idempotently load all 4 split domain DBs.

Usage:
    # 1. Export verified JSON backup from LEGACY_MONOLITH_DATABASE_URL
    python scripts/migrate_monolith_to_split_dbs.py export \
        --source-url "$LEGACY_MONOLITH_DATABASE_URL" \
        --backup-file backend/backups/legacy_monolith_export.json

    # 2. Load specific domains (e.g. learning, ai, roadmap before pausing legacy)
    python scripts/migrate_monolith_to_split_dbs.py load \
        --backup-file backend/backups/legacy_monolith_export.json \
        --domains learning ai roadmap

    # 3. Load auth domain after provisioning Auth DB
    python scripts/migrate_monolith_to_split_dbs.py load \
        --backup-file backend/backups/legacy_monolith_export.json \
        --domains auth
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings

ALL_DOMAINS = ("auth", "learning", "ai", "roadmap")

EXPORT_TABLES: Tuple[str, ...] = (
    "users",
    "refresh_tokens",
    "password_reset_tokens",
    "user_profiles",
    "course_categories",
    "courses",
    "course_modules",
    "lessons",
    "user_saved_courses",
    "user_course_progress",
    "user_lesson_progress",
    "user_revision_items",
    "conversations",
    "messages",
    "user_memories",
    "chat_generation_requests",
    "syllabus_documents",
    "syllabus_chunks",
    "syllabus_chunk_id_registry",
    "roadmaps",
    "roadmap_items",
    "user_saved_roadmaps",
    "roadmap_assessment_sessions",
    "roadmap_generation_jobs",
)

DOMAIN_LOAD_ORDER: Dict[str, Tuple[str, ...]] = {
    "auth": ("users", "refresh_tokens", "password_reset_tokens"),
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
    ),
    "ai": (
        "conversations",
        "messages",
        "user_memories",
        "chat_generation_requests",
        "syllabus_documents",
        "syllabus_chunks",
    ),
    "roadmap": (
        "roadmaps",
        "roadmap_items",
        "user_saved_roadmaps",
        "roadmap_assessment_sessions",
        "roadmap_generation_jobs",
    ),
}

JSONB_COLUMNS = frozenset(
    {
        "prerequisites",
        "citations_payload",
        "response_metadata",
        "structure",
        "skills",
        "collected_profile",
        "messages",
        "pending_quiz",
        "checkpoint_data",
        "context_snapshot",
    }
)
DATETIME_COLUMNS = frozenset(
    {
        "created_at",
        "updated_at",
        "expires_at",
        "last_accessed",
        "completion_date",
        "last_used_at",
        "lease_expires_at",
        "heartbeat_at",
        "cancel_requested_at",
    }
)
DATE_COLUMNS = frozenset({"enrollment_date"})


def _encode_value(col: str, val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if col == "embedding":
        return str(val)
    return val


def _decode_value(col: str, val: Any) -> Any:
    if val is None:
        return None
    if col in JSONB_COLUMNS:
        if isinstance(val, str):
            return val
        return json.dumps(val, ensure_ascii=False)
    if col in DATETIME_COLUMNS and isinstance(val, str):
        return datetime.fromisoformat(val)
    if col in DATE_COLUMNS and isinstance(val, str):
        return date.fromisoformat(val[:10])
    return val


def _build_engine(raw_url: str) -> AsyncEngine:
    norm = Settings._normalize_async_database_url(raw_url)
    return create_async_engine(
        norm,
        pool_pre_ping=True,
        connect_args={"statement_cache_size": 0, "timeout": 45, "command_timeout": 180}
        if "postgresql" in norm
        else {},
    )


async def export_legacy_database(source_url: str, backup_path: Path) -> Dict[str, Any]:
    """Export all 24 domain tables cleanly into a local verified JSON snapshot."""
    eng = _build_engine(source_url)
    snapshot: Dict[str, Any] = {
        "schema_version": 1,
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "counts": {},
        "tables": {},
    }
    small_batch_tables = frozenset(
        {"syllabus_chunks", "roadmap_assessment_sessions", "roadmaps", "messages", "chat_generation_requests"}
    )
    try:
        async with eng.connect() as conn:
            for tbl in EXPORT_TABLES:
                col_rows = (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = :t "
                            "ORDER BY ordinal_position"
                        ),
                        {"t": tbl},
                    )
                ).scalars().all()
                if not col_rows:
                    raise RuntimeError(f"Table {tbl!r} missing from legacy source database")

                select_exprs = [
                    "embedding::text AS embedding" if c == "embedding" else f'"{c}"'
                    for c in col_rows
                ]
                order_col = '"id"' if "id" in col_rows else "ctid"
                batch_sz = 50 if tbl in small_batch_tables else 250
                serialized: List[Dict[str, Any]] = []
                offset = 0
                while True:
                    rows = (
                        await conn.execute(
                            text(
                                f'SELECT {", ".join(select_exprs)} FROM "{tbl}" '
                                f"ORDER BY {order_col} LIMIT :lim OFFSET :off"
                            ),
                            {"lim": batch_sz, "off": offset},
                        )
                    ).mappings().all()
                    if not rows:
                        break
                    serialized.extend(
                        {c: _encode_value(c, r[c]) for c in col_rows} for r in rows
                    )
                    if len(rows) < batch_sz:
                        break
                    offset += len(rows)

                snapshot["tables"][tbl] = serialized
                snapshot["counts"][tbl] = len(serialized)
                print(f"[export] {tbl}: {len(serialized)} rows", flush=True)
    finally:
        await eng.dispose()

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)
    backup_path.write_text(payload, encoding="utf-8")

    # Verify round-trip readback & row count integrity
    verified = json.loads(backup_path.read_text(encoding="utf-8"))
    for tbl in EXPORT_TABLES:
        if len(verified["tables"][tbl]) != verified["counts"][tbl]:
            raise RuntimeError(f"Backup verification mismatch on table {tbl}")
    sha256 = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    return {
        "backup_file": str(backup_path),
        "sha256": sha256,
        "bytes": backup_path.stat().st_size,
        "counts": verified["counts"],
    }


async def _load_table_rows(
    conn,
    table: str,
    rows: List[Dict[str, Any]],
    *,
    profile_names: Dict[str, str],
) -> int:
    if not rows:
        return 0

    target_cols = list(
        (
            await conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t "
                    "ORDER BY ordinal_position"
                ),
                {"t": table},
            )
        ).scalars().all()
    )
    if not target_cols:
        raise RuntimeError(f"Target table {table!r} not found; run Alembic migrations first.")

    if table == "syllabus_chunks":
        existing_ids = set(
            (
                await conn.execute(text("SELECT id FROM syllabus_chunk_id_registry"))
            ).scalars().all()
        )
        rows = [r for r in rows if r["id"] not in existing_ids]
        if not rows:
            return 0

    sample_keys = set(rows[0].keys())
    insert_cols = [c for c in target_cols if c in sample_keys]

    if table == "users" and "display_name" in target_cols and "display_name" not in insert_cols:
        insert_cols.append("display_name")
    if table == "user_profiles":
        for extra in ("context_version", "account_status"):
            if extra in target_cols and extra not in insert_cols:
                insert_cols.append(extra)

    col_sql = ", ".join(f'"{c}"' for c in insert_cols)
    val_parts = []
    for c in insert_cols:
        if c == "embedding":
            val_parts.append("CAST(:embedding AS vector)")
        elif c in JSONB_COLUMNS:
            val_parts.append(f"CAST(:{c} AS jsonb)")
        else:
            val_parts.append(f":{c}")
    val_sql = ", ".join(val_parts)

    if table == "users":
        conflict_sql = (
            " ON CONFLICT (id) DO UPDATE SET "
            "display_name = COALESCE(NULLIF(users.display_name, ''), EXCLUDED.display_name)"
        )
    elif table == "syllabus_chunks":
        conflict_sql = ""
    else:
        conflict_sql = " ON CONFLICT (id) DO NOTHING"

    stmt = text(f'INSERT INTO "{table}" ({col_sql}) VALUES ({val_sql}){conflict_sql}')

    batch: List[Dict[str, Any]] = []
    for row in rows:
        item = {c: _decode_value(c, row.get(c)) for c in insert_cols if c in row}
        if table == "users" and "display_name" in insert_cols:
            existing_dn = (row.get("display_name") or "").strip()
            prof_dn = (profile_names.get(str(row["id"])) or "").strip()
            fallback_dn = str(row.get("email") or "").split("@", 1)[0]
            item["display_name"] = existing_dn or prof_dn or fallback_dn
        if table == "user_profiles":
            if "context_version" in insert_cols and item.get("context_version") is None:
                item["context_version"] = 1
            if "account_status" in insert_cols and not item.get("account_status"):
                item["account_status"] = "active"
        batch.append(item)

    chunk_size = 50 if table == "syllabus_chunks" else 200
    for i in range(0, len(batch), chunk_size):
        await conn.execute(stmt, batch[i : i + chunk_size])
    return len(batch)


async def load_domain_from_backup(
    domain: str,
    target_url: str,
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    tables_data: Dict[str, List[Dict[str, Any]]] = snapshot["tables"]
    profile_names = {
        str(p["user_id"]): str(p.get("full_name") or "").strip()
        for p in tables_data.get("user_profiles", [])
        if p.get("user_id")
    }

    eng = _build_engine(target_url)
    loaded: Dict[str, int] = {}
    counts: Dict[str, int] = {}
    try:
        async with eng.begin() as conn:
            for tbl in DOMAIN_LOAD_ORDER[domain]:
                n = await _load_table_rows(
                    conn, tbl, tables_data.get(tbl, []), profile_names=profile_names
                )
                loaded[tbl] = n

        async with eng.connect() as conn:
            check_tables = list(DOMAIN_LOAD_ORDER[domain])
            if domain == "ai":
                check_tables.append("syllabus_chunk_id_registry")
            for tbl in check_tables:
                counts[tbl] = int((await conn.scalar(text(f'SELECT COUNT(*) FROM "{tbl}"'))) or 0)
    finally:
        await eng.dispose()

    mismatches = {
        tbl: {"expected": snapshot["counts"][tbl], "actual": cnt}
        for tbl, cnt in counts.items()
        if tbl in snapshot["counts"] and cnt != snapshot["counts"][tbl]
    }
    return {
        "domain": domain,
        "inserted_this_run": loaded,
        "target_counts": counts,
        "mismatches": mismatches,
        "matched": len(mismatches) == 0,
    }


async def run_load(
    backup_file: Path,
    domains: Sequence[str],
    domain_urls: Dict[str, str],
) -> Dict[str, Any]:
    snapshot = json.loads(backup_file.read_text(encoding="utf-8"))
    results: Dict[str, Any] = {"domains": {}, "all_matched": True}
    for domain in domains:
        res = await load_domain_from_backup(domain, domain_urls[domain], snapshot)
        results["domains"][domain] = res
        if not res["matched"]:
            results["all_matched"] = False
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export legacy monolith DB and idempotently load split domain DBs."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    exp = sub.add_parser("export", help="Export legacy monolith database to verified JSON.")
    exp.add_argument("--source-url", default=None)
    exp.add_argument("--backup-file", required=True)

    ld = sub.add_parser("load", help="Idempotently load domains from verified backup JSON.")
    ld.add_argument("--backup-file", required=True)
    ld.add_argument("--domains", nargs="+", choices=ALL_DOMAINS, default=list(ALL_DOMAINS))
    ld.add_argument("--auth-url", default=None)
    ld.add_argument("--learning-url", default=None)
    ld.add_argument("--ai-url", default=None)
    ld.add_argument("--roadmap-url", default=None)

    args = parser.parse_args()
    if args.cmd == "export":
        from dotenv import dotenv_values

        root_env = dotenv_values(BACKEND_ROOT.parent / ".env")
        src = (
            args.source_url
            or os.environ.get("LEGACY_MONOLITH_DATABASE_URL")
            or root_env.get("LEGACY_MONOLITH_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or root_env.get("DATABASE_URL")
        )
        if not src:
            print("Source database URL is required.", file=sys.stderr)
            sys.exit(2)
        summary = asyncio.run(export_legacy_database(src, Path(args.backup_file)))
        print(json.dumps(summary, indent=2))
        return

    domain_urls = {
        "auth": args.auth_url or os.environ.get("AUTH_DIRECT_DATABASE_URL") or os.environ.get("AUTH_DATABASE_URL", ""),
        "learning": args.learning_url or os.environ.get("LEARNING_DIRECT_DATABASE_URL") or os.environ.get("LEARNING_DATABASE_URL", ""),
        "ai": args.ai_url or os.environ.get("AI_DIRECT_DATABASE_URL") or os.environ.get("AI_DATABASE_URL", ""),
        "roadmap": args.roadmap_url or os.environ.get("ROADMAP_DIRECT_DATABASE_URL") or os.environ.get("ROADMAP_DATABASE_URL", ""),
    }
    for d in args.domains:
        if not domain_urls[d]:
            print(f"Missing target URL for domain {d!r}.", file=sys.stderr)
            sys.exit(2)
    summary = asyncio.run(run_load(Path(args.backup_file), args.domains, domain_urls))
    print(json.dumps(summary, indent=2))
    if not summary["all_matched"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
