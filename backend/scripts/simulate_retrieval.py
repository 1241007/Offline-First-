import sqlite3
import struct
import math

db = sqlite3.connect('backend/models/edunova_syllabus_populated.db')
cur = db.cursor()

query = 'What is a chemical reaction?'
clean_query = query.replace('"', '').strip()
raw_tokens = [t.lower() for t in clean_query.split()]
stopwords = {'a', 'about', 'an', 'and', 'are', 'as', 'at', 'be', 'by', 'for', 'from', 'has', 'he', 'in', 'is', 'it', 'its', 'of', 'on', 'that', 'the', 'to', 'was', 'were', 'will', 'with'}
keywords = [t for t in raw_tokens if len(t) >= 2 and t not in stopwords]
print('Keywords:', keywords)

# Test searchChunks
where = "c.board = ? AND c.class_grade = ? AND c.subject LIKE ?"
filter_args = ['CBSE', '10', '%Science%']
kw_clauses = []
for kw in keywords:
    p = f"%{kw}%"
    filter_args.extend([p, p, p])
    kw_clauses.append("(lower(c.content) LIKE ? OR lower(c.chapter_title) LIKE ? OR lower(c.subject) LIKE ?)")
where += " AND (" + " OR ".join(kw_clauses) + ")"

sql = f"SELECT c.chunk_id, c.chapter_title, substr(c.content, 1, 80) FROM syllabus_chunks c WHERE {where} LIMIT 5"
cur.execute(sql, filter_args)
rows = cur.fetchall()
print('Keyword matches count:', len(rows))
for r in rows:
    print(' -', r[0], '|', r[1], '|', r[2])

# Now check searchByVector query
cur.execute("""
    SELECT count(*) 
    FROM syllabus_chunks 
    WHERE embedding IS NOT NULL 
      AND (embedding_model = 'intfloat/multilingual-e5-small' OR embedding_model IS NULL)
      AND (embedding_version = '1.0' OR embedding_version IS NULL)
      AND board = 'CBSE' AND class_grade = '10' AND subject LIKE '%Science%'
""")
vec_cnt = cur.fetchone()[0]
print("Chunks matching vector filters:", vec_cnt)

# Now check: what are the distinct subjects in syllabus_chunks?
cur.execute("SELECT DISTINCT board, class_grade, subject FROM syllabus_chunks")
print("Distinct boards/grades/subjects in DB:", cur.fetchall())

db.close()
