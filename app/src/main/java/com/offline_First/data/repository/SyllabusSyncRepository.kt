package com.offline_First.data.repository

import android.util.Log
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.SyllabusChunkRecord
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.remote.SyllabusSyncClient
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.IOException

private const val TAG = "SyllabusSyncRepo"
private const val EXPECTED_EMBEDDING_MODEL = E5EmbeddingService.MODEL_ID
private const val EXPECTED_EMBEDDING_VERSION = E5EmbeddingService.MODEL_VERSION
private const val EXPECTED_EMBEDDING_DIMENSION = 384
private const val MAX_PAGE_RETRIES = 3

sealed class SyllabusSyncState {
    object Idle : SyllabusSyncState()
    object Checking : SyllabusSyncState()
    data class Syncing(
        val packId: String,
        val downloadedChunks: Int,
        val totalChunks: Int,
        val progress: Float
    ) : SyllabusSyncState()
    data class Success(val packId: String, val totalChunks: Int) : SyllabusSyncState()
    data class IncompatibleModel(
        val packId: String,
        val expectedModel: String,
        val receivedModel: String,
        val message: String
    ) : SyllabusSyncState()
    data class Error(val message: String) : SyllabusSyncState()
}

/**
 * Orchestrates downloading precomputed syllabus packs from the backend into
 * the local SQLite database for offline RAG retrieval.
 */
