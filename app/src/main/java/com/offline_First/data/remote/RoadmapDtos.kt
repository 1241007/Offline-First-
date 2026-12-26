package com.offline_First.data.remote

import com.offline_First.data.staging.LearningPathItem
import com.offline_First.data.staging.LessonPackItem
import com.offline_First.data.staging.RoadmapFaqItem
import com.offline_First.data.staging.RoadmapModuleData
import com.offline_First.data.staging.RoadmapProjectItem
import com.offline_First.data.staging.VisualRoadmapNode
import com.offline_First.domain.model.PythonModule
import com.offline_First.domain.model.StaticRoadmapCatalog
import com.offline_First.domain.model.StaticRoadmapTrack
import com.offline_First.domain.model.WebDevNode
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class StaticCatalogDto(
    val roleBasedCourses: List<String> = emptyList(),
    val skillBasedCourses: List<String> = emptyList(),
    val learningPaths: List<LearningPathItem> = emptyList(),
    val lessonPacks: List<LessonPackItem> = emptyList(),
    val projects: List<RoadmapProjectItem> = emptyList()
) {
    fun toDomain(): StaticRoadmapCatalog = StaticRoadmapCatalog(
        roleBasedCourses = roleBasedCourses,
        skillBasedCourses = skillBasedCourses,
        learningPaths = learningPaths,
        lessonPacks = lessonPacks,
        projects = projects
    )
}

@Serializable
data class StaticRoadmapTrackDto(
    val slug: String,
    val title: String,
    val description: String = "",
    val category: String = "Skill-based",
    val visualNodes: List<VisualRoadmapNode> = emptyList(),
    val stagingModules: List<RoadmapModuleData> = emptyList(),
    val studyModules: List<PythonModule> = emptyList(),
    val webdevNodes: List<WebDevNode> = emptyList(),
    val faqs: List<RoadmapFaqItem> = emptyList(),
    val projects: List<RoadmapProjectItem> = emptyList()
) {
    fun toDomain(): StaticRoadmapTrack = StaticRoadmapTrack(
        slug = slug,
        title = title,
        description = description,
        category = category,
        visualNodes = visualNodes,
        stagingModules = stagingModules,
        studyModules = studyModules,
        webdevNodes = webdevNodes,
        faqs = faqs,
        projects = projects
    )
}

@Serializable
data class RoadmapDto(
    val id: String,
    val title: String,
    val category: String,
    val description: String,
    val skills: List<String> = emptyList(),
    val level: String,
    val duration: String,
    val stages: Int,
    val icon: String,
    @SerialName("accentTheme") val accentTheme: String = "primary"
)

@Serializable
data class RoadmapItemDto(
    val id: String,
    val title: String,
    val description: String? = null,
    @SerialName("courseId") val courseId: String? = null,
    val skills: List<String>? = null,
    val duration: String? = null
)

@Serializable
data class RoadmapDetailDto(
    val id: String,
    val title: String,
    val category: String,
    val description: String,
    val level: String,
    val duration: String,
    val stages: Int,
    val icon: String,
    @SerialName("accentTheme") val accentTheme: String = "primary",
    val items: List<RoadmapItemDto> = emptyList()
)

// --- Personalized Roadmap DTOs ---

@Serializable
data class AssessmentQuizPublicDto(
    val question: String,
    val options: List<String> = emptyList(),
    @SerialName("skillTested") val skillTested: String? = null,
    @SerialName("skill_tested") val skillTestedSnake: String? = null,
    val difficulty: String? = null,
    @SerialName("selectionRationale") val selectionRationale: String? = null,
    @SerialName("selection_rationale") val selectionRationaleSnake: String? = null
) {
    val effectiveSkillTested: String?
        get() = skillTested ?: skillTestedSnake

    val effectiveSelectionRationale: String?
        get() = selectionRationale ?: selectionRationaleSnake
}

@Serializable
data class AssessmentMessageItemDto(
    val sender: String,
    val text: String,
    val options: List<String> = emptyList(),
    val quiz: AssessmentQuizPublicDto? = null,
    @SerialName("stepId") val stepId: String? = null,
    val dimension: String? = null,
    @SerialName("turnIndex") val turnIndex: Int? = null,
    @SerialName("allowFreeText") val allowFreeText: Boolean = true,
    val timestamp: String? = null
)

