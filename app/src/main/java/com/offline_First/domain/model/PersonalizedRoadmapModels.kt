package com.offline_First.domain.model

import java.util.UUID

// ---------------------------------------------------------------------------
// Assessment Domain
// ---------------------------------------------------------------------------

enum class AssessmentQuestionType {
    MULTIPLE_CHOICE,
    CODE_OUTPUT,
    DEBUGGING,
    FREE_TEXT
}

data class AssessmentQuestion(
    val id: String = UUID.randomUUID().toString(),
    val topicTag: String,
    val questionType: AssessmentQuestionType,
    val prompt: String,
    val codeSnippet: String? = null,
    val options: List<String> = emptyList(),
    val correctOptionIndex: Int? = null,
    val difficultyLevel: Int = 1,
    val explanation: String = "",
    val dimension: String? = null,
    val allowFreeText: Boolean = true
)

enum class TopicMasteryLevel {
    UNKNOWN,
    WEAK,
    ADEQUATE,
    STRONG
}

data class TopicMasteryState(
    val topicTag: String,
    val masteryLevel: TopicMasteryLevel = TopicMasteryLevel.UNKNOWN,
    val evidenceCount: Int = 0,
    val correctCount: Int = 0
)

enum class AssessmentPhase {
    PROFILE_COLLECTION,
    DIAGNOSTIC,
    SUMMARY,
    ROADMAP_READY
}

data class CorrectionPrompt(
    val field: String,
    val currentValue: String,
    val suggestedValue: String,
    val reason: String
)

// ---------------------------------------------------------------------------
// Canonical Personalized Roadmap Domain (Schema v2.0 + v1 Compatibility)
// ---------------------------------------------------------------------------

enum class NodeType {
    TOPIC,
    SUBTOPIC,
    PROJECT,
    CHECKPOINT,
    CAREER_MILESTONE
}

enum class TopicClassification {
    MANDATORY,
    OPTIONAL,
    SPECIALIZATION,
    ALTERNATIVE
}

enum class EdgeRelationshipType {
    PREREQUISITE,
    RECOMMENDED_NEXT,
    ALTERNATIVE_BRANCH,
    OPTIONAL_SPECIALIZATION,
    PROJECT_MILESTONE
}

enum class PersonalizedTopicStatus {
    LOCKED,
    UNLOCKED,
    IN_PROGRESS,
    REVIEWED,
    ASSESSMENT_PENDING,
    NEEDS_REVISION,
    VERIFIED_COMPLETE,
    MASTERED,
    COMPLETED,
    SKIPPED;

    val isDone: Boolean get() = this in setOf(COMPLETED, VERIFIED_COMPLETE, MASTERED)
    val isVerified: Boolean get() = this in setOf(VERIFIED_COMPLETE, MASTERED)
}

data class TopicLearningResource(
    val title: String,
    val url: String,
    val sourceName: String,
    val description: String,
    val isVerified: Boolean = true,
    val resourceType: String = "official_docs",
    val authorityTier: String = "official",
    val discoverySource: String = "authoritative_registry",
    val discoveredAt: String? = null,
    val verifiedAt: String? = null,
    val verificationStatus: String = "cached_verified",
    val isLiveVerified: Boolean = false,
    val relevanceScore: Double = 1.0
)

data class PersonalizedRoadmapTopic(
    val id: String = UUID.randomUUID().toString(),
    val topicTag: String,
    val title: String,
    val shortDescription: String = "",
    val estimatedMinutes: Int = 20,
    val prerequisiteTopicIds: List<String> = emptyList(),
    val status: PersonalizedTopicStatus = PersonalizedTopicStatus.LOCKED,
    val masteryLevel: TopicMasteryLevel = TopicMasteryLevel.UNKNOWN,
    val priorityScore: Int = 0,
    val accelerated: Boolean = false,
    val explanation: String = "",
    // Canonical v2.0 typed node metadata
    val nodeType: NodeType = NodeType.TOPIC,
    val parentTopicId: String? = null,
    val phaseId: String? = null,
    val phaseTitle: String = "",
    val category: String = "General",
    val difficulty: String = "beginner",
    val classification: TopicClassification = TopicClassification.MANDATORY,
    val isOptional: Boolean = false,
    val branchGroup: String? = null,
    val recommendedOrder: Int = 0,
    val whyItMatters: String = "",
    val learningObjectives: List<String> = emptyList(),
    val practicalExercises: List<String> = emptyList(),
    val assessmentCriteria: String = "",
    val passingCriteria: String = "",
    val deliverables: List<String> = emptyList(),
    val actionItems: List<String> = emptyList(),
    val resources: List<TopicLearningResource> = emptyList(),
    val codeExample: String? = null,
    val subtopics: List<String> = emptyList()
)

/**
 * Directed relationship edge in the canonical graph.
 * Prerequisite semantics: fromTopicId = prerequisite, toTopicId = dependent topic.
 */
data class PersonalizedRoadmapEdge(
    val fromTopicId: String,
    val toTopicId: String,
    val relationshipType: EdgeRelationshipType = EdgeRelationshipType.PREREQUISITE
)

