package com.offline_First.data.repository

import com.offline_First.domain.model.AssessmentSessionState
import com.offline_First.domain.model.GeneratedRoadmapPreview
import com.offline_First.domain.model.GenerationJobState
import com.offline_First.domain.model.PersonalizedRoadmapDetail
import com.offline_First.domain.model.RoadmapDetail
import com.offline_First.domain.model.RoadmapOption
import com.offline_First.domain.model.RoadmapRecommendations
import com.offline_First.domain.model.TopicLearningContent
import com.offline_First.domain.model.TopicReviewResult
import com.offline_First.domain.model.TopicAssessmentResult

/**
 * Repository interface for system and personalized roadmap operations.
 * Handles online API communication, offline caching, and session persistence.
 */
interface RoadmapRepository {
    suspend fun getRoadmaps(
        limit: Int? = null,
        offset: Int = 0,
        category: String? = null
    ): Result<List<RoadmapOption>>

    suspend fun getCategories(): List<String>

    suspend fun getRoadmapDetail(roadmapId: String): Result<RoadmapDetail> =
        Result.failure(UnsupportedOperationException("Roadmap detail not supported"))

    suspend fun getStaticCatalog(): Result<com.offline_First.domain.model.StaticRoadmapCatalog> =
        Result.failure(UnsupportedOperationException("Static roadmap catalog not supported"))

    suspend fun getStaticRoadmap(slug: String): Result<com.offline_First.domain.model.StaticRoadmapTrack> =
        Result.failure(UnsupportedOperationException("Static roadmap track not supported"))

    // --- Diagnostic Assessment ---

    suspend fun validateSubject(subject: String): Result<Pair<Boolean, String>>

    suspend fun startPersonalizedAssessment(domain: String = "Python"): Result<AssessmentSessionState>

    suspend fun startPersonalizedAssessment(
        domain: String,
        goal: String?,
        level: String?,
        weeklyHours: Double?
    ): Result<AssessmentSessionState> = startPersonalizedAssessment(domain)

    suspend fun getActiveAssessmentSession(): Result<AssessmentSessionState?>

    suspend fun getAssessmentSession(sessionId: String): Result<AssessmentSessionState>

    suspend fun submitAssessmentAnswer(
        sessionId: String,
        answer: String,
        quizSelectedIndex: Int? = null
    ): Result<AssessmentSessionState>

    suspend fun editAssessmentAnswer(
        sessionId: String,
        turnIndex: Int? = null,
        dimension: String? = null,
        newAnswer: String
    ): Result<AssessmentSessionState> =
        Result.failure(UnsupportedOperationException("Answer editing not supported"))

    suspend fun correctProfileField(
        sessionId: String,
        field: String,
        value: String
    ): Result<AssessmentSessionState>

    // --- Resumable Personalized Roadmap Generation Jobs ---

    suspend fun enqueueRoadmapGeneration(
        sessionId: String,
        idempotencyKey: String? = null,
        forceRetry: Boolean = false
    ): Result<GenerationJobState> =
        Result.failure(UnsupportedOperationException("Async generation jobs not supported"))

    suspend fun getGenerationJob(jobId: String): Result<GenerationJobState> =
        Result.failure(UnsupportedOperationException("Async generation jobs not supported"))

    suspend fun getSessionGenerationJob(sessionId: String): Result<GenerationJobState?> =
        Result.success(null)

    suspend fun retryGenerationJob(jobId: String): Result<GenerationJobState> =
        Result.failure(UnsupportedOperationException("Async generation jobs not supported"))

    suspend fun updateTopicProgress(
        roadmapId: String,
        topicId: String,
        status: String? = null,
        timeSpentMinutes: Int? = null,
        mistakeNote: String? = null
    ): Result<RoadmapRecommendations> =
        Result.failure(UnsupportedOperationException("Progress updates not supported"))

    suspend fun getRoadmapRecommendations(roadmapId: String): Result<RoadmapRecommendations> =
        Result.success(RoadmapRecommendations(roadmapId = roadmapId))

    // --- Personalized Roadmap Generation & Persistence ---

    suspend fun generatePersonalizedRoadmap(sessionId: String): Result<PersonalizedRoadmapDetail>

    suspend fun getMyPersonalizedRoadmaps(
        limit: Int? = null,
        offset: Int = 0
    ): Result<List<PersonalizedRoadmapDetail>>

    fun getMyPersonalizedRoadmapsCached(): List<PersonalizedRoadmapDetail>

    suspend fun getPersonalizedRoadmapDetail(roadmapId: String): Result<PersonalizedRoadmapDetail>

    suspend fun savePersonalizedRoadmap(roadmap: PersonalizedRoadmapDetail): Result<PersonalizedRoadmapDetail>

    suspend fun deletePersonalizedRoadmap(roadmapId: String): Result<Unit>

    suspend fun renamePersonalizedRoadmap(
        roadmapId: String,
        newTitle: String
    ): Result<PersonalizedRoadmapDetail>

    // --- Offline-First Milestone Progress & Sync ---

    suspend fun getCompletedMilestones(roadmapId: String): Set<String>

    suspend fun toggleMilestoneProgress(roadmapId: String, milestoneKey: String): Result<Set<String>>

    suspend fun syncPendingMilestoneProgress(): Result<Unit>

    suspend fun syncPendingRoadmaps(): Result<Unit>

    suspend fun getTopicLearningContent(roadmapId: String, topicId: String): Result<TopicLearningContent>

    suspend fun reviewTopic(roadmapId: String, topicId: String): Result<TopicReviewResult> =
        Result.success(TopicReviewResult(roadmapId, topicId, "REVIEWED", "Learning activity reviewed."))

    suspend fun submitTopicAssessment(
        roadmapId: String,
        topicId: String,
        answers: List<Int>,
        hintsUsed: Int = 0,
        solutionRevealed: Boolean = false
    ): Result<TopicAssessmentResult> = Result.failure(UnsupportedOperationException("Assessment submission not supported"))

    suspend fun completeTopic(roadmapId: String, topicId: String, quizPassed: Boolean = true): Result<PersonalizedRoadmapDetail>

    // --- Saved Roadmaps ---
    suspend fun saveRoadmap(roadmapId: String): Result<Boolean> = Result.success(true)
    suspend fun unsaveRoadmap(roadmapId: String): Result<Boolean> = Result.success(true)
    suspend fun isRoadmapSaved(roadmapId: String): Boolean = false
    suspend fun isRoadmapOfflineReady(roadmapId: String): Boolean = false
    suspend fun getSavedRoadmaps(): Result<List<RoadmapOption>> = Result.success(emptyList())

    // Legacy method for backward compatibility
    suspend fun generatePersonalizedRoadmap(
        goal: String,
        level: String,
        studyTime: String,
        interest: String
    ): Result<GeneratedRoadmapPreview>
}