@Serializable
data class StartAssessmentRequestDto(
    val domain: String = "Python",
    val goal: String? = null,
    val level: String? = null,
    @SerialName("weeklyHours") val weeklyHours: Double? = null,
    @SerialName("app_mode") val appMode: String? = null,
    @SerialName("education_mode") val educationMode: String? = null,
    @SerialName("board") val board: String? = null,
    @SerialName("class_grade") val classGrade: String? = null,
    @SerialName("subject") val subject: String? = null
)

@Serializable
data class AssessmentSessionResponseDto(
    val id: String,
    val state: String,
    val domain: String = "Python",
    @SerialName("currentStepId") val currentStepId: String? = null,
    @SerialName("completedSteps") val completedSteps: List<String> = emptyList(),
    val goal: String? = null,
    @SerialName("targetLevel") val targetLevel: String? = null,
    @SerialName("targetTimeline") val targetTimeline: String? = null,
    @SerialName("weeklyHours") val weeklyHours: Double? = null,
    @SerialName("latestMessage") val latestMessage: String? = null,
    val options: List<String> = emptyList(),
    val quiz: AssessmentQuizPublicDto? = null,
    @SerialName("completenessPercentage") val completenessPercentage: Int = 0,
    @SerialName("roadmapId") val roadmapId: String? = null,
    @SerialName("allowFreeText") val allowFreeText: Boolean = true,
    @SerialName("coveredDimensions") val coveredDimensions: List<String> = emptyList(),
    @SerialName("missingDimensions") val missingDimensions: List<String> = emptyList(),
    val messages: List<AssessmentMessageItemDto> = emptyList(),
    @SerialName("app_mode") val appMode: String? = null,
    @SerialName("education_mode") val educationMode: String? = null,
    @SerialName("board") val board: String? = null,
    @SerialName("class_grade") val classGrade: String? = null,
    @SerialName("subject") val subject: String? = null
)

@Serializable
data class SubmitAssessmentAnswerRequestDto(
    val answer: String,
    @SerialName("quizSelectedIndex") val quizSelectedIndex: Int? = null
)

@Serializable
data class ProfileCorrectionRequestDto(
    val field: String,
    val value: String
)

@Serializable
data class PersonalizedTaskDto(
    val id: String,
    val title: String,
    val description: String = "",
    val instructions: String = "",
    @SerialName("estimatedHours") val estimatedHours: Double = 1.0,
    val resources: List<String> = emptyList(),
    @SerialName("completionCriteria") val completionCriteria: String = "",
    @SerialName("isCompleted") val isCompleted: Boolean = false,
    val dependencies: List<String> = emptyList(),
    @SerialName("topicId") val topicId: String? = null,
    val status: String? = null,
    val subtopics: List<String> = emptyList(),
    @SerialName("learningObjectives") val learningObjectives: List<String> = emptyList(),
    @SerialName("codeExample") val codeExample: String? = null,
    @SerialName("skipReason") val skipReason: String? = null
)

@Serializable
data class PersonalizedMilestoneDto(
    val title: String,
    @SerialName("completionCriteria") val completionCriteria: List<String> = emptyList(),
    val assessment: String = "",
    @SerialName("passingCriteria") val passingCriteria: String = ""
)

@Serializable
data class PersonalizedPhaseDto(
    val id: String? = null,
    val title: String,
    val objective: String,
    @SerialName("durationWeeks") val durationWeeks: Int = 1,
    @SerialName("nodeIds") val nodeIds: List<String> = emptyList(),
    val topics: List<String> = emptyList(),
    val tasks: List<PersonalizedTaskDto> = emptyList(),
    val activities: List<String> = emptyList(),
    val resources: List<String> = emptyList(),
    val milestones: List<PersonalizedMilestoneDto> = emptyList(),
    @SerialName("recommendedCourseIds") val recommendedCourseIds: List<String> = emptyList()
)

