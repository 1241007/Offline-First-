package com.offline_First.data.remote

import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.UserProfile
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RAGContextPropagationTest {

    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    @Test
    fun testUserProfileCurriculumFields() {
        val profile = UserProfile(
            fullName = "Ananya Sharma",
            email = "ananya@example.com",
            mobile = "9876543210",
            interests = "Science and Math",
            level = "Intermediate",
            educationMode = EducationMode.SCHOOL,
            board = "CBSE",
            classGrade = "10",
            subject = "Science",
            preferredLanguage = "en"
        )

        assertEquals("CBSE", profile.board)
        assertEquals("10", profile.classGrade)
        assertEquals("Science", profile.subject)
        assertEquals("en", profile.preferredLanguage)
        assertEquals(EducationMode.SCHOOL, profile.educationMode)
    }

    @Test
    fun testSendMessageRequestDtoSerialization() {
        val dto = SendMessageRequestDto(
            content = "Explain life processes",
            explanationMode = "teacher",
            clientMessageId = "msg-123",
            parentId = null,
            appMode = "student",
            board = "CBSE",
            classGrade = "10",
            subject = "Science",
            language = "en",
            selectedChapter = "Chapter 6 Life Processes"
        )

        val serialized = json.encodeToString(SendMessageRequestDto.serializer(), dto)
        assertTrue(serialized.contains("\"app_mode\":\"student\""))
        assertTrue(serialized.contains("\"board\":\"CBSE\""))
        assertTrue(serialized.contains("\"class_grade\":\"10\""))
        assertTrue(serialized.contains("\"subject\":\"Science\""))
        assertTrue(serialized.contains("\"selected_chapter\":\"Chapter 6 Life Processes\""))

        val deserialized = json.decodeFromString(SendMessageRequestDto.serializer(), serialized)
        assertEquals("student", deserialized.appMode)
        assertEquals("CBSE", deserialized.board)
        assertEquals("10", deserialized.classGrade)
        assertEquals("Science", deserialized.subject)
        assertEquals("Chapter 6 Life Processes", deserialized.selectedChapter)
    }

    @Test
    fun testProfileDtoCurriculumSerialization() {
        val rawJson = """
            {
                "fullName": "Rohan Verma",
                "email": "rohan@example.com",
                "mobile": "9998887776",
                "interests": "Coding",
                "level": "Advanced",
                "educationMode": "school",
                "board": "ICSE",
                "classGrade": "11",
                "subject": "Computer Science",
                "preferredLanguage": "en"
            }
        """.trimIndent()

        val dto = json.decodeFromString(ProfileResponseDto.serializer(), rawJson)
        assertEquals("ICSE", dto.board)
        assertEquals("11", dto.classGrade)
        assertEquals("Computer Science", dto.subject)
        assertEquals("en", dto.preferredLanguage)
        assertEquals("school", dto.educationMode)
    }

    @Test
    fun testSendMessageRequestDtoClientEmbeddingSerialization() {
        val vec = List(384) { idx -> if (idx == 0) 1.0f else 0.0f }
        val dto = SendMessageRequestDto(
            content = "What is Ohm's law?",
            explanationMode = "general",
            clientMessageId = "cmsg-1",
            appMode = "student",
            queryEmbedding = vec,
            embeddingQuery = "what is ohm's law?",
            embeddingModelId = "intfloat/multilingual-e5-small",
            embeddingVersion = "1.0"
        )
        val serialized = json.encodeToString(SendMessageRequestDto.serializer(), dto)
        assertTrue(serialized.contains("\"query_embedding\":[1.0"))
        assertTrue(serialized.contains("\"embedding_query\":\"what is ohm's law?\""))
        assertTrue(serialized.contains("\"embedding_model_id\":\"intfloat/multilingual-e5-small\""))
        assertTrue(serialized.contains("\"embedding_version\":\"1.0\""))

        val generalDto = SendMessageRequestDto(
            content = "Hello",
            explanationMode = "general",
            clientMessageId = "cmsg-2",
            appMode = "general"
        )
        val generalSerialized = json.encodeToString(SendMessageRequestDto.serializer(), generalDto)
        assertTrue(!generalSerialized.contains("query_embedding"))
        assertTrue(!generalSerialized.contains("embedding_query"))
    }

    @Test
    fun testStreamEventDtoResetAndAttemptMetadata() {
        val raw = """{"type":"reset","attempt_count":2,"progress_seq":0,"assistant_message_id":"asst-1"}"""
        val ev = json.decodeFromString(StreamEventDto.serializer(), raw)
        assertEquals("reset", ev.type)
        assertEquals(2, ev.attemptCount)
        assertEquals(0, ev.progressSeq)
        assertEquals("asst-1", ev.assistantMessageId)
    }
}
