package com.offline_First

import android.content.Context
import android.util.Log
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.offline_First.data.SessionManager
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.LocalAIRepository
import com.offline_First.data.local.OfflineModelManager
import com.offline_First.data.local.OfflineSyllabusRepository
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.remote.AuthenticatedApiClient
import com.offline_First.data.remote.RemoteSyllabusSyncClient
import com.offline_First.data.remote.SyllabusChunksResponseDto
import com.offline_First.data.remote.SyllabusManifestDto
import com.offline_First.data.remote.SyllabusPackSummaryDto
import com.offline_First.data.remote.SyllabusSyncClient
import com.offline_First.data.repository.SyllabusSyncRepository
import com.offline_First.data.repository.SyllabusSyncState
import com.offline_First.domain.model.AppMode
import com.offline_First.domain.model.ConnectionMode
import com.offline_First.domain.model.EvidenceOutcome
import com.offline_First.domain.model.RAGRequestContext
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.sqrt

@RunWith(AndroidJUnit4::class)
class ProductionAcceptanceInstrumentedTest {

    companion object {
        private const val TAG = "ProdAcceptanceTest"
        private const val EXPECTED_PACK_COUNT = 24
        private const val EXPECTED_TOTAL_CHUNKS = 352
        private const val EXPECTED_FINGERPRINT =
            "4930b3494b726b9c44957f6f897a60a7bf1086dd2c8078ba4f31e4ddc54d18bb"

        // Fresh 7-day JWT signed with local dev JWT_SECRET_KEY
        private const val TEST_JWT =
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." +
                "eyJzdWIiOiJhbmRyb2lkLWUyZS10ZXN0ZXIiLCJlbWFpbCI6InRlc3RlckBlZHVub3ZhLmFpIiwicm9sZSI6InVzZXIiLCJ0eXBlIjoiYWNjZXNzIiwiaWF0IjoxNzk2NDAwNDc2LCJleHAiOjE3OTcwMDUyNzZ9." +
                "Dl2TRfteK1IHlE_-0uBvaLHt6udSkoyqFY685gGvaMI"
    }