data class WorkloadSummary(
    val mandatoryHours: Double = 0.0,
    val optionalHours: Double = 0.0,
    val specializationHours: Double = 0.0,
    val totalEffortHours: Double = 0.0,
    val criticalPathHours: Double = 0.0,
    val parallelTrackFactor: Double = 1.0,
    val expectedCalendarWeeks: Int = 1,
    val weeklyHours: Double = 5.0,
    val durationAssumptions: List<String> = emptyList()
)

data class PersonalizationSummary(
    val generationMode: String = "ai_personalized",
    val isFallback: Boolean = false,
    val skippedTopics: List<String> = emptyList(),
    val skipPolicy: String = "",
    val reinforcedWeakAreas: List<String> = emptyList(),
    val durationAssumptions: List<String> = emptyList(),
    val fallbackDisclosure: String? = null
)

data class GenerationJobState(
    val jobId: String,
    val sessionId: String,
    val idempotencyKey: String = "",
    val status: String = "QUEUED",  // QUEUED | RUNNING | COMPLETED | FAILED
    val stage: String = "ANALYZING_CONTEXT",
    val stageLabel: String = "Queued for personalized roadmap generation",
    val progressPct: Int = 0,
    val attemptCount: Int = 0,
    val maxAttempts: Int = 3,
    val isRetryable: Boolean = true,
    val errorCode: String? = null,
    val errorMessage: String? = null,
    val roadmapId: String? = null,
    val roadmap: PersonalizedRoadmapDetail? = null,
    val updatedAt: String? = null
)

data class RecommendationNodeSummary(
    val id: String,
    val title: String,
    val reason: String = "",
    val nodeType: String = "topic",
    val estimatedHours: Double = 2.0,
    val classification: String = "mandatory"
)

data class RoadmapRecommendations(
    val roadmapId: String,
    val recommendedNextTopics: List<RecommendationNodeSummary> = emptyList(),
    val revisionRequiredTopics: List<RecommendationNodeSummary> = emptyList(),
    val weakPrerequisiteTopics: List<RecommendationNodeSummary> = emptyList(),
    val newlyUnlockedBranches: List<RecommendationNodeSummary> = emptyList(),
    val scheduleAdjustment: String = ""
)

data class TopicCodeExample(
    val title: String,
    val code: String,
    val explanation: String,
    val expectedOutput: String = ""
)

data class TopicCommonMistake(
    val mistake: String,
    val whyItHappens: String,
    val howToFix: String
)

data class IndependentPracticeTask(
    val title: String,
    val prompt: String,
    val instructions: String,
    val expectedDeliverable: String
)

data class ProgressiveHints(
    val hint1Concept: String,
    val hint2Strategy: String,
    val hint3Scaffold: String,
    val solution: String? = null
)

data class TopicPracticeQuiz(
    val id: String = "",
    val question: String,
    val options: List<String>,
    val correctOptionIndex: Int? = null,
    val explanation: String? = null,
    val skillTested: String? = null,
    val difficulty: String? = null
)

data class AssessmentFeedbackItem(
    val question: String,
    val selectedOptionIndex: Int,
    val correctOptionIndex: Int,
    val isCorrect: Boolean,
    val explanation: String
)

data class TopicAssessmentResult(
    val roadmapId: String,
    val topicId: String,
    val scorePercentage: Int,
    val passed: Boolean,
    val status: String,
    val feedback: List<AssessmentFeedbackItem>,
    val revisionGuidance: String? = null,
    val progressPercentage: Int,
    val completedTopicIds: List<String> = emptyList(),
    val unlockedTopicIds: List<String> = emptyList()
)

data class TopicReviewResult(
    val roadmapId: String,
    val topicId: String,
    val status: String,
    val message: String
)

data class TopicLearningContent(
    val topicId: String,
    val topicTitle: String,
    val domain: String,
    val nodeType: String = "topic",
    val difficulty: String = "beginner",
    val classification: String = "mandatory",
    val estimatedHours: Double = 2.0,
    val whyItMatters: String = "",
    val prerequisites: List<String> = emptyList(),
    val subtopics: List<String> = emptyList(),
    val investigationGuidance: String = "",
    val learningObjectives: List<String> = emptyList(),
    val beginnerExplanation: String = "",
    val syntaxAndConcepts: String = "",
    val practicalExercises: List<String> = emptyList(),
    val deliverables: List<String> = emptyList(),
    val independentTask: IndependentPracticeTask? = null,
    val hints: ProgressiveHints? = null,
    val codeExamples: List<TopicCodeExample> = emptyList(),
    val commonMistakes: List<TopicCommonMistake> = emptyList(),
    val practiceQuiz: TopicPracticeQuiz? = null,
    val assessmentQuestions: List<TopicPracticeQuiz> = emptyList(),
    val verificationCriteria: String = "",
    val currentStatus: String = "NOT_STARTED",
    val nextRecommendedAction: String = "",
    val resources: List<TopicLearningResource> = emptyList()
)