@Serializable
data class WeeklyScheduleItemDto(
    @SerialName("dayOrWeek") val dayOrWeek: String,
    @SerialName("focusTopic") val focusTopic: String,
    @SerialName("estimatedHours") val estimatedHours: Double,
    val tasks: List<String> = emptyList()
)

@Serializable
data class SkillGapItemDto(
    val skill: String,
    val status: String = "developing",
    val source: String = "diagnostic_verified",
    @SerialName("evidenceCategory") val evidenceCategory: String = "assessment_demonstrated",
    val score: Double? = null,
    val confidence: Double = 1.0,
    @SerialName("verifiedAt") val verifiedAt: String? = null,
    val rationale: String? = null,
    @SerialName("topicId") val topicId: String? = null
)

@Serializable
data class AssessmentSummaryDto(
    val strengths: List<String> = emptyList(),
    @SerialName("skillGaps") val skillGaps: List<String> = emptyList(),
    @SerialName("verifiedEvidence") val verifiedEvidence: List<String> = emptyList(),
    @SerialName("selfReportedInformation") val selfReportedInformation: List<String> = emptyList(),
    val unknowns: List<String> = emptyList(),
    @SerialName("skillGapBreakdown") val skillGapBreakdown: List<SkillGapItemDto> = emptyList(),
    @SerialName("curriculumRationale") val curriculumRationale: String? = null
)

@Serializable
data class PersonalizedTopicDto(
    val id: String,
    @SerialName("nodeType") val nodeType: String = "topic",
    val title: String,
    val description: String = "",
    @SerialName("whyItMatters") val whyItMatters: String = "",
    @SerialName("parentTopicId") val parentTopicId: String? = null,
    @SerialName("phaseId") val phaseId: String? = null,
    @SerialName("phaseTitle") val phaseTitle: String = "",
    val category: String = "General",
    val difficulty: String = "beginner",
    val classification: String = "mandatory",
    @SerialName("isOptional") val isOptional: Boolean = false,
    @SerialName("branchGroup") val branchGroup: String? = null,
    @SerialName("estimatedHours") val estimatedHours: Double = 2.0,
    @SerialName("recommendedOrder") val recommendedOrder: Int = 0,
    val status: String = "UNLOCKED",
    @SerialName("skipReason") val skipReason: String? = null,
    @SerialName("learningObjectives") val learningObjectives: List<String> = emptyList(),
    @SerialName("practicalExercises") val practicalExercises: List<String> = emptyList(),
    @SerialName("assessmentCriteria") val assessmentCriteria: String = "",
    @SerialName("passingCriteria") val passingCriteria: String = "",
    val deliverables: List<String> = emptyList(),
    @SerialName("actionItems") val actionItems: List<String> = emptyList(),
    val resources: List<TopicLearningResourceDto> = emptyList(),
    @SerialName("codeExample") val codeExample: String? = null,
    val subtopics: List<String> = emptyList(),
    @SerialName("prerequisiteTopicIds") val prerequisiteTopicIds: List<String> = emptyList()
)

@Serializable
data class PersonalizedEdgeDto(
    @SerialName("fromNodeId") val fromNodeId: String? = null,
    @SerialName("toNodeId") val toNodeId: String? = null,
    @SerialName("fromTopicId") val fromTopicId: String? = null,
    @SerialName("toTopicId") val toTopicId: String? = null,
    @SerialName("relationshipType") val relationshipType: String = "prerequisite"
) {
    val resolvedFromNodeId: String get() = fromNodeId ?: fromTopicId ?: ""
    val resolvedToNodeId: String get() = toNodeId ?: toTopicId ?: ""
}

@Serializable
data class WorkloadSummaryDto(
    @SerialName("mandatoryHours") val mandatoryHours: Double = 0.0,
    @SerialName("optionalHours") val optionalHours: Double = 0.0,
    @SerialName("specializationHours") val specializationHours: Double = 0.0,
    @SerialName("totalEffortHours") val totalEffortHours: Double = 0.0,
    @SerialName("criticalPathHours") val criticalPathHours: Double = 0.0,
    @SerialName("parallelTrackFactor") val parallelTrackFactor: Double = 1.0,
    @SerialName("expectedCalendarWeeks") val expectedCalendarWeeks: Int = 1,
    @SerialName("weeklyHours") val weeklyHours: Double = 5.0,
    @SerialName("durationAssumptions") val durationAssumptions: List<String> = emptyList()
)