    @Test
    fun test01_interruptedResumeAndFailedReplacementPreservesPack(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val probeDb = SyllabusDatabase(context)
        val dbName = probeDb.databaseName
        probeDb.close()
        context.deleteDatabase(dbName)

        val db = SyllabusDatabase(context)
        val tokenStorage = TestTokenStorage(TEST_JWT)
        val apiClient = AuthenticatedApiClient(
            tokenStorage = tokenStorage,
            sessionManager = SessionManager(tokenStorage),
            publicClient = {
                OkHttpClient.Builder()
                    .connectTimeout(15, TimeUnit.SECONDS)
                    .readTimeout(15, TimeUnit.SECONDS)
                    .build()
            },
            baseUrl = "http://127.0.0.1:8000"
        )
        val realClient = RemoteSyllabusSyncClient(apiClient, "http://127.0.0.1:8000")

        try {
            val packs = realClient.fetchAvailablePacks()
            val targetPack = packs.first { it.chunkCount >= 10 }
            val realManifest = realClient.fetchPackManifest(targetPack.packId)
            val fullPage = realClient.fetchPackChunks(targetPack.packId, cursor = null, limit = 100)
            assertTrue("Target pack must have >= 10 chunks", fullPage.chunks.size >= 10)
            val splitCursor = "resume_at_5"

            // 1) Simulate unrecoverable interruption on page 2 (exceeds MAX_PAGE_RETRIES=3)
            var shouldFailSecondPage = true
            val interruptingClient = object : SyllabusSyncClient {
                override suspend fun fetchAvailablePacks(): List<SyllabusPackSummaryDto> =
                    realClient.fetchAvailablePacks()

                override suspend fun fetchPackManifest(packId: String): SyllabusManifestDto =
                    realManifest

                override suspend fun fetchPackChunks(
                    packId: String,
                    cursor: String?,
                    limit: Int
                ): SyllabusChunksResponseDto {
                    return if (cursor == null) {
                        fullPage.copy(
                            chunks = fullPage.chunks.take(5),
                            nextCursor = splitCursor,
                            hasMore = true
                        )
                    } else if (shouldFailSecondPage) {
                        throw IOException("Simulated network drop mid-sync")
                    } else {
                        fullPage.copy(
                            chunks = fullPage.chunks.drop(5),
                            nextCursor = null,
                            hasMore = false
                        )
                    }
                }
            }

            val repo = SyllabusSyncRepository(interruptingClient, db)
            val firstAttempt = repo.syncCurriculumPack(
                board = targetPack.board,
                classGrade = targetPack.classGrade,
                subject = targetPack.subject
            )
            assertTrue("Expected failure on simulated drop", firstAttempt.isFailure)

            val checkpoint = db.getSyncCheckpoint(
                targetPack.packId,
                realManifest.contentHash,
                realManifest.embeddingFingerprint
            )
            assertNotNull("Checkpoint should be saved for resume", checkpoint)
            assertEquals(splitCursor, checkpoint?.lastCursor)
            assertEquals(5, db.getStagedCount(targetPack.packId))
            assertNull("Nothing should be committed before completion", db.getInstalledPack(targetPack.packId))

            // 2) Resume from saved cursor
            shouldFailSecondPage = false
            val resumed = repo.syncCurriculumPack(
                board = targetPack.board,
                classGrade = targetPack.classGrade,
                subject = targetPack.subject
            )
            assertTrue("Expected success on resume: ${resumed.exceptionOrNull()}", resumed.isSuccess)
            val installedAfterResume = db.getInstalledPack(targetPack.packId)
            assertNotNull(installedAfterResume)
            assertEquals(fullPage.chunks.size, installedAfterResume?.chunkCount)

            // 3) Failed replacement download must preserve valid installed pack
            val failingReplacementClient = object : SyllabusSyncClient {
                override suspend fun fetchAvailablePacks(): List<SyllabusPackSummaryDto> =
                    realClient.fetchAvailablePacks()

                override suspend fun fetchPackManifest(packId: String): SyllabusManifestDto =
                    realManifest.copy(contentHash = "new-hash-triggers-resync")

                override suspend fun fetchPackChunks(
                    packId: String,
                    cursor: String?,
                    limit: Int
                ): SyllabusChunksResponseDto {
                    if (cursor == null) {
                        return fullPage.copy(
                            chunks = fullPage.chunks.take(3),
                            nextCursor = "page2",
                            hasMore = true
                        )
                    }
                    throw IOException("Simulated replacement failure")
                }
            }

            val replaceRepo = SyllabusSyncRepository(failingReplacementClient, db)
            val failedReplace = replaceRepo.syncCurriculumPack(
                board = targetPack.board,
                classGrade = targetPack.classGrade,
                subject = targetPack.subject
            )
            assertTrue("Expected failure on failed replacement", failedReplace.isFailure)

            val preservedPack = db.getInstalledPack(targetPack.packId)
            assertNotNull("Existing installed pack must survive failed replacement", preservedPack)
            assertEquals(fullPage.chunks.size, preservedPack?.chunkCount)
            assertEquals(realManifest.contentHash, preservedPack?.contentHash)

            Log.i(TAG, "RESILIENCE_OK: pack=${targetPack.packId}, preservedChunks=${preservedPack?.chunkCount}")
        } finally {
            db.close()
        }
    }

