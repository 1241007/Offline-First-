package com.offline_First.data.remote

import com.offline_First.domain.model.TopicLearningContent
import com.offline_First.domain.model.TopicLearningResource
import com.offline_First.domain.model.TopicCodeExample
import com.offline_First.domain.model.TopicCommonMistake
import com.offline_First.domain.model.TopicPracticeQuiz
import com.offline_First.domain.model.IndependentPracticeTask
import com.offline_First.domain.model.ProgressiveHints
import com.offline_First.domain.model.AssessmentFeedbackItem
import com.offline_First.domain.model.TopicAssessmentResult
import com.offline_First.domain.model.TopicReviewResult
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ---------------------------------------------------------------------------
// Topic Learning & Assessment DTOs
// ---------------------------------------------------------------------------



@Serializable
data class TopicLearningResourceDto(
    val title: String,
    val url: String,
    @SerialName("source_name") val sourceNameCamelFallback: String? = null,
    @SerialName("sourceName") val sourceName: String = "Official Documentation",
    val description: String = "",
    @SerialName("resourceType") val resourceType: String = "official_docs",
    @SerialName("authorityTier") val authorityTier: String = "official",
    @SerialName("discoverySource") val discoverySource: String = "authoritative_registry",
    @SerialName("discoveredAt") val discoveredAt: String? = null,
    @SerialName("verifiedAt") val verifiedAt: String? = null,
    @SerialName("verificationStatus") val verificationStatus: String = "cached_verified",
    @SerialName("isLiveVerified") val isLiveVerified: Boolean = false,
    @SerialName("isVerified") val isVerifiedCamel: Boolean? = null,
    @SerialName("is_verified") val isVerified: Boolean = true,
    @SerialName("relevanceScore") val relevanceScore: Double = 1.0
) {
    val effectiveSourceName: String get() = sourceNameCamelFallback ?: sourceName
    val effectiveVerified: Boolean get() = isVerifiedCamel ?: isVerified
}

@Serializable
data class TopicCodeExampleDto(
    val title: String,
    val code: String,
    val explanation: String,
    @SerialName("expected_output") val expectedOutput: String = ""
)

@Serializable
data class TopicCommonMistakeDto(
    val mistake: String,
    @SerialName("why_it_happens") val whyItHappens: String,
    @SerialName("how_to_fix") val howToFix: String
)

@Serializable
data class IndependentPracticeTaskDto(
    val title: String = "",
    val prompt: String = "",
    val instructions: String = "",
    @SerialName("expectedDeliverable") val expectedDeliverable: String = ""
)

@Serializable
data class ProgressiveHintsDto(
    @SerialName("hint1Concept") val hint1Concept: String = "",
    @SerialName("hint2Strategy") val hint2Strategy: String = "",
    @SerialName("hint3Scaffold") val hint3Scaffold: String = "",
    val solution: String? = null
)

@Serializable
data class TopicPracticeQuizDto(
    val id: String = "",
    val question: String = "",
    val options: List<String> = emptyList(),
    @SerialName("correctOptionIndex") val correctOptionIndex: Int? = null,
    val explanation: String? = null,
    @SerialName("skillTested") val skillTested: String? = null,
    val difficulty: String? = null
)

@Serializable
data class TopicAssessmentFeedbackItemDto(
    val question: String = "",
    @SerialName("selectedOptionIndex") val selectedOptionIndex: Int = -1,
    @SerialName("correctOptionIndex") val correctOptionIndex: Int = 0,
    @SerialName("isCorrect") val isCorrect: Boolean = false,
    val explanation: String = ""
)

@Serializable
data class SubmitTopicAssessmentRequestDto(
    val answers: List<Int> = emptyList(),
    @SerialName("hintsUsed") val hintsUsed: Int = 0,
    @SerialName("solutionRevealed") val solutionRevealed: Boolean = false
)

@Serializable
data class SubmitTopicAssessmentResponseDto(
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("topicId") val topicId: String,
    @SerialName("scorePercentage") val scorePercentage: Int,
    val passed: Boolean,
    val status: String,
    val feedback: List<TopicAssessmentFeedbackItemDto> = emptyList(),
    @SerialName("revisionGuidance") val revisionGuidance: String? = null,
    @SerialName("progressPercentage") val progressPercentage: Int = 0,
    @SerialName("completedTopicIds") val completedTopicIds: List<String> = emptyList(),
    @SerialName("unlockedTopicIds") val unlockedTopicIds: List<String> = emptyList()
)

@Serializable
data class ReviewTopicResponseDto(
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("topicId") val topicId: String,
    val status: String,
    val message: String
)