@Serializable
data class PersonalizationSummaryDto(
    @SerialName("generationMode") val generationMode: String = "ai_personalized",
    @SerialName("isFallback") val isFallback: Boolean = false,
    @SerialName("skippedTopics") val skippedTopics: List<String> = emptyList(),
    @SerialName("skipPolicy") val skipPolicy: String = "",
    @SerialName("reinforcedWeakAreas") val reinforcedWeakAreas: List<String> = emptyList(),
    @SerialName("durationAssumptions") val durationAssumptions: List<String> = emptyList(),
    @SerialName("fallbackDisclosure") val fallbackDisclosure: String? = null
)

@Serializable
data class PersonalizedRoadmapStructureDto(
    @SerialName("schemaVersion") val schemaVersion: String = "2.0",
    @SerialName("isFallback") val isFallback: Boolean = false,
    @SerialName("generationMode") val generationMode: String = "ai_personalized",
    val title: String,
    val goal: String,
    @SerialName("startingLevel") val startingLevel: String,
    val category: String = "General",
    @SerialName("estimatedDuration") val estimatedDuration: String,
    @SerialName("weeklyHours") val weeklyHours: Double,
    @SerialName("learningOutcomes") val learningOutcomes: List<String> = emptyList(),
    @SerialName("assessmentSummary") val assessmentSummary: AssessmentSummaryDto = AssessmentSummaryDto(),
    @SerialName("personalizationSummary") val personalizationSummary: PersonalizationSummaryDto? = null,
    @SerialName("workloadSummary") val workloadSummary: WorkloadSummaryDto? = null,
    val phases: List<PersonalizedPhaseDto> = emptyList(),
    @SerialName("weeklySchedule") val weeklySchedule: List<WeeklyScheduleItemDto> = emptyList(),
    val assumptions: List<String> = emptyList(),
    @SerialName("capstoneProject") val capstoneProject: String = "",
    @SerialName("nextAction") val nextAction: String = "",
    @SerialName("completedMilestones") val completedMilestones: List<String> = emptyList(),
    val domain: String? = null,
    val nodes: List<PersonalizedTopicDto> = emptyList(),
    val topics: List<PersonalizedTopicDto> = emptyList(),
    val edges: List<PersonalizedEdgeDto> = emptyList()
)

@Serializable
data class PersonalizedRoadmapDetailResponseDto(
    val id: String,
    val title: String,
    val goal: String,
    val category: String,
    val level: String,
    val duration: String,
    val stages: Int,
    val icon: String,
    @SerialName("accentTheme") val accentTheme: String = "primary",
    val structure: PersonalizedRoadmapStructureDto,
    val items: List<RoadmapItemDto> = emptyList(),
    @SerialName("createdAt") val createdAt: String? = null
)

@Serializable
data class RoadmapMilestonesSyncRequestDto(
    @SerialName("milestoneKey") val milestoneKey: String? = null,
    @SerialName("isCompleted") val isCompleted: Boolean? = null,
    @SerialName("completedMilestones") val completedMilestones: List<String>? = null
)

@Serializable
data class RoadmapMilestonesSyncResponseDto(
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("completedMilestones") val completedMilestones: List<String> = emptyList()
)

@Serializable
data class SavePersonalizedRoadmapRequestDto(
    val id: String? = null,
    val title: String,
    val goal: String,
    val category: String? = "General",
    val level: String? = "Beginner",
    val duration: String? = "8 weeks",
    val icon: String? = "school",
    @SerialName("accentTheme") val accentTheme: String? = "primary",
    val structure: PersonalizedRoadmapStructureDto
)

@Serializable
data class RenamePersonalizedRoadmapRequestDto(
    val title: String
)

@Serializable
data class ValidateSubjectRequestDto(
    val subject: String
)

@Serializable
data class ValidateSubjectResponseDto(
    @SerialName("isValid") val isValid: Boolean = true,
    @SerialName("standardizedName") val standardizedName: String,
    val suggestions: List<String> = emptyList(),
    val message: String? = null
)