    @Test
    fun test02_syncAll24AuthorizedPacksAndVerifyIntegrity(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val probeDb = SyllabusDatabase(context)
        val dbName = probeDb.databaseName
        probeDb.close()
        context.deleteDatabase(dbName)

        val db = SyllabusDatabase(context)
        val tokenStorage = TestTokenStorage(TEST_JWT)
        val apiClient = AuthenticatedApiClient(
            tokenStorage = tokenStorage,
            sessionManager = SessionManager(tokenStorage),
            publicClient = {
                OkHttpClient.Builder()
                    .connectTimeout(15, TimeUnit.SECONDS)
                    .readTimeout(15, TimeUnit.SECONDS)
                    .build()
            },
            baseUrl = "http://127.0.0.1:8000"
        )
        val syncClient = RemoteSyllabusSyncClient(apiClient, "http://127.0.0.1:8000")
        val syncRepo = SyllabusSyncRepository(syncClient, db)

        try {
            val packs = syncRepo.getAvailablePacks()
            assertEquals("Expected 24 authorized CBSE packs", EXPECTED_PACK_COUNT, packs.size)

            var syncedTotal = 0
            for (pack in packs) {
                val res = syncRepo.syncCurriculumPack(
                    board = pack.board,
                    classGrade = pack.classGrade,
                    subject = pack.subject
                )
                assertTrue(
                    "Pack ${pack.packId} sync failed: ${res.exceptionOrNull()}",
                    res.isSuccess
                )
                assertTrue(
                    "Expected Success state for ${pack.packId}, got ${syncRepo.syncState.value}",
                    syncRepo.syncState.value is SyllabusSyncState.Success
                )
                syncedTotal += res.getOrThrow()
            }

            val installedPacks = db.getInstalledPacks()
            assertEquals(EXPECTED_PACK_COUNT, installedPacks.size)

            val readable = db.readableDatabase
            val totalRows = readable.rawQuery("SELECT COUNT(*) FROM syllabus_chunks", null).use { c ->
                c.moveToFirst(); c.getInt(0)
            }
            val distinctRows = readable.rawQuery("SELECT COUNT(DISTINCT id) FROM syllabus_chunks", null).use { c ->
                c.moveToFirst(); c.getInt(0)
            }
            val validEmbeddings = readable.rawQuery(
                "SELECT COUNT(*) FROM syllabus_chunks WHERE embedding IS NOT NULL AND length(embedding) = 1536",
                null
            ).use { c ->
                c.moveToFirst(); c.getInt(0)
            }

            assertEquals("Total chunks mismatch", EXPECTED_TOTAL_CHUNKS, totalRows)
            assertEquals("Duplicate chunk IDs found", EXPECTED_TOTAL_CHUNKS, distinctRows)
            assertEquals("Missing/invalid 384-dim embeddings", EXPECTED_TOTAL_CHUNKS, validEmbeddings)
            assertEquals("Synced total mismatch", EXPECTED_TOTAL_CHUNKS, syncedTotal)

            val validModelRows = readable.rawQuery(
                "SELECT COUNT(*) FROM syllabus_chunks WHERE embedding_model = ? AND embedding_version = ?",
                arrayOf(E5EmbeddingService.MODEL_ID, E5EmbeddingService.MODEL_VERSION)
            ).use { c ->
                c.moveToFirst(); c.getInt(0)
            }
            assertEquals("Embedding model/version mismatch in chunks", EXPECTED_TOTAL_CHUNKS, validModelRows)

            for (pack in installedPacks) {
                assertEquals(
                    "Fingerprint mismatch on ${pack.packId}",
                    EXPECTED_FINGERPRINT,
                    pack.embeddingFingerprint
                )
            }

            Log.i(
                TAG,
                "SYNC_ACCEPTANCE_OK: packs=${installedPacks.size}, chunks=$totalRows, " +
                    "validEmbeddings=$validEmbeddings, fingerprint=$EXPECTED_FINGERPRINT"
            )
        } finally {
            db.close()
        }
    }

