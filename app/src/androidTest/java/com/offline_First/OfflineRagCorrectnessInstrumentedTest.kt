package com.offline_First

import android.content.Context
import android.util.Log
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.LocalAIRepository
import com.offline_First.data.local.OfflineModelManager
import com.offline_First.data.local.OfflineSyllabusRepository
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.remote.OnlineAIRepository
import com.offline_First.domain.model.AppMode
import com.offline_First.domain.model.ConnectionMode
import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.EvidenceOutcome
import com.offline_First.domain.model.RAGRequestContext
import com.offline_First.domain.model.UserProfile
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Regression suite verifying exact canonical subject filtering, genuine sparse/dense
 * evidence gating, offline citations, extractive fallback, and abstention against
 * the synced 24-pack / 352-chunk SQLite corpus and on-device ONNX + GGUF models.
 */
@RunWith(AndroidJUnit4::class)
class OfflineRagCorrectnessInstrumentedTest {

    companion object {
        private const val TAG = "OfflineRagCorrectness"
    }

    @Test
    fun test01_exactCanonicalSubjectFilteringAcrossBothBranches(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val db = SyllabusDatabase(context)
        val e5 = E5EmbeddingService(context)
        val repo = OfflineSyllabusRepository(context, db)

        try {
            assertEquals(24, db.getInstalledPacks().size)
            assertTrue(e5.isModelReady())

            val sciEmb = e5.embedQuery("chemical reactions and equations")
            val socEmb = e5.embedQuery("nationalism in India history")
            val csEmb = e5.embedQuery("python programming database")
            val mathEmb = e5.embedQuery("quadratic equations standard form")

            // 1 & 3 & 4: Class 10 Science returns ONLY Science (never Social Science or Computer Science)
            val (sciChunks, _) = repo.retrieve(
                query = "chemical reactions and equations",
                context = RAGRequestContext(ConnectionMode.OFFLINE, AppMode.STUDENT, "CBSE", "10", "Science"),
                topK = 5,
                queryEmbedding = sciEmb
            )
            assertTrue("Expected Science chunks", sciChunks.isNotEmpty())
            for (c in sciChunks) {
                assertEquals("CBSE", c.board)
                assertEquals("10", c.classGrade)
                assertEquals("science", SyllabusDatabase.normalizeSubject(c.subject ?: ""))
                assertFalse(c.subject.equals("Social Science", ignoreCase = true))
                assertFalse(c.subject.equals("Computer Science", ignoreCase = true))
            }

            // 2: Class 10 Social Science returns ONLY Social Science (even with underscore/whitespace variants)
            val (socChunks, _) = repo.retrieve(
                query = "nationalism in India",
                context = RAGRequestContext(ConnectionMode.OFFLINE, AppMode.STUDENT, "CBSE", "10", "  Social_Science "),
                topK = 5,
                queryEmbedding = socEmb
            )
            assertTrue("Expected Social Science chunks", socChunks.isNotEmpty())
            for (c in socChunks) {
                assertEquals("CBSE", c.board)
                assertEquals("10", c.classGrade)
                assertEquals("social science", SyllabusDatabase.normalizeSubject(c.subject ?: ""))
            }

            // 5: Computer Science (Class 11) returns ONLY Computer Science
            val (csChunks, _) = repo.retrieve(
                query = "python programming",
                context = RAGRequestContext(ConnectionMode.OFFLINE, AppMode.STUDENT, "CBSE", "11", "computer   science"),
                topK = 5,
                queryEmbedding = csEmb
            )
            assertTrue("Expected Computer Science chunks", csChunks.isNotEmpty())
            for (c in csChunks) {
                assertEquals("CBSE", c.board)
                assertEquals("11", c.classGrade)
                assertEquals("computer science", SyllabusDatabase.normalizeSubject(c.subject ?: ""))
            }

            // 6: Mathematics returns ONLY Mathematics
            val (mathChunks, _) = repo.retrieve(
                query = "quadratic equations",
                context = RAGRequestContext(ConnectionMode.OFFLINE, AppMode.STUDENT, "CBSE", "10", "MATHEMATICS"),
                topK = 5,
                queryEmbedding = mathEmb
            )
            assertTrue("Expected Mathematics chunks", mathChunks.isNotEmpty())
            for (c in mathChunks) {
                assertEquals("CBSE", c.board)
                assertEquals("10", c.classGrade)
                assertEquals("mathematics", SyllabusDatabase.normalizeSubject(c.subject ?: ""))
            }

            // Also verify keyword-only branch (queryEmbedding = null) for Science never returns Social Science
            val kwSci = db.searchChunks("science reactions", board = "CBSE", classGrade = "10", subject = "Science", limit = 10)
            for (c in kwSci) {
                assertEquals("science", SyllabusDatabase.normalizeSubject(c.subject ?: ""))
            }

            Log.i(
                TAG,
                "SUBJECT_FILTER_OK: sci=${sciChunks.size} (${sciChunks.first().subject}), " +
                    "soc=${socChunks.size} (${socChunks.first().subject}), " +
                    "cs=${csChunks.size} (${csChunks.first().subject}), " +
                    "math=${mathChunks.size} (${mathChunks.first().subject})"
            )
        } finally {
            e5.close()
            db.close()
        }
    }

