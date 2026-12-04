package com.offline_First.data.remote

import com.offline_First.domain.model.AssessmentMessage
import com.offline_First.domain.model.AssessmentPhase
import com.offline_First.domain.model.AssessmentQuestion
import com.offline_First.domain.model.AssessmentQuestionType
import com.offline_First.domain.model.AssessmentSessionState
import com.offline_First.domain.model.AssessmentSpeaker
import com.offline_First.domain.model.AssessmentSummary
import com.offline_First.domain.model.DiagnosticQuiz
import com.offline_First.domain.model.EdgeRelationshipType
import com.offline_First.domain.model.GenerationJobState
import com.offline_First.domain.model.NodeType
import com.offline_First.domain.model.PersonalizationSummary
import com.offline_First.domain.model.PersonalizedMilestone
import com.offline_First.domain.model.PersonalizedPhase
import com.offline_First.domain.model.PersonalizedRoadmapDetail
import com.offline_First.domain.model.PersonalizedRoadmapEdge
import com.offline_First.domain.model.PersonalizedRoadmapTopic
import com.offline_First.domain.model.PersonalizedTask
import com.offline_First.domain.model.PersonalizedTopicStatus
import com.offline_First.domain.model.RecommendationNodeSummary
import com.offline_First.domain.model.RoadmapAccentTheme
import com.offline_First.domain.model.RoadmapRecommendations
import com.offline_First.domain.model.SkillGapItem
import com.offline_First.domain.model.TopicClassification
import com.offline_First.domain.model.TopicLearningResource
import com.offline_First.domain.model.WeeklyScheduleItem
import com.offline_First.domain.model.WorkloadSummary

fun parseRoadmapAccentTheme(theme: String?): RoadmapAccentTheme {
    return when (theme?.trim()?.lowercase()) {
        "secondary" -> RoadmapAccentTheme.SECONDARY
        "accent" -> RoadmapAccentTheme.ACCENT
        "success" -> RoadmapAccentTheme.SUCCESS
        else -> RoadmapAccentTheme.PRIMARY
    }
}

fun parseNodeType(raw: String?): NodeType {
    return when (raw?.trim()?.lowercase()) {
        "subtopic" -> NodeType.SUBTOPIC
        "project" -> NodeType.PROJECT
        "checkpoint" -> NodeType.CHECKPOINT
        "career_milestone" -> NodeType.CAREER_MILESTONE
        else -> NodeType.TOPIC
    }
}

fun NodeType.toWireValue(): String = when (this) {
    NodeType.TOPIC -> "topic"
    NodeType.SUBTOPIC -> "subtopic"
    NodeType.PROJECT -> "project"
    NodeType.CHECKPOINT -> "checkpoint"
    NodeType.CAREER_MILESTONE -> "career_milestone"
}

fun parseTopicClassification(raw: String?): TopicClassification {
    return when (raw?.trim()?.lowercase()) {
        "optional" -> TopicClassification.OPTIONAL
        "specialization" -> TopicClassification.SPECIALIZATION
        "alternative" -> TopicClassification.ALTERNATIVE
        else -> TopicClassification.MANDATORY
    }
}

fun TopicClassification.toWireValue(): String = when (this) {
    TopicClassification.MANDATORY -> "mandatory"
    TopicClassification.OPTIONAL -> "optional"
    TopicClassification.SPECIALIZATION -> "specialization"
    TopicClassification.ALTERNATIVE -> "alternative"
}

fun parseEdgeRelationshipType(raw: String?): EdgeRelationshipType {
    return when (raw?.trim()?.lowercase()) {
        "recommended_next" -> EdgeRelationshipType.RECOMMENDED_NEXT
        "alternative_branch" -> EdgeRelationshipType.ALTERNATIVE_BRANCH
        "optional_specialization" -> EdgeRelationshipType.OPTIONAL_SPECIALIZATION
        "project_milestone" -> EdgeRelationshipType.PROJECT_MILESTONE
        else -> EdgeRelationshipType.PREREQUISITE
    }
}

