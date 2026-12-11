package com.offline_First.data.local

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.util.Log
import com.offline_First.domain.model.RetrievedChunk
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.sqrt

private const val TAG = "SyllabusDatabase"
private const val SYLLABUS_DB_NAME = "edunova_syllabus.db"
// Bumped from version 1 to 2 to safely migrate away from unsupported SQLite FTS5 module
// on Android and enable safe LIKE-based search plus 384-dimensional vector embeddings.
private const val SYLLABUS_DB_VERSION = 5

/** Data class representing a locally installed syllabus pack record. */
data class InstalledPackRecord(
    val packId: String,
    val board: String,
    val classGrade: String,
    val subject: String,
    val academicYear: String? = "2026-27",
    val corpusVersion: String? = "1.0",
    val chunkCount: Int = 0,
    val contentHash: String? = null,
    val lastSyncedAt: Long = 0L,
    val embeddingFingerprint: String? = null
)

/** Persistent sync checkpoint for resumable paginated pack downloads. */
data class SyncCheckpointRecord(
    val packId: String,
    val manifestHash: String?,
    val embeddingFingerprint: String?,
    val expectedChunks: Int,
    val lastCursor: String?,
    val downloadedChunks: Int,
    val updatedAt: Long
)

/** Data class for inserting or syncing syllabus chunks with precomputed embeddings. */
data class SyllabusChunkRecord(
    val chunkId: String,
    val board: String,
    val classGrade: String,
    val subject: String,
    val chapterTitle: String,
    val sectionTitle: String? = null,
    val pageReference: String? = null,
    val content: String,
    val sourceId: String? = null,
    val corpusVersion: String? = null,
    val language: String = "en",
    val contentHash: String? = null,
    val embedding: FloatArray? = null,
    val embeddingModel: String? = null,
    val embeddingVersion: String? = null,
    val packId: String? = null
)

/**
 * Android SQLite database for curriculum syllabus content and offline retrieval.
 *
 * Replaces the unverified FTS5 virtual table with a robust, Android API 24+ compatible
 * LIKE-based keyword search combined with local cosine-similarity vector search over
 * precomputed 384-dimensional multilingual embeddings.
 *
 * Upgrades safely from existing DB v1 instances without deleting existing records.
 */