    @Test
    fun test02_evidenceGatingAndOutOfSyllabusAbstention(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val db = SyllabusDatabase(context)
        val e5 = E5EmbeddingService(context)
        val repo = OfflineSyllabusRepository(context, db)
        val mathCtx = RAGRequestContext(ConnectionMode.OFFLINE, AppMode.STUDENT, "CBSE", "10", "Mathematics")

        try {
            // A. In-syllabus Mathematics question -> SUFFICIENT with genuine dual match
            val mathQuery = "What is a quadratic equation and its standard form?"
            val (mathChunks, mathOutcome) = repo.retrieve(
                query = mathQuery,
                context = mathCtx,
                topK = 3,
                queryEmbedding = e5.embedQuery(mathQuery)
            )
            assertEquals(EvidenceOutcome.SUFFICIENT, mathOutcome)
            assertTrue(mathChunks.isNotEmpty())
            assertNotNull(mathChunks[0].vectorRank)
            assertNotNull(mathChunks[0].sparseRank)

            // B. Previously failing out-of-syllabus query -> NO synthetic sparseRank, MUST abstain (MISSING)
            val cryptoQuery = "cryptocurrency blockchain mining consensus"
            val (cryptoChunks, cryptoOutcome) = repo.retrieve(
                query = cryptoQuery,
                context = mathCtx,
                topK = 3,
                queryEmbedding = e5.embedQuery(cryptoQuery)
            )
            assertEquals("Expected MISSING for cryptocurrency query", EvidenceOutcome.MISSING, cryptoOutcome)
            if (cryptoChunks.isNotEmpty()) {
                assertNull("Must not assign synthetic sparseRank to non-matching row", cryptoChunks[0].sparseRank)
            }

            // C. Multiple other out-of-syllabus queries -> MISSING
            val unrelatedQueries = listOf(
                "French pastry chocolate lava cake recipe",
                "quantum entanglement Fermi Dirac statistics",
                "ancient Babylonian cuneiform clay tablets"
            )
            for (uq in unrelatedQueries) {
                val (_, uOutcome) = repo.retrieve(
                    query = uq,
                    context = mathCtx,
                    topK = 3,
                    queryEmbedding = e5.embedQuery(uq)
                )
                assertEquals("Out-of-syllabus query '$uq' must abstain", EvidenceOutcome.MISSING, uOutcome)
            }

            Log.i(
                TAG,
                "GATING_OK: mathOutcome=$mathOutcome (vRank=${mathChunks[0].vectorRank}, sRank=${mathChunks[0].sparseRank}), " +
                    "cryptoOutcome=$cryptoOutcome (sRank=${cryptoChunks.firstOrNull()?.sparseRank})"
            )
        } finally {
            e5.close()
            db.close()
        }
    }