fun EdgeRelationshipType.toWireValue(): String = when (this) {
    EdgeRelationshipType.PREREQUISITE -> "prerequisite"
    EdgeRelationshipType.RECOMMENDED_NEXT -> "recommended_next"
    EdgeRelationshipType.ALTERNATIVE_BRANCH -> "alternative_branch"
    EdgeRelationshipType.OPTIONAL_SPECIALIZATION -> "optional_specialization"
    EdgeRelationshipType.PROJECT_MILESTONE -> "project_milestone"
}

fun parsePersonalizedTopicStatus(raw: String?): PersonalizedTopicStatus {
    return when (raw?.trim()?.uppercase()) {
        "COMPLETED" -> PersonalizedTopicStatus.COMPLETED
        "VERIFIED_COMPLETE" -> PersonalizedTopicStatus.VERIFIED_COMPLETE
        "MASTERED" -> PersonalizedTopicStatus.MASTERED
        "REVIEWED" -> PersonalizedTopicStatus.REVIEWED
        "NEEDS_REVISION" -> PersonalizedTopicStatus.NEEDS_REVISION
        "ASSESSMENT_PENDING" -> PersonalizedTopicStatus.ASSESSMENT_PENDING
        "SKIPPED" -> PersonalizedTopicStatus.SKIPPED
        "IN_PROGRESS" -> PersonalizedTopicStatus.IN_PROGRESS
        "UNLOCKED" -> PersonalizedTopicStatus.UNLOCKED
        else -> PersonalizedTopicStatus.LOCKED
    }
}

fun TopicLearningResource.toDto(): TopicLearningResourceDto = TopicLearningResourceDto(
    title = title,
    url = url,
    sourceName = sourceName,
    description = description,
    resourceType = resourceType,
    authorityTier = authorityTier,
    discoverySource = discoverySource,
    discoveredAt = discoveredAt,
    verifiedAt = verifiedAt,
    verificationStatus = verificationStatus,
    isLiveVerified = isLiveVerified,
    isVerified = isVerified,
    relevanceScore = relevanceScore
)

fun AssessmentQuizPublicDto.toDomain(): DiagnosticQuiz = DiagnosticQuiz(
    question = question,
    options = options,
    skillTested = effectiveSkillTested,
    difficulty = difficulty,
    selectionRationale = effectiveSelectionRationale
)

fun PersonalizedTaskDto.toDomain(): PersonalizedTask = PersonalizedTask(
    id = id,
    title = title,
    description = description,
    instructions = instructions,
    estimatedHours = estimatedHours,
    resources = resources,
    completionCriteria = completionCriteria,
    isCompleted = isCompleted,
    dependencies = dependencies,
    topicId = topicId,
    status = status,
    subtopics = subtopics,
    learningObjectives = learningObjectives,
    codeExample = codeExample,
    skipReason = skipReason
)

fun PersonalizedTask.toDto(): PersonalizedTaskDto = PersonalizedTaskDto(
    id = id,
    title = title,
    description = description,
    instructions = instructions,
    estimatedHours = estimatedHours,
    resources = resources,
    completionCriteria = completionCriteria,
    isCompleted = isCompleted,
    dependencies = dependencies,
    topicId = topicId,
    status = status,
    subtopics = subtopics,
    learningObjectives = learningObjectives,
    codeExample = codeExample,
    skipReason = skipReason
)

fun SkillGapItemDto.toDomain(): SkillGapItem = SkillGapItem(
    skill = skill,
    status = status,
    source = source,
    confidence = confidence,
    rationale = rationale
)

fun SkillGapItem.toDto(): SkillGapItemDto = SkillGapItemDto(
    skill = skill,
    status = status,
    source = source,
    confidence = confidence,
    rationale = rationale
)

fun AssessmentMessageItemDto.toDomain(): AssessmentMessage {
    val spk = if (sender.equals("mentor", ignoreCase = true) || sender.equals("assistant", ignoreCase = true)) {
        AssessmentSpeaker.MENTOR
    } else {
        AssessmentSpeaker.LEARNER
    }
    return AssessmentMessage(
        speaker = spk,
        text = text,
        options = options,
        quiz = quiz?.toDomain(),
        stepId = stepId,
        timestamp = timestamp
    )
}

