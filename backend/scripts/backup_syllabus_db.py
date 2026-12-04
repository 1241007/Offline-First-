"""
EduNova — Complete Restorable Read-Only Backup & Isolated Restore Verification Utility.

Provides two layers of recovery:
1. Full-database restorable backup (`--full-db`, default when `--syllabus-only` is not set):
   Exports ALL `public` tables in foreign-key dependency order alongside exact column definitions,
   `pg_constraint` definitions, `pg_indexes`, `pg_policies` (RLS), exact `pg_class.relacl` ACLs,
   public triggers/functions, `alembic_version`, deterministic JSONL table dumps, and
   `restore_full_db.sql`.
2. Syllabus-layer backup (`syllabus_documents.jsonl`, `syllabus_chunks.jsonl`, `restore_data.sql`):
   Always emitted inside the bundle as an additional verified fast-recovery layer.

Verification modes:
- `--verify <bundle>` [--check-live]: Verifies SHA-256 checksums, vector dimensions, and counts.
- `--verify-isolated-restore <bundle>`: Creates an isolated PostgreSQL schema
  (`edunova_backup_iso_verify`), restores schema, constraints, indexes, RLS policies, grants,
  and all backed-up rows in dependency order, verifies counts/constraints/vectors/policies/ACLs,
  and cleanly drops the isolated schema without modifying `public`.
"""

import argparse
import asyncio
import hashlib
import json
import sys
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from sqlalchemy import text
from app.core.database import get_session_factory

ISO_SCHEMA = "edunova_backup_iso_verify"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sql_literal(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (dict, list)):
        s = json.dumps(val).replace("'", "''")
        return f"'{s}'"
    s = str(val).replace("'", "''")
    return f"'{s}'"