@Serializable
data class CompleteTopicRequestDto(
    @SerialName("quizPassed") val quizPassed: Boolean = true,
    @SerialName("quizScore") val quizScore: Int? = 100
)

@Serializable
data class CompleteTopicResponseDto(
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("topicId") val topicId: String,
    @SerialName("isCompleted") val isCompleted: Boolean = true,
    @SerialName("progressPercentage") val progressPercentage: Int = 0,
    @SerialName("completedTopicIds") val completedTopicIds: List<String> = emptyList()
)

@Serializable
data class SavedRoadmapActionResponseDto(
    val success: Boolean = true,
    val message: String = "",
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("isSaved") val isSaved: Boolean = true
)

@Serializable
data class SavedRoadmapResponseDto(
    val id: String,
    @SerialName("userId") val userId: String,
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("roadmapType") val roadmapType: String = "system",
    @SerialName("savedAt") val savedAt: String,
    val title: String,
    val category: String = "",
    val description: String = "",
    val skills: List<String> = emptyList(),
    val level: String = "Beginner",
    val duration: String = "",
    val stages: Int = 0,
    val icon: String = "",
    @SerialName("accentTheme") val accentTheme: String = "primary"
)

@Serializable
data class EditAssessmentAnswerRequestDto(
    @SerialName("turnIndex") val turnIndex: Int? = null,
    val dimension: String? = null,
    @SerialName("newAnswer") val newAnswer: String
)

@Serializable
data class GenerateRoadmapRequestDto(
    @SerialName("idempotencyKey") val idempotencyKey: String? = null,
    @SerialName("forceRetry") val forceRetry: Boolean = false
)

@Serializable
data class GenerationJobResponseDto(
    @SerialName("jobId") val jobId: String,
    @SerialName("sessionId") val sessionId: String,
    @SerialName("idempotencyKey") val idempotencyKey: String = "",
    val status: String,
    val stage: String = "ANALYZING_CONTEXT",
    @SerialName("stageLabel") val stageLabel: String = "",
    @SerialName("progressPct") val progressPct: Int = 0,
    @SerialName("attemptCount") val attemptCount: Int = 0,
    @SerialName("maxAttempts") val maxAttempts: Int = 3,
    @SerialName("isRetryable") val isRetryable: Boolean = true,
    @SerialName("errorCode") val errorCode: String? = null,
    @SerialName("errorMessage") val errorMessage: String? = null,
    @SerialName("roadmapId") val roadmapId: String? = null,
    val roadmap: PersonalizedRoadmapDetailResponseDto? = null,
    @SerialName("createdAt") val createdAt: String? = null,
    @SerialName("updatedAt") val updatedAt: String? = null
)

@Serializable
data class TopicProgressUpdateRequestDto(
    val status: String? = null,
    @SerialName("timeSpentMinutes") val timeSpentMinutes: Int? = null,
    @SerialName("mistakeNote") val mistakeNote: String? = null
)

@Serializable
data class RecommendationNodeSummaryDto(
    val id: String,
    val title: String,
    val reason: String = "",
    @SerialName("nodeType") val nodeType: String = "topic",
    @SerialName("estimatedHours") val estimatedHours: Double = 2.0,
    val classification: String = "mandatory"
)

@Serializable
data class RoadmapRecommendationsResponseDto(
    @SerialName("roadmapId") val roadmapId: String,
    @SerialName("recommendedNextTopics") val recommendedNextTopics: List<RecommendationNodeSummaryDto> = emptyList(),
    @SerialName("revisionRequiredTopics") val revisionRequiredTopics: List<RecommendationNodeSummaryDto> = emptyList(),
    @SerialName("weakPrerequisiteTopics") val weakPrerequisiteTopics: List<RecommendationNodeSummaryDto> = emptyList(),
    @SerialName("newlyUnlockedBranches") val newlyUnlockedBranches: List<RecommendationNodeSummaryDto> = emptyList(),
    @SerialName("scheduleAdjustment") val scheduleAdjustment: String = ""
)