fun AssessmentSessionResponseDto.toDomain(): AssessmentSessionState {
    val isDone = state.equals("READY_FOR_GENERATION", ignoreCase = true) ||
        currentStepId.equals("READY_FOR_GENERATION", ignoreCase = true) ||
        state.equals("SUMMARY", ignoreCase = true) ||
        completenessPercentage >= 100 ||
        !roadmapId.isNullOrBlank()

    val determinedPhase = when {
        isDone || state.equals("SUMMARY", ignoreCase = true) || currentStepId.equals("STAGE_REVIEW", ignoreCase = true) ->
            AssessmentPhase.SUMMARY
        quiz != null || currentStepId?.contains("SKILL", ignoreCase = true) == true || currentStepId?.contains("DIAGNOSTIC", ignoreCase = true) == true ->
            AssessmentPhase.DIAGNOSTIC
        else ->
            AssessmentPhase.PROFILE_COLLECTION
    }

    val domainName = this.domain.takeIf { it.isNotBlank() }
        ?: goal?.takeIf { it.isNotBlank() }
        ?: "Python"

    val lastMentorMsg = messages.lastOrNull {
        it.sender.equals("mentor", ignoreCase = true) || it.sender.equals("assistant", ignoreCase = true)
    }

    val effectivePrompt = quiz?.question
        ?: latestMessage
        ?: lastMentorMsg?.text
        ?: "Tell me about your background and learning goals:"

    val effectiveOptions = when {
        quiz != null && quiz.options.isNotEmpty() -> quiz.options
        options.isNotEmpty() -> options
        else -> lastMentorMsg?.options ?: emptyList()
    }

    val question = if (determinedPhase == AssessmentPhase.SUMMARY) {
        null
    } else {
        AssessmentQuestion(
            id = "${currentStepId ?: state}_${completedSteps.size}_${quiz?.effectiveSkillTested ?: effectivePrompt.hashCode()}",
            topicTag = quiz?.effectiveSkillTested ?: currentStepId ?: "general",
            questionType = if (effectiveOptions.isEmpty() && allowFreeText) {
                AssessmentQuestionType.FREE_TEXT
            } else {
                AssessmentQuestionType.MULTIPLE_CHOICE
            },
            prompt = effectivePrompt,
            options = effectiveOptions,
            difficultyLevel = when (quiz?.difficulty?.lowercase()) {
                "advanced" -> 3
                "intermediate" -> 2
                else -> 1
            },
            explanation = quiz?.effectiveSelectionRationale ?: "",
            dimension = lastMentorMsg?.dimension ?: currentStepId,
            allowFreeText = allowFreeText
        )
    }

    val totalDims = (coveredDimensions.size + missingDimensions.size).coerceAtLeast(5)
    val qNum = (completedSteps.size + 1).coerceAtMost(totalDims)

    return AssessmentSessionState(
        id = id,
        sessionId = id,
        state = state,
        currentStepId = currentStepId,
        completedSteps = completedSteps,
        goal = goal,
        targetLevel = targetLevel,
        targetTimeline = targetTimeline,
        weeklyHours = weeklyHours,
        latestMessage = latestMessage,
        options = options,
        quiz = quiz?.toDomain(),
        completenessPercentage = completenessPercentage,
        roadmapId = roadmapId,
        messages = messages.map { it.toDomain() },
        phase = determinedPhase,
        domain = domainName,
        currentQuestion = question,
        questionNumber = qNum,
        totalQuestions = totalDims,
        isComplete = isDone,
        allowFreeText = allowFreeText,
        coveredDimensions = coveredDimensions,
        missingDimensions = missingDimensions
    )
}

fun PersonalizedMilestoneDto.toDomain(isCompleted: Boolean = false): PersonalizedMilestone = PersonalizedMilestone(
    title = title,
    completionCriteria = completionCriteria,
    assessment = assessment,
    passingCriteria = passingCriteria,
    isCompleted = isCompleted
)

fun PersonalizedMilestone.toDto(): PersonalizedMilestoneDto = PersonalizedMilestoneDto(
    title = title,
    completionCriteria = completionCriteria,
    assessment = assessment,
    passingCriteria = passingCriteria
)

fun PersonalizedPhaseDto.toDomain(): PersonalizedPhase = PersonalizedPhase(
    id = id,
    title = title,
    objective = objective,
    durationWeeks = durationWeeks,
    nodeIds = nodeIds,
    topics = topics,
    tasks = tasks.map { it.toDomain() },
    activities = activities,
    resources = resources,
    milestones = milestones.map { it.toDomain() },
    recommendedCourseIds = recommendedCourseIds
)