    @Test
    fun test03_offlineChatMessageCitationsExtractiveFallbackAndAbstention(): Unit = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val db = SyllabusDatabase(context)
        val e5 = E5EmbeddingService(context)
        val mathProfile = UserProfile(
            fullName = "Test Student",
            email = "test@edunova.ai",
            mobile = "9999999999",
            interests = "Mathematics",
            level = "Class 10",
            educationMode = EducationMode.SCHOOL,
            board = "CBSE",
            classGrade = "10",
            subject = "Mathematics"
        )

        try {
            // 1) Real offline Qwen2.5 + E5 ONNX via OnlineAIRepository -> ChatMessage has citations attached
            val localAi = LocalAIRepository(context)
            localAi.setConnectionMode(ConnectionMode.OFFLINE)
            val repoWithGguf = OnlineAIRepository(
                context = context,
                delegate = localAi,
                offlineSyllabusRepositoryProvider = { OfflineSyllabusRepository(context, db) },
                e5EmbeddingServiceProvider = { e5 },
                profileProvider = { mathProfile }
            )
            repoWithGguf.createNewChat()
            val streamedTokens = repoWithGguf.streamMessage("What is a quadratic equation and its standard form?").toList()
            assertTrue("Expected streamed offline answer", streamedTokens.joinToString("").isNotBlank())
            val sessionAfterGguf = repoWithGguf.observeCurrentSession().first()
            val assistantMsg = sessionAfterGguf?.messages?.lastOrNull { !it.fromUser }
            assertNotNull("Expected assistant ChatMessage", assistantMsg)
            assertTrue("Expected citations attached to ChatMessage", assistantMsg!!.citations.isNotEmpty())
            val topCitation = assistantMsg.citations.first()
            assertFalse("Citation chapter must not be blank", topCitation.chapter.isNullOrBlank())
            assertFalse("Citation pageReference must not be blank", topCitation.pageReference.isNullOrBlank())

            // 2) Abstention message via OnlineAIRepository for out-of-syllabus query
            val oosTokens = repoWithGguf.streamMessage("cryptocurrency blockchain mining consensus").toList()
            val oosText = oosTokens.joinToString("")
            assertTrue(
                "Expected official curriculum abstention message, got: $oosText",
                oosText.contains("not found in the official curriculum", ignoreCase = true) ||
                    oosText.contains("not part of the official curriculum", ignoreCase = true)
            )
            localAi.modelManager.unload()

            // 3) Actual extractive fallback response when GGUF runtime is unavailable
            val noGgufLocalAi = LocalAIRepository(
                context = null,
                inferenceEngine = null,
                modelLifecycleManager = OfflineModelManager(null)
            )
            val repoNoGguf = OnlineAIRepository(
                context = context,
                delegate = noGgufLocalAi,
                offlineSyllabusRepositoryProvider = { OfflineSyllabusRepository(context, db) },
                e5EmbeddingServiceProvider = { e5 },
                profileProvider = { mathProfile }
            )
            repoNoGguf.setConnectionMode(ConnectionMode.OFFLINE)
            repoNoGguf.createNewChat()
            val extractiveTokens = repoNoGguf.streamMessage("What is a quadratic equation and its standard form?").toList()
            val extractiveText = extractiveTokens.joinToString("")
            assertTrue(
                "Expected extractive fallback header, got: $extractiveText",
                extractiveText.contains("Here is the relevant excerpt from your official curriculum")
            )
            assertTrue(
                "Expected Chapter in extractive fallback",
                extractiveText.contains("Chapter:")
            )
            val extractiveMsg = repoNoGguf.observeCurrentSession().first()?.messages?.lastOrNull { !it.fromUser }
            assertNotNull(extractiveMsg)
            assertTrue("Expected citations on extractive fallback ChatMessage", extractiveMsg!!.citations.isNotEmpty())

            Log.i(
                TAG,
                "UI_FALLBACK_OK: citations=${assistantMsg.citations.size} (${topCitation.chapter} | ${topCitation.pageReference}), " +
                    "oosText='${oosText.take(80)}', extractiveLen=${extractiveText.length}"
            )
        } finally {
            e5.close()
            db.close()
        }
    }
}