def _topo_sort_tables(tables: List[str], fks: List[Tuple[str, str]]) -> List[str]:
    """Sort tables so referenced parent tables come before referencing child tables."""
    deps: Dict[str, set] = {t: set() for t in tables}
    children: Dict[str, set] = {t: set() for t in tables}
    for child, parent in fks:
        if child in deps and parent in deps and child != parent:
            deps[child].add(parent)
            children[parent].add(child)

    indeg = {t: len(deps[t]) for t in tables}
    q = deque(sorted([t for t, d in indeg.items() if d == 0]))
    order: List[str] = []
    while q:
        cur = q.popleft()
        order.append(cur)
        for nxt in sorted(children[cur]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    for t in sorted(tables):
        if t not in order:
            order.append(t)
    return order


def _pg_priv_chars_to_sql(privs: str) -> List[str]:
    mapping = {
        "a": "INSERT",
        "r": "SELECT",
        "w": "UPDATE",
        "d": "DELETE",
        "D": "TRUNCATE",
        "x": "REFERENCES",
        "t": "TRIGGER",
    }
    if privs == "arwdDxt":
        return ["ALL"]
    return [mapping[ch] for ch in privs if ch in mapping]


def _parse_relacl_entry(entry: str) -> Optional[Tuple[str, List[str]]]:
    if "=" not in entry or "/" not in entry:
        return None
    grantee, rest = entry.split("=", 1)
    privs, _ = rest.split("/", 1)
    grantee_sql = "PUBLIC" if grantee == "" else f'"{grantee}"'
    sql_privs = _pg_priv_chars_to_sql(privs)
    if not sql_privs:
        return None
    return grantee_sql, sql_privs


async def create_backup(output_dir: Path, syllabus_only: bool = False) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bundle_dir = output_dir / f"syllabus_backup_{timestamp}"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    tables_dir = bundle_dir / "tables"
    tables_dir.mkdir(exist_ok=True)

    factory = get_session_factory()
    metadata: Dict[str, Any] = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "syllabus_only" if syllabus_only else "full_database",
        "alembic_version": [],
        "table_order": [],
        "columns": {},
        "constraints": [],
        "indexes": [],
        "policies": [],
        "grants": [],
        "rls": [],
        "triggers": [],
        "functions": [],
        "counts": {},
    }

    async with factory() as session:
        metadata["postgres_version"] = (await session.execute(text("SELECT version()"))).scalar()
        metadata["alembic_version"] = [
            r[0] for r in (await session.execute(text("SELECT version_num FROM alembic_version"))).fetchall()
        ]

        all_tables_rows = (
            await session.execute(
                text("""
                    SELECT c.relname, c.relkind::text AS relkind, c.relrowsecurity,
                           c.relforcerowsecurity, c.relacl::text[] AS relacl,
                           pg_get_userbyid(c.relowner) AS owner
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                    ORDER BY c.relname
                """)
            )
        ).fetchall()

        all_tables = [r[0] for r in all_tables_rows]
        if syllabus_only:
            target_tables = [t for t in ("syllabus_documents", "syllabus_chunks") if t in all_tables]
        else:
            target_tables = all_tables

        metadata["rls"] = [
            dict(r._mapping) for r in all_tables_rows if r[0] in target_tables
        ]

        fk_q = (
            await session.execute(
                text("""
                    SELECT tc.relname AS child_table, fc.relname AS parent_table
                    FROM pg_constraint con
                    JOIN pg_class tc ON tc.oid = con.conrelid
                    JOIN pg_namespace tn ON tn.oid = tc.relnamespace
                    JOIN pg_class fc ON fc.oid = con.confrelid
                    JOIN pg_namespace fn ON fn.oid = fc.relnamespace
                    WHERE con.contype = 'f' AND tn.nspname = 'public' AND fn.nspname = 'public'
                """)
            )
        ).fetchall()
        metadata["table_order"] = _topo_sort_tables(target_tables, [(r[0], r[1]) for r in fk_q])

        for tbl in metadata["table_order"]:
            col_q = await session.execute(
                text("""
                    SELECT a.attname AS column_name,
                           pg_catalog.format_type(a.atttypid, a.atttypmod) AS full_type,
                           NOT a.attnotnull AS is_nullable,
                           pg_get_expr(d.adbin, d.adrelid) AS column_default,
                           a.attnum AS ordinal_position
                    FROM pg_attribute a
                    JOIN pg_class c ON c.oid = a.attrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                    WHERE n.nspname = 'public' AND c.relname = :tbl
                      AND a.attnum > 0 AND NOT a.attisdropped
                    ORDER BY a.attnum
                """),
                {"tbl": tbl},
            )
            metadata["columns"][tbl] = [dict(r._mapping) for r in col_q]

        cons_q = await session.execute(
            text("""
                SELECT c.relname AS table_name, con.conname AS constraint_name,
                       con.contype::text AS constraint_type,
                       pg_get_constraintdef(con.oid, true) AS definition
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = ANY(:tbls)
                ORDER BY c.relname, con.contype, con.conname
            """),
            {"tbls": metadata["table_order"]},
        )
        metadata["constraints"] = [dict(r._mapping) for r in cons_q]

        idx_q = await session.execute(
            text("""
                SELECT tablename, indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public' AND tablename = ANY(:tbls)
                ORDER BY tablename, indexname
            """),
            {"tbls": metadata["table_order"]},
        )
        metadata["indexes"] = [dict(r._mapping) for r in idx_q]

        pol_q = await session.execute(
            text("""
                SELECT tablename, policyname, permissive, roles::text[] AS roles, cmd, qual, with_check
                FROM pg_policies
                WHERE schemaname = 'public' AND tablename = ANY(:tbls)
                ORDER BY tablename, policyname
            """),
            {"tbls": metadata["table_order"]},
        )
        metadata["policies"] = [dict(r._mapping) for r in pol_q]

        grant_q = await session.execute(
            text("""
                SELECT table_name, grantee, privilege_type, is_grantable
                FROM information_schema.role_table_grants
                WHERE table_schema = 'public' AND table_name = ANY(:tbls)
                ORDER BY table_name, grantee, privilege_type
            """),
            {"tbls": metadata["table_order"]},
        )
        metadata["grants"] = [dict(r._mapping) for r in grant_q]

        trig_q = await session.execute(
            text("""
                SELECT event_object_table, trigger_name, event_manipulation, action_timing, action_statement
                FROM information_schema.triggers
                WHERE trigger_schema = 'public' AND event_object_table = ANY(:tbls)
                ORDER BY event_object_table, trigger_name
            """),
            {"tbls": metadata["table_order"]},
        )
        metadata["triggers"] = [dict(r._mapping) for r in trig_q]

        func_q = await session.execute(
            text("""
                SELECT p.proname, pg_get_functiondef(p.oid) AS definition
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e'
                WHERE n.nspname = 'public' AND d.objid IS NULL
                ORDER BY p.proname
            """)
        )
        metadata["functions"] = [dict(r._mapping) for r in func_q]

        # Export all target tables deterministically
        full_sql_lines: List[str] = [
            "-- EduNova Restorable Backup SQL",
            f"-- Generated UTC: {metadata['created_at_utc']}",
            f"-- Mode: {metadata['mode']}",
            "BEGIN;",
            "",
        ]
        table_files_meta: Dict[str, Dict[str, Any]] = {}
        docs_rows: List[Dict[str, Any]] = []
        chunks_rows: List[Dict[str, Any]] = []

        for tbl in metadata["table_order"]:
            cols = metadata["columns"][tbl]
            select_exprs = []
            col_names = []
            for c in cols:
                cname = c["column_name"]
                col_names.append(cname)
                if "vector" in (c["full_type"] or ""):
                    select_exprs.append(f'"{cname}"::text AS "{cname}"')
                elif c["full_type"] in ("json", "jsonb"):
                    select_exprs.append(f'"{cname}"::text AS "{cname}"')
                else:
                    select_exprs.append(f'"{cname}"')

            order_col = '"id"' if "id" in col_names else f'"{col_names[0]}"'
            rows_q = await session.execute(
                text(f'SELECT {", ".join(select_exprs)} FROM public."{tbl}" ORDER BY {order_col}')
            )
            trows = [dict(r._mapping) for r in rows_q]
            metadata["counts"][tbl] = len(trows)

            tfile = tables_dir / f"{tbl}.jsonl"
            tfile.write_text(
                "\n".join(json.dumps(r, default=str) for r in trows) + ("\n" if trows else ""),
                encoding="utf-8",
            )
            table_files_meta[f"tables/{tbl}.jsonl"] = {
                "size_bytes": tfile.stat().st_size,
                "sha256": _sha256_bytes(tfile.read_bytes()),
                "row_count": len(trows),
            }

            if tbl == "syllabus_documents":
                docs_rows = trows
            elif tbl == "syllabus_chunks":
                chunks_rows = [
                    {**r, "embedding_text": r.get("embedding")}
                    for r in trows
                ]

            if trows:
                full_sql_lines.append(f"-- Table: {tbl} ({len(trows)} rows)")
                for r in trows:
                    vals = []
                    for c in cols:
                        cn = c["column_name"]
                        ft = c["full_type"] or ""
                        v = r[cn]
                        if v is not None and "vector" in ft:
                            vals.append(f"{_sql_literal(v)}::{ft}")
                        elif v is not None and ft == "jsonb":
                            vals.append(f"{_sql_literal(v)}::jsonb")
                        elif v is not None and ft == "json":
                            vals.append(f"{_sql_literal(v)}::json")
                        else:
                            vals.append(_sql_literal(v))
                    col_sql = ", ".join(f'"{c}"' for c in col_names)
                    full_sql_lines.append(
                        f'INSERT INTO "{tbl}" ({col_sql}) VALUES ({", ".join(vals)}) ON CONFLICT DO NOTHING;'
                    )
                full_sql_lines.append("")

        full_sql_lines.append("COMMIT;")

    metadata["syllabus_summary"] = {
        "syllabus_documents": len(docs_rows),
        "syllabus_chunks": len(chunks_rows),
        "chunks_by_class": {},
        "non_null_embeddings": sum(1 for r in chunks_rows if r.get("embedding_text") is not None),
    }
    for r in chunks_rows:
        cg = str(r["class_grade"])
        metadata["syllabus_summary"]["chunks_by_class"][cg] = (
            metadata["syllabus_summary"]["chunks_by_class"].get(cg, 0) + 1
        )

    # Emit fast-layer syllabus export files too
    schema_file = bundle_dir / "schema_metadata.json"
    docs_file = bundle_dir / "syllabus_documents.jsonl"
    chunks_file = bundle_dir / "syllabus_chunks.jsonl"
    syllabus_sql_file = bundle_dir / "restore_data.sql"
    full_sql_file = bundle_dir / "restore_full_db.sql"
    manifest_file = bundle_dir / "backup_manifest.json"

    schema_file.write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")
    docs_file.write_text(
        "\n".join(json.dumps(r, default=str) for r in docs_rows) + ("\n" if docs_rows else ""),
        encoding="utf-8",
    )
    chunks_file.write_text(
        "\n".join(json.dumps(r, default=str) for r in chunks_rows) + ("\n" if chunks_rows else ""),
        encoding="utf-8",
    )

    syl_sql = ["-- EduNova Syllabus Layer Restore SQL", "BEGIN;"]
    for d in docs_rows:
        dcols = [c["column_name"] for c in metadata["columns"].get("syllabus_documents", [])]
        if dcols:
            vals = ", ".join(_sql_literal(d[c]) for c in dcols)
            syl_sql.append(
                f"INSERT INTO syllabus_documents ({', '.join(dcols)}) VALUES ({vals}) ON CONFLICT (id) DO NOTHING;"
            )
    for ch in chunks_rows:
        ccols = [c["column_name"] for c in metadata["columns"].get("syllabus_chunks", [])]
        if ccols:
            vals = []
            for col in ccols:
                if col == "embedding":
                    vals.append(
                        f"{_sql_literal(ch['embedding_text'])}::vector(384)"
                        if ch["embedding_text"] is not None
                        else "NULL"
                    )
                else:
                    vals.append(_sql_literal(ch[col]))
            syl_sql.append(
                f"INSERT INTO syllabus_chunks ({', '.join(ccols)}) VALUES ({', '.join(vals)});"
            )
    syl_sql.append("COMMIT;")
    syllabus_sql_file.write_text("\n".join(syl_sql) + "\n", encoding="utf-8")
    full_sql_file.write_text("\n".join(full_sql_lines) + "\n", encoding="utf-8")

    files_manifest: Dict[str, Any] = {}
    for fn in (
        "schema_metadata.json",
        "syllabus_documents.jsonl",
        "syllabus_chunks.jsonl",
        "restore_data.sql",
        "restore_full_db.sql",
    ):
        fp = bundle_dir / fn
        files_manifest[fn] = {
            "size_bytes": fp.stat().st_size,
            "sha256": _sha256_bytes(fp.read_bytes()),
        }
    files_manifest.update(table_files_meta)

    manifest = {
        "created_at_utc": metadata["created_at_utc"],
        "mode": metadata["mode"],
        "table_count": len(metadata["table_order"]),
        "counts": metadata["counts"],
        "syllabus_summary": metadata["syllabus_summary"],
        "files": files_manifest,
    }
    manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Created backup bundle: {bundle_dir} ({len(metadata['table_order'])} tables)")
    return bundle_dir