fun PersonalizedPhase.toDto(): PersonalizedPhaseDto = PersonalizedPhaseDto(
    id = id,
    title = title,
    objective = objective,
    durationWeeks = durationWeeks,
    nodeIds = nodeIds,
    topics = topics,
    tasks = tasks.map { it.toDto() },
    activities = activities,
    resources = resources,
    milestones = milestones.map { it.toDto() },
    recommendedCourseIds = recommendedCourseIds
)

fun WeeklyScheduleItemDto.toDomain(): WeeklyScheduleItem = WeeklyScheduleItem(
    dayOrWeek = dayOrWeek,
    focusTopic = focusTopic,
    estimatedHours = estimatedHours,
    tasks = tasks
)

fun WeeklyScheduleItem.toDto(): WeeklyScheduleItemDto = WeeklyScheduleItemDto(
    dayOrWeek = dayOrWeek,
    focusTopic = focusTopic,
    estimatedHours = estimatedHours,
    tasks = tasks
)

fun AssessmentSummaryDto.toDomain(): AssessmentSummary = AssessmentSummary(
    strengths = strengths,
    skillGaps = skillGaps,
    verifiedEvidence = verifiedEvidence,
    selfReportedInformation = selfReportedInformation,
    unknowns = unknowns,
    skillGapBreakdown = skillGapBreakdown.map { it.toDomain() },
    curriculumRationale = curriculumRationale
)

fun AssessmentSummary.toDto(): AssessmentSummaryDto = AssessmentSummaryDto(
    strengths = strengths,
    skillGaps = skillGaps,
    verifiedEvidence = verifiedEvidence,
    selfReportedInformation = selfReportedInformation,
    unknowns = unknowns,
    skillGapBreakdown = skillGapBreakdown.map { it.toDto() },
    curriculumRationale = curriculumRationale
)

fun WorkloadSummaryDto.toDomain(): WorkloadSummary = WorkloadSummary(
    mandatoryHours = mandatoryHours,
    optionalHours = optionalHours,
    specializationHours = specializationHours,
    totalEffortHours = totalEffortHours,
    criticalPathHours = criticalPathHours,
    parallelTrackFactor = parallelTrackFactor,
    expectedCalendarWeeks = expectedCalendarWeeks,
    weeklyHours = weeklyHours,
    durationAssumptions = durationAssumptions
)

fun WorkloadSummary.toDto(): WorkloadSummaryDto = WorkloadSummaryDto(
    mandatoryHours = mandatoryHours,
    optionalHours = optionalHours,
    specializationHours = specializationHours,
    totalEffortHours = totalEffortHours,
    criticalPathHours = criticalPathHours,
    parallelTrackFactor = parallelTrackFactor,
    expectedCalendarWeeks = expectedCalendarWeeks,
    weeklyHours = weeklyHours,
    durationAssumptions = durationAssumptions
)

fun PersonalizationSummaryDto.toDomain(): PersonalizationSummary = PersonalizationSummary(
    generationMode = generationMode,
    isFallback = isFallback,
    skippedTopics = skippedTopics,
    skipPolicy = skipPolicy,
    reinforcedWeakAreas = reinforcedWeakAreas,
    durationAssumptions = durationAssumptions,
    fallbackDisclosure = fallbackDisclosure
)

fun PersonalizationSummary.toDto(): PersonalizationSummaryDto = PersonalizationSummaryDto(
    generationMode = generationMode,
    isFallback = isFallback,
    skippedTopics = skippedTopics,
    skipPolicy = skipPolicy,
    reinforcedWeakAreas = reinforcedWeakAreas,
    durationAssumptions = durationAssumptions,
    fallbackDisclosure = fallbackDisclosure
)

fun PersonalizedEdgeDto.toDomain(): PersonalizedRoadmapEdge = PersonalizedRoadmapEdge(
    fromTopicId = resolvedFromNodeId,
    toTopicId = resolvedToNodeId,
    relationshipType = parseEdgeRelationshipType(relationshipType)
)

