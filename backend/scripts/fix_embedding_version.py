import sqlite3

db = sqlite3.connect('backend/models/edunova_syllabus_populated.db')
cur = db.cursor()

# Update embedding_version to '1.0' for all chunks so vector search matches!
cur.execute("UPDATE syllabus_chunks SET embedding_version = '1.0'")
db.commit()

# Now check how many chunks match searchByVector:
cur.execute("""
    SELECT count(*) 
    FROM syllabus_chunks 
    WHERE embedding IS NOT NULL 
      AND (embedding_model = 'intfloat/multilingual-e5-small' OR embedding_model IS NULL)
      AND (embedding_version = '1.0' OR embedding_version IS NULL)
      AND board = 'CBSE' AND class_grade = '10' AND subject LIKE '%Science%'
""")
print("Vector matches with version=1.0:", cur.fetchone()[0])

# Check chunks from Chapter 1 Chemical Reactions
cur.execute("""
    SELECT chunk_id, chapter_title, substr(content, 1, 100), length(embedding)
    FROM syllabus_chunks
    WHERE chapter_title LIKE '%chemical%'
""")
rows = cur.fetchall()
print(f"Chemical Reactions chunks ({len(rows)}):")
for r in rows:
    print(" -", r[0], "|", r[1], "|", r[3], "bytes |", r[2])

db.close()
