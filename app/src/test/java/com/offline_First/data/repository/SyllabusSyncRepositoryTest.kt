package com.offline_First.data.repository

import com.offline_First.data.local.SyllabusChunkRecord
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.remote.SyllabusChunkDto
import com.offline_First.data.remote.SyllabusChunksResponseDto
import com.offline_First.data.remote.SyllabusManifestDto
import com.offline_First.data.remote.SyllabusPackSummaryDto
import com.offline_First.data.remote.SyllabusSyncClient
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Fake implementation of SyllabusSyncClient that provides deterministic mock data
 * without requiring network calls.
 */
class FakeSyllabusSyncClient(
    var packsToReturn: List<SyllabusPackSummaryDto> = emptyList(),
    var manifestToReturn: SyllabusManifestDto? = null,
    var chunksToReturn: SyllabusChunksResponseDto? = null
) : SyllabusSyncClient {
    override suspend fun fetchAvailablePacks(): List<SyllabusPackSummaryDto> = packsToReturn

    override suspend fun fetchPackManifest(packId: String): SyllabusManifestDto =
        manifestToReturn ?: throw NoSuchElementException("Manifest not configured in fake")

    override suspend fun fetchPackChunks(
        packId: String,
        cursor: String?,
        limit: Int
    ): SyllabusChunksResponseDto =
        chunksToReturn ?: throw NoSuchElementException("Chunks not configured in fake")
}

/**
 * Fake in-memory syllabus database to test repository orchestration.
 */
class FakeSyllabusDatabase : SyllabusDatabase(
    android.content.ContextWrapper(null)
) {
    val importedRecords = mutableListOf<SyllabusChunkRecord>()
    var recordedPackId: String? = null
    var recordedHash: String? = null
    var recordedCount: Int = 0
    var isCurrentResult: Boolean = false

    override fun importSyllabusRecords(records: List<SyllabusChunkRecord>) {
        importedRecords.addAll(records)
    }

    override fun recordPackSync(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String?,
        corpusVersion: String?,
        contentHash: String?,
        chunkCount: Int
    ) {
        recordedPackId = packId
        recordedHash = contentHash
        recordedCount = chunkCount
    }

    override fun replacePackChunks(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String?,
        corpusVersion: String?,
        contentHash: String?,
        records: List<SyllabusChunkRecord>
    ) {
        importedRecords.clear()
        importedRecords.addAll(records)
        recordedPackId = packId
        recordedHash = contentHash
        recordedCount = records.size
    }

    override fun isPackCurrent(packId: String, remoteContentHash: String?): Boolean {
        return isCurrentResult
    }

    var recordedFingerprint: String? = null
    override fun getPackEmbeddingFingerprint(packId: String): String? = recordedFingerprint

    override fun isPackCurrent(
        packId: String,
        remoteContentHash: String?,
        remoteEmbeddingFingerprint: String?
    ): Boolean {
        if (!isCurrentResult) return false
        if (!remoteEmbeddingFingerprint.isNullOrBlank()) {
            return !recordedFingerprint.isNullOrBlank() &&
                recordedFingerprint.equals(remoteEmbeddingFingerprint.trim(), ignoreCase = true)
        }
        return true
    }

    private val stagingMap = mutableMapOf<String, MutableList<SyllabusChunkRecord>>()
    private val checkpointMap = mutableMapOf<String, com.offline_First.data.local.SyncCheckpointRecord>()

    override fun getSyncCheckpoint(
        packId: String,
        manifestHash: String?,
        embeddingFingerprint: String?
    ): com.offline_First.data.local.SyncCheckpointRecord? {
        val cp = checkpointMap[packId] ?: return null
        return if ((cp.manifestHash ?: "") == (manifestHash ?: "") &&
            (cp.embeddingFingerprint ?: "") == (embeddingFingerprint ?: "")
        ) cp else null
    }

    override fun saveSyncPageToStaging(
        packId: String,
        manifestHash: String?,
        embeddingFingerprint: String?,
        expectedChunks: Int,
        records: List<SyllabusChunkRecord>,
        nextCursor: String?
    ): Int {
        val list = stagingMap.getOrPut(packId) { mutableListOf() }
        for (r in records) {
            list.removeAll { it.chunkId == r.chunkId }
            list.add(r)
        }
        checkpointMap[packId] = com.offline_First.data.local.SyncCheckpointRecord(
            packId = packId,
            manifestHash = manifestHash,
            embeddingFingerprint = embeddingFingerprint,
            expectedChunks = expectedChunks,
            lastCursor = nextCursor,
            downloadedChunks = list.size,
            updatedAt = System.currentTimeMillis()
        )
        return list.size
    }

    override fun getStagedCount(packId: String): Int = stagingMap[packId]?.size ?: 0

    override fun commitStagedPack(
        packId: String,
        board: String,
        classGrade: String,
        subject: String,
        academicYear: String?,
        corpusVersion: String?,
        contentHash: String?,
        embeddingFingerprint: String?
    ): Int {
        val records = stagingMap[packId]?.toList() ?: emptyList()
        replacePackChunks(packId, board, classGrade, subject, academicYear, corpusVersion, contentHash, records)
        clearSyncStaging(packId)
        return records.size
    }

    override fun clearSyncStaging(packId: String) {
        stagingMap.remove(packId)
        checkpointMap.remove(packId)
    }
}