@Serializable
data class TopicLearningContentDto(
    @SerialName("topicId") val topicId: String = "",
    @SerialName("topicTitle") val topicTitle: String = "",
    @SerialName("nodeType") val nodeType: String = "topic",
    val domain: String = "Python",
    val difficulty: String = "beginner",
    val classification: String = "mandatory",
    @SerialName("estimatedHours") val estimatedHours: Double = 2.0,
    @SerialName("whyItMatters") val whyItMatters: String = "",
    val prerequisites: List<String> = emptyList(),
    val subtopics: List<String> = emptyList(),
    @SerialName("investigationGuidance") val investigationGuidance: String = "",
    @SerialName("learningObjectives") val learningObjectives: List<String> = emptyList(),
    @SerialName("beginnerExplanation") val beginnerExplanation: String = "",
    @SerialName("syntaxAndConcepts") val syntaxAndConcepts: String = "",
    @SerialName("practicalExercises") val practicalExercises: List<String> = emptyList(),
    val deliverables: List<String> = emptyList(),
    @SerialName("independentTask") val independentTask: IndependentPracticeTaskDto? = null,
    val hints: ProgressiveHintsDto? = null,
    @SerialName("codeExamples") val codeExamples: List<TopicCodeExampleDto> = emptyList(),
    @SerialName("commonMistakes") val commonMistakes: List<TopicCommonMistakeDto> = emptyList(),
    @SerialName("practiceQuiz") val practiceQuiz: TopicPracticeQuizDto? = null,
    @SerialName("assessmentQuestions") val assessmentQuestions: List<TopicPracticeQuizDto> = emptyList(),
    @SerialName("verificationCriteria") val verificationCriteria: String = "",
    @SerialName("currentStatus") val currentStatus: String = "NOT_STARTED",
    @SerialName("nextRecommendedAction") val nextRecommendedAction: String = "",
    val resources: List<TopicLearningResourceDto> = emptyList()
)

fun TopicLearningResourceDto.toDomain(): TopicLearningResource = TopicLearningResource(
    title = title,
    url = url,
    sourceName = effectiveSourceName,
    description = description,
    isVerified = effectiveVerified,
    resourceType = resourceType,
    authorityTier = authorityTier,
    discoverySource = discoverySource,
    discoveredAt = discoveredAt,
    verifiedAt = verifiedAt,
    verificationStatus = verificationStatus,
    isLiveVerified = isLiveVerified,
    relevanceScore = relevanceScore
)

fun TopicCodeExampleDto.toDomain(): TopicCodeExample = TopicCodeExample(
    title = title,
    code = code,
    explanation = explanation,
    expectedOutput = expectedOutput
)

fun TopicCommonMistakeDto.toDomain(): TopicCommonMistake = TopicCommonMistake(
    mistake = mistake,
    whyItHappens = whyItHappens,
    howToFix = howToFix
)

fun IndependentPracticeTaskDto.toDomain(): IndependentPracticeTask = IndependentPracticeTask(
    title = title,
    prompt = prompt,
    instructions = instructions,
    expectedDeliverable = expectedDeliverable
)

fun ProgressiveHintsDto.toDomain(): ProgressiveHints = ProgressiveHints(
    hint1Concept = hint1Concept,
    hint2Strategy = hint2Strategy,
    hint3Scaffold = hint3Scaffold,
    solution = solution
)

fun TopicPracticeQuizDto.toDomain(): TopicPracticeQuiz = TopicPracticeQuiz(
    id = id,
    question = question,
    options = options,
    correctOptionIndex = correctOptionIndex,
    explanation = explanation,
    skillTested = skillTested,
    difficulty = difficulty
)

fun TopicAssessmentFeedbackItemDto.toDomain(): AssessmentFeedbackItem = AssessmentFeedbackItem(
    question = question,
    selectedOptionIndex = selectedOptionIndex,
    correctOptionIndex = correctOptionIndex,
    isCorrect = isCorrect,
    explanation = explanation
)

fun SubmitTopicAssessmentResponseDto.toDomain(): TopicAssessmentResult = TopicAssessmentResult(
    roadmapId = roadmapId,
    topicId = topicId,
    scorePercentage = scorePercentage,
    passed = passed,
    status = status,
    feedback = feedback.map { it.toDomain() },
    revisionGuidance = revisionGuidance,
    progressPercentage = progressPercentage,
    completedTopicIds = completedTopicIds,
    unlockedTopicIds = unlockedTopicIds
)

fun ReviewTopicResponseDto.toDomain(): TopicReviewResult = TopicReviewResult(
    roadmapId = roadmapId,
    topicId = topicId,
    status = status,
    message = message
)

fun TopicLearningContentDto.toDomain(): TopicLearningContent = TopicLearningContent(
    topicId = topicId,
    topicTitle = topicTitle,
    domain = domain,
    nodeType = nodeType,
    difficulty = difficulty,
    classification = classification,
    estimatedHours = estimatedHours,
    whyItMatters = whyItMatters,
    prerequisites = prerequisites,
    subtopics = subtopics,
    investigationGuidance = investigationGuidance,
    learningObjectives = learningObjectives,
    beginnerExplanation = beginnerExplanation,
    syntaxAndConcepts = syntaxAndConcepts,
    practicalExercises = practicalExercises,
    deliverables = deliverables,
    independentTask = independentTask?.toDomain(),
    hints = hints?.toDomain(),
    codeExamples = codeExamples.map { it.toDomain() },
    commonMistakes = commonMistakes.map { it.toDomain() },
    practiceQuiz = practiceQuiz?.toDomain(),
    assessmentQuestions = assessmentQuestions.map { it.toDomain() },
    verificationCriteria = verificationCriteria,
    currentStatus = currentStatus,
    nextRecommendedAction = nextRecommendedAction,
    resources = resources.map { it.toDomain() }
)

