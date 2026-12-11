package com.offline_First.data.remote

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class ConversationDto(
    val id: String,
    val title: String,
    @SerialName("created_at") val createdAt: String,
    @SerialName("updated_at") val updatedAt: String,
    @SerialName("is_archived") val isArchived: Boolean = false,
    @SerialName("is_pinned") val isPinned: Boolean = false,
    @SerialName("draft_text") val draftText: String = ""
)

@Serializable
data class ConversationSummaryDto(
    val id: String,
    val title: String,
    @SerialName("updated_at") val updatedAt: String,
    @SerialName("is_archived") val isArchived: Boolean = false,
    @SerialName("is_pinned") val isPinned: Boolean = false,
    @SerialName("draft_text") val draftText: String = ""
)

@Serializable
data class MessageDto(
    val id: String,
    @SerialName("conversation_id") val conversationId: String,
    val role: String,  // "user" | "assistant"
    val content: String,
    @SerialName("parent_id") val parentId: String? = null,
    @SerialName("is_edited") val isEdited: Boolean = false,
    @SerialName("created_at") val createdAt: String
)

@Serializable
data class ConversationDetailDto(
    val id: String,
    val title: String,
    @SerialName("created_at") val createdAt: String,
    @SerialName("updated_at") val updatedAt: String,
    @SerialName("is_archived") val isArchived: Boolean = false,
    @SerialName("is_pinned") val isPinned: Boolean = false,
    @SerialName("draft_text") val draftText: String = "",
    val messages: List<MessageDto> = emptyList()
)

@Serializable
data class SendMessageRequestDto(
    val content: String,
    @SerialName("explanation_mode") val explanationMode: String,
    @SerialName("client_message_id") val clientMessageId: String? = null,
    @SerialName("parent_id") val parentId: String? = null,
    @SerialName("app_mode") val appMode: String? = null,
    @SerialName("board") val board: String? = null,
    @SerialName("class_grade") val classGrade: String? = null,
    @SerialName("subject") val subject: String? = null,
    @SerialName("language") val language: String? = "en",
    @SerialName("selected_chapter") val selectedChapter: String? = null,
    @SerialName("query_embedding") val queryEmbedding: List<Float>? = null,
    @SerialName("embedding_query") val embeddingQuery: String? = null,
    @SerialName("embedding_model_id") val embeddingModelId: String? = null,
    @SerialName("embedding_version") val embeddingVersion: String? = null
)

@Serializable
data class SendMessageResponseDto(
    @SerialName("user_message") val userMessage: MessageDto,
    @SerialName("assistant_message") val assistantMessage: MessageDto
)

@Serializable
data class CitationDto(
    @SerialName("chunk_id") val chunkId: String? = null,
    @SerialName("textbook_title") val textbookTitle: String? = null,
    val chapter: String? = null,
    val section: String? = null,
    @SerialName("page_reference") val pageReference: String? = null,
    val score: Float? = null
)

@Serializable
data class StreamEventDto(
    val type: String, // "metadata" | "route" | "citations" | "token" | "reset" | "done" | "error"
    val content: String? = null,
    val detail: String? = null,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("limit_source") val limitSource: String? = null,
    @SerialName("user_message_id") val userMessageId: String? = null,
    @SerialName("assistant_message_id") val assistantMessageId: String? = null,
    val title: String? = null,
    val decision: String? = null,
    val query: String? = null,
    val outcome: String? = null,
    val citations: List<CitationDto>? = null,
    @SerialName("finish_reason") val finishReason: String? = null,
    val truncated: Boolean? = false,
    @SerialName("attempt_count") val attemptCount: Int? = null,
    @SerialName("progress_seq") val progressSeq: Int? = null
)

@Serializable
data class SyncMessageItemDto(
    val id: String,
    @SerialName("conversation_id") val conversationId: String,
    val role: String,
    val content: String,
    @SerialName("parent_id") val parentId: String? = null,
    @SerialName("created_at") val createdAt: String
)

@Serializable
data class SyncMessagesRequestDto(
    val messages: List<SyncMessageItemDto>
)

@Serializable
data class SyncMessagesResponseDto(
    @SerialName("synced_ids") val syncedIds: List<String>
)

@Serializable
data class MemoryDto(
    val id: String,
    @SerialName("user_id") val userId: String,
    val category: String,
    val content: String,
    val importance: Float = 1.0f,
    val confidence: Float = 1.0f,
    val active: Boolean = true
)

@Serializable
data class MemoryListResponseDto(
    val memories: List<MemoryDto> = emptyList()
)

@Serializable
data class MemoryCreateRequestDto(
    val category: String,
    val content: String,
    val importance: Float = 1.0f,
    val confidence: Float = 1.0f
)