    @Test
    fun test03_offlineAirplaneModeRagOnnxAndQwen25(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val db = SyllabusDatabase(context)
        val e5Service = E5EmbeddingService(context)
        val localAi = LocalAIRepository(context)
        val offlineRepo = OfflineSyllabusRepository(context, db)

        try {
            assertEquals(EXPECTED_PACK_COUNT, db.getInstalledPacks().size)
            assertTrue("E5 ONNX model & tokenizer must be ready", e5Service.isModelReady())

            // 1) On-device E5 ONNX embedding
            val query = "What is a quadratic equation and its standard form?"
            val queryEmb = e5Service.embedQuery(query)
            assertEquals(384, queryEmb.size)
            var sumSq = 0f
            for (v in queryEmb) sumSq += v * v
            val norm = sqrt(sumSq)
            assertTrue("Query embedding not L2-normalized: norm=$norm", norm in 0.98f..1.02f)

            // 2) Hybrid SQLite retrieval + RRF + evidence gating
            val mathCtx = RAGRequestContext(
                executionMode = ConnectionMode.OFFLINE,
                appMode = AppMode.STUDENT,
                board = "CBSE",
                classGrade = "10",
                subject = "Mathematics"
            )
            val (chunks, outcome) = offlineRepo.retrieve(
                query = query,
                context = mathCtx,
                topK = 3,
                queryEmbedding = queryEmb
            )
            assertTrue("Expected grounded outcome, got $outcome", outcome != EvidenceOutcome.MISSING)
            assertTrue("Expected retrieved chunks", chunks.isNotEmpty())
            assertNotNull("Expected vectorRank from hybrid search", chunks[0].vectorRank)
            assertTrue("Expected positive RRF score", (chunks[0].rawRrfScore ?: 0.0f) > 0.0f)

            // 3) Real Qwen2.5 GGUF on-device generation with citations
            val evidenceBlock = chunks.mapIndexed { idx, c ->
                val ch = c.chapter ?: "Syllabus"
                val pg = c.pageReference ?: "N/A"
                "[${idx + 1}] (${c.textbookTitle ?: "CBSE"}, Chapter: $ch, Page: $pg): ${c.content}"
            }.joinToString("\n\n")

            val systemPrompt =
                "You are an offline CBSE tutor. Answer concisely using ONLY the syllabus excerpts below, and include the Chapter and Page citation."
            val userPrompt = "Excerpts:\n$evidenceBlock\n\nQuestion: $query"

            val genResult = localAi.generateOfflineInference(
                systemPrompt = systemPrompt,
                history = emptyList(),
                prompt = userPrompt
            )
            assertTrue("Qwen2.5 GGUF inference failed: ${genResult.exceptionOrNull()}", genResult.isSuccess)
            val answer = genResult.getOrThrow().trim()
            assertTrue("Generated answer is empty", answer.isNotBlank())
            Log.i(TAG, "QWEN25_OFFLINE_ANSWER: ${answer.replace("\n", " ")}")

            // 4) Out-of-syllabus abstention
            val oosQuery = "cryptocurrency blockchain mining consensus"
            val oosEmb = e5Service.embedQuery(oosQuery)
            val (oosChunks, oosOutcome) = offlineRepo.retrieve(
                query = oosQuery,
                context = mathCtx,
                topK = 3,
                queryEmbedding = oosEmb
            )
            Log.i(
                TAG,
                "OOS_RESULT: query='$oosQuery', outcome=$oosOutcome, chunks=${oosChunks.size}, " +
                    "topScore=${oosChunks.firstOrNull()?.normalizedScore}, " +
                    "vRank=${oosChunks.firstOrNull()?.vectorRank}, sRank=${oosChunks.firstOrNull()?.sparseRank}, " +
                    "sim=${oosChunks.firstOrNull()?.similarityScore}"
            )
            assertEquals("Out-of-syllabus query must abstain", EvidenceOutcome.MISSING, oosOutcome)

            // 5) Keyword-only fallback (E5 unavailable -> queryEmbedding = null)
            val (kwChunks, kwOutcome) = offlineRepo.retrieve(
                query = "quadratic equation",
                context = mathCtx,
                topK = 3,
                queryEmbedding = null
            )
            assertTrue("Keyword fallback failed", kwOutcome != EvidenceOutcome.MISSING && kwChunks.isNotEmpty())
            assertTrue("Expected positive relevanceScore in keyword fallback", (kwChunks[0].relevanceScore ?: 0f) > 0f)

            // 6) Extractive fallback when GGUF runtime unavailable
            val noGgufRepo = LocalAIRepository(
                context = null,
                inferenceEngine = null,
                modelLifecycleManager = OfflineModelManager(null)
            )
            val noGgufRes = noGgufRepo.generateOfflineInference(systemPrompt, emptyList(), userPrompt)
            assertTrue("Missing GGUF should return failure to trigger extractive fallback", noGgufRes.isFailure)

            Log.i(
                TAG,
                "OFFLINE_AI_OK: e5Norm=$norm, topChunkCh=${chunks[0].chapter}, topPage=${chunks[0].pageReference}, " +
                    "rrf=${chunks[0].rawRrfScore}, kwChunks=${kwChunks.size}, oosOutcome=$oosOutcome"
            )
        } finally {
            localAi.modelManager.unload()
            e5Service.close()
            db.close()
        }
    }

