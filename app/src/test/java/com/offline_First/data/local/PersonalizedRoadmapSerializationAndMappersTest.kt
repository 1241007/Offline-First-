package com.offline_First.data.local

import com.offline_First.data.remote.AssessmentSummaryDto
import com.offline_First.data.remote.GenerationJobResponseDto
import com.offline_First.data.remote.PersonalizedEdgeDto
import com.offline_First.data.remote.PersonalizedPhaseDto
import com.offline_First.data.remote.PersonalizedRoadmapDetailResponseDto
import com.offline_First.data.remote.PersonalizedRoadmapStructureDto
import com.offline_First.data.remote.PersonalizedTopicDto
import com.offline_First.data.remote.TopicLearningResourceDto
import com.offline_First.data.remote.WorkloadSummaryDto
import com.offline_First.data.remote.toDomain
import com.offline_First.data.remote.toSaveRequestDto
import com.offline_First.domain.model.EdgeRelationshipType
import com.offline_First.domain.model.NodeType
import com.offline_First.domain.model.PersonalizedRoadmapDetail
import com.offline_First.domain.model.PersonalizedRoadmapEdge
import com.offline_First.domain.model.PersonalizedRoadmapTopic
import com.offline_First.domain.model.PersonalizedTopicStatus
import com.offline_First.domain.model.TopicClassification
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PersonalizedRoadmapSerializationAndMappersTest {

    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun canonicalV2Dto_mapsTypedNodesEdgesWorkloadAndResourceProvenance() {
        val dto = PersonalizedRoadmapDetailResponseDto(
            id = "rm-v2-1",
            title = "Backend Developer Roadmap",
            goal = "Become a Backend Engineer",
            category = "Backend",
            level = "Intermediate",
            duration = "12 weeks",
            stages = 3,
            icon = "dns",
            accentTheme = "primary",
            structure = PersonalizedRoadmapStructureDto(
                schemaVersion = "2.0",
                isFallback = true,
                generationMode = "context_aware_fallback",
                title = "Backend Developer Roadmap",
                goal = "Become a Backend Engineer",
                startingLevel = "Intermediate",
                estimatedDuration = "12 weeks",
                weeklyHours = 10.0,
                workloadSummary = WorkloadSummaryDto(
                    mandatoryHours = 90.0,
                    optionalHours = 12.0,
                    specializationHours = 18.0,
                    totalEffortHours = 120.0,
                    criticalPathHours = 72.0,
                    expectedCalendarWeeks = 12,
                    weeklyHours = 10.0
                ),
                phases = listOf(
                    PersonalizedPhaseDto(
                        id = "p1",
                        title = "Phase 1: Core APIs",
                        objective = "Master REST and SQL",
                        durationWeeks = 4,
                        nodeIds = listOf("n1", "n2", "n3")
                    )
                ),
                nodes = listOf(
                    PersonalizedTopicDto(
                        id = "n1",
                        nodeType = "topic",
                        title = "HTTP & REST",
                        status = "UNLOCKED",
                        resources = listOf(
                            TopicLearningResourceDto(
                                title = "MDN HTTP Guide",
                                url = "https://developer.mozilla.org/en-US/docs/Web/HTTP",
                                sourceName = "MDN Web Docs",
                                verificationStatus = "live_verified",
                                isLiveVerified = true,
                                verifiedAt = "2026-12-04T12:00:00Z",
                                isVerified = true
                            )
                        )
                    ),
                    PersonalizedTopicDto(
                        id = "n2",
                        nodeType = "topic",
                        title = "PostgreSQL Indexing",
                        status = "LOCKED"
                    ),
                    PersonalizedTopicDto(
                        id = "n3",
                        nodeType = "project",
                        title = "Async API Gateway Project",
                        classification = "optional",
                        isOptional = true,
                        status = "UNLOCKED",
                        deliverables = listOf("OpenAPI Spec", "Integration Tests")
                    )
                ),
                edges = listOf(
                    PersonalizedEdgeDto(fromNodeId = "n1", toNodeId = "n2", relationshipType = "prerequisite"),
                    PersonalizedEdgeDto(fromNodeId = "n1", toNodeId = "n3", relationshipType = "optional_specialization")
                )
            )
        )

        val domain = dto.toDomain()
        assertEquals("2.0", domain.schemaVersion)
        assertTrue(domain.isFallback)
        assertEquals(3, domain.topics.size)
        assertEquals(2, domain.edges.size)
        assertEquals(12, domain.workloadSummary?.expectedCalendarWeeks)
        assertTrue(domain.topics[0].resources[0].isLiveVerified)

        // Prerequisite node n2 starts LOCKED while n1 is not done; optional branch n3 does NOT lock on n1
        val n2 = domain.topics.first { it.id == "n2" }
        val n3 = domain.topics.first { it.id == "n3" }
        assertEquals(PersonalizedTopicStatus.LOCKED, n2.status)
        assertEquals(NodeType.PROJECT, n3.nodeType)
        assertEquals(PersonalizedTopicStatus.UNLOCKED, n3.status)

        // Roundtrip save DTO preserves canonical nodes & edges
        val saveDto = domain.toSaveRequestDto()
        val encoded = json.encodeToString(saveDto)
        val decoded = json.decodeFromString<com.offline_First.data.remote.SavePersonalizedRoadmapRequestDto>(encoded)
        assertEquals(3, decoded.structure.nodes.size)
        assertEquals("optional_specialization", decoded.structure.edges[1].relationshipType)
    }

    @Test
    fun recomputeStatuses_unlocksDependentOnlyOnPrerequisiteDoneOrSkipped() {
        val topics = listOf(
            PersonalizedRoadmapTopic(id = "t1", topicTag = "t1", title = "Foundations", status = PersonalizedTopicStatus.VERIFIED_COMPLETE),
            PersonalizedRoadmapTopic(id = "t2", topicTag = "t2", title = "Core API", status = PersonalizedTopicStatus.LOCKED),
            PersonalizedRoadmapTopic(id = "t3", topicTag = "t3", title = "Capstone", status = PersonalizedTopicStatus.LOCKED)
        )
        val edges = listOf(
            PersonalizedRoadmapEdge("t1", "t2", EdgeRelationshipType.PREREQUISITE),
            PersonalizedRoadmapEdge("t2", "t3", EdgeRelationshipType.PREREQUISITE)
        )
        val detail = PersonalizedRoadmapDetail(
            id = "rm-unlock",
            topics = topics,
            edges = edges,
            completedTopicIds = setOf("t1")
        ).withRecomputedStatuses()

        assertEquals(PersonalizedTopicStatus.VERIFIED_COMPLETE, detail.topics.first { it.id == "t1" }.status)
        assertEquals(PersonalizedTopicStatus.UNLOCKED, detail.topics.first { it.id == "t2" }.status)
        assertEquals(PersonalizedTopicStatus.LOCKED, detail.topics.first { it.id == "t3" }.status)
    }

    @Test
    fun generationJobDto_mapsProgressAndFailureRetryState() {
        val jobDto = GenerationJobResponseDto(
            jobId = "job-99",
            sessionId = "sess-42",
            idempotencyKey = "idem-42",
            status = "FAILED",
            stage = "ENRICHING_RESOURCES",
            stageLabel = "Verifying learning resources",
            progressPct = 65,
            attemptCount = 2,
            maxAttempts = 3,
            isRetryable = true,
            errorCode = "TRANSIENT_TIMEOUT",
            errorMessage = "Upstream timed out"
        )
        val domain = jobDto.toDomain()
        assertEquals("job-99", domain.jobId)
        assertEquals("FAILED", domain.status)
        assertEquals(65, domain.progressPct)
        assertTrue(domain.isRetryable)
        assertEquals("Upstream timed out", domain.errorMessage)
    }
}