class SyllabusSyncRepositoryTest {

    @Test
    fun testRejectsIncompatibleEmbeddingModel() = runBlocking {
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-science",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Science",
                    chunkCount = 50,
                    embeddingModel = "openai/text-embedding-3-small"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-science",
                board = "CBSE",
                classGrade = "10",
                subject = "Science",
                chunkCount = 50,
                corpusVersion = "1.0",
                embeddingModel = "openai/text-embedding-3-small", // Incompatible model
                embeddingDimension = 1536
            )
        )
        val fakeDb = FakeSyllabusDatabase()

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Science")

        assertTrue(result.isFailure)
        val state = repo.syncState.value
        assertTrue(state is SyllabusSyncState.IncompatibleModel)
        val incomp = state as SyllabusSyncState.IncompatibleModel
        assertEquals("intfloat/multilingual-e5-small", incomp.expectedModel)
    }

    @Test
    fun testRejectsIncompatibleEmbeddingDimension() = runBlocking {
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-science",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Science",
                    chunkCount = 50,
                    embeddingModel = "intfloat/multilingual-e5-small"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-science",
                board = "CBSE",
                classGrade = "10",
                subject = "Science",
                chunkCount = 50,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                embeddingDimension = 512 // Incompatible dimension
            )
        )
        val fakeDb = FakeSyllabusDatabase()

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Science")

        assertTrue(result.isFailure)
        val state = repo.syncState.value
        assertTrue(state is SyllabusSyncState.IncompatibleModel)
    }

    @Test
    fun testSyncCurriculumPackSuccess() = runBlocking {
        val dummyVector = List(384) { 0.05f }
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-science",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Science",
                    chunkCount = 2,
                    embeddingModel = "intfloat/multilingual-e5-small",
                    embeddingVersion = "1.0"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-science",
                board = "CBSE",
                classGrade = "10",
                subject = "Science",
                chunkCount = 2,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                embeddingVersion = "1.0",
                embeddingDimension = 384
            ),
            chunksToReturn = SyllabusChunksResponseDto(
                packId = "cbse-10-science",
                chunks = listOf(
                    SyllabusChunkDto(
                        chunkId = "c1",
                        content = "Chemical Reactions and Equations",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Science",
                        chapter = "Chemical Reactions",
                        embedding = dummyVector
                    ),
                    SyllabusChunkDto(
                        chunkId = "c2",
                        content = "Acids, Bases and Salts",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Science",
                        chapter = "Acids, Bases and Salts",
                        embedding = dummyVector
                    )
                ),
                nextCursor = null,
                hasMore = false,
                totalChunks = 2,
                embeddingModel = "intfloat/multilingual-e5-small",
                embeddingVersion = "1.0",
                embeddingDimension = 384
            )
        )
        val fakeDb = FakeSyllabusDatabase()

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Science")

        assertTrue(result.isSuccess)
        assertEquals(2, result.getOrNull())
        val state = repo.syncState.value
        assertTrue(state is SyllabusSyncState.Success)
        assertEquals(2, (state as SyllabusSyncState.Success).totalChunks)
        assertEquals(2, fakeDb.importedRecords.size)
        assertEquals("cbse-10-science", fakeDb.recordedPackId)
    }

    @Test
    fun testSkipsDownloadWhenPackAlreadyCurrent() = runBlocking {
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-mathematics",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Mathematics",
                    chunkCount = 10,
                    embeddingModel = "intfloat/multilingual-e5-small"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-mathematics",
                board = "CBSE",
                classGrade = "10",
                subject = "Mathematics",
                chunkCount = 10,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                contentHash = "mock-sha256-hash-12345"
            ),
            // Chunks should NOT be fetched
            chunksToReturn = null
        )
        val fakeDb = FakeSyllabusDatabase().apply {
            isCurrentResult = true // Simulates that local database already has current hash
        }

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Mathematics")

        assertTrue(result.isSuccess)
        assertEquals(10, result.getOrNull())
        // Verified: No chunks were imported because local pack was already current
        assertEquals(0, fakeDb.importedRecords.size)
        assertTrue(repo.syncState.value is SyllabusSyncState.Success)
    }

    @Test
    fun testFailsWhenPackDownloadIncomplete() = runBlocking {
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-mathematics",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Mathematics",
                    chunkCount = 10,
                    embeddingModel = "intfloat/multilingual-e5-small"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-mathematics",
                board = "CBSE",
                classGrade = "10",
                subject = "Mathematics",
                chunkCount = 10,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                contentHash = "hash-expecting-10"
            ),
            chunksToReturn = SyllabusChunksResponseDto(
                packId = "cbse-10-mathematics",
                chunks = listOf(
                    SyllabusChunkDto(
                        chunkId = "c1",
                        content = "Partial content",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Mathematics"
                    )
                ),
                nextCursor = null,
                hasMore = false, // Interrupted early!
                totalChunks = 10
            )
        )
        val fakeDb = FakeSyllabusDatabase()

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Mathematics")

        assertTrue(result.isFailure)
        assertTrue(repo.syncState.value is SyllabusSyncState.Error)
        // Verified: Incomplete download does NOT record pack as completed
        assertEquals(null, fakeDb.recordedPackId)
        // Verified: Zero partial chunks were imported to database (staging prevented partial state)
        assertEquals(0, fakeDb.importedRecords.size)
    }

    @Test
    fun testInterruptedUpdatePreservesExistingRecords() = runBlocking {
        // Pre-populate database with existing valid v1 pack records
        val initialRecord = SyllabusChunkRecord(
            chunkId = "v1-chunk-1",
            board = "CBSE",
            classGrade = "10",
            subject = "Mathematics",
            chapterTitle = "Real Numbers",
            content = "Old v1 curriculum content"
        )
        val fakeDb = FakeSyllabusDatabase().apply {
            importedRecords.add(initialRecord)
            recordedPackId = "cbse-10-mathematics"
            recordedHash = "old-v1-hash"
        }

        // Remote has new v2 version (different content hash), but download fails halfway
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-mathematics",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Mathematics",
                    chunkCount = 5,
                    embeddingModel = "intfloat/multilingual-e5-small"
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-mathematics",
                board = "CBSE",
                classGrade = "10",
                subject = "Mathematics",
                chunkCount = 5,
                corpusVersion = "2.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                contentHash = "new-v2-hash"
            ),
            chunksToReturn = SyllabusChunksResponseDto(
                packId = "cbse-10-mathematics",
                chunks = listOf(
                    SyllabusChunkDto(
                        chunkId = "v2-new-chunk-1",
                        content = "New v2 partial content",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Mathematics"
                    )
                ),
                nextCursor = null,
                hasMore = false, // Interrupted download!
                totalChunks = 5
            )
        )

        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Mathematics")

        // Sync must fail
        assertTrue(result.isFailure)
        assertTrue(repo.syncState.value is SyllabusSyncState.Error)

        // Verified: Existing database records were preserved without corruption or mixed state
        assertEquals(1, fakeDb.importedRecords.size)
        assertEquals("v1-chunk-1", fakeDb.importedRecords[0].chunkId)
        assertEquals("old-v1-hash", fakeDb.recordedHash)
    }

    @Test
    fun testNormalizedSubjectMatchingPreventsSubstringCollision() = runBlocking {
        val dummyVector = List(384) { 0.05f }
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-11-computer-science",
                    board = "CBSE",
                    classGrade = "11",
                    subject = "Computer Science",
                    chunkCount = 1
                ),
                SyllabusPackSummaryDto(
                    packId = "cbse-10-social-science",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Social_Science",
                    chunkCount = 1
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-social-science",
                board = "CBSE",
                classGrade = "10",
                subject = "Social Science",
                chunkCount = 1,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                embeddingVersion = "1.0",
                embeddingDimension = 384,
                embeddingFingerprint = "fp-1",
                contentHash = "hash-ss-10"
            ),
            chunksToReturn = SyllabusChunksResponseDto(
                packId = "cbse-10-social-science",
                chunks = listOf(
                    SyllabusChunkDto(
                        chunkId = "ss-1",
                        content = "Social Science curriculum",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Social Science",
                        embedding = dummyVector
                    )
                ),
                totalChunks = 1
            )
        )
        val repo = SyllabusSyncRepository(fakeClient, FakeSyllabusDatabase())

        // Asking for "Science" in Class 11 must NOT match "Computer Science"
        val noMatch = repo.syncCurriculumPack("CBSE", "11", "Science")
        assertTrue(noMatch.isFailure)

        // Asking for "Social Science" in Class 10 MUST match "Social_Science"
        val match = repo.syncCurriculumPack("CBSE", "10", "Social Science")
        assertTrue(match.isSuccess)
        assertEquals(1, match.getOrNull())
    }

    @Test
    fun testRejectsChunkWithInvalidEmbeddingDimension() = runBlocking {
        val fakeClient = FakeSyllabusSyncClient(
            packsToReturn = listOf(
                SyllabusPackSummaryDto(
                    packId = "cbse-10-science",
                    board = "CBSE",
                    classGrade = "10",
                    subject = "Science",
                    chunkCount = 1
                )
            ),
            manifestToReturn = SyllabusManifestDto(
                packId = "cbse-10-science",
                board = "CBSE",
                classGrade = "10",
                subject = "Science",
                chunkCount = 1,
                corpusVersion = "1.0",
                embeddingModel = "intfloat/multilingual-e5-small",
                embeddingVersion = "1.0",
                embeddingDimension = 384,
                contentHash = "hash-bad-dim"
            ),
            chunksToReturn = SyllabusChunksResponseDto(
                packId = "cbse-10-science",
                chunks = listOf(
                    SyllabusChunkDto(
                        chunkId = "bad-1",
                        content = "Bad vector length",
                        board = "CBSE",
                        classGrade = "10",
                        subject = "Science",
                        embedding = listOf(0.1f, 0.2f) // Not 384!
                    )
                ),
                totalChunks = 1
            )
        )
        val fakeDb = FakeSyllabusDatabase()
        val repo = SyllabusSyncRepository(fakeClient, fakeDb)
        val result = repo.syncCurriculumPack("CBSE", "10", "Science")
        assertTrue(result.isFailure)
        assertEquals(0, fakeDb.importedRecords.size)
    }
}