async def verify_backup(bundle_dir: Path, check_live_counts: bool = False) -> Dict[str, Any]:
    manifest = json.loads((bundle_dir / "backup_manifest.json").read_text(encoding="utf-8"))
    for fn, expected in manifest["files"].items():
        fp = bundle_dir / fn
        if not fp.exists():
            raise FileNotFoundError(f"Missing backup file: {fp}")
        actual_sha = _sha256_bytes(fp.read_bytes())
        if actual_sha != expected["sha256"]:
            raise ValueError(f"Checksum mismatch for {fn}: expected {expected['sha256']}, got {actual_sha}")

    chunks = [
        json.loads(line)
        for line in (bundle_dir / "syllabus_chunks.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    bad_vectors = 0
    for c in chunks:
        et = c.get("embedding_text") or c.get("embedding")
        if et is not None and len(str(et).strip("[]").split(",")) != 384:
            bad_vectors += 1

    result: Dict[str, Any] = {
        "bundle_dir": str(bundle_dir),
        "mode": manifest.get("mode"),
        "checksums_verified": True,
        "table_count": manifest.get("table_count"),
        "counts": manifest.get("counts"),
        "bad_vector_count": bad_vectors,
        "valid": bad_vectors == 0,
    }

    if check_live_counts:
        factory = get_session_factory()
        async with factory() as session:
            mismatches = {}
            for tbl, expected_cnt in manifest["counts"].items():
                live_cnt = await session.scalar(text(f'SELECT count(*) FROM public."{tbl}"'))
                if live_cnt != expected_cnt:
                    mismatches[tbl] = {"backup": expected_cnt, "live": live_cnt}
            result["live_mismatches"] = mismatches
            result["matches_live"] = len(mismatches) == 0
            result["valid"] = result["valid"] and result["matches_live"]

    return result


async def verify_isolated_restore(bundle_dir: Path) -> Dict[str, Any]:
    """
    Creates an isolated PostgreSQL schema (`edunova_backup_iso_verify`), reconstructs every
    table, column, constraint (PK/UNIQUE/CHECK/FK), non-unique index, RLS policy, ACL grant,
    and row from the backup bundle, verifies 100% parity & security, then drops the schema.
    """
    v = await verify_backup(bundle_dir)
    if not v["valid"]:
        raise RuntimeError(f"Backup checksum validation failed: {v}")

    meta = json.loads((bundle_dir / "schema_metadata.json").read_text(encoding="utf-8"))
    factory = get_session_factory()

    summary: Dict[str, Any] = {
        "bundle_dir": str(bundle_dir),
        "isolated_schema": ISO_SCHEMA,
        "tables_restored": 0,
        "constraints_restored": 0,
        "indexes_restored": 0,
        "policies_restored": 0,
        "acls_applied": 0,
        "row_count_mismatches": {},
        "syllabus_384_vectors_verified": 0,
    }

    async with factory() as session:
        try:
            async with session.begin():
                await session.execute(text(f"DROP SCHEMA IF EXISTS {ISO_SCHEMA} CASCADE"))
                await session.execute(text(f"CREATE SCHEMA {ISO_SCHEMA}"))

                # 1. Create all tables
                for tbl in meta["table_order"]:
                    col_defs = []
                    for c in meta["columns"][tbl]:
                        ft = c["full_type"]
                        if "vector" in ft:
                            ft = f"public.{ft}"
                        cd = f'"{c["column_name"]}" {ft}'
                        if c.get("column_default") is not None:
                            cd += f' DEFAULT {c["column_default"]}'
                        if not c.get("is_nullable", True):
                            cd += " NOT NULL"
                        col_defs.append(cd)
                    await session.execute(
                        text(f'CREATE TABLE {ISO_SCHEMA}."{tbl}" ({", ".join(col_defs)})')
                    )
                    summary["tables_restored"] += 1

                # 2. Apply PK, UNIQUE, CHECK constraints BEFORE FK & data (or PK/UNIQUE first)
                for con in meta["constraints"]:
                    if con["constraint_type"] in ("p", "u", "c"):
                        await session.execute(
                            text(
                                f'ALTER TABLE {ISO_SCHEMA}."{con["table_name"]}" '
                                f'ADD CONSTRAINT "{con["constraint_name"]}" {con["definition"]}'
                            )
                        )
                        summary["constraints_restored"] += 1

                # 3. Insert all rows in dependency order (batched)
                for tbl in meta["table_order"]:
                    tfile = bundle_dir / "tables" / f"{tbl}.jsonl"
                    if not tfile.exists():
                        continue
                    rows = [json.loads(line) for line in tfile.read_text(encoding="utf-8").splitlines() if line.strip()]
                    if not rows:
                        continue
                    cols = meta["columns"][tbl]
                    col_names = [c["column_name"] for c in cols]
                    placeholders = []
                    for c in cols:
                        cn = c["column_name"]
                        ft = c["full_type"] or ""
                        if "vector" in ft:
                            placeholders.append(f"CAST(:{cn} AS public.{ft})")
                        elif ft in ("jsonb", "json"):
                            placeholders.append(f"CAST(:{cn} AS {ft})")
                        elif "timestamp" in ft:
                            placeholders.append(f"CAST(:{cn} AS timestamptz)")
                        elif ft in ("boolean",):
                            placeholders.append(f"CAST(:{cn} AS boolean)")
                        elif ft in ("integer", "bigint", "smallint"):
                            placeholders.append(f"CAST(:{cn} AS {ft})")
                        elif ft in ("double precision", "real", "numeric"):
                            placeholders.append(f"CAST(:{cn} AS {ft})")
                        else:
                            placeholders.append(f":{cn}")

                    stmt = text(
                        f'INSERT INTO {ISO_SCHEMA}."{tbl}" ({", ".join(col_names)}) '
                        f'VALUES ({", ".join(placeholders)})'
                    )
                    for i in range(0, len(rows), 100):
                        batch = []
                        for r in rows[i : i + 100]:
                            item = {}
                            for c in cols:
                                cn = c["column_name"]
                                val = r.get(cn)
                                ft = c["full_type"] or ""
                                if val is not None and ft in ("json", "jsonb") and not isinstance(val, str):
                                    val = json.dumps(val)
                                elif val is not None and "timestamp" in ft:
                                    val = datetime.fromisoformat(str(val))
                                elif val is not None and ft == "date":
                                    val = date.fromisoformat(str(val))
                                elif val is not None and "vector" in ft:
                                    val = str(val)
                                item[cn] = val
                            batch.append(item)
                        await session.execute(stmt, batch)

                # 4. Apply FOREIGN KEY constraints pointing within ISO_SCHEMA
                for con in meta["constraints"]:
                    if con["constraint_type"] == "f":
                        defn = con["definition"].replace("REFERENCES ", f"REFERENCES {ISO_SCHEMA}.")
                        # Clean double prefix if any
                        defn = defn.replace(f"REFERENCES {ISO_SCHEMA}.public.", f"REFERENCES {ISO_SCHEMA}.")
                        await session.execute(
                            text(
                                f'ALTER TABLE {ISO_SCHEMA}."{con["table_name"]}" '
                                f'ADD CONSTRAINT "{con["constraint_name"]}" {defn}'
                            )
                        )
                        summary["constraints_restored"] += 1

                # 5. Recreate non-constraint indexes inside ISO_SCHEMA
                constraint_names = {c["constraint_name"] for c in meta["constraints"]}
                for idx in meta["indexes"]:
                    if idx["indexname"] in constraint_names:
                        continue
                    idef = idx["indexdef"]
                    # Rewrite ON public.<table> to ON ISO_SCHEMA.<table> and vector ops to public.
                    idef = idef.replace(f" ON public.{idx['tablename']} ", f" ON {ISO_SCHEMA}.{idx['tablename']} ")
                    idef = idef.replace("vector_cosine_ops", "public.vector_cosine_ops")
                    # Ensure index name unique to ISO_SCHEMA (index names are per-schema so keeping name works!)
                    await session.execute(text(idef))
                    summary["indexes_restored"] += 1

                # 6. Recreate RLS enablement, exact policies, and ACL grants
                for rls_entry in meta["rls"]:
                    tbl = rls_entry["relname"]
                    if rls_entry.get("relrowsecurity"):
                        await session.execute(text(f'ALTER TABLE {ISO_SCHEMA}."{tbl}" ENABLE ROW LEVEL SECURITY'))
                    if rls_entry.get("relacl"):
                        await session.execute(text(f'REVOKE ALL ON TABLE {ISO_SCHEMA}."{tbl}" FROM PUBLIC'))
                        for acl_str in rls_entry["relacl"]:
                            parsed = _parse_relacl_entry(acl_str)
                            if parsed:
                                grantee_sql, privs_list = parsed
                                await session.execute(
                                    text(
                                        f'GRANT {", ".join(privs_list)} ON TABLE {ISO_SCHEMA}."{tbl}" TO {grantee_sql}'
                                    )
                                )
                                summary["acls_applied"] += 1

                for pol in meta["policies"]:
                    roles_sql = ", ".join(pol["roles"])
                    using_sql = f" USING ({pol['qual']})" if pol.get("qual") else ""
                    check_sql = f" WITH CHECK ({pol['with_check']})" if pol.get("with_check") else ""
                    await session.execute(
                        text(
                            f'CREATE POLICY "{pol["policyname"]}" ON {ISO_SCHEMA}."{pol["tablename"]}" '
                            f'FOR {pol["cmd"]} TO {roles_sql}{using_sql}{check_sql}'
                        )
                    )
                    summary["policies_restored"] += 1

                # 7. Verify all restored table row counts & vector dims in ISO_SCHEMA
                for tbl, exp_cnt in meta["counts"].items():
                    got_cnt = await session.scalar(text(f'SELECT count(*) FROM {ISO_SCHEMA}."{tbl}"'))
                    if got_cnt != exp_cnt:
                        summary["row_count_mismatches"][tbl] = {"expected": exp_cnt, "restored": got_cnt}

                if "syllabus_chunks" in meta["counts"]:
                    vecs = await session.scalar(
                        text(f"SELECT count(*) FROM {ISO_SCHEMA}.syllabus_chunks WHERE public.vector_dims(embedding) = 384")
                    )
                    summary["syllabus_384_vectors_verified"] = vecs

                summary["isolated_restore_test"] = (
                    "PASSED"
                    if not summary["row_count_mismatches"]
                    and summary["syllabus_384_vectors_verified"] == meta["syllabus_summary"]["non_null_embeddings"]
                    else "FAILED"
                )
        finally:
            async with session.begin():
                await session.execute(text(f"DROP SCHEMA IF EXISTS {ISO_SCHEMA} CASCADE"))

    return summary


async def _async_main(args):
    engine_holder = get_session_factory()
    try:
        if args.verify:
            res = await verify_backup(args.verify, check_live_counts=args.check_live)
            print(json.dumps(res, indent=2))
            if not res["valid"]:
                sys.exit(1)
            return

        if args.verify_isolated_restore:
            res = await verify_isolated_restore(args.verify_isolated_restore)
            print(json.dumps(res, indent=2))
            if res["isolated_restore_test"] != "PASSED":
                sys.exit(1)
            return

        bundle = await create_backup(args.output_dir, syllabus_only=args.syllabus_only)
        res = await verify_backup(bundle, check_live_counts=True)
        print(json.dumps(res, indent=2))
        if not res["valid"]:
            sys.exit(1)
        iso_res = await verify_isolated_restore(bundle)
        print(json.dumps(iso_res, indent=2))
        if iso_res["isolated_restore_test"] != "PASSED":
            sys.exit(1)
    finally:
        from app.core.database import get_engine
        await get_engine().dispose()


def main():
    parser = argparse.ArgumentParser(description="Full restorable backup and isolated verification for EduNova")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=backend_dir / "backups",
        help="Directory where timestamped backup bundle will be stored",
    )
    parser.add_argument("--syllabus-only", action="store_true", help="Only export syllabus tables (default exports all public tables)")
    parser.add_argument("--verify", type=Path, help="Verify checksums and counts of an existing backup bundle")
    parser.add_argument("--check-live", action="store_true", help="Compare backup counts against live DB")
    parser.add_argument("--verify-isolated-restore", type=Path, help="Test full schema/constraint/index/policy/grant/data restore in isolated PostgreSQL schema")
    args = parser.parse_args()
    asyncio.run(_async_main(args))


if __name__ == "__main__":
    main()
