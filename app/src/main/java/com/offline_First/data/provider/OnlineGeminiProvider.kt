package com.offline_First.data.provider

import android.util.Log
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.QueryNormalizer
import com.offline_First.data.remote.ChatApiClient
import com.offline_First.domain.model.ChatMessage
import com.offline_First.domain.model.ExplanationMode
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * Online LLM Provider communicating with FastAPI & OpenRouter via SSE streaming.
 */
class OnlineGeminiProvider(
    private val profileProvider: () -> com.offline_First.domain.model.UserProfile? = {
        try {
            com.offline_First.data.AppContainer.profileRepository.currentProfile
        } catch (_: Throwable) {
            null
        }
    },
    private val e5EmbeddingServiceProvider: () -> E5EmbeddingService? = {
        try {
            com.offline_First.data.AppContainer.sharedE5Service
        } catch (_: Throwable) {
            null
        }
    },
    private val onBufferReset: (() -> Unit)? = null
) : LLMProvider {
    override val name: String = "Online"
    private var activeJob: Job? = null
    @Volatile
    private var activeConversationId: String? = null
    @Volatile
    private var activeClientMessageId: String? = null
    private var capturedCitations: List<com.offline_First.domain.model.SourceCitation> = emptyList()
    private var capturedTitle: String? = null
    var onStreamReset: (() -> Unit)? = null

    override fun getLastCitations(): List<com.offline_First.domain.model.SourceCitation> = capturedCitations
    override fun getLastTitle(): String? = capturedTitle

    override fun streamInference(
        prompt: String,
        conversationId: String,
        clientMessageId: String,
        parentId: String?,
        explanationMode: ExplanationMode,
        history: List<ChatMessage>,
        systemPrompt: String
    ): Flow<String> = flow {
        capturedCitations = emptyList()
        capturedTitle = null
        activeConversationId = conversationId
        activeClientMessageId = clientMessageId
        val modeStr = when (explanationMode) {
            ExplanationMode.TEACHER -> "teacher"
            ExplanationMode.EXPLAINABLE -> "explainable"
            else -> "general"
        }

        val profile = profileProvider()
        val isSchool = profile?.educationMode == com.offline_First.domain.model.EducationMode.SCHOOL
        val appMode = if (isSchool) "student" else "general"
        val board = if (isSchool) profile?.board else null
        val classGrade = if (isSchool) profile?.classGrade else null
        val subject = if (isSchool) profile?.subject else null
        val language = profile?.preferredLanguage ?: "en"

        var queryEmbedding: List<Float>? = null
        var embeddingQuery: String? = null
        var embeddingModelId: String? = null
        var embeddingVersion: String? = null

        if (isSchool) {
            val canonicalQuery = QueryNormalizer.normalize(prompt)
            val e5 = try {
                e5EmbeddingServiceProvider()
            } catch (_: Throwable) {
                null
            }
            if (canonicalQuery.isNotEmpty() && e5 != null && e5.isModelReady()) {
                try {
                    val rawVec = e5.embedQuery(canonicalQuery)
                    val normalizedVec = E5EmbeddingService.l2Normalize(rawVec.copyOf())
                    if (normalizedVec.size == E5EmbeddingService.EMBEDDING_DIMENSION &&
                        normalizedVec.all { it.isFinite() }
                    ) {
                        queryEmbedding = normalizedVec.toList()
                        embeddingQuery = canonicalQuery
                        embeddingModelId = E5EmbeddingService.MODEL_ID
                        embeddingVersion = E5EmbeddingService.MODEL_VERSION
                    }
                } catch (e: Throwable) {
                    Log.w("OnlineGeminiProvider", "Client E5 embedding failed; omitting vector: ${e.message}")
                    queryEmbedding = null
                    embeddingQuery = null
                    embeddingModelId = null
                    embeddingVersion = null
                }
            }
        }

        var bufferedCitations: List<com.offline_First.data.remote.CitationDto>? = null

        ChatApiClient.streamMessage(
            conversationId = conversationId,
            content = prompt,
            explanationMode = modeStr,
            clientMessageId = clientMessageId,
            parentId = parentId,
            appMode = appMode,
            board = board,
            classGrade = classGrade,
            subject = subject,
            language = language,
            queryEmbedding = queryEmbedding,
            embeddingQuery = embeddingQuery,
            embeddingModelId = embeddingModelId,
            embeddingVersion = embeddingVersion
        ).collect { chunk ->
            when (chunk.type) {
                "reset" -> {
                    capturedCitations = emptyList()
                    capturedTitle = null
                    bufferedCitations = null
                    onBufferReset?.invoke()
                    onStreamReset?.invoke()
                }
                "token" -> {
                    val tokenText = chunk.content
                    if (tokenText != null) {
                        emit(tokenText)
                    }
                }
                "citations" -> {
                    if (!chunk.citations.isNullOrEmpty()) {
                        bufferedCitations = chunk.citations
                        capturedCitations = chunk.citations.map { c ->
                            com.offline_First.domain.model.SourceCitation(
                                textbookTitle = c.textbookTitle,
                                chapter = c.chapter,
                                section = c.section,
                                pageReference = c.pageReference,
                                sourceId = c.chunkId
                            )
                        }
                    }
                }
                "done" -> {
                    if (!chunk.title.isNullOrBlank()) {
                        capturedTitle = chunk.title
                    }
                    bufferedCitations?.let { list ->
                        if (list.isNotEmpty()) {
                            val formatted = buildString {
                                append("\n\n---\n**Curriculum References:**\n")
                                list.forEachIndexed { index, c ->
                                    val title = c.textbookTitle ?: "Curriculum Reference"
                                    val chapter = if (!c.chapter.isNullOrBlank()) " | Chapter: ${c.chapter}" else ""
                                    val section = if (!c.section.isNullOrBlank()) " | Section: ${c.section}" else ""
                                    val page = if (!c.pageReference.isNullOrBlank()) " | ${c.pageReference}" else ""
                                    append("${index + 1}. *$title*$chapter$section$page\n")
                                }
                            }
                            emit(formatted)
                            bufferedCitations = null
                        }
                    }
                }
            }
        }

        // Fallback in case 'done' event was omitted but stream finished
        bufferedCitations?.let { list ->
            if (list.isNotEmpty()) {
                val formatted = buildString {
                    append("\n\n---\n**Curriculum References:**\n")
                    list.forEachIndexed { index, c ->
                        val title = c.textbookTitle ?: "Curriculum Reference"
                        val chapter = if (!c.chapter.isNullOrBlank()) " | Chapter: ${c.chapter}" else ""
                        val section = if (!c.section.isNullOrBlank()) " | Section: ${c.section}" else ""
                        val page = if (!c.pageReference.isNullOrBlank()) " | ${c.pageReference}" else ""
                        append("${index + 1}. *$title*$chapter$section$page\n")
                    }
                }
                emit(formatted)
                bufferedCitations = null
            }
        }
    }

    override suspend fun stopInference() {
        activeJob?.cancel()
        activeJob = null
        val convId = activeConversationId
        val msgId = activeClientMessageId
        if (!convId.isNullOrBlank() && !msgId.isNullOrBlank()) {
            try {
                ChatApiClient.stopGeneration(convId, msgId)
            } catch (_: Throwable) {
            }
        }
    }
}