fun PersonalizedRoadmapEdge.toDto(): PersonalizedEdgeDto = PersonalizedEdgeDto(
    fromNodeId = fromTopicId,
    toNodeId = toTopicId,
    relationshipType = relationshipType.toWireValue()
)

fun PersonalizedTopicDto.toDomain(
    prereqIdsFromEdges: List<String> = emptyList()
): PersonalizedRoadmapTopic {
    val parsedStatus = parsePersonalizedTopicStatus(status)
    val prereqs = if (prereqIdsFromEdges.isNotEmpty()) prereqIdsFromEdges else prerequisiteTopicIds
    return PersonalizedRoadmapTopic(
        id = id,
        topicTag = id,
        title = title,
        shortDescription = description,
        estimatedMinutes = (estimatedHours * 60).toInt().coerceAtLeast(15),
        prerequisiteTopicIds = prereqs,
        status = parsedStatus,
        accelerated = parsedStatus == PersonalizedTopicStatus.SKIPPED,
        explanation = skipReason ?: description,
        nodeType = parseNodeType(nodeType),
        parentTopicId = parentTopicId,
        phaseId = phaseId,
        phaseTitle = phaseTitle,
        category = category.ifBlank { phaseTitle.ifBlank { "General" } },
        difficulty = difficulty,
        classification = parseTopicClassification(classification),
        isOptional = isOptional,
        branchGroup = branchGroup,
        recommendedOrder = recommendedOrder,
        whyItMatters = whyItMatters,
        learningObjectives = learningObjectives,
        practicalExercises = practicalExercises,
        assessmentCriteria = assessmentCriteria,
        passingCriteria = passingCriteria,
        deliverables = deliverables,
        actionItems = actionItems,
        resources = resources.map { it.toDomain() },
        codeExample = codeExample,
        subtopics = subtopics
    )
}

fun PersonalizedRoadmapTopic.toDto(): PersonalizedTopicDto = PersonalizedTopicDto(
    id = id,
    nodeType = nodeType.toWireValue(),
    title = title,
    description = shortDescription,
    whyItMatters = whyItMatters,
    parentTopicId = parentTopicId,
    phaseId = phaseId,
    phaseTitle = phaseTitle,
    category = category,
    difficulty = difficulty,
    classification = classification.toWireValue(),
    isOptional = isOptional,
    branchGroup = branchGroup,
    estimatedHours = (estimatedMinutes / 60.0).coerceAtLeast(0.25),
    recommendedOrder = recommendedOrder,
    status = status.name,
    skipReason = if (status == PersonalizedTopicStatus.SKIPPED) explanation else null,
    learningObjectives = learningObjectives,
    practicalExercises = practicalExercises,
    assessmentCriteria = assessmentCriteria,
    passingCriteria = passingCriteria,
    deliverables = deliverables,
    actionItems = actionItems,
    resources = resources.map { it.toDto() },
    codeExample = codeExample,
    subtopics = subtopics,
    prerequisiteTopicIds = prerequisiteTopicIds
)