    @Test
    fun test04_offlineAfterFreshProcessRestart(): Unit = runBlocking {
        // Executed in a separate `am instrument` invocation while airplane mode is ON
        val context = ApplicationProvider.getApplicationContext<Context>()
        val db = SyllabusDatabase(context)
        val e5Service = E5EmbeddingService(context)
        val localAi = LocalAIRepository(context)
        val offlineRepo = OfflineSyllabusRepository(context, db)

        try {
            assertEquals(EXPECTED_PACK_COUNT, db.getInstalledPacks().size)
            val readable = db.readableDatabase
            val totalRows = readable.rawQuery("SELECT COUNT(*) FROM syllabus_chunks", null).use { c ->
                c.moveToFirst(); c.getInt(0)
            }
            assertEquals(EXPECTED_TOTAL_CHUNKS, totalRows)
            assertTrue(e5Service.isModelReady())

            val query = "Explain chemical reactions and equations in Class 10 Science"
            val emb = e5Service.embedQuery(query)
            val sciCtx = RAGRequestContext(
                executionMode = ConnectionMode.OFFLINE,
                appMode = AppMode.STUDENT,
                board = "CBSE",
                classGrade = "10",
                subject = "Science"
            )
            val (chunks, outcome) = offlineRepo.retrieve(query, sciCtx, topK = 3, queryEmbedding = emb)
            assertTrue("Expected Science chunks after restart, got $outcome", outcome != EvidenceOutcome.MISSING && chunks.isNotEmpty())
            assertEquals("science", SyllabusDatabase.normalizeSubject(chunks[0].subject ?: ""))

            val evidenceBlock = chunks.mapIndexed { idx, c ->
                "[${idx + 1}] (${c.textbookTitle ?: "CBSE"}, Chapter: ${c.chapter ?: "N/A"}, Page: ${c.pageReference ?: "N/A"}): ${c.content}"
            }.joinToString("\n\n")
            val genResult = localAi.generateOfflineInference(
                systemPrompt = "Answer concisely using ONLY the syllabus excerpts and cite Chapter and Page.",
                history = emptyList(),
                prompt = "Excerpts:\n$evidenceBlock\n\nQuestion: $query"
            )
            assertTrue("Qwen2.5 post-restart failed: ${genResult.exceptionOrNull()}", genResult.isSuccess)
            assertTrue(genResult.getOrThrow().isNotBlank())

            Log.i(
                TAG,
                "RESTART_OFFLINE_OK: chunks=$totalRows, topCh=${chunks[0].chapter}, answerSample=${genResult.getOrThrow().take(180).replace("\n", " ")}"
            )
        } finally {
            localAi.modelManager.unload()
            e5Service.close()
            db.close()
        }
    }
}
