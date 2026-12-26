package com.offline_First.data.remote

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.BufferedReader
import java.io.InputStreamReader
import java.util.concurrent.TimeUnit
import com.offline_First.domain.model.PersonalizedRoadmapDetail

private val json = Json {
    ignoreUnknownKeys = true
    isLenient = true
}

object ChatApiClient {

    private const val MAX_RETRIES = 2
    private const val RETRY_DELAY_MS = 1000L

    private val defaultClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .dns(AppDns)
            .connectTimeout(ChatApiConfig.CONNECT_TIMEOUT_MS.toLong(), TimeUnit.MILLISECONDS)
            .readTimeout(ChatApiConfig.READ_TIMEOUT_MS.toLong(), TimeUnit.MILLISECONDS)
            .writeTimeout(ChatApiConfig.READ_TIMEOUT_MS.toLong(), TimeUnit.MILLISECONDS)
            .followRedirects(true)
            .followSslRedirects(true)
            .retryOnConnectionFailure(true)
            .build()
    }

    @Volatile
    private var customClient: OkHttpClient? = null

    var okHttpClient: OkHttpClient
        get() = customClient ?: defaultClient
        set(value) {
            customClient = value
        }

    fun initialize(client: OkHttpClient) {
        customClient = client
    }

    @Volatile
    var customBaseUrl: String? = null

    private fun buildUrl(path: String): String {
        val base = customBaseUrl ?: ChatApiConfig.BASE_URL
        return "$base${ChatApiConfig.API_PREFIX}$path"
    }

    private suspend fun <T> retryOnNetworkError(block: suspend () -> T): T {
        var lastError: Throwable? = null
        repeat(MAX_RETRIES) { attempt ->
            try {
                return block()
            } catch (e: java.net.UnknownHostException) {
                lastError = e
                android.util.Log.w("ChatApiClient", "Attempt ${attempt + 1}/$MAX_RETRIES failed (UnknownHost), retrying...")
            } catch (e: java.net.SocketTimeoutException) {
                lastError = e
                android.util.Log.w("ChatApiClient", "Attempt ${attempt + 1}/$MAX_RETRIES failed (Timeout), retrying...")
            } catch (e: java.net.ConnectException) {
                lastError = e
                android.util.Log.w("ChatApiClient", "Attempt ${attempt + 1}/$MAX_RETRIES failed (ConnectException), retrying...")
            } catch (e: java.io.IOException) {
                lastError = e
                android.util.Log.w("ChatApiClient", "Attempt ${attempt + 1}/$MAX_RETRIES failed (IOException: ${e.message}), retrying...")
            }
            if (attempt < MAX_RETRIES - 1) {
                val waitMs = (RETRY_DELAY_MS * (attempt + 1)).coerceAtMost(10_000L)
                delay(waitMs)
            }
        }
        throw lastError!!
    }

    private suspend fun get(path: String): Pair<Int, String> = withContext(Dispatchers.IO) {
        val url = buildUrl(path)
        retryOnNetworkError {
            val request = Request.Builder()
                .url(url)
                .addHeader("Accept", "application/json")
                .build()
            okHttpClient.newCall(request).execute().use { response ->
                Pair(response.code, response.body?.string().orEmpty())
            }
        }
    }

    private suspend fun post(path: String, bodyJson: String = ""): Pair<Int, String> =
        withContext(Dispatchers.IO) {
            val url = buildUrl(path)
            retryOnNetworkError {
                val mediaType = "application/json; charset=utf-8".toMediaType()
                val requestBody = bodyJson.toRequestBody(mediaType)
                val request = Request.Builder()
                    .url(url)
                    .post(requestBody)
                    .addHeader("Content-Type", "application/json")
                    .addHeader("Accept", "application/json")
                    .build()
                okHttpClient.newCall(request).execute().use { response ->
                    Pair(response.code, response.body?.string().orEmpty())
                }
            }
        }

    private suspend fun patch(path: String, bodyJson: String = ""): Pair<Int, String> =
        withContext(Dispatchers.IO) {
            val url = buildUrl(path)
            retryOnNetworkError {
                val mediaType = "application/json; charset=utf-8".toMediaType()
                val requestBody = bodyJson.toRequestBody(mediaType)
                val request = Request.Builder()
                    .url(url)
                    .patch(requestBody)
                    .addHeader("Content-Type", "application/json")
                    .addHeader("Accept", "application/json")
                    .build()
                okHttpClient.newCall(request).execute().use { response ->
                    Pair(response.code, response.body?.string().orEmpty())
                }
            }
        }

    private suspend fun put(path: String, bodyJson: String = ""): Pair<Int, String> =
        withContext(Dispatchers.IO) {
            val url = buildUrl(path)
            retryOnNetworkError {
                val mediaType = "application/json; charset=utf-8".toMediaType()
                val requestBody = bodyJson.toRequestBody(mediaType)
                val request = Request.Builder()
                    .url(url)
                    .put(requestBody)
                    .addHeader("Content-Type", "application/json")
                    .addHeader("Accept", "application/json")
                    .build()
                okHttpClient.newCall(request).execute().use { response ->
                    Pair(response.code, response.body?.string().orEmpty())
                }
            }
        }


    private suspend fun delete(path: String): Pair<Int, String> = withContext(Dispatchers.IO) {
        val url = buildUrl(path)
        retryOnNetworkError {
            val request = Request.Builder()
                .url(url)
                .delete()
                .addHeader("Accept", "application/json")
                .build()
            okHttpClient.newCall(request).execute().use { response ->
                Pair(response.code, response.body?.string().orEmpty())
            }
        }
    }

    // --- Chat APIs ---

    suspend fun createConversation(): Result<ConversationDto> = runCatching {
        val (code, body) = post("/chat/conversations")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<ConversationDto>(body)
    }

    suspend fun listConversations(
        limit: Int = 20,
        cursor: String? = null,
        search: String? = null,
        includeArchived: Boolean = false
    ): Result<List<ConversationSummaryDto>> = runCatching {
        val params = mutableListOf("limit=$limit")
        if (cursor != null) params.add("cursor=$cursor")
        if (!search.isNullOrBlank()) params.add("search=$search")
        if (includeArchived) params.add("include_archived=true")
        val path = "/chat/conversations?" + params.joinToString("&")
        val (code, body) = get(path)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<ConversationSummaryDto>>(body)
    }

    suspend fun getConversation(id: String): Result<ConversationDetailDto> = runCatching {
        val (code, body) = get("/chat/conversations/$id")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<ConversationDetailDto>(body)
    }

    suspend fun getConversationMessages(
        conversationId: String,
        limit: Int = 30,
        beforeTimestamp: String? = null
    ): Result<List<MessageDto>> = runCatching {
        val params = mutableListOf("limit=$limit")
        if (beforeTimestamp != null) params.add("before_timestamp=$beforeTimestamp")
        val path = "/chat/conversations/$conversationId/messages?" + params.joinToString("&")
        val (code, body) = get(path)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<MessageDto>>(body)
    }

    suspend fun sendMessage(
        conversationId: String,
        content: String,
        explanationMode: String = "general",
        clientMessageId: String? = null,
        parentId: String? = null
    ): Result<SendMessageResponseDto> = runCatching {
        android.util.Log.i("ChatApiClient", "ONLINE_CHAT: request_started")
        val requestBody = json.encodeToString(
            SendMessageRequestDto(
                content = content,
                explanationMode = explanationMode,
                clientMessageId = clientMessageId,
                parentId = parentId
            )
        )
        android.util.Log.i("ChatApiClient", "ONLINE_CHAT: request_authenticated")
        val (code, body) = post("/chat/conversations/$conversationId/messages", requestBody)
        if (code !in 200..299) {
            android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed HTTP $code")
            error("HTTP $code: $body")
        }
        android.util.Log.i("ChatApiClient", "ONLINE_CHAT: stream_completed")
        json.decodeFromString<SendMessageResponseDto>(body)
    }.onFailure {
        android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed ${it.message}")
    }

    /**
     * POST Server-Sent Events (SSE) AI generation streaming with cancellation support.
     * Cancelling this Flow immediately cancels the underlying HTTP call, signaling Stop Generation to backend.
     * Transport drops BEFORE the first content token are retried reusing the exact same clientMessageId;
     * drops after content tokens, terminal SSE error events, or user cancellation are never retried.
     */
    fun streamMessage(
        conversationId: String,
        content: String,
        explanationMode: String = "general",
        clientMessageId: String? = null,
        parentId: String? = null,
        appMode: String? = null,
        board: String? = null,
        classGrade: String? = null,
        subject: String? = null,
        language: String? = "en",
        selectedChapter: String? = null,
        queryEmbedding: List<Float>? = null,
        embeddingQuery: String? = null,
        embeddingModelId: String? = null,
        embeddingVersion: String? = null
    ): Flow<StreamEventDto> = callbackFlow {
        android.util.Log.i("ChatApiClient", "ONLINE_CHAT: request_started")
        val effectiveClientMessageId = clientMessageId?.takeIf { it.isNotBlank() }
            ?: java.util.UUID.randomUUID().toString()
        val url = buildUrl("/chat/conversations/$conversationId/messages/stream")
        val bodyJson = json.encodeToString(
            SendMessageRequestDto(
                content = content,
                explanationMode = explanationMode,
                clientMessageId = effectiveClientMessageId,
                parentId = parentId,
                appMode = appMode,
                board = board,
                classGrade = classGrade,
                subject = subject,
                language = language,
                selectedChapter = selectedChapter,
                queryEmbedding = queryEmbedding,
                embeddingQuery = embeddingQuery,
                embeddingModelId = embeddingModelId,
                embeddingVersion = embeddingVersion
            )
        )
        val mediaType = "application/json; charset=utf-8".toMediaType()
        val streamingClient = okHttpClient.newBuilder()
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()

        var activeCall: okhttp3.Call? = null
        var userCancelled = false
        var hasReceivedContentToken = false
        var receivedTerminalError = false
        val maxTransportAttempts = MAX_RETRIES + 1

        var attempt = 0
        while (attempt < maxTransportAttempts) {
            attempt++
            if (userCancelled || isClosedForSend) break

            val request = Request.Builder()
                .url(url)
                .post(bodyJson.toRequestBody(mediaType))
                .addHeader("Accept", "text/event-stream")
                .build()

            android.util.Log.i("ChatApiClient", "ONLINE_CHAT: request_authenticated (attempt=$attempt)")
            val call = streamingClient.newCall(request)
            activeCall = call

            var shouldRetryTransport = false
            var pendingError: Throwable? = null

            try {
                val response: Response = call.execute()
                if (!response.isSuccessful) {
                    val errorBody = response.body?.string().orEmpty()
                    android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed HTTP ${response.code} $errorBody")
                    val errorMsg = when (response.code) {
                        401 -> "AI service authentication failed (HTTP 401). Please verify API credentials or login."
                        402 -> "AI provider account credits or key spending limit exhausted (HTTP 402). Please check your OpenRouter account."
                        403 -> "Access denied (HTTP 403). Please check your account permissions."
                        404 -> "The selected AI model is currently unavailable (HTTP 404)."
                        429 -> {
                            if (errorBody.contains("daily", ignoreCase = true) || errorBody.contains("50 requests", ignoreCase = true)) {
                                "Daily free AI limit reached (50 requests/day). Resets at 00:00 UTC. Check back tomorrow or switch to offline mode."
                            } else {
                                "AI service is temporarily rate limited (max 20 requests/minute). Please try again shortly."
                            }
                        }
                        502, 503, 504 -> "AI service temporarily unavailable (HTTP ${response.code}). Please try again."
                        else -> "AI service returned HTTP ${response.code}."
                    }
                    val err = java.io.IOException(errorMsg)
                    if (response.code in listOf(502, 503, 504) && !hasReceivedContentToken && attempt < maxTransportAttempts && !userCancelled) {
                        shouldRetryTransport = true
                        pendingError = err
                    } else {
                        close(err)
                        return@callbackFlow
                    }
                } else {
                    android.util.Log.i("ChatApiClient", "ONLINE_CHAT: stream_started")
                    val body = response.body
                    if (body == null) {
                        android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed Empty response body")
                        val err = java.io.IOException("Empty response body from AI service.")
                        if (!hasReceivedContentToken && attempt < maxTransportAttempts && !userCancelled) {
                            shouldRetryTransport = true
                            pendingError = err
                        } else {
                            close(err)
                            return@callbackFlow
                        }
                    } else {
                        var receivedDoneEvent = false
                        val reader = BufferedReader(InputStreamReader(body.byteStream()))
                        var line: String? = reader.readLine()
                        while (line != null) {
                            if (line.startsWith(":")) {
                                // Ignore SSE keepalive/comment lines
                                line = reader.readLine()
                                continue
                            }
                            if (line.startsWith("data: ")) {
                                val data = line.removePrefix("data: ").trim()
                                if (data.isNotEmpty()) {
                                    try {
                                        val event = json.decodeFromString<StreamEventDto>(data)
                                        if (event.type == "error") {
                                            receivedTerminalError = true
                                            android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed ${event.detail}")
                                            val friendlyMessage = when (event.errorCode) {
                                                "PAYMENT_REQUIRED" -> event.detail ?: "AI provider account credits or spending limit exhausted. Please check your OpenRouter account."
                                                "AUTH_FAILED" -> "AI service authentication failed. Please verify API configuration."
                                                "RATE_LIMIT_EXCEEDED" -> {
                                                    if (event.detail?.contains("daily", ignoreCase = true) == true || event.detail?.contains("50 requests", ignoreCase = true) == true) {
                                                        "Daily free AI limit reached (50 requests/day). Resets at 00:00 UTC. Check back tomorrow or switch to offline mode."
                                                    } else {
                                                        event.detail ?: "AI service is temporarily rate limited (max 20 requests/minute). Please try again shortly."
                                                    }
                                                }
                                                "MODEL_UNAVAILABLE" -> "Requested AI model is currently unavailable."
                                                else -> event.detail ?: "Streaming error from AI service"
                                            }
                                            close(java.io.IOException(friendlyMessage))
                                            return@callbackFlow
                                        }
                                        if (event.type == "token" && !event.content.isNullOrEmpty()) {
                                            if (!hasReceivedContentToken) {
                                                hasReceivedContentToken = true
                                                android.util.Log.i("ChatApiClient", "ONLINE_CHAT: first_token_received")
                                            }
                                        }
                                        trySend(event)
                                        if (event.type == "done") {
                                            receivedDoneEvent = true
                                            android.util.Log.i("ChatApiClient", "ONLINE_CHAT: stream_completed")
                                            break
                                        }
                                    } catch (e: Exception) {
                                        android.util.Log.e("ChatApiClient", "Error parsing SSE event: $data", e)
                                    }
                                }
                            }
                            line = reader.readLine()
                        }
                        if (!receivedDoneEvent) {
                            android.util.Log.e("ChatApiClient", "ONLINE_CHAT: stream_interrupted_unexpected_eof")
                            val eofErr = java.io.IOException("Incomplete stream: SSE connection closed before completion event.")
                            if (!hasReceivedContentToken && !receivedTerminalError && !userCancelled && attempt < maxTransportAttempts) {
                                shouldRetryTransport = true
                                pendingError = eofErr
                            } else {
                                close(eofErr)
                                return@callbackFlow
                            }
                        } else {
                            close()
                            return@callbackFlow
                        }
                    }
                }
            } catch (e: Exception) {
                android.util.Log.e("ChatApiClient", "ONLINE_CHAT: request_failed ${e.message}")
                if (!hasReceivedContentToken && !receivedTerminalError && !userCancelled &&
                    e is java.io.IOException && attempt < maxTransportAttempts
                ) {
                    shouldRetryTransport = true
                    pendingError = e
                } else {
                    close(e)
                    return@callbackFlow
                }
            }

            if (shouldRetryTransport) {
                val waitMs = (RETRY_DELAY_MS * attempt).coerceAtMost(10_000L)
                android.util.Log.w("ChatApiClient", "ONLINE_CHAT: pre-first-token transport retry in ${waitMs}ms (attempt=$attempt, client_message_id=$effectiveClientMessageId)")
                delay(waitMs)
            } else if (pendingError != null) {
                close(pendingError)
                return@callbackFlow
            }
        }

        awaitClose {
            userCancelled = true
            activeCall?.cancel()
        }
    }.flowOn(Dispatchers.IO)

    suspend fun stopGeneration(
        conversationId: String,
        clientMessageId: String
    ): Result<Unit> = runCatching {
        val (code, body) = post("/chat/conversations/$conversationId/generations/$clientMessageId/stop", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
    }

    suspend fun updateConversation(
        conversationId: String,
        title: String? = null,
        isArchived: Boolean? = null,
        isPinned: Boolean? = null,
        draftText: String? = null
    ): Result<Unit> = runCatching {
        val map = mutableMapOf<String, Any?>()
        if (title != null) map["title"] = title
        if (isArchived != null) map["is_archived"] = isArchived
        if (isPinned != null) map["is_pinned"] = isPinned
        if (draftText != null) map["draft_text"] = draftText
        val (code, body) = patch("/chat/conversations/$conversationId", json.encodeToString(map))
        if (code !in 200..299) error("HTTP $code: $body")
    }

    suspend fun deleteConversation(conversationId: String): Result<Unit> = runCatching {
        val (code, body) = delete("/chat/conversations/$conversationId")
        if (code !in 200..299) error("HTTP $code: $body")
    }

    suspend fun syncMessages(messages: List<SyncMessageItemDto>): Result<List<String>> = runCatching {
        val requestBody = json.encodeToString(SyncMessagesRequestDto(messages = messages))
        val (code, body) = post("/chat/sync", requestBody)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SyncMessagesResponseDto>(body).syncedIds
    }

    // --- Long-Term Memory APIs ---

    suspend fun listMemories(): Result<List<MemoryDto>> = runCatching {
        val (code, body) = get("/memory")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<MemoryListResponseDto>(body).memories
    }

    suspend fun createMemory(category: String, content: String): Result<MemoryDto> = runCatching {
        val requestBody = json.encodeToString(MemoryCreateRequestDto(category = category, content = content))
        val (code, body) = post("/memory", requestBody)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<MemoryDto>(body)
    }

    suspend fun deleteMemory(memoryId: String): Result<Unit> = runCatching {
        val (code, body) = delete("/memory/$memoryId")
        if (code !in 200..299) error("HTTP $code: $body")
    }

    suspend fun clearAllMemories(): Result<Unit> = runCatching {
        val (code, body) = delete("/memory")
        if (code !in 200..299) error("HTTP $code: $body")
    }

    // --- Courses API ---

    suspend fun getCourses(
        featured: Boolean? = null,
        category: String? = null,
        limit: Int? = null,
        offset: Int = 0
    ): Result<List<CourseDto>> = runCatching {
        val params = mutableListOf<String>()
        if (featured != null) {
            params.add("featured=$featured")
        }
        if (!category.isNullOrBlank()) {
            val encodedCategory = java.net.URLEncoder.encode(category, "UTF-8")
            params.add("category=$encodedCategory")
        }
        if (limit != null) {
            params.add("limit=$limit")
        }
        if (offset > 0) {
            params.add("offset=$offset")
        }
        val query = if (params.isNotEmpty()) "?" + params.joinToString("&") else ""
        val (code, body) = get("/courses$query")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<CourseDto>>(body)
    }

    suspend fun getCourseDetail(courseId: String): Result<CourseDetailDto?> = runCatching {
        val encodedId = java.net.URLEncoder.encode(courseId, "UTF-8")
        val (code, body) = get("/courses/$encodedId")
        if (code == 404) return@runCatching null
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<CourseDetailDto>(body)
    }

    suspend fun getSavedCourses(): Result<List<SavedCourseResponseDto>> = runCatching {
        val (code, body) = get("/courses/saved")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<SavedCourseResponseDto>>(body)
    }

    suspend fun saveCourse(courseId: String): Result<SavedCourseActionResponseDto> = runCatching {
        val encodedId = java.net.URLEncoder.encode(courseId, "UTF-8")
        val (code, body) = post("/courses/$encodedId/save", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SavedCourseActionResponseDto>(body)
    }

    suspend fun unsaveCourse(courseId: String): Result<SavedCourseActionResponseDto> = runCatching {
        val encodedId = java.net.URLEncoder.encode(courseId, "UTF-8")
        val (code, body) = delete("/courses/$encodedId/save")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SavedCourseActionResponseDto>(body)
    }

    suspend fun completeLesson(lessonId: String): Result<Boolean> = runCatching {
        val encodedId = java.net.URLEncoder.encode(lessonId, "UTF-8")
        val (code, body) = post("/learning/lessons/$encodedId/complete", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
        true
    }

    // --- Roadmaps API ---

    suspend fun getRoadmaps(
        category: String? = null,
        limit: Int? = null,
        offset: Int = 0
    ): Result<List<RoadmapDto>> = runCatching {
        val params = mutableListOf<String>()
        if (category != null) params.add("category=$category")
        if (limit != null) params.add("limit=$limit")
        if (offset > 0) params.add("offset=$offset")
        val path = if (params.isEmpty()) "/roadmaps" else "/roadmaps?" + params.joinToString("&")
        val (code, body) = get(path)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<RoadmapDto>>(body)
    }

    suspend fun getRoadmapDetail(roadmapId: String): Result<RoadmapDetailDto> = runCatching {
        val (code, body) = get("/roadmaps/$roadmapId")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<RoadmapDetailDto>(body)
    }

    suspend fun getRoadmapCategories(): Result<List<String>> = runCatching {
        val (code, body) = get("/roadmaps/categories")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<String>>(body)
    }

    suspend fun getStaticRoadmapCatalog(): Result<StaticCatalogDto> = runCatching {
        val (code, body) = get("/roadmaps/static-catalog")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<StaticCatalogDto>(body)
    }

    suspend fun getStaticRoadmap(slug: String): Result<StaticRoadmapTrackDto> = runCatching {
        val encodedSlug = java.net.URLEncoder.encode(slug.trim(), "UTF-8")
        val (code, body) = get("/roadmaps/static/$encodedSlug")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<StaticRoadmapTrackDto>(body)
    }

    suspend fun getSavedRoadmaps(): Result<List<SavedRoadmapResponseDto>> = runCatching {
        val (code, body) = get("/roadmaps/saved")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<SavedRoadmapResponseDto>>(body)
    }

    suspend fun saveRoadmap(roadmapId: String): Result<SavedRoadmapActionResponseDto> = runCatching {
        val encodedId = java.net.URLEncoder.encode(roadmapId, "UTF-8")
        val (code, body) = post("/roadmaps/$encodedId/save", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SavedRoadmapActionResponseDto>(body)
    }

    suspend fun unsaveRoadmap(roadmapId: String): Result<SavedRoadmapActionResponseDto> = runCatching {
        val encodedId = java.net.URLEncoder.encode(roadmapId, "UTF-8")
        val (code, body) = delete("/roadmaps/$encodedId/save")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SavedRoadmapActionResponseDto>(body)
    }

    // --- Personalized Roadmap Assessment & Generation API ---

    suspend fun startPersonalizedAssessment(
        domain: String = "Python",
        goal: String? = null,
        level: String? = null,
        weeklyHours: Double? = null,
        appMode: String? = null,
        educationMode: String? = null,
        board: String? = null,
        classGrade: String? = null,
        subject: String? = null
    ): Result<AssessmentSessionResponseDto> = runCatching {
        val payload = json.encodeToString(
            StartAssessmentRequestDto(
                domain = domain,
                goal = goal,
                level = level,
                weeklyHours = weeklyHours,
                appMode = appMode,
                educationMode = educationMode,
                board = board,
                classGrade = classGrade,
                subject = subject
            )
        )
        val (code, body) = post("/roadmaps/personalized/start", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun validateSubject(subject: String): Result<ValidateSubjectResponseDto> = runCatching {
        val payload = json.encodeToString(ValidateSubjectRequestDto(subject = subject))
        val (code, body) = post("/roadmaps/personalized/validate-subject", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<ValidateSubjectResponseDto>(body)
    }

    suspend fun completeTopic(
        roadmapId: String,
        topicId: String,
        quizPassed: Boolean = true
    ): Result<CompleteTopicResponseDto> = runCatching {
        val payload = json.encodeToString(CompleteTopicRequestDto(quizPassed = quizPassed))
        val (code, body) = post("/roadmaps/personalized/$roadmapId/topics/$topicId/complete", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<CompleteTopicResponseDto>(body)
    }

    suspend fun getTopicLearningContent(
        roadmapId: String,
        topicId: String
    ): Result<TopicLearningContentDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/$roadmapId/topics/$topicId/content")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<TopicLearningContentDto>(body)
    }

    suspend fun reviewTopic(
        roadmapId: String,
        topicId: String
    ): Result<ReviewTopicResponseDto> = runCatching {
        val (code, body) = post("/roadmaps/personalized/$roadmapId/topics/$topicId/review", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<ReviewTopicResponseDto>(body)
    }

    suspend fun submitTopicAssessment(
        roadmapId: String,
        topicId: String,
        answers: List<Int>,
        hintsUsed: Int = 0,
        solutionRevealed: Boolean = false
    ): Result<SubmitTopicAssessmentResponseDto> = runCatching {
        val payload = json.encodeToString(
            SubmitTopicAssessmentRequestDto(
                answers = answers,
                hintsUsed = hintsUsed,
                solutionRevealed = solutionRevealed
            )
        )
        val (code, body) = post("/roadmaps/personalized/$roadmapId/topics/$topicId/submit-assessment", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<SubmitTopicAssessmentResponseDto>(body)
    }

    suspend fun getActiveAssessmentSession(): Result<AssessmentSessionResponseDto?> = runCatching {
        val (code, body) = get("/roadmaps/personalized/active")
        if (code == 404 || body.trim() == "null" || body.trim().isEmpty()) return@runCatching null
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun getAssessmentSession(sessionId: String): Result<AssessmentSessionResponseDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/session/$sessionId")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun submitAssessmentAnswer(
        sessionId: String,
        answer: String,
        quizSelectedIndex: Int? = null
    ): Result<AssessmentSessionResponseDto> = runCatching {
        val payload = json.encodeToString(
            SubmitAssessmentAnswerRequestDto(
                answer = answer,
                quizSelectedIndex = quizSelectedIndex
            )
        )
        val (code, body) = post("/roadmaps/personalized/session/$sessionId/message", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun correctProfileField(
        sessionId: String,
        field: String,
        value: String
    ): Result<AssessmentSessionResponseDto> = runCatching {
        val payload = json.encodeToString(
            ProfileCorrectionRequestDto(
                field = field,
                value = value
            )
        )
        val (code, body) = post("/roadmaps/personalized/session/$sessionId/correct-field", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun editAssessmentAnswer(
        sessionId: String,
        turnIndex: Int? = null,
        dimension: String? = null,
        newAnswer: String
    ): Result<AssessmentSessionResponseDto> = runCatching {
        val payload = json.encodeToString(
            EditAssessmentAnswerRequestDto(
                turnIndex = turnIndex,
                dimension = dimension,
                newAnswer = newAnswer
            )
        )
        val (code, body) = post("/roadmaps/personalized/session/$sessionId/edit-answer", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<AssessmentSessionResponseDto>(body)
    }

    suspend fun enqueueRoadmapGeneration(
        sessionId: String,
        idempotencyKey: String? = null,
        forceRetry: Boolean = false
    ): Result<GenerationJobResponseDto> = runCatching {
        val payload = json.encodeToString(
            GenerateRoadmapRequestDto(
                idempotencyKey = idempotencyKey,
                forceRetry = forceRetry
            )
        )
        val (code, body) = post("/roadmaps/personalized/session/$sessionId/generate", payload)
        if (code !in 200..299) error("HTTP $code: $body")

        val obj: JsonObject = json.parseToJsonElement(body).jsonObject
        if ("jobId" in obj && "status" in obj) {
            json.decodeFromString<GenerationJobResponseDto>(body)
        } else {
            // Backward compatibility: older backend versions return PersonalizedRoadmapDetailResponseDto synchronously.
            val roadmapDto = json.decodeFromString<PersonalizedRoadmapDetailResponseDto>(body)
            GenerationJobResponseDto(
                jobId = roadmapDto.id,
                sessionId = sessionId,
                idempotencyKey = idempotencyKey ?: "",
                status = "COMPLETED",
                stage = "FINALIZING",
                stageLabel = "Roadmap Ready",
                progressPct = 100,
                attemptCount = 1,
                maxAttempts = 1,
                isRetryable = false,
                roadmapId = roadmapDto.id,
                roadmap = roadmapDto
            )
        }
    }

    suspend fun getGenerationJob(jobId: String): Result<GenerationJobResponseDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/jobs/$jobId")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<GenerationJobResponseDto>(body)
    }

    suspend fun getSessionGenerationJob(sessionId: String): Result<GenerationJobResponseDto?> = runCatching {
        val (code, body) = get("/roadmaps/personalized/session/$sessionId/job")
        if (code == 404 || code == 405 || body.trim() == "null" || body.trim().isEmpty()) return@runCatching null
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<GenerationJobResponseDto>(body)
    }

    suspend fun retryGenerationJob(jobId: String): Result<GenerationJobResponseDto> = runCatching {
        val (code, body) = post("/roadmaps/personalized/jobs/$jobId/retry", "{}")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<GenerationJobResponseDto>(body)
    }

    suspend fun updateTopicProgress(
        roadmapId: String,
        topicId: String,
        status: String? = null,
        timeSpentMinutes: Int? = null,
        mistakeNote: String? = null
    ): Result<RoadmapRecommendationsResponseDto> = runCatching {
        val payload = json.encodeToString(
            TopicProgressUpdateRequestDto(
                status = status,
                timeSpentMinutes = timeSpentMinutes,
                mistakeNote = mistakeNote
            )
        )
        val (code, body) = post("/roadmaps/personalized/$roadmapId/topics/$topicId/progress", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<RoadmapRecommendationsResponseDto>(body)
    }

    suspend fun getRoadmapRecommendations(roadmapId: String): Result<RoadmapRecommendationsResponseDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/$roadmapId/recommendations")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<RoadmapRecommendationsResponseDto>(body)
    }

    suspend fun getMyPersonalizedRoadmaps(
        limit: Int? = null,
        offset: Int = 0
    ): Result<List<PersonalizedRoadmapDetailResponseDto>> = runCatching {
        val params = mutableListOf<String>()
        if (limit != null) params.add("limit=$limit")
        if (offset > 0) params.add("offset=$offset")
        val path = if (params.isEmpty()) "/roadmaps/personalized/my-roadmaps" else "/roadmaps/personalized/my-roadmaps?" + params.joinToString("&")
        val (code, body) = get(path)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<List<PersonalizedRoadmapDetailResponseDto>>(body)
    }

    suspend fun getPersonalizedRoadmapDetail(roadmapId: String): Result<PersonalizedRoadmapDetailResponseDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/$roadmapId")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<PersonalizedRoadmapDetailResponseDto>(body)
    }

    suspend fun getRoadmapMilestones(roadmapId: String): Result<RoadmapMilestonesSyncResponseDto> = runCatching {
        val (code, body) = get("/roadmaps/personalized/$roadmapId/milestones")
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<RoadmapMilestonesSyncResponseDto>(body)
    }

    suspend fun syncRoadmapMilestones(
        roadmapId: String,
        milestoneKey: String? = null,
        isCompleted: Boolean? = null,
        completedMilestones: List<String>? = null
    ): Result<RoadmapMilestonesSyncResponseDto> = runCatching {
        val payload = json.encodeToString(
            RoadmapMilestonesSyncRequestDto(
                milestoneKey = milestoneKey,
                isCompleted = isCompleted,
                completedMilestones = completedMilestones
            )
        )
        val (code, body) = put("/roadmaps/personalized/$roadmapId/milestones", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<RoadmapMilestonesSyncResponseDto>(body)
    }

    suspend fun savePersonalizedRoadmap(
        request: SavePersonalizedRoadmapRequestDto
    ): Result<PersonalizedRoadmapDetailResponseDto> = runCatching {
        val payload = json.encodeToString(request)
        val (code, body) = post("/roadmaps/personalized/save", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<PersonalizedRoadmapDetailResponseDto>(body)
    }

    suspend fun deletePersonalizedRoadmap(roadmapId: String): Result<Unit> = runCatching {
        val (code, body) = delete("/roadmaps/personalized/$roadmapId")
        if (code !in 200..299) error("HTTP $code: $body")
    }

    suspend fun renamePersonalizedRoadmap(
        roadmapId: String,
        title: String
    ): Result<PersonalizedRoadmapDetailResponseDto> = runCatching {
        val payload = json.encodeToString(RenamePersonalizedRoadmapRequestDto(title = title))
        val (code, body) = patch("/roadmaps/personalized/$roadmapId/rename", payload)
        if (code !in 200..299) error("HTTP $code: $body")
        json.decodeFromString<PersonalizedRoadmapDetailResponseDto>(body)
    }
}