fun PersonalizedRoadmapDetailResponseDto.toDomain(): PersonalizedRoadmapDetail {
    val mappedEdges = structure.edges.map { it.toDomain() }.filter {
        it.fromTopicId.isNotBlank() && it.toTopicId.isNotBlank()
    }
    val prereqLookup = mappedEdges
        .filter { it.relationshipType == EdgeRelationshipType.PREREQUISITE }
        .groupBy({ it.toTopicId }, { it.fromTopicId })

    val rawNodes = if (structure.nodes.isNotEmpty()) structure.nodes else structure.topics
    val mappedTopics = rawNodes.map { dto ->
        dto.toDomain(prereqIdsFromEdges = prereqLookup[dto.id].orEmpty())
    }

    val doneSet = mappedTopics
        .filter { it.status.isDone }
        .map { it.id }
        .toSet()
    val inProgressSet = mappedTopics
        .filter { it.status == PersonalizedTopicStatus.IN_PROGRESS }
        .map { it.id }
        .toSet()

    val detail = PersonalizedRoadmapDetail(
        id = id,
        title = title,
        goal = goal,
        category = category,
        level = level,
        duration = duration,
        stages = stages,
        icon = icon,
        accentTheme = parseRoadmapAccentTheme(accentTheme),
        weeklyHours = structure.weeklyHours,
        assessmentSummary = structure.assessmentSummary.toDomain(),
        phases = structure.phases.map { it.toDomain() },
        weeklySchedule = structure.weeklySchedule.map { it.toDomain() },
        assumptions = structure.assumptions,
        capstoneProject = structure.capstoneProject,
        nextAction = structure.nextAction,
        completedMilestones = structure.completedMilestones,
        createdAt = createdAt,
        domain = structure.domain ?: (goal.ifBlank { title }),
        studyHoursPerWeek = structure.weeklyHours.toInt().coerceAtLeast(1),
        estimatedWeeks = structure.workloadSummary?.expectedCalendarWeeks ?: 0,
        topics = mappedTopics,
        edges = mappedEdges,
        completedTopicIds = doneSet + structure.completedMilestones,
        inProgressTopicIds = inProgressSet,
        schemaVersion = structure.schemaVersion,
        isFallback = structure.isFallback,
        generationMode = structure.generationMode,
        learningOutcomes = structure.learningOutcomes,
        workloadSummary = structure.workloadSummary?.toDomain(),
        personalizationSummary = structure.personalizationSummary?.toDomain()
    )
    return if (mappedTopics.isNotEmpty()) {
        detail.withRecomputedStatuses()
    } else {
        detail.withSynthesizedTopicsIfEmpty()
    }
}

fun PersonalizedRoadmapDetail.toSaveRequestDto(): SavePersonalizedRoadmapRequestDto {
    val canonicalNodes = topics.map { it.toDto() }
    val canonicalEdges = edges.map { it.toDto() }
    val structureDto = PersonalizedRoadmapStructureDto(
        schemaVersion = schemaVersion,
        isFallback = isFallback,
        generationMode = generationMode,
        title = title,
        goal = goal,
        startingLevel = level,
        category = category,
        estimatedDuration = duration,
        weeklyHours = weeklyHours,
        learningOutcomes = learningOutcomes,
        assessmentSummary = assessmentSummary.toDto(),
        personalizationSummary = personalizationSummary?.toDto(),
        workloadSummary = workloadSummary?.toDto(),
        phases = phases.map { it.toDto() },
        weeklySchedule = weeklySchedule.map { it.toDto() },
        assumptions = assumptions,
        capstoneProject = capstoneProject,
        nextAction = nextAction,
        completedMilestones = completedMilestones,
        domain = domain,
        nodes = canonicalNodes,
        topics = canonicalNodes,
        edges = canonicalEdges
    )
    return SavePersonalizedRoadmapRequestDto(
        id = id,
        title = title,
        goal = goal,
        category = category,
        level = level,
        duration = duration,
        icon = icon,
        accentTheme = accentTheme.name.lowercase(),
        structure = structureDto
    )
}

fun GenerationJobResponseDto.toDomain(): GenerationJobState = GenerationJobState(
    jobId = jobId,
    sessionId = sessionId,
    idempotencyKey = idempotencyKey,
    status = status,
    stage = stage,
    stageLabel = stageLabel,
    progressPct = progressPct,
    attemptCount = attemptCount,
    maxAttempts = maxAttempts,
    isRetryable = isRetryable,
    errorCode = errorCode,
    errorMessage = errorMessage,
    roadmapId = roadmapId,
    roadmap = roadmap?.toDomain(),
    updatedAt = updatedAt
)

fun RecommendationNodeSummaryDto.toDomain(): RecommendationNodeSummary = RecommendationNodeSummary(
    id = id,
    title = title,
    reason = reason,
    nodeType = nodeType,
    estimatedHours = estimatedHours,
    classification = classification
)

fun RoadmapRecommendationsResponseDto.toDomain(): RoadmapRecommendations = RoadmapRecommendations(
    roadmapId = roadmapId,
    recommendedNextTopics = recommendedNextTopics.map { it.toDomain() },
    revisionRequiredTopics = revisionRequiredTopics.map { it.toDomain() },
    weakPrerequisiteTopics = weakPrerequisiteTopics.map { it.toDomain() },
    newlyUnlockedBranches = newlyUnlockedBranches.map { it.toDomain() },
    scheduleAdjustment = scheduleAdjustment
)
