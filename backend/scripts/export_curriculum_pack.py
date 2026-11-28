import asyncio
import sqlite3
import struct
import math
import hashlib
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from app.core.config import settings

async def export_pack():
    print("Exporting CBSE Class 10 Science curriculum pack from Supabase...")
    engine = create_async_engine(settings.async_database_url)
    
    out_db = Path("backend/models/edunova_syllabus_populated.db")
    if out_db.exists():
        out_db.unlink()
        
    sqlite_conn = sqlite3.connect(str(out_db))
    cur = sqlite_conn.cursor()
    
    # Schema v2
    cur.execute("""
        CREATE TABLE syllabus_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chunk_id TEXT UNIQUE NOT NULL,
            board TEXT NOT NULL,
            class_grade TEXT NOT NULL,
            subject TEXT NOT NULL,
            chapter_title TEXT NOT NULL,
            section_title TEXT,
            page_reference TEXT,
            content TEXT NOT NULL,
            source_id TEXT,
            corpus_version TEXT,
            language TEXT DEFAULT 'en',
            content_hash TEXT,
            embedding BLOB,
            embedding_model TEXT,
            embedding_version TEXT,
            created_at TEXT,
            updated_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE syllabus_packs (
            pack_id TEXT PRIMARY KEY,
            board TEXT NOT NULL,
            class_grade TEXT NOT NULL,
            subject TEXT NOT NULL,
            academic_year TEXT,
            corpus_version TEXT,
            content_hash TEXT,
            chunk_count INTEGER,
            last_synced_at INTEGER
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_board ON syllabus_chunks(board)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_class ON syllabus_chunks(class_grade)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_subject ON syllabus_chunks(subject)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_chapter ON syllabus_chunks(chapter_title)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_chunk_id ON syllabus_chunks(chunk_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sc_hash ON syllabus_chunks(content_hash)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sp_pack_id ON syllabus_packs(pack_id)")

    async with engine.connect() as conn:
        res = await conn.execute(text("""
            SELECT 
                sc.id, sc.board, sc.class_grade, sc.subject,
                COALESCE(sc.chapter, 'Chemical Reactions and Equations') as chapter,
                sc.section, sc.page_reference, sc.content,
                sc.source_id, sc.corpus_version, sc.language,
                sc.content_hash, sc.embedding::text,
                sc.embedding_model, sc.embedding_version
            FROM syllabus_chunks sc
            JOIN syllabus_documents sd ON sc.document_id = sd.id
            WHERE sc.class_grade = '10' 
              AND sc.subject ILIKE '%science%'
              AND sc.embedding IS NOT NULL
            ORDER BY sc.chapter, sc.chunk_index
        """))
        rows = res.fetchall()
        print(f"Fetched {len(rows)} Class 10 Science chunks from Supabase.")
        
        sqlite_conn.execute("BEGIN TRANSACTION")
        inserted = 0
        all_hashes = []
        for r in rows:
            cid, board, grade, subject, chapter, section, page_ref, content, source_id, corpus_v, lang, chash, emb_str, emb_model, emb_v = r
            if not emb_str:
                continue
            vals = [float(x) for x in emb_str.strip('[]').split(',')]
            blob = struct.pack(f"<{len(vals)}f", *vals)
            
            cur.execute("""
                INSERT OR REPLACE INTO syllabus_chunks (
                    chunk_id, board, class_grade, subject, chapter_title, section_title,
                    page_reference, content, source_id, corpus_version, language,
                    content_hash, embedding, embedding_model, embedding_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                cid, board or "CBSE", grade or "10", "Science",
                chapter, section, page_ref, content, source_id, corpus_v or "1.0",
                lang or "en", chash or "", blob,
                emb_model or "intfloat/multilingual-e5-small", emb_v or "1.0"
            ))
            inserted += 1
            all_hashes.append(chash or cid)
            
        # Also pack record
        combined_hash = hashlib.sha256("".join(sorted(all_hashes)).encode("utf-8")).hexdigest()
        cur.execute("""
            INSERT OR REPLACE INTO syllabus_packs (
                pack_id, board, class_grade, subject, academic_year,
                corpus_version, content_hash, chunk_count, last_synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "cbse-10-science", "CBSE", "10", "Science", "2026-27",
            "1.0", combined_hash, inserted, 1792080000000
        ))
        
        sqlite_conn.commit()
        print(f"Successfully inserted {inserted} chunks into {out_db}")
        
    await engine.dispose()
    
    # Test verification
    test_cur = sqlite_conn.cursor()
    test_cur.execute("SELECT count(*) FROM syllabus_chunks WHERE content LIKE '%chemical%'")
    chem_cnt = test_cur.fetchone()[0]
    print(f"Chunks matching 'chemical': {chem_cnt}")
    
    test_cur.execute("SELECT chunk_id, chapter_title, substr(content, 1, 100) FROM syllabus_chunks WHERE content LIKE '%chemical%' LIMIT 3")
    for r in test_cur.fetchall():
        print("  -", r[0], "|", r[1], "|", r[2])
        
    sqlite_conn.close()
    print("Done!")

if __name__ == "__main__":
    asyncio.run(export_pack())