class SyllabusSyncRepository(
    val syncClient: SyllabusSyncClient,
    private val database: SyllabusDatabase
) {
    private val _syncState = MutableStateFlow<SyllabusSyncState>(SyllabusSyncState.Idle)
    val syncState: StateFlow<SyllabusSyncState> = _syncState.asStateFlow()
    private val syncMutex = Mutex()

    private fun normalizeGrade(grade: String): String {
        val trimmed = grade.trim()
        val digits = trimmed.filter { it.isDigit() }
        return if (digits.isNotEmpty()) digits else trimmed.lowercase()
    }

    private suspend fun <T> withRetry(attempts: Int = MAX_PAGE_RETRIES, block: suspend () -> T): T {
        var lastError: Throwable? = null
        for (attempt in 1..attempts) {
            try {
                return block()
            } catch (e: IOException) {
                lastError = e
                if (attempt < attempts) {
                    delay(300L * attempt)
                }
            }
        }
        throw lastError ?: IOException("Transient sync failure")
    }

    suspend fun getAvailablePacks(): List<com.offline_First.data.remote.SyllabusPackSummaryDto> = withContext(Dispatchers.IO) {
        syncClient.fetchAvailablePacks()
    }

    /**
     * Synchronizes a syllabus curriculum pack matching user's board, class grade, and subject.
     * Enforces model/version/fingerprint verification, resumable SQLite staging, per-chunk
     * 384-dim validation, and atomic commit without overwriting existing packs on partial failure.
     */
    suspend fun syncCurriculumPack(
        board: String,
        classGrade: String,
        subject: String
    ): Result<Int> = withContext(Dispatchers.IO) {
        syncMutex.withLock {
            _syncState.value = SyllabusSyncState.Checking
            try {
                val packs = withRetry { syncClient.fetchAvailablePacks() }
                val targetSubject = SyllabusDatabase.normalizeSubject(subject)
                val matchedPack = packs.firstOrNull { p ->
                    p.board.equals(board.trim(), ignoreCase = true) &&
                    normalizeGrade(p.classGrade) == normalizeGrade(classGrade) &&
                    SyllabusDatabase.normalizeSubject(p.subject) == targetSubject
                }

                if (matchedPack == null) {
                    val msg = "No available syllabus pack for $board Class $classGrade $subject"
                    Log.i(TAG, msg)
                    _syncState.value = SyllabusSyncState.Error(msg)
                    return@withLock Result.failure(NoSuchElementException(msg))
                }

                val packId = matchedPack.packId

                // 1. Fetch manifest and verify model/version/dimension compatibility
                val manifest = withRetry { syncClient.fetchPackManifest(packId) }
                if (!manifest.embeddingModel.equals(EXPECTED_EMBEDDING_MODEL, ignoreCase = true)) {
                    val err = "Incompatible embedding model: expected '$EXPECTED_EMBEDDING_MODEL', received '${manifest.embeddingModel}'"
                    Log.e(TAG, err)
                    _syncState.value = SyllabusSyncState.IncompatibleModel(
                        packId = packId,
                        expectedModel = EXPECTED_EMBEDDING_MODEL,
                        receivedModel = manifest.embeddingModel,
                        message = err
                    )
                    return@withLock Result.failure(IllegalStateException(err))
                }

                if (!manifest.embeddingVersion.equals(EXPECTED_EMBEDDING_VERSION, ignoreCase = true)) {
                    val err = "Incompatible embedding version: expected '$EXPECTED_EMBEDDING_VERSION', received '${manifest.embeddingVersion}'"
                    Log.e(TAG, err)
                    _syncState.value = SyllabusSyncState.IncompatibleModel(
                        packId = packId,
                        expectedModel = "$EXPECTED_EMBEDDING_MODEL ($EXPECTED_EMBEDDING_VERSION)",
                        receivedModel = "${manifest.embeddingModel} (${manifest.embeddingVersion})",
                        message = err
                    )
                    return@withLock Result.failure(IllegalStateException(err))
                }

                if (manifest.embeddingDimension != EXPECTED_EMBEDDING_DIMENSION) {
                    val err = "Incompatible embedding dimension: expected $EXPECTED_EMBEDDING_DIMENSION, received ${manifest.embeddingDimension}"
                    Log.e(TAG, err)
                    _syncState.value = SyllabusSyncState.IncompatibleModel(
                        packId = packId,
                        expectedModel = "$EXPECTED_EMBEDDING_MODEL ($EXPECTED_EMBEDDING_DIMENSION-dim)",
                        receivedModel = "${manifest.embeddingModel} (${manifest.embeddingDimension}-dim)",
                        message = err
                    )
                    return@withLock Result.failure(IllegalStateException(err))
                }

                // 2. Check if local pack is current via content_hash AND embedding_fingerprint
                if (database.isPackCurrent(packId, manifest.contentHash, manifest.embeddingFingerprint)) {
                    Log.i(TAG, "Syllabus pack '$packId' is already up to date (hash: ${manifest.contentHash}). Skipping re-download.")
                    _syncState.value = SyllabusSyncState.Success(packId = packId, totalChunks = manifest.chunkCount)
                    return@withLock Result.success(manifest.chunkCount)
                }

                // 3. Resumable SQLite-staged paginated chunk download (never corrupts installed packs)
                val checkpoint = database.getSyncCheckpoint(packId, manifest.contentHash, manifest.embeddingFingerprint)
                var cursor: String? = checkpoint?.lastCursor
                var downloadedCount = if (checkpoint != null) database.getStagedCount(packId) else 0
                if (checkpoint == null) {
                    database.clearSyncStaging(packId)
                }
                val totalCount = manifest.chunkCount

                _syncState.value = SyllabusSyncState.Syncing(
                    packId = packId,
                    downloadedChunks = downloadedCount,
                    totalChunks = totalCount,
                    progress = if (totalCount > 0) (downloadedCount.toFloat() / totalCount).coerceIn(0.0f, 1.0f) else 0.0f
                )

                var hasMore: Boolean
                do {
                    val page = withRetry { syncClient.fetchPackChunks(packId = packId, cursor = cursor, limit = 200) }

                    val records = page.chunks.map { dto ->
                        val vec = dto.embedding
                        if (vec == null || vec.size != EXPECTED_EMBEDDING_DIMENSION || vec.any { !it.isFinite() }) {
                            throw IllegalStateException(
                                "Invalid embedding on chunk '${dto.chunkId}': expected $EXPECTED_EMBEDDING_DIMENSION finite floats, got ${vec?.size}"
                            )
                        }
                        if (!dto.embeddingModel.equals(EXPECTED_EMBEDDING_MODEL, ignoreCase = true) ||
                            !dto.embeddingVersion.equals(EXPECTED_EMBEDDING_VERSION, ignoreCase = true)
                        ) {
                            throw IllegalStateException(
                                "Incompatible chunk embedding metadata on '${dto.chunkId}': ${dto.embeddingModel}:${dto.embeddingVersion}"
                            )
                        }
                        SyllabusChunkRecord(
                            chunkId = dto.chunkId,
                            board = dto.board,
                            classGrade = dto.classGrade,
                            subject = dto.subject,
                            chapterTitle = dto.chapter ?: "General",
                            sectionTitle = dto.section,
                            pageReference = dto.pageReference,
                            content = dto.content,
                            sourceId = dto.sourceId,
                            corpusVersion = dto.corpusVersion,
                            language = dto.language,
                            contentHash = dto.contentHash,
                            embedding = vec.toFloatArray(),
                            embeddingModel = dto.embeddingModel,
                            embeddingVersion = dto.embeddingVersion,
                            packId = packId
                        )
                    }

                    cursor = page.nextCursor
                    hasMore = page.hasMore && !cursor.isNullOrBlank()
                    downloadedCount = database.saveSyncPageToStaging(
                        packId = packId,
                        manifestHash = manifest.contentHash,
                        embeddingFingerprint = manifest.embeddingFingerprint,
                        expectedChunks = totalCount,
                        records = records,
                        nextCursor = cursor
                    )

                    val progress = if (totalCount > 0) downloadedCount.toFloat() / totalCount else 1.0f
                    _syncState.value = SyllabusSyncState.Syncing(
                        packId = packId,
                        downloadedChunks = downloadedCount,
                        totalChunks = totalCount,
                        progress = progress.coerceIn(0.0f, 1.0f)
                    )
                } while (hasMore)

                // Verify integrity of downloaded pack count before committing
                if (totalCount > 0 && downloadedCount < totalCount) {
                    val err = "Pack download incomplete: expected $totalCount chunks, received $downloadedCount"
                    Log.w(TAG, err)
                    _syncState.value = SyllabusSyncState.Error(err)
                    return@withLock Result.failure(IllegalStateException(err))
                }

                // 4. Atomically commit staged chunks and metadata in a single SQLite transaction
                val committedCount = database.commitStagedPack(
                    packId = packId,
                    board = manifest.board,
                    classGrade = manifest.classGrade,
                    subject = manifest.subject,
                    academicYear = manifest.academicYear,
                    corpusVersion = manifest.corpusVersion,
                    contentHash = manifest.contentHash,
                    embeddingFingerprint = manifest.embeddingFingerprint
                )

                Log.i(TAG, "Successfully synced syllabus pack '$packId' ($committedCount chunks, hash: ${manifest.contentHash})")
                _syncState.value = SyllabusSyncState.Success(packId = packId, totalChunks = committedCount)
                Result.success(committedCount)

            } catch (e: Exception) {
                Log.e(TAG, "Failed to sync syllabus pack: ${e.message}", e)
                _syncState.value = SyllabusSyncState.Error(e.message ?: "Unknown sync error")
                Result.failure(e)
            }
        }
    }
}