open class SyllabusDatabase(context: Context) : SQLiteOpenHelper(
    context,
    SYLLABUS_DB_NAME,
    null,
    SYLLABUS_DB_VERSION
) {

    companion object {
        const val TABLE_CHUNKS = "syllabus_chunks"
        const val TABLE_PACKS = "syllabus_packs"
        const val TABLE_SYNC_STAGING = "syllabus_sync_staging"
        const val TABLE_SYNC_PROGRESS = "syllabus_sync_progress"
        const val DATABASE_VERSION = SYLLABUS_DB_VERSION
        const val EMBEDDING_DIMENSION = 384

        fun normalizeSubject(subject: String): String {
            return subject.trim().lowercase().replace(Regex("[\\s_-]+"), " ").trim()
        }

        private val SENIOR_SECONDARY_SCIENCE_SUBJECTS = setOf(
            "science",
            "physics",
            "chemistry",
            "biology",
            "mathematics",
            "computer science"
        )

        private val SENIOR_SECONDARY_COMMERCE_SUBJECTS = setOf(
            "commerce",
            "accountancy",
            "business studies",
            "economics",
            "mathematics"
        )

        private const val VECTOR_CANDIDATE_RERANK_THRESHOLD = 250

        internal fun allowedNormalizedSubjects(
            targetSubject: String?,
            classGrade: String?
        ): List<String> {
            if (targetSubject.isNullOrBlank()) return emptyList()
            val normTarget = normalizeSubject(targetSubject)
            val result = linkedSetOf(normTarget)
            val gradeNum = classGrade?.filter { it.isDigit() }?.toIntOrNull()
            if (gradeNum == 11 || gradeNum == 12) {
                if (normTarget == "science") result.addAll(SENIOR_SECONDARY_SCIENCE_SUBJECTS)
                if (normTarget == "commerce") result.addAll(SENIOR_SECONDARY_COMMERCE_SUBJECTS)
            }
            return result.toList()
        }

        internal fun appendSubjectSqlFilter(
            subjectColumnExpr: String,
            targetSubject: String?,
            classGrade: String?,
            whereClauses: MutableList<String>,
            args: MutableList<String>
        ) {
            val allowed = allowedNormalizedSubjects(targetSubject, classGrade)
            if (allowed.isEmpty()) return
            val placeholders = allowed.joinToString(", ") { "?" }
            whereClauses.add("lower(trim(replace(replace($subjectColumnExpr, '_', ' '), '-', ' '))) IN ($placeholders)")
            args.addAll(allowed)
        }

        /**
         * Returns true when a chunk's subject matches the requested profile subject.
         * For senior secondary grades (11/12), stream names like "science" or "commerce"
         * match their constituent subject packs.
         */
        internal fun matchesSubject(
            chunkSubject: String,
            targetSubject: String?,
            classGrade: String?
        ): Boolean {
            if (targetSubject == null) return true
            val normChunk = normalizeSubject(chunkSubject)
            if (normChunk == targetSubject) return true
            val gradeNum = classGrade?.filter { it.isDigit() }?.toIntOrNull()
            if (gradeNum == 11 || gradeNum == 12) {
                if (targetSubject == "science" && normChunk in SENIOR_SECONDARY_SCIENCE_SUBJECTS) return true
                if (targetSubject == "commerce" && normChunk in SENIOR_SECONDARY_COMMERCE_SUBJECTS) return true
            }
            return false
        }

        // Common short stop words that do not add keyword filtering value
        private val STOPWORDS = setOf(
            "a", "about", "an", "and", "are", "as", "at", "be", "by", "for", "from",
            "has", "he", "how", "in", "is", "it", "its", "of", "on", "that", "the",
            "to", "was", "were", "what", "when", "where", "which", "who", "whom",
            "whose", "why", "will", "with"
        )

        /**
         * Matches whole-word tokens (or word-start 5-char stem for tokens >= 6 chars)
         * to prevent substring false positives such as "mining" matching "determining".
         */
        internal fun containsWordOrStem(textLower: String, token: String): Boolean {
            if (token.isBlank() || textLower.isBlank()) return false
            val escaped = Regex.escape(token)
            if (Regex("\\b$escaped\\b").containsMatchIn(textLower)) return true
            if (token.length >= 6) {
                val stem = Regex.escape(token.substring(0, 5))
                if (Regex("\\b$stem").containsMatchIn(textLower)) return true
            }
            return false
        }

        /**
         * Serializes a 384-element float array into raw 1536-byte little-endian BLOB.
         */
        fun floatArrayToBlob(vector: FloatArray?): ByteArray? {
            if (vector == null || vector.isEmpty()) return null
            val buffer = ByteBuffer.allocate(vector.size * 4).order(ByteOrder.LITTLE_ENDIAN)
            for (f in vector) {
                buffer.putFloat(f)
            }
            return buffer.array()
        }

        /**
         * Deserializes a raw little-endian BLOB into a float array.
         */
        fun blobToFloatArray(blob: ByteArray?): FloatArray? {
            if (blob == null || blob.isEmpty() || blob.size % 4 != 0) return null
            val count = blob.size / 4
            val buffer = ByteBuffer.wrap(blob).order(ByteOrder.LITTLE_ENDIAN)
            val result = FloatArray(count)
            for (i in 0 until count) {
                result[i] = buffer.float
            }
            return result
        }

        /**
         * Calculates cosine similarity between two float vectors.
         */
        fun cosineSimilarity(v1: FloatArray, v2: FloatArray): Float {
            if (v1.size != v2.size || v1.isEmpty()) return 0.0f
            var dot = 0.0f
            var norm1 = 0.0f
            var norm2 = 0.0f
            for (i in v1.indices) {
                val a = v1[i]
                val b = v2[i]
                dot += a * b
                norm1 += a * a
                norm2 += b * b
            }
            val denom = sqrt(norm1) * sqrt(norm2)
            return if (denom > 1e-9f) (dot / denom).coerceIn(-1.0f, 1.0f) else 0.0f
        }
    }

    override fun onCreate(db: SQLiteDatabase) {
        // 1. Core syllabus chunks table with full curriculum metadata and embedding storage
        db.execSQL("""
            CREATE TABLE IF NOT EXISTS $TABLE_CHUNKS (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chunk_id TEXT UNIQUE NOT NULL,
                pack_id TEXT,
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
        """.trimIndent())

        // 2. Syllabus packs metadata table for version tracking, integrity, and idempotency
        db.execSQL("""
            CREATE TABLE IF NOT EXISTS $TABLE_PACKS (
                pack_id TEXT PRIMARY KEY,
                board TEXT NOT NULL,
                class_grade TEXT NOT NULL,
                subject TEXT NOT NULL,
                academic_year TEXT,
                corpus_version TEXT,
                content_hash TEXT,
                chunk_count INTEGER,
                last_synced_at INTEGER,
                embedding_fingerprint TEXT DEFAULT ''
            )
        """.trimIndent())

        // 3. Staging & progress tables for crash-safe resumable pagination
        createSyncStagingTables(db)

        // 4. High-performance B-tree indexes for fast curriculum filtering and keyword lookups
        createIndexes(db)
    }

    private fun createSyncStagingTables(db: SQLiteDatabase) {
        db.execSQL("""
            CREATE TABLE IF NOT EXISTS $TABLE_SYNC_STAGING (
                pack_id TEXT NOT NULL,
                chunk_id TEXT NOT NULL,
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
                PRIMARY KEY (pack_id, chunk_id)
            )
        """.trimIndent())

        db.execSQL("""
            CREATE TABLE IF NOT EXISTS $TABLE_SYNC_PROGRESS (
                pack_id TEXT PRIMARY KEY,
                manifest_hash TEXT,
                embedding_fingerprint TEXT,
                expected_chunks INTEGER DEFAULT 0,
                last_cursor TEXT,
                downloaded_chunks INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0
            )
        """.trimIndent())
    }

    private fun createIndexes(db: SQLiteDatabase) {
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_board ON $TABLE_CHUNKS(board)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_class ON $TABLE_CHUNKS(class_grade)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_subject ON $TABLE_CHUNKS(subject)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_board_class_subject ON $TABLE_CHUNKS(board, class_grade, subject)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_chapter ON $TABLE_CHUNKS(chapter_title)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_chunk_id ON $TABLE_CHUNKS(chunk_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_pack_id ON $TABLE_CHUNKS(pack_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_hash ON $TABLE_CHUNKS(content_hash)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_sp_pack_id ON $TABLE_PACKS(pack_id)")
    }

    private fun hasColumn(db: SQLiteDatabase, tableName: String, columnName: String): Boolean {
        val cursor = db.rawQuery("PRAGMA table_info($tableName)", null)
        cursor.use { c ->
            val nameIdx = c.getColumnIndex("name")
            while (c.moveToNext()) {
                if (nameIdx >= 0 && c.getString(nameIdx).equals(columnName, ignoreCase = true)) {
                    return true
                }
            }
        }
        return false
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        Log.i(TAG, "Upgrading database from version $oldVersion to $newVersion")
        if (oldVersion < 2) {
            // Safe upgrade path from v1 (which had FTS5 dependencies) to v2
            // 1. Remove legacy FTS5 triggers safely
            val triggers = listOf("chunks_ai", "chunks_ad", "chunks_au")
            for (trigger in triggers) {
                try {
                    db.execSQL("DROP TRIGGER IF EXISTS $trigger")
                } catch (e: Exception) {
                    Log.w(TAG, "Could not drop legacy trigger $trigger: ${e.message}")
                }
            }

            // 2. Remove legacy FTS5 virtual table if it exists
            try {
                db.execSQL("DROP TABLE IF EXISTS chunks_fts")
            } catch (e: Exception) {
                Log.w(TAG, "Could not drop legacy virtual table chunks_fts: ${e.message}")
            }

            // 3. Inspect existing syllabus_chunks columns and add any missing ones without dropping rows
            try {
                val existingCols = mutableSetOf<String>()
                val cursor = db.rawQuery("PRAGMA table_info($TABLE_CHUNKS)", null)
                cursor.use { c ->
                    val nameIdx = c.getColumnIndex("name")
                    while (c.moveToNext()) {
                        if (nameIdx >= 0) {
                            existingCols.add(c.getString(nameIdx).lowercase())
                        }
                    }
                }

                val columnsToAdd = listOf(
                    "language" to "TEXT DEFAULT 'en'",
                    "content_hash" to "TEXT",
                    "embedding" to "BLOB",
                    "embedding_model" to "TEXT",
                    "embedding_version" to "TEXT",
                    "created_at" to "TEXT",
                    "updated_at" to "TEXT"
                )

                for ((colName, colType) in columnsToAdd) {
                    if (!existingCols.contains(colName.lowercase())) {
                        db.execSQL("ALTER TABLE $TABLE_CHUNKS ADD COLUMN $colName $colType")
                        Log.i(TAG, "Added column $colName to $TABLE_CHUNKS")
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Failed to safely migrate columns on $TABLE_CHUNKS: ${e.message}", e)
            }

            // 4. Ensure indexes exist
            createIndexes(db)
        }

        if (oldVersion < 3) {
            try {
                if (!hasColumn(db, TABLE_CHUNKS, "pack_id")) {
                    db.execSQL("ALTER TABLE $TABLE_CHUNKS ADD COLUMN pack_id TEXT DEFAULT NULL")
                    db.execSQL("CREATE INDEX IF NOT EXISTS idx_sc_pack_id ON $TABLE_CHUNKS(pack_id)")
                }
                // Backfill existing chunks only when exactly one installed pack matches (board, class_grade, subject)
                db.execSQL("""
                    UPDATE $TABLE_CHUNKS
                    SET pack_id = (
                        SELECT sp.pack_id FROM $TABLE_PACKS sp
                        WHERE sp.board = $TABLE_CHUNKS.board
                          AND sp.class_grade = $TABLE_CHUNKS.class_grade
                          AND sp.subject = $TABLE_CHUNKS.subject
                    )
                    WHERE pack_id IS NULL
                      AND (
                        SELECT COUNT(*) FROM $TABLE_PACKS sp
                        WHERE sp.board = $TABLE_CHUNKS.board
                          AND sp.class_grade = $TABLE_CHUNKS.class_grade
                          AND sp.subject = $TABLE_CHUNKS.subject
                      ) = 1
                """.trimIndent())
                Log.i(TAG, "Successfully migrated $TABLE_CHUNKS to v3 with pack_id and unambiguous backfill")
            } catch (e: Exception) {
                Log.e(TAG, "Failed to migrate $TABLE_CHUNKS to v3: ${e.message}", e)
                throw e
            }
        }
        if (oldVersion < 4) {
            try {
                if (!hasColumn(db, TABLE_PACKS, "embedding_fingerprint")) {
                    db.execSQL("ALTER TABLE $TABLE_PACKS ADD COLUMN embedding_fingerprint TEXT DEFAULT ''")
                }
                createSyncStagingTables(db)
                Log.i(TAG, "Successfully migrated $TABLE_PACKS to v4 with embedding_fingerprint and sync staging")
            } catch (e: Exception) {
                Log.e(TAG, "Failed to migrate database to v4: ${e.message}", e)
                throw e
            }
        }
        if (oldVersion < 5) {
            createIndexes(db)
            Log.i(TAG, "Successfully migrated $TABLE_CHUNKS to v5 with composite (board, class_grade, subject) index")
        }
    }

    /**
     * Backward-compatible rebuild index stub.
     * With standard B-tree tables, SQLite handles indexing automatically.
     */
    fun rebuildIndex() {
        // No-op for B-tree tables. Safe to call from existing code without exceptions.
    }

    /**
     * Inserts or updates a single syllabus chunk.
     */
    fun insertChunk(
        chunkId: String,
        board: String,
        classGrade: String,
        subject: String,
        chapterTitle: String,
        sectionTitle: String?,
        pageReference: String?,
        content: String,
        sourceId: String? = null,
        corpusVersion: String? = null,
        language: String = "en",
        contentHash: String? = null,
        embedding: FloatArray? = null,
        embeddingModel: String? = if (embedding != null) E5EmbeddingService.MODEL_ID else null,
        embeddingVersion: String? = if (embedding != null) E5EmbeddingService.MODEL_VERSION else null
    ): Long {
        val cv = ContentValues().apply {
            put("chunk_id", chunkId)
            put("board", board)
            put("class_grade", classGrade)
            put("subject", subject)
            put("chapter_title", chapterTitle)
            put("section_title", sectionTitle)
            put("page_reference", pageReference)
            put("content", content)
            put("source_id", sourceId)
            put("corpus_version", corpusVersion)
            put("language", language)
            put("content_hash", contentHash)
            if (embedding != null) {
                put("embedding", floatArrayToBlob(embedding))
            }
            put("embedding_model", embeddingModel)
            put("embedding_version", embeddingVersion)
            put("updated_at", System.currentTimeMillis().toString())
        }
        return writableDatabase.insertWithOnConflict(
            TABLE_CHUNKS,
            null,
            cv,
            SQLiteDatabase.CONFLICT_REPLACE
        )
    }

    /**
     * Updates an existing chunk's content.
     */
    fun updateChunkContent(chunkId: String, newContent: String): Int {
        val cv = ContentValues().apply {
            put("content", newContent)
            put("updated_at", System.currentTimeMillis().toString())
        }
        return writableDatabase.update(
            TABLE_CHUNKS,
            cv,
            "chunk_id = ?",
            arrayOf(chunkId)
        )
    }

    /**
     * Deletes a chunk by chunk_id.
     */
    fun deleteChunk(chunkId: String): Int {
        return writableDatabase.delete(
            TABLE_CHUNKS,
            "chunk_id = ?",
            arrayOf(chunkId)
        )
    }

    /**
     * Bulk imports a syllabus pack from legacy map format.
     */
    fun importSyllabusPack(chunks: List<Map<String, String>>) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (item in chunks) {
                val cv = ContentValues().apply {
                    put("chunk_id", item["chunk_id"] ?: java.util.UUID.randomUUID().toString())
                    put("board", item["board"] ?: "CBSE")
                    put("class_grade", item["class_grade"] ?: "10")
                    put("subject", item["subject"] ?: "Science")
                    put("chapter_title", item["chapter_title"] ?: "General")
                    put("section_title", item["section_title"])
                    put("page_reference", item["page_reference"])
                    put("content", item["content"] ?: "")
                    put("source_id", item["source_id"])
                    put("corpus_version", item["corpus_version"])
                    put("language", item["language"] ?: "en")
                    put("content_hash", item["content_hash"])
                    put("embedding_model", item["embedding_model"])
                    put("embedding_version", item["embedding_version"])
                }
                db.insertWithOnConflict(TABLE_CHUNKS, null, cv, SQLiteDatabase.CONFLICT_REPLACE)
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Bulk imports syllabus chunk records including precomputed vector embeddings.
     */
    open fun importSyllabusRecords(records: List<SyllabusChunkRecord>) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (rec in records) {
                val cv = ContentValues().apply {
                    put("chunk_id", rec.chunkId)
                    put("board", rec.board)
                    put("class_grade", rec.classGrade)
                    put("subject", rec.subject)
                    put("chapter_title", rec.chapterTitle)
                    put("section_title", rec.sectionTitle)
                    put("page_reference", rec.pageReference)
                    put("content", rec.content)
                    put("source_id", rec.sourceId)
                    put("corpus_version", rec.corpusVersion)
                    put("language", rec.language)
                    put("content_hash", rec.contentHash)
                    if (rec.embedding != null) {
                        put("embedding", floatArrayToBlob(rec.embedding))
                    }
                    put("embedding_model", rec.embeddingModel)
                    put("embedding_version", rec.embeddingVersion)
                    put("updated_at", System.currentTimeMillis().toString())
                }
                db.insertWithOnConflict(TABLE_CHUNKS, null, cv, SQLiteDatabase.CONFLICT_REPLACE)
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Checks if a syllabus pack is available locally.
     */
    fun hasPack(board: String?, classGrade: String?, subject: String?): Boolean {
        val db = readableDatabase
        val whereClauses = mutableListOf<String>()
        val args = mutableListOf<String>()

        if (!board.isNullOrBlank()) {
            whereClauses.add("board = ?")
            args.add(board.trim())
        }
        if (!classGrade.isNullOrBlank()) {
            whereClauses.add("class_grade = ?")
            args.add(classGrade.trim())
        }
        val targetSubject = subject?.takeIf { it.isNotBlank() }?.let { normalizeSubject(it) }
        appendSubjectSqlFilter("subject", targetSubject, classGrade, whereClauses, args)

        val whereStr = if (whereClauses.isNotEmpty()) "WHERE " + whereClauses.joinToString(" AND ") else ""
        val cursor: Cursor = db.rawQuery("SELECT DISTINCT subject FROM $TABLE_CHUNKS $whereStr", args.toTypedArray())
        return cursor.use {
            while (it.moveToNext()) {
                val rowSubject = it.getString(0) ?: ""
                if (matchesSubject(rowSubject, targetSubject, classGrade)) {
                    return@use true
                }
            }
            false
        }
    }

    /**
     * Returns the distinct class grades installed in the local curriculum chunks table.
     */
    open fun getInstalledClasses(board: String? = null): List<String> {
        val db = readableDatabase
        val args = if (!board.isNullOrBlank()) arrayOf(board.trim()) else emptyArray()
        val where = if (!board.isNullOrBlank()) "WHERE board = ?" else ""
        val cursor = db.rawQuery("SELECT DISTINCT class_grade FROM $TABLE_CHUNKS $where", args)
        val list = mutableListOf<String>()
        cursor.use {
            while (it.moveToNext()) {
                list.add(it.getString(0))
            }
        }
        return list
    }

    /**
     * Determines whether the local curriculum coverage contains all core grade packs
     * (e.g. Classes 9, 10, 11, 12 for CBSE secondary/senior secondary).
     */
    open fun isCurriculumCoverageComplete(board: String? = null): Boolean {
        val installed = getInstalledClasses(board).toSet()
        val standardGrades = setOf("9", "10", "11", "12")
        return standardGrades.all { it in installed }
    }

    /**
     * Records successful syllabus pack synchronization with its deterministic content hash.
     */
    open fun recordPackSync(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String? = "2026-27",
        corpusVersion: String? = "1.0",
        contentHash: String? = null,
        chunkCount: Int = 0
    ) {
        val cv = ContentValues().apply {
            put("pack_id", packId)
            put("board", board)
            put("class_grade", classGrade)
            put("subject", subject)
            put("academic_year", academicYear)
            put("corpus_version", corpusVersion)
            put("content_hash", contentHash)
            put("chunk_count", chunkCount)
            put("last_synced_at", System.currentTimeMillis())
        }
        writableDatabase.insertWithOnConflict(
            TABLE_PACKS,
            null,
            cv,
            SQLiteDatabase.CONFLICT_REPLACE
        )
    }

    /**
     * Atomically replaces all chunks for a curriculum pack and updates the pack sync record
     * in a single ACID transaction. If any failure occurs during staging or writing, the
     * previous pack chunks and metadata remain completely uncorrupted.
     */
    open fun replacePackChunks(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String? = "2026-27",
        corpusVersion: String? = "1.0",
        contentHash: String? = null,
        records: List<SyllabusChunkRecord>
    ) {
        replacePackChunks(
            packId = packId,
            board = board,
            classGrade = classGrade,
            subject = subject,
            academicYear = academicYear,
            corpusVersion = corpusVersion,
            contentHash = contentHash,
            records = records,
            embeddingFingerprint = null
        )
    }

    open fun replacePackChunks(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String? = "2026-27",
        corpusVersion: String? = "1.0",
        contentHash: String? = null,
        records: List<SyllabusChunkRecord>,
        embeddingFingerprint: String?
    ) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            // 1. Delete previous chunks for this exact pack_id
            val deletedByPackId = db.delete(
                TABLE_CHUNKS,
                "pack_id = ?",
                arrayOf(packId)
            )

            // If no chunks were tagged with this pack_id (e.g. legacy records),
            // verify that ownership is unambiguous before deleting by board/class/subject
            if (deletedByPackId == 0) {
                val matchingPacksCount = db.rawQuery(
                    "SELECT COUNT(*) FROM $TABLE_PACKS WHERE board = ? AND class_grade = ? AND subject = ?",
                    arrayOf(board, classGrade, subject)
                ).use { if (it.moveToFirst()) it.getInt(0) else 0 }
                if (matchingPacksCount <= 1) {
                    db.delete(
                        TABLE_CHUNKS,
                        "pack_id IS NULL AND board = ? AND class_grade = ? AND subject = ?",
                        arrayOf(board, classGrade, subject)
                    )
                }
            }

            // 2. Insert all new staged records tagged with the exact pack_id
            for (rec in records) {
                val cv = ContentValues().apply {
                    put("chunk_id", rec.chunkId)
                    put("pack_id", packId)
                    put("board", rec.board)
                    put("class_grade", rec.classGrade)
                    put("subject", rec.subject)
                    put("chapter_title", rec.chapterTitle)
                    put("section_title", rec.sectionTitle)
                    put("page_reference", rec.pageReference)
                    put("content", rec.content)
                    put("source_id", rec.sourceId)
                    put("corpus_version", rec.corpusVersion)
                    put("language", rec.language)
                    put("content_hash", rec.contentHash)
                    if (rec.embedding != null) {
                        put("embedding", floatArrayToBlob(rec.embedding))
                    }
                    put("embedding_model", rec.embeddingModel)
                    put("embedding_version", rec.embeddingVersion)
                    put("updated_at", System.currentTimeMillis().toString())
                }
                db.insertWithOnConflict(TABLE_CHUNKS, null, cv, SQLiteDatabase.CONFLICT_REPLACE)
            }

            // 3. Atomically update syllabus_packs table
            val packCv = ContentValues().apply {
                put("pack_id", packId)
                put("board", board)
                put("class_grade", classGrade)
                put("subject", subject)
                put("academic_year", academicYear)
                put("corpus_version", corpusVersion)
                put("content_hash", contentHash)
                put("chunk_count", records.size)
                put("last_synced_at", System.currentTimeMillis())
                put("embedding_fingerprint", embeddingFingerprint ?: "")
            }
            db.insertWithOnConflict(
                TABLE_PACKS,
                null,
                packCv,
                SQLiteDatabase.CONFLICT_REPLACE
            )

            db.setTransactionSuccessful()
            Log.i(TAG, "Atomically replaced pack '$packId' with ${records.size} chunks (hash: $contentHash)")
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Safely and atomically deletes a single syllabus pack and its associated chunks,
     * strictly preserving all other packs, chat history, user memories, and model files.
     */
    open fun deletePack(packId: String): Boolean {
        val db = writableDatabase
        val cursor = db.rawQuery(
            "SELECT board, class_grade, subject FROM $TABLE_PACKS WHERE pack_id = ?",
            arrayOf(packId)
        )
        val packInfo = cursor.use { c ->
            if (c.moveToFirst()) Triple(c.getString(0), c.getString(1), c.getString(2)) else null
        } ?: return false

        db.beginTransaction()
        try {
            // Delete chunks tagged with this pack_id
            db.delete(TABLE_CHUNKS, "pack_id = ?", arrayOf(packId))

            // If legacy chunks with null pack_id exist, delete only if unambiguous
            val matchingPacksCount = db.rawQuery(
                "SELECT COUNT(*) FROM $TABLE_PACKS WHERE board = ? AND class_grade = ? AND subject = ?",
                arrayOf(packInfo.first, packInfo.second, packInfo.third)
            ).use { if (it.moveToFirst()) it.getInt(0) else 0 }
            if (matchingPacksCount <= 1) {
                db.delete(
                    TABLE_CHUNKS,
                    "pack_id IS NULL AND board = ? AND class_grade = ? AND subject = ?",
                    arrayOf(packInfo.first, packInfo.second, packInfo.third)
                )
            }

            // Delete pack metadata
            db.delete(TABLE_PACKS, "pack_id = ?", arrayOf(packId))
            db.setTransactionSuccessful()
            Log.i(TAG, "Safely deleted syllabus pack '$packId' and its associated chunks")
            return true
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Returns all locally installed syllabus packs.
     */
    open fun getInstalledPacks(): List<InstalledPackRecord> {
        val db = readableDatabase
        val cursor = db.rawQuery(
            "SELECT pack_id, board, class_grade, subject, academic_year, corpus_version, chunk_count, content_hash, last_synced_at, embedding_fingerprint FROM $TABLE_PACKS ORDER BY board, class_grade, subject",
            null
        )
        val list = mutableListOf<InstalledPackRecord>()
        cursor.use { c ->
            while (c.moveToNext()) {
                list.add(
                    InstalledPackRecord(
                        packId = c.getString(0),
                        board = c.getString(1),
                        classGrade = c.getString(2),
                        subject = c.getString(3),
                        academicYear = c.getString(4),
                        corpusVersion = c.getString(5),
                        chunkCount = c.getInt(6),
                        contentHash = c.getString(7),
                        lastSyncedAt = c.getLong(8),
                        embeddingFingerprint = c.getString(9)
                    )
                )
            }
        }
        return list
    }

    /**
     * Retrieves an installed pack by its unique pack_id.
     */
    open fun getInstalledPack(packId: String): InstalledPackRecord? {
        val db = readableDatabase
        val cursor = db.rawQuery(
            "SELECT pack_id, board, class_grade, subject, academic_year, corpus_version, chunk_count, content_hash, last_synced_at, embedding_fingerprint FROM $TABLE_PACKS WHERE pack_id = ?",
            arrayOf(packId)
        )
        return cursor.use { c ->
            if (c.moveToFirst()) {
                InstalledPackRecord(
                    packId = c.getString(0),
                    board = c.getString(1),
                    classGrade = c.getString(2),
                    subject = c.getString(3),
                    academicYear = c.getString(4),
                    corpusVersion = c.getString(5),
                    chunkCount = c.getInt(6),
                    contentHash = c.getString(7),
                    lastSyncedAt = c.getLong(8),
                    embeddingFingerprint = c.getString(9)
                )
            } else null
        }
    }

    /**
     * Retrieves an installed pack matching board, class grade, and normalized subject.
     */
    open fun getInstalledPack(board: String, classGrade: String, subject: String): InstalledPackRecord? {
        val normBoard = board.trim().lowercase()
        val normGrade = classGrade.trim().lowercase()
        val normSubject = normalizeSubject(subject)
        return getInstalledPacks().firstOrNull {
            it.board.trim().lowercase() == normBoard &&
                it.classGrade.trim().lowercase() == normGrade &&
                normalizeSubject(it.subject) == normSubject
        }
    }

    /**
     * Returns distinct ordered chapter titles from the locally installed syllabus chunks
     * matching the given (board, classGrade, subject) slice.
     */
    open fun getChaptersForSyllabus(
        board: String?,
        classGrade: String?,
        subject: String?
    ): List<String> {
        val db = readableDatabase
        val whereClauses = mutableListOf<String>()
        val args = mutableListOf<String>()
        if (!board.isNullOrBlank()) {
            whereClauses.add("board = ?")
            args.add(board.trim())
        }
        if (!classGrade.isNullOrBlank()) {
            whereClauses.add("class_grade = ?")
            args.add(classGrade.trim())
        }
        val targetSubject = subject?.takeIf { it.isNotBlank() }?.let { normalizeSubject(it) }
        appendSubjectSqlFilter("subject", targetSubject, classGrade, whereClauses, args)

        val whereSql = if (whereClauses.isNotEmpty()) "WHERE ${whereClauses.joinToString(" AND ")}" else ""
        val sql = """
            SELECT chapter_title
            FROM $TABLE_CHUNKS
            $whereSql
            GROUP BY chapter_title
            ORDER BY MIN(id) ASC
        """.trimIndent()

        val chapters = mutableListOf<String>()
        try {
            db.rawQuery(sql, args.toTypedArray()).use { c ->
                while (c.moveToNext()) {
                    val title = c.getString(0)?.trim()
                    if (!title.isNullOrBlank()) {
                        chapters.add(title)
                    }
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to query syllabus chapters: ${e.message}", e)
        }
        return chapters
    }

    /**
     * Retrieves the stored content hash for a locally synchronized pack.
     */
    open fun getPackContentHash(packId: String): String? {
        val db = readableDatabase
        val cursor = db.rawQuery("SELECT content_hash FROM $TABLE_PACKS WHERE pack_id = ?", arrayOf(packId))
        return cursor.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
    }

    /**
     * Retrieves the stored embedding pipeline fingerprint for a locally synchronized pack.
     */
    open fun getPackEmbeddingFingerprint(packId: String): String? {
        val db = readableDatabase
        val cursor = db.rawQuery("SELECT embedding_fingerprint FROM $TABLE_PACKS WHERE pack_id = ?", arrayOf(packId))
        return cursor.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
    }

    /**
     * Checks if the local pack is current by comparing remote content hash AND embedding pipeline
     * fingerprint. When remoteEmbeddingFingerprint is supplied, any pre-v4 or mismatched pack forces
     * an automatic refresh without destroying the existing local pack until replacement completes.
     */
    open fun isPackCurrent(packId: String, remoteContentHash: String?): Boolean {
        return isPackCurrent(packId, remoteContentHash, null)
    }

    open fun isPackCurrent(
        packId: String,
        remoteContentHash: String?,
        remoteEmbeddingFingerprint: String?
    ): Boolean {
        if (remoteEmbeddingFingerprint.isNullOrBlank()) {
            return isPackCurrent(packId, remoteContentHash)
        }
        if (remoteContentHash.isNullOrBlank()) return false
        val localHash = getPackContentHash(packId)
        if (localHash == null || !localHash.equals(remoteContentHash.trim(), ignoreCase = true)) {
            return false
        }
        val localFingerprint = getPackEmbeddingFingerprint(packId)
        return !localFingerprint.isNullOrBlank() &&
            localFingerprint.equals(remoteEmbeddingFingerprint.trim(), ignoreCase = true)
    }

    open fun getSyncCheckpoint(
        packId: String,
        manifestHash: String?,
        embeddingFingerprint: String?
    ): SyncCheckpointRecord? {
        val db = readableDatabase
        val cursor = db.rawQuery(
            "SELECT pack_id, manifest_hash, embedding_fingerprint, expected_chunks, last_cursor, downloaded_chunks, updated_at FROM $TABLE_SYNC_PROGRESS WHERE pack_id = ?",
            arrayOf(packId)
        )
        return cursor.use { c ->
            if (!c.moveToFirst()) return@use null
            val rec = SyncCheckpointRecord(
                packId = c.getString(0),
                manifestHash = c.getString(1),
                embeddingFingerprint = c.getString(2),
                expectedChunks = c.getInt(3),
                lastCursor = c.getString(4),
                downloadedChunks = c.getInt(5),
                updatedAt = c.getLong(6)
            )
            val hashMatch = (rec.manifestHash ?: "") == (manifestHash ?: "")
            val fpMatch = (rec.embeddingFingerprint ?: "") == (embeddingFingerprint ?: "")
            if (hashMatch && fpMatch) rec else null
        }
    }

    open fun saveSyncPageToStaging(
        packId: String,
        manifestHash: String?,
        embeddingFingerprint: String?,
        expectedChunks: Int,
        records: List<SyllabusChunkRecord>,
        nextCursor: String?
    ): Int {
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (rec in records) {
                val cv = ContentValues().apply {
                    put("pack_id", packId)
                    put("chunk_id", rec.chunkId)
                    put("board", rec.board)
                    put("class_grade", rec.classGrade)
                    put("subject", rec.subject)
                    put("chapter_title", rec.chapterTitle)
                    put("section_title", rec.sectionTitle)
                    put("page_reference", rec.pageReference)
                    put("content", rec.content)
                    put("source_id", rec.sourceId)
                    put("corpus_version", rec.corpusVersion)
                    put("language", rec.language)
                    put("content_hash", rec.contentHash)
                    if (rec.embedding != null) {
                        put("embedding", floatArrayToBlob(rec.embedding))
                    }
                    put("embedding_model", rec.embeddingModel)
                    put("embedding_version", rec.embeddingVersion)
                }
                db.insertWithOnConflict(TABLE_SYNC_STAGING, null, cv, SQLiteDatabase.CONFLICT_REPLACE)
            }
            val totalStaged = db.rawQuery(
                "SELECT COUNT(*) FROM $TABLE_SYNC_STAGING WHERE pack_id = ?",
                arrayOf(packId)
            ).use { if (it.moveToFirst()) it.getInt(0) else 0 }

            val progressCv = ContentValues().apply {
                put("pack_id", packId)
                put("manifest_hash", manifestHash)
                put("embedding_fingerprint", embeddingFingerprint)
                put("expected_chunks", expectedChunks)
                put("last_cursor", nextCursor)
                put("downloaded_chunks", totalStaged)
                put("updated_at", System.currentTimeMillis())
            }
            db.insertWithOnConflict(TABLE_SYNC_PROGRESS, null, progressCv, SQLiteDatabase.CONFLICT_REPLACE)
            db.setTransactionSuccessful()
            return totalStaged
        } finally {
            db.endTransaction()
        }
    }

    open fun getStagedCount(packId: String): Int {
        val cursor = readableDatabase.rawQuery(
            "SELECT COUNT(*) FROM $TABLE_SYNC_STAGING WHERE pack_id = ?",
            arrayOf(packId)
        )
        return cursor.use { if (it.moveToFirst()) it.getInt(0) else 0 }
    }

    open fun commitStagedPack(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String? = "2026-27",
        corpusVersion: String? = "1.0",
        contentHash: String? = null,
        embeddingFingerprint: String? = null
    ): Int {
        val stagedRecords = mutableListOf<SyllabusChunkRecord>()
        val cursor = readableDatabase.rawQuery(
            """
            SELECT chunk_id, board, class_grade, subject, chapter_title, section_title,
                   page_reference, content, source_id, corpus_version, language,
                   content_hash, embedding, embedding_model, embedding_version
            FROM $TABLE_SYNC_STAGING WHERE pack_id = ?
            """.trimIndent(),
            arrayOf(packId)
        )
        cursor.use { c ->
            while (c.moveToNext()) {
                stagedRecords.add(
                    SyllabusChunkRecord(
                        chunkId = c.getString(0),
                        board = c.getString(1),
                        classGrade = c.getString(2),
                        subject = c.getString(3),
                        chapterTitle = c.getString(4),
                        sectionTitle = c.getString(5),
                        pageReference = c.getString(6),
                        content = c.getString(7),
                        sourceId = c.getString(8),
                        corpusVersion = c.getString(9),
                        language = c.getString(10),
                        contentHash = c.getString(11),
                        embedding = blobToFloatArray(c.getBlob(12)),
                        embeddingModel = c.getString(13),
                        embeddingVersion = c.getString(14),
                        packId = packId
                    )
                )
            }
        }
        replacePackChunks(
            packId = packId,
            board = board,
            classGrade = classGrade,
            subject = subject,
            academicYear = academicYear,
            corpusVersion = corpusVersion,
            contentHash = contentHash,
            records = stagedRecords,
            embeddingFingerprint = embeddingFingerprint
        )
        clearSyncStaging(packId)
        return stagedRecords.size
    }

    open fun clearSyncStaging(packId: String) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            db.delete(TABLE_SYNC_STAGING, "pack_id = ?", arrayOf(packId))
            db.delete(TABLE_SYNC_PROGRESS, "pack_id = ?", arrayOf(packId))
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Identifies and invalidates any legacy or incompatible embeddings (e.g. SHA-256 pseudo-vectors
     * or older model versions) so they cannot silently coexist with genuine E5 embeddings.
     * Sets their embedding BLOB to null so they safely fall back to keyword search until re-synced.
     *
     * @return Number of invalidated records.
     */
    fun invalidateIncompatibleEmbeddings(
        expectedModel: String = E5EmbeddingService.MODEL_ID,
        expectedVersion: String = E5EmbeddingService.MODEL_VERSION
    ): Int {
        val db = writableDatabase
        val cursor = db.rawQuery(
            "SELECT COUNT(*) FROM $TABLE_CHUNKS WHERE embedding IS NOT NULL AND (embedding_model IS NOT NULL AND embedding_model != ? OR embedding_version IS NOT NULL AND embedding_version != ?)",
            arrayOf(expectedModel, expectedVersion)
        )
        val count = cursor.use { if (it.moveToFirst()) it.getInt(0) else 0 }
        if (count > 0) {
            val cv = ContentValues().apply {
                putNull("embedding")
                putNull("embedding_model")
                putNull("embedding_version")
            }
            db.update(
                TABLE_CHUNKS,
                cv,
                "embedding IS NOT NULL AND (embedding_model IS NOT NULL AND embedding_model != ? OR embedding_version IS NOT NULL AND embedding_version != ?)",
                arrayOf(expectedModel, expectedVersion)
            )
            Log.i(TAG, "Invalidated $count incompatible embedding records")
        }
        return count
    }

    /**
     * Safely rebuilds embeddings for chunks whose embedding is missing or was invalidated,
     * using the real on-device E5EmbeddingService.
     */
    suspend fun rebuildMissingEmbeddings(
        e5Service: E5EmbeddingService,
        batchSize: Int = 50
    ): Int {
        if (!e5Service.isModelReady()) return 0
        val db = writableDatabase
        val cursor = db.rawQuery(
            "SELECT chunk_id, content FROM $TABLE_CHUNKS WHERE embedding IS NULL LIMIT ?",
            arrayOf(batchSize.toString())
        )
        val chunksToEmbed = mutableListOf<Pair<String, String>>()
        cursor.use { c ->
            while (c.moveToNext()) {
                chunksToEmbed.add(Pair(c.getString(0), c.getString(1)))
            }
        }
        var updated = 0
        for ((chunkId, content) in chunksToEmbed) {
            val vector = e5Service.embedPassage(content)
            val cv = ContentValues().apply {
                put("embedding", floatArrayToBlob(vector))
                put("embedding_model", E5EmbeddingService.MODEL_ID)
                put("embedding_version", E5EmbeddingService.MODEL_VERSION)
                put("updated_at", System.currentTimeMillis().toString())
            }
            db.update(TABLE_CHUNKS, cv, "chunk_id = ?", arrayOf(chunkId))
            updated++
        }
        return updated
    }

    /**
     * Executes reliable LIKE-based keyword search on Android SQLite.
     *
     * Extracts keywords, constructs weighted score expressions, filters by curriculum metadata,
     * and normalizes the resulting relevance scores.
     */
    fun searchChunks(
        query: String,
        board: String? = null,
        classGrade: String? = null,
        subject: String? = null,
        limit: Int = 5
    ): List<RetrievedChunk> {
        val cleanQuery = query.replace("\"", "").trim()
        if (cleanQuery.isEmpty()) return emptyList()

        val rawTokens = cleanQuery.split("\\s+".toRegex()).map { it.trim().lowercase().replace(Regex("^[^a-z0-9]+|[^a-z0-9]+$"), "") }.filter { it.isNotBlank() }
        val filteredTokens = rawTokens.filter { it.length >= 2 && !STOPWORDS.contains(it) }
        val keywords = if (filteredTokens.isNotEmpty()) filteredTokens else rawTokens
        if (keywords.isEmpty()) return emptyList()

        val db = readableDatabase
        val targetSubject = subject?.takeIf { it.isNotBlank() }?.let { normalizeSubject(it) }

        // WHERE clauses (SQL prefilter by board, class_grade, and candidate token substrings;
        // exact canonical subject equality and whole-word/stem scoring are enforced below)
        val whereClauses = mutableListOf<String>()
        val filterArgs = mutableListOf<String>()

        val keywordMatchClauses = keywords.map { kw ->
            val p = if (kw.length >= 6) "%${kw.substring(0, 5)}%" else "%$kw%"
            filterArgs.add(p)
            filterArgs.add(p)
            filterArgs.add(p)
            "(lower(c.content) LIKE ? OR lower(c.chapter_title) LIKE ? OR lower(coalesce(c.section_title, '')) LIKE ?)"
        }
        whereClauses.add("(${keywordMatchClauses.joinToString(" OR ")})")

        if (!board.isNullOrBlank()) {
            whereClauses.add("c.board = ?")
            filterArgs.add(board.trim())
        }
        if (!classGrade.isNullOrBlank()) {
            whereClauses.add("c.class_grade = ?")
            filterArgs.add(classGrade.trim())
        }
        appendSubjectSqlFilter("c.subject", targetSubject, classGrade, whereClauses, filterArgs)

        val sql = """
            SELECT c.chunk_id, c.content, c.board, c.class_grade, c.subject,
                   c.chapter_title, c.section_title, c.page_reference, c.source_id
            FROM $TABLE_CHUNKS c
            WHERE ${whereClauses.joinToString(" AND ")}
        """.trimIndent()

        data class ScoredCandidate(
            val chunk: RetrievedChunk,
            val rawScore: Float
        )
        val candidates = mutableListOf<ScoredCandidate>()
        val maxTheoreticalScore = (keywords.size * 4.0f + 5.0f).coerceAtLeast(1.0f)
        val phraseLower = cleanQuery.lowercase()

        try {
            val cursor = db.rawQuery(sql, filterArgs.toTypedArray())
            cursor.use { c ->
                while (c.moveToNext()) {
                    val chunkId = c.getString(0)
                    val content = c.getString(1)
                    val b = c.getString(2)
                    val cg = c.getString(3)
                    val s = c.getString(4)
                    if (!matchesSubject(s, targetSubject, classGrade)) {
                        continue
                    }

                    val chapter = c.getString(5)
                    val section = c.getString(6)
                    val pageRef = c.getString(7)
                    val sourceId = c.getString(8)

                    val contentLower = content.lowercase()
                    val chapterLower = chapter.lowercase()
                    val sectionLower = section.orEmpty().lowercase()

                    var rawScore = 0.0f
                    for (kw in keywords) {
                        if (containsWordOrStem(chapterLower, kw)) rawScore += 4.0f
                        if (containsWordOrStem(sectionLower, kw)) rawScore += 2.0f
                        if (containsWordOrStem(contentLower, kw)) rawScore += 1.0f
                    }
                    if (rawScore <= 0.0f) {
                        continue
                    }

                    if (phraseLower in contentLower) rawScore += 5.0f
                    if (phraseLower in chapterLower) rawScore += 5.0f

                    candidates.add(
                        ScoredCandidate(
                            chunk = RetrievedChunk(
                                chunkId = chunkId,
                                content = content,
                                board = b,
                                classGrade = cg,
                                subject = s,
                                chapter = chapter,
                                section = section,
                                textbookTitle = "$b Class $cg $s",
                                pageReference = pageRef,
                                sourceId = sourceId,
                                relevanceScore = rawScore,
                                rawRrfScore = rawScore
                            ),
                            rawScore = rawScore
                        )
                    )
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "LIKE search query failed: ${e.message}", e)
        }

        candidates.sortWith(compareByDescending<ScoredCandidate> { it.rawScore }.thenBy { it.chunk.chunkId })
        return candidates.take(limit).mapIndexed { idx, item ->
            val rank = idx + 1
            val scoreFactor = (item.rawScore / maxTheoreticalScore).coerceIn(0.1f, 1.0f)
            val rankDecay = 1.0f / (rank * 0.35f + 0.65f)
            val normalizedScore = (scoreFactor * 0.7f + rankDecay * 0.3f).coerceIn(0.0f, 1.0f)
            item.chunk.copy(
                normalizedScore = normalizedScore,
                sparseRank = rank
            )
        }
    }

    /**
     * Executes local vector cosine similarity search over stored 384-dimensional embeddings.
     */
    fun searchByVector(
        queryEmbedding: FloatArray,
        board: String? = null,
        classGrade: String? = null,
        subject: String? = null,
        limit: Int = 5
    ): List<RetrievedChunk> {
        if (queryEmbedding.size != EMBEDDING_DIMENSION) {
            Log.w(TAG, "Query embedding dimension ${queryEmbedding.size} does not match expected $EMBEDDING_DIMENSION")
            return emptyList()
        }

        val db = readableDatabase
        val whereClauses = mutableListOf(
            "embedding IS NOT NULL",
            "(embedding_model = ? OR embedding_model IS NULL)",
            "(embedding_version = ? OR embedding_version IS NULL)"
        )
        val args = mutableListOf(E5EmbeddingService.MODEL_ID, E5EmbeddingService.MODEL_VERSION)

        if (!board.isNullOrBlank()) {
            whereClauses.add("board = ?")
            args.add(board.trim())
        }
        if (!classGrade.isNullOrBlank()) {
            whereClauses.add("class_grade = ?")
            args.add(classGrade.trim())
        }
        val targetSubject = subject?.takeIf { it.isNotBlank() }?.let { normalizeSubject(it) }
        appendSubjectSqlFilter("subject", targetSubject, classGrade, whereClauses, args)

        val sql = """
            SELECT chunk_id, content, board, class_grade, subject,
                   chapter_title, section_title, page_reference, source_id, embedding
            FROM $TABLE_CHUNKS
            WHERE ${whereClauses.joinToString(" AND ")}
        """.trimIndent()

        data class ScoredItem(val chunk: RetrievedChunk, val similarity: Float)
        val scoredList = mutableListOf<ScoredItem>()

        try {
            val cursor = db.rawQuery(sql, args.toTypedArray())
            cursor.use { c ->
                while (c.moveToNext()) {
                    val chunkId = c.getString(0)
                    val content = c.getString(1)
                    val b = c.getString(2)
                    val cg = c.getString(3)
                    val s = c.getString(4)
                    if (!matchesSubject(s, targetSubject, classGrade)) {
                        continue
                    }
                    val chapter = c.getString(5)
                    val section = c.getString(6)
                    val pageRef = c.getString(7)
                    val sourceId = c.getString(8)
                    val blob = c.getBlob(9)

                    val chunkEmbedding = blobToFloatArray(blob) ?: continue
                    val sim = cosineSimilarity(queryEmbedding, chunkEmbedding)

                    val chunk = RetrievedChunk(
                        chunkId = chunkId,
                        content = content,
                        board = b,
                        classGrade = cg,
                        subject = s,
                        chapter = chapter,
                        section = section,
                        textbookTitle = "$b Class $cg $s",
                        pageReference = pageRef,
                        sourceId = sourceId,
                        relevanceScore = sim,
                        rawRrfScore = sim,
                        normalizedScore = ((sim + 1.0f) / 2.0f).coerceIn(0.0f, 1.0f),
                        vectorRank = null,
                        sparseRank = null,
                        similarityScore = sim
                    )
                    scoredList.add(ScoredItem(chunk, sim))
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Vector search failed: ${e.message}", e)
        }

        scoredList.sortWith(compareByDescending<ScoredItem> { it.similarity }.thenBy { it.chunk.chunkId })
        return scoredList.take(limit).mapIndexed { idx, item ->
            item.chunk.copy(vectorRank = idx + 1)
        }
    }

    private fun countVectorPartitionSize(
        board: String?,
        classGrade: String?,
        subject: String?
    ): Int {
        val db = readableDatabase
        val whereClauses = mutableListOf("embedding IS NOT NULL")
        val args = mutableListOf<String>()
        if (!board.isNullOrBlank()) {
            whereClauses.add("board = ?")
            args.add(board.trim())
        }
        if (!classGrade.isNullOrBlank()) {
            whereClauses.add("class_grade = ?")
            args.add(classGrade.trim())
        }
        val targetSubject = subject?.takeIf { it.isNotBlank() }?.let { normalizeSubject(it) }
        appendSubjectSqlFilter("subject", targetSubject, classGrade, whereClauses, args)
        val sql = "SELECT COUNT(*) FROM $TABLE_CHUNKS WHERE ${whereClauses.joinToString(" AND ")}"
        return try {
            db.rawQuery(sql, args.toTypedArray()).use { c ->
                if (c.moveToFirst()) c.getInt(0) else 0
            }
        } catch (_: Exception) {
            0
        }
    }

    /**
     * Reranks a pre-filtered candidate chunk ID list by cosine similarity against [queryEmbedding].
     */
    internal fun rerankCandidatesByVector(
        candidateIds: List<String>,
        queryEmbedding: FloatArray,
        limit: Int = 5
    ): List<RetrievedChunk> {
        if (candidateIds.isEmpty() || queryEmbedding.size != EMBEDDING_DIMENSION) return emptyList()
        val db = readableDatabase
        val placeholders = candidateIds.joinToString(", ") { "?" }
        val args = mutableListOf(E5EmbeddingService.MODEL_ID, E5EmbeddingService.MODEL_VERSION)
        args.addAll(candidateIds)
        val sql = """
            SELECT chunk_id, content, board, class_grade, subject,
                   chapter_title, section_title, page_reference, source_id, embedding
            FROM $TABLE_CHUNKS
            WHERE embedding IS NOT NULL
              AND (embedding_model = ? OR embedding_model IS NULL)
              AND (embedding_version = ? OR embedding_version IS NULL)
              AND chunk_id IN ($placeholders)
        """.trimIndent()

        data class ScoredItem(val chunk: RetrievedChunk, val similarity: Float)
        val scoredList = mutableListOf<ScoredItem>()
        try {
            db.rawQuery(sql, args.toTypedArray()).use { c ->
                while (c.moveToNext()) {
                    val chunkId = c.getString(0)
                    val content = c.getString(1)
                    val b = c.getString(2)
                    val cg = c.getString(3)
                    val s = c.getString(4)
                    val chapter = c.getString(5)
                    val section = c.getString(6)
                    val pageRef = c.getString(7)
                    val sourceId = c.getString(8)
                    val blob = c.getBlob(9)
                    val chunkEmbedding = blobToFloatArray(blob) ?: continue
                    val sim = cosineSimilarity(queryEmbedding, chunkEmbedding)
                    scoredList.add(
                        ScoredItem(
                            chunk = RetrievedChunk(
                                chunkId = chunkId,
                                content = content,
                                board = b,
                                classGrade = cg,
                                subject = s,
                                chapter = chapter,
                                section = section,
                                textbookTitle = "$b Class $cg $s",
                                pageReference = pageRef,
                                sourceId = sourceId,
                                relevanceScore = sim,
                                rawRrfScore = sim,
                                normalizedScore = ((sim + 1.0f) / 2.0f).coerceIn(0.0f, 1.0f),
                                similarityScore = sim
                            ),
                            similarity = sim
                        )
                    )
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Vector candidate reranking failed: ${e.message}", e)
        }
        scoredList.sortWith(compareByDescending<ScoredItem> { it.similarity }.thenBy { it.chunk.chunkId })
        return scoredList.take(limit).mapIndexed { idx, item ->
            item.chunk.copy(vectorRank = idx + 1)
        }
    }

    /**
     * Executes hybrid retrieval combining keyword search and vector search with RRF scoring.
     * Uses candidate generation + vector reranking on large partitions (> 250 chunks) with a
     * recall-safe fallback to full partition vector scan when keyword candidates are sparse.
     */
    fun hybridSearch(
        query: String,
        queryEmbedding: FloatArray? = null,
        board: String? = null,
        classGrade: String? = null,
        subject: String? = null,
        limit: Int = 5
    ): List<RetrievedChunk> {
        val tKwStart = System.currentTimeMillis()
        val candidatePoolLimit = maxOf(limit * 10, 50)
        val allKeywordCandidates = searchChunks(query, board, classGrade, subject, limit = candidatePoolLimit)
        val keywordResults = allKeywordCandidates.take(limit * 2)
        val kwDuration = System.currentTimeMillis() - tKwStart

        if (queryEmbedding == null || queryEmbedding.isEmpty()) {
            android.util.Log.i("SyllabusDatabase", "OFFLINE_LATENCY: sqlite_keyword_completed, time=${kwDuration}ms, count=${keywordResults.size}")
            return keywordResults.take(limit).mapIndexed { idx, chunk ->
                chunk.copy(sparseRank = idx + 1)
            }
        }

        val tVecStart = System.currentTimeMillis()
        val partitionSize = countVectorPartitionSize(board, classGrade, subject)
        val usedCandidateRerank = partitionSize > VECTOR_CANDIDATE_RERANK_THRESHOLD && allKeywordCandidates.size >= limit
        var vectorResults = if (usedCandidateRerank) {
            rerankCandidatesByVector(allKeywordCandidates.map { it.chunkId }, queryEmbedding, limit = limit * 2)
        } else {
            searchByVector(queryEmbedding, board, classGrade, subject, limit = limit * 2)
        }
        if (usedCandidateRerank && vectorResults.isEmpty()) {
            // Recall-safe fallback when keyword candidates lack stored embeddings
            vectorResults = searchByVector(queryEmbedding, board, classGrade, subject, limit = limit * 2)
        }
        val vecDuration = System.currentTimeMillis() - tVecStart
        android.util.Log.i("SyllabusDatabase", "OFFLINE_LATENCY: sqlite_retrieval_breakdown: keyword=${kwDuration}ms (${keywordResults.size} matches), vector=${vecDuration}ms (${vectorResults.size} matches, partition=$partitionSize, rerank=$usedCandidateRerank)")
        if (vectorResults.isEmpty()) {
            return keywordResults.take(limit).mapIndexed { idx, chunk ->
                chunk.copy(sparseRank = idx + 1)
            }
        }

        // Reciprocal Rank Fusion (k=60)
        val rrfK = 60
        val rrfMaxScore = (1.0f / (rrfK + 1)) * 2.0f
        val scores = mutableMapOf<String, Float>()
        val chunkMap = mutableMapOf<String, RetrievedChunk>()
        val vectorRanks = mutableMapOf<String, Int>()
        val sparseRanks = mutableMapOf<String, Int>()
        val similarities = mutableMapOf<String, Float>()

        keywordResults.forEachIndexed { idx, chunk ->
            val rank = idx + 1
            scores[chunk.chunkId] = (scores[chunk.chunkId] ?: 0.0f) + (1.0f / (rrfK + rank))
            sparseRanks[chunk.chunkId] = rank
            chunkMap[chunk.chunkId] = chunk
        }

        vectorResults.forEachIndexed { idx, chunk ->
            val rank = idx + 1
            scores[chunk.chunkId] = (scores[chunk.chunkId] ?: 0.0f) + (1.0f / (rrfK + rank))
            vectorRanks[chunk.chunkId] = rank
            chunk.similarityScore?.let { similarities[chunk.chunkId] = it }
                ?: chunk.relevanceScore?.let { similarities[chunk.chunkId] = it }
            chunkMap.putIfAbsent(chunk.chunkId, chunk)
        }

        val sorted = scores.entries.sortedWith(compareByDescending<Map.Entry<String, Float>> { it.value }.thenBy { it.key })
        return sorted.take(limit).mapNotNull { entry ->
            val baseChunk = chunkMap[entry.key] ?: return@mapNotNull null
            val rawRrf = entry.value
            val normalized = (rawRrf / rrfMaxScore).coerceIn(0.0f, 1.0f)
            baseChunk.copy(
                relevanceScore = normalized,
                rawRrfScore = rawRrf,
                normalizedScore = normalized,
                vectorRank = vectorRanks[entry.key],
                sparseRank = sparseRanks[entry.key],
                similarityScore = similarities[entry.key]
            )
        }
    }
}
