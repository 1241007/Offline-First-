package com.offline_First.data.remote

import android.content.Context
import android.util.Log
import com.offline_First.data.local.ChatCacheDatabase
import com.offline_First.data.repository.RoadmapRepository
import com.offline_First.domain.model.*
import kotlinx.coroutines.delay

class OnlineRoadmapRepository(
    context: Context? = null,
    private val userIdProvider: () -> String = { "default_user" },
    val cacheDb: ChatCacheDatabase? = context?.let { ChatCacheDatabase(it.applicationContext) },
    private val tokenProvider: () -> String? = { null },
    private val isOnlineProvider: () -> Boolean = { true },
    private val profileProvider: () -> UserProfile? = {
        try {
            com.offline_First.data.AppContainer.profileRepository.currentProfile
        } catch (_: Throwable) {
            null
        }
    }
) : RoadmapRepository {

    val isOnline: Boolean
        get() = isOnlineProvider()

    private val currentUserId: String
        get() = userIdProvider().ifBlank { "default_user" }

    // In-memory cache for fast UI rendering between refreshes
    private val _roadmapCache = mutableListOf<PersonalizedRoadmapDetail>()

    // Local milestone progress store (keyed: "$roadmapId/$milestoneKey")
    // Replaced with backend sync in syncPendingMilestoneProgress()
    private val _localMilestones = mutableMapOf<String, MutableSet<String>>()

    // -----------------------------------------------------------------------
    // Static roadmap catalogue
    // -----------------------------------------------------------------------

    private fun mapAccentTheme(theme: String): RoadmapAccentTheme {
        return when (theme.lowercase()) {
            "secondary", "purple", "teal", "orange" -> RoadmapAccentTheme.SECONDARY
            "accent", "red" -> RoadmapAccentTheme.ACCENT
            "success", "green" -> RoadmapAccentTheme.SUCCESS
            else -> RoadmapAccentTheme.PRIMARY
        }
    }

    private fun RoadmapDto.toDomain(): RoadmapOption {
        return RoadmapOption(
            id = id,
            title = title,
            category = category,
            description = description,
            skills = skills,
            level = level,
            duration = duration,
            stages = stages,
            icon = icon,
            accentTheme = mapAccentTheme(accentTheme),
            isPersonalized = false
        )
    }

    private fun RoadmapDetailDto.toDetailDomain(): RoadmapDetail {
        return RoadmapDetail(
            id = id,
            title = title,
            category = category,
            description = description,
            level = level,
            duration = duration,
            stages = stages,
            icon = icon,
            accentTheme = mapAccentTheme(accentTheme),
            items = items.map { item ->
                RoadmapStageItem(
                    id = item.id,
                    title = item.title,
                    description = item.description,
                    courseId = item.courseId,
                    skills = item.skills.orEmpty(),
                    duration = item.duration
                )
            }
        )
    }

    private fun RoadmapDetailDto.toOptionDomain(): RoadmapOption {
        val aggregatedSkills = items.flatMap { it.skills.orEmpty() }.distinct().take(10)
        return RoadmapOption(
            id = id,
            title = title,
            category = category,
            description = description,
            skills = aggregatedSkills,
            level = level,
            duration = duration,
            stages = stages,
            icon = icon,
            accentTheme = mapAccentTheme(accentTheme),
            isPersonalized = false
        )
    }

    override suspend fun getRoadmaps(
        limit: Int?,
        offset: Int,
        category: String?
    ): Result<List<RoadmapOption>> {
        val uId = currentUserId
        if (!isOnline) {
            val offlineRoadmaps = cacheDb?.getSavedRoadmaps(uId).orEmpty()
            val filtered = if (category != null) {
                offlineRoadmaps.filter { it.category.equals(category, ignoreCase = true) }
            } else {
                offlineRoadmaps
            }
            return Result.success(if (offset == 0) filtered else emptyList())
        }

        return ChatApiClient.getRoadmaps(category = category, limit = limit, offset = offset)
            .map { dtos -> dtos.map { it.toDomain() } }
            .recoverCatching {
                val offlineRoadmaps = cacheDb?.getSavedRoadmaps(uId).orEmpty()
                val filtered = if (category != null) {
                    offlineRoadmaps.filter { it.category.equals(category, ignoreCase = true) }
                } else {
                    offlineRoadmaps
                }
                if (offset == 0) filtered else emptyList()
            }
    }

    override suspend fun getCategories(): List<String> {
        if (!isOnline) {
            return emptyList()
        }
        return ChatApiClient.getRoadmapCategories()
            .getOrElse { emptyList() }
    }

    private fun resolveStaticSlug(slugOrId: String): String? {
        return when (slugOrId.trim().lowercase()) {
            "python", "python-developer", "python-programming", "python_programming", "python developer" -> "python"
            "java", "java-developer", "java-programming", "java developer" -> "java"
            "machine-learning", "machine_learning", "ml", "machine-learning-engineer", "machine learning", "machine learning engineer" -> "machine-learning"
            "sql", "sql-databases", "sql-roadmap", "sql & database management", "sql databases" -> "sql"
            "web-development", "web-dev", "frontend-development", "frontend", "frontend development", "front-end", "front-end roadmap", "web development", "web dev" -> "web-development"
            else -> null
        }
    }

    private fun resolveStaticBookmarkId(slugOrId: String): String {
        return when (resolveStaticSlug(slugOrId)) {
            "python" -> "python-developer"
            "java" -> "java-developer"
            "machine-learning" -> "machine-learning"
            "sql" -> "sql-databases"
            "web-development" -> "web-development"
            else -> slugOrId.trim()
        }
    }

    override suspend fun getStaticCatalog(): Result<StaticRoadmapCatalog> {
        if (!isOnline) {
            return Result.failure(IllegalStateException("Connect to the internet to browse static roadmaps."))
        }
        return ChatApiClient.getStaticRoadmapCatalog().map { it.toDomain() }
    }

    override suspend fun getStaticRoadmap(slug: String): Result<StaticRoadmapTrack> {
        val canonicalSlug = resolveStaticSlug(slug) ?: slug.trim().lowercase()
        val bookmarkId = resolveStaticBookmarkId(canonicalSlug)
        val uId = currentUserId

        if (!isOnline) {
            val savedTrack = if (cacheDb?.isRoadmapSaved(uId, bookmarkId) == true) {
                cacheDb.getSavedStaticRoadmapPayload(uId, canonicalSlug)
            } else {
                null
            }
            return if (savedTrack != null) {
                Result.success(savedTrack)
            } else {
                Result.failure(
                    IllegalStateException("This roadmap isn't saved for offline viewing. Connect to the internet or bookmark it first.")
                )
            }
        }

        return ChatApiClient.getStaticRoadmap(canonicalSlug)
            .map { it.toDomain() }
            .recoverCatching { err ->
                val savedTrack = if (cacheDb?.isRoadmapSaved(uId, bookmarkId) == true) {
                    cacheDb.getSavedStaticRoadmapPayload(uId, canonicalSlug)
                } else {
                    null
                }
                savedTrack ?: throw err
            }
    }

    override suspend fun getRoadmapDetail(roadmapId: String): Result<RoadmapDetail> {
        val uId = currentUserId
        if (!isOnline) {
            val savedOption = cacheDb?.getSavedRoadmaps(uId)?.find { it.id == roadmapId }
            return if (savedOption != null) {
                Result.success(
                    RoadmapDetail(
                        id = savedOption.id,
                        title = savedOption.title,
                        category = savedOption.category,
                        description = savedOption.description,
                        level = savedOption.level,
                        duration = savedOption.duration,
                        stages = savedOption.stages,
                        icon = savedOption.icon,
                        accentTheme = savedOption.accentTheme,
                        items = emptyList()
                    )
                )
            } else {
                Result.failure(IllegalStateException("This roadmap isn't available offline. Connect to the internet and save it first."))
            }
        }

        return ChatApiClient.getRoadmapDetail(roadmapId)
            .map { it.toDetailDomain() }
            .recoverCatching { error ->
                val savedOption = cacheDb?.getSavedRoadmaps(uId)?.find { it.id == roadmapId }
                if (savedOption != null) {
                    RoadmapDetail(
                        id = savedOption.id,
                        title = savedOption.title,
                        category = savedOption.category,
                        description = savedOption.description,
                        level = savedOption.level,
                        duration = savedOption.duration,
                        stages = savedOption.stages,
                        icon = savedOption.icon,
                        accentTheme = savedOption.accentTheme,
                        items = emptyList()
                    )
                } else {
                    throw error
                }
            }
    }

    override suspend fun validateSubject(subject: String): Result<Pair<Boolean, String>> {
        return ChatApiClient.validateSubject(subject)
            .map { Pair(it.isValid, it.standardizedName) }
            .recoverCatching { Pair(true, subject.trim()) }
    }

    override suspend fun startPersonalizedAssessment(domain: String): Result<AssessmentSessionState> {
        return startPersonalizedAssessment(domain = domain, goal = null, level = null, weeklyHours = null)
    }

    override suspend fun startPersonalizedAssessment(
        domain: String,
        goal: String?,
        level: String?,
        weeklyHours: Double?
    ): Result<AssessmentSessionState> {
        val profile = profileProvider()
        val isSchool = profile?.educationMode == EducationMode.SCHOOL
        return startPersonalizedAssessment(
            domain = domain,
            goal = goal,
            level = level,
            weeklyHours = weeklyHours,
            appMode = if (isSchool) "student" else "general",
            educationMode = profile?.educationMode?.name?.lowercase(),
            board = if (isSchool) profile?.board else null,
            classGrade = if (isSchool) profile?.classGrade else null,
            subject = if (isSchool) profile?.subject else null
        )
    }

    suspend fun startPersonalizedAssessment(
        domain: String,
        goal: String?,
        level: String?,
        weeklyHours: Double?,
        appMode: String?,
        educationMode: String?,
        board: String?,
        classGrade: String?,
        subject: String?
    ): Result<AssessmentSessionState> {
        return ChatApiClient.startPersonalizedAssessment(
            domain = domain,
            goal = goal,
            level = level,
            weeklyHours = weeklyHours,
            appMode = appMode,
            educationMode = educationMode,
            board = board,
            classGrade = classGrade,
            subject = subject
        ).map { it.toDomain() }
    }

    override suspend fun getActiveAssessmentSession(): Result<AssessmentSessionState?> {
        return ChatApiClient.getActiveAssessmentSession()
            .map { it?.toDomain() }
    }

    override suspend fun getAssessmentSession(sessionId: String): Result<AssessmentSessionState> {
        return ChatApiClient.getAssessmentSession(sessionId)
            .map { it.toDomain() }
    }

    override suspend fun submitAssessmentAnswer(
        sessionId: String,
        answer: String,
        quizSelectedIndex: Int?
    ): Result<AssessmentSessionState> {
        return ChatApiClient.submitAssessmentAnswer(
            sessionId = sessionId,
            answer = answer,
            quizSelectedIndex = quizSelectedIndex
        ).map { it.toDomain() }
    }

    override suspend fun editAssessmentAnswer(
        sessionId: String,
        turnIndex: Int?,
        dimension: String?,
        newAnswer: String
    ): Result<AssessmentSessionState> {
        return ChatApiClient.editAssessmentAnswer(
            sessionId = sessionId,
            turnIndex = turnIndex,
            dimension = dimension,
            newAnswer = newAnswer
        ).map { it.toDomain() }
    }

    override suspend fun correctProfileField(
        sessionId: String,
        field: String,
        value: String
    ): Result<AssessmentSessionState> {
        return ChatApiClient.correctProfileField(
            sessionId = sessionId,
            field = field,
            value = value
        ).map { it.toDomain() }
    }

    override suspend fun enqueueRoadmapGeneration(
        sessionId: String,
        idempotencyKey: String?,
        forceRetry: Boolean
    ): Result<GenerationJobState> {
        return ChatApiClient.enqueueRoadmapGeneration(
            sessionId = sessionId,
            idempotencyKey = idempotencyKey,
            forceRetry = forceRetry
        ).map { dto ->
            val job = dto.toDomain()
            cacheDb?.upsertGenerationJob(job, currentUserId)
            job.roadmap?.let { roadmap ->
                cacheDb?.upsertPersonalizedRoadmaps(listOf(roadmap), currentUserId, syncStatus = "synced")
            }
            job
        }
    }

    override suspend fun getGenerationJob(jobId: String): Result<GenerationJobState> {
        return ChatApiClient.getGenerationJob(jobId)
            .map { dto ->
                val job = dto.toDomain()
                cacheDb?.upsertGenerationJob(job, currentUserId)
                job.roadmap?.let { roadmap ->
                    cacheDb?.upsertPersonalizedRoadmaps(listOf(roadmap), currentUserId, syncStatus = "synced")
                }
                job
            }
            .recoverCatching { err ->
                cacheDb?.getGenerationJob(jobId, currentUserId) ?: throw err
            }
    }

    override suspend fun getSessionGenerationJob(sessionId: String): Result<GenerationJobState?> {
        return ChatApiClient.getSessionGenerationJob(sessionId)
            .map { dto ->
                val job = dto?.toDomain()
                if (job != null) {
                    cacheDb?.upsertGenerationJob(job, currentUserId)
                    job.roadmap?.let { roadmap ->
                        cacheDb?.upsertPersonalizedRoadmaps(listOf(roadmap), currentUserId, syncStatus = "synced")
                    }
                }
                job
            }
            .recoverCatching {
                cacheDb?.getLatestSessionGenerationJob(sessionId, currentUserId)
            }
    }

    override suspend fun retryGenerationJob(jobId: String): Result<GenerationJobState> {
        return ChatApiClient.retryGenerationJob(jobId)
            .map { dto ->
                val job = dto.toDomain()
                cacheDb?.upsertGenerationJob(job, currentUserId)
                job
            }
    }

    override suspend fun generatePersonalizedRoadmap(sessionId: String): Result<PersonalizedRoadmapDetail> {
        val initialJob = enqueueRoadmapGeneration(sessionId).getOrElse { return Result.failure(it) }
        var currentJob = initialJob
        if (currentJob.status == "COMPLETED" && currentJob.roadmap != null) {
            return Result.success(currentJob.roadmap!!)
        }
        val maxWaitMs = 180_000L
        var elapsedMs = 0L
        var pollIndex = 0
        while (elapsedMs < maxWaitMs) {
            if (currentJob.status == "COMPLETED") {
                val ready = currentJob.roadmap ?: currentJob.roadmapId?.let { rid ->
                    getPersonalizedRoadmapDetail(rid).getOrNull()
                }
                if (ready != null) return Result.success(ready)
            }
            if (currentJob.status == "FAILED") {
                return Result.failure(IllegalStateException(currentJob.errorMessage ?: "Roadmap generation failed"))
            }
            val delayMs = adaptivePollDelayMs(pollIndex++)
            delay(delayMs)
            elapsedMs += delayMs
            currentJob = getGenerationJob(currentJob.jobId).getOrElse { return Result.failure(it) }
        }
        return if (currentJob.status == "COMPLETED" && currentJob.roadmap != null) {
            Result.success(currentJob.roadmap!!)
        } else {
            Result.failure(IllegalStateException("Generation still running in background (job=${currentJob.jobId})"))
        }
    }

    internal fun adaptivePollDelayMs(pollIndex: Int): Long = when {
        pollIndex < 5 -> 1500L
        pollIndex < 12 -> 2500L
        pollIndex < 25 -> 4000L
        else -> 5000L
    }

    override suspend fun updateTopicProgress(
        roadmapId: String,
        topicId: String,
        status: String?,
        timeSpentMinutes: Int?,
        mistakeNote: String?
    ): Result<RoadmapRecommendations> {
        return ChatApiClient.updateTopicProgress(
            roadmapId = roadmapId,
            topicId = topicId,
            status = status,
            timeSpentMinutes = timeSpentMinutes,
            mistakeNote = mistakeNote
        ).map { it.toDomain() }
    }

    override suspend fun getRoadmapRecommendations(roadmapId: String): Result<RoadmapRecommendations> {
        return ChatApiClient.getRoadmapRecommendations(roadmapId)
            .map { it.toDomain() }
            .recoverCatching { RoadmapRecommendations(roadmapId = roadmapId) }
    }

    override fun getMyPersonalizedRoadmapsCached(): List<PersonalizedRoadmapDetail> {
        return cacheDb?.getPersonalizedRoadmaps(currentUserId) ?: emptyList()
    }

    override suspend fun getMyPersonalizedRoadmaps(
        limit: Int?,
        offset: Int
    ): Result<List<PersonalizedRoadmapDetail>> {
        val db = cacheDb
        val cached = db?.getPersonalizedRoadmaps(currentUserId) ?: emptyList()

        // Sync any queued offline changes in background (both pending milestones and pending roadmaps)
        runCatching {
            syncPendingRoadmaps()
            syncPendingMilestoneProgress()
        }

        return ChatApiClient.getMyPersonalizedRoadmaps(limit = limit, offset = offset)
            .map { dtos ->
                val list = dtos.map { it.toDomain() }
                if (db != null) {
                    db.upsertPersonalizedRoadmaps(list, currentUserId, syncStatus = "synced")
                    db.getPersonalizedRoadmaps(currentUserId)
                } else {
                    list
                }
            }
            .recoverCatching { error ->
                if (cached.isNotEmpty()) {
                    cached
                } else {
                    throw error
                }
            }
    }

    override suspend fun getPersonalizedRoadmapDetail(roadmapId: String): Result<PersonalizedRoadmapDetail> {
        val db = cacheDb
        val cached = db?.getPersonalizedRoadmapById(roadmapId, currentUserId)

        return ChatApiClient.getPersonalizedRoadmapDetail(roadmapId)
            .map { dto ->
                val domain = dto.toDomain()
                db?.upsertPersonalizedRoadmaps(listOf(domain), currentUserId, syncStatus = "synced")
                domain
            }
            .recoverCatching { error ->
                cached ?: throw error
            }
    }

    override suspend fun savePersonalizedRoadmap(roadmap: PersonalizedRoadmapDetail): Result<PersonalizedRoadmapDetail> {
        val db = cacheDb
        // 1. Save immediately to local persistent SQLite with pending_sync status
        db?.savePersonalizedRoadmap(roadmap, currentUserId, syncStatus = "pending_sync")

        // 2. Attempt immediate cloud synchronization
        runCatching {
            val req = roadmap.toSaveRequestDto()
            val resp = ChatApiClient.savePersonalizedRoadmap(req).getOrThrow()
            val domain = resp.toDomain()
            db?.savePersonalizedRoadmap(domain, currentUserId, syncStatus = "synced")
            domain
        }.onFailure {
            // Local state remains durably saved with sync_status = 'pending_sync'
        }

        val local = db?.getPersonalizedRoadmapById(roadmap.id, currentUserId) ?: roadmap
        return Result.success(local)
    }

    override suspend fun deletePersonalizedRoadmap(roadmapId: String): Result<Unit> {
        val db = cacheDb
        db?.deletePersonalizedRoadmap(roadmapId, currentUserId)
        runCatching {
            ChatApiClient.deletePersonalizedRoadmap(roadmapId).getOrThrow()
        }
        return Result.success(Unit)
    }

    override suspend fun renamePersonalizedRoadmap(
        roadmapId: String,
        newTitle: String
    ): Result<PersonalizedRoadmapDetail> {
        val db = cacheDb
        val cleanTitle = newTitle.trim().ifEmpty { "Personalized Roadmap" }
        db?.updatePersonalizedRoadmapTitle(roadmapId, cleanTitle, currentUserId)

        runCatching {
            val updatedDto = ChatApiClient.renamePersonalizedRoadmap(roadmapId, cleanTitle).getOrThrow()
            val domain = updatedDto.toDomain()
            db?.savePersonalizedRoadmap(domain, currentUserId, syncStatus = "synced")
            return Result.success(domain)
        }
        val fallback = db?.getPersonalizedRoadmapById(roadmapId, currentUserId)
            ?: PersonalizedRoadmapDetail(id = roadmapId, title = cleanTitle)
        return Result.success(fallback)
    }

    override suspend fun getTopicLearningContent(roadmapId: String, topicId: String): Result<TopicLearningContent> {
        if (isOnline) {
            val remoteResult = ChatApiClient.getTopicLearningContent(roadmapId, topicId)
            if (remoteResult.isSuccess) {
                return Result.success(remoteResult.getOrThrow().toDomain())
            }
        }

        val roadmap = cacheDb?.getPersonalizedRoadmapById(roadmapId, currentUserId)?.withSynthesizedTopicsIfEmpty()
            ?: _roadmapCache.find { it.id == roadmapId }?.withSynthesizedTopicsIfEmpty()
            ?: return Result.failure(IllegalArgumentException("Roadmap $roadmapId not found"))

        val topic = roadmap.topics.find { it.id == topicId }
            ?: return Result.failure(IllegalArgumentException("Topic $topicId not found in roadmap"))

        val associatedTask = roadmap.phases.flatMap { it.tasks }.find { it.id == topicId || it.title == topic.title }
        val associatedPhase = roadmap.phases.find { it.tasks.any { t -> t.id == topicId || t.title == topic.title } }

        val objectives = buildList {
            if (associatedTask?.instructions?.isNotBlank() == true) add(associatedTask.instructions)
            if (associatedTask?.completionCriteria?.isNotBlank() == true) add(associatedTask.completionCriteria)
            if (isEmpty()) {
                add("Master the foundational principles of ${topic.title}")
                add("Apply practical patterns to solve real-world problems")
                add("Verify edge cases, error handling, and performance")
            }
        }

        val explanation = associatedTask?.description?.takeIf { it.isNotBlank() }
            ?: topic.shortDescription.takeIf { it.isNotBlank() }
            ?: "This module provides focused, practical training on ${topic.title} tailored for ${roadmap.level} proficiency."

        val concepts = associatedTask?.instructions?.takeIf { it.isNotBlank() }
            ?: associatedPhase?.objective?.takeIf { it.isNotBlank() }
            ?: "Follow step-by-step guidance and architectural best practices to implement ${topic.title}."

        val content = TopicLearningContent(
            topicId = topic.id,
            topicTitle = topic.title,
            domain = roadmap.goal.ifBlank { roadmap.title },
            whyItMatters = "Understanding ${topic.title} is essential for achieving proficiency in ${roadmap.goal.ifBlank { roadmap.title }}.",
            prerequisites = topic.prerequisiteTopicIds,
            investigationGuidance = "Investigate core syntax, review reference patterns, and test boundary conditions.",
            learningObjectives = objectives,
            beginnerExplanation = explanation,
            syntaxAndConcepts = concepts,
            independentTask = IndependentPracticeTask(
                title = "Independent Practice: ${topic.title}",
                prompt = "Implement a working example of ${topic.title} handling basic operations and edge cases.",
                instructions = "1. Define your module structure.\n2. Implement the core functionality.\n3. Validate with unit tests and error handling.",
                expectedDeliverable = "Clean, verified code meeting the functional requirements."
            ),
            hints = ProgressiveHints(
                hint1Concept = "Recall the fundamental purpose of ${topic.title}.",
                hint2Strategy = "Break the implementation into discrete input, processing, and output steps.",
                hint3Scaffold = "Review the official language documentation and handle empty/null inputs gracefully.",
                solution = "Review curriculum documentation and test edge cases before submitting."
            ),
            codeExamples = listOf(
                TopicCodeExample(
                    title = "${topic.title} Demonstration",
                    code = "// Verified implementation for ${topic.title}",
                    explanation = "Demonstrates correct idioms and patterns for ${topic.title}.",
                    expectedOutput = "Executes successfully"
                )
            ),
            commonMistakes = listOf(
                TopicCommonMistake(
                    mistake = "Skipping prerequisite validation",
                    whyItHappens = "Moving forward before verifying foundational syntax or dependencies.",
                    howToFix = "Review prerequisite concepts and run validation checks."
                )
            ),
            practiceQuiz = TopicPracticeQuiz(
                id = "${topic.id}_quiz_1",
                question = "What is the primary role of ${topic.title} in ${roadmap.goal.ifBlank { roadmap.title }}?",
                options = listOf(
                    "Reinforces essential domain competencies and structured execution",
                    "Disables error monitoring and exception logging",
                    "Bypasses automated validation checks",
                    "None of the above"
                ),
                correctOptionIndex = 0,
                explanation = "Correct! ${topic.title} establishes reliable patterns and verified competency."
            ),
            assessmentQuestions = listOf(
                TopicPracticeQuiz(
                    id = "${topic.id}_q1",
                    question = "What is the primary role of ${topic.title} in ${roadmap.goal.ifBlank { roadmap.title }}?",
                    options = listOf(
                        "Reinforces essential domain competencies and structured execution",
                        "Disables error monitoring and exception logging",
                        "Bypasses automated validation checks",
                        "None of the above"
                    ),
                    correctOptionIndex = 0,
                    explanation = "Correct! ${topic.title} establishes reliable patterns and verified competency."
                ),
                TopicPracticeQuiz(
                    id = "${topic.id}_q2",
                    question = "How should edge cases and invalid parameters be handled in ${topic.title}?",
                    options = listOf(
                        "Validate inputs upfront and return clear error states or exceptions",
                        "Silently ignore invalid input and proceed",
                        "Hardcode return values",
                        "Crash the application immediately"
                    ),
                    correctOptionIndex = 0,
                    explanation = "Defensive validation prevents invalid system states."
                )
            ),
            verificationCriteria = "Achieve at least 70% on the topic assessment and complete independent practice.",
            currentStatus = if (roadmap.completedTopicIds.contains(topic.id)) "VERIFIED_COMPLETE" else "NOT_STARTED",
            nextRecommendedAction = "Complete the independent lab and verify understanding via the topic assessment.",
            resources = (associatedTask?.resources ?: emptyList()).map { res ->
                TopicLearningResource(
                    title = res,
                    url = "https://docs.edunova.dev",
                    sourceName = "Curriculum Resource",
                    description = "Official curriculum reference for ${topic.title}."
                )
            }
        )
        return Result.success(content)
    }

    override suspend fun reviewTopic(roadmapId: String, topicId: String): Result<TopicReviewResult> {
        if (isOnline) {
            val remoteResult = ChatApiClient.reviewTopic(roadmapId, topicId)
            if (remoteResult.isSuccess) {
                return Result.success(remoteResult.getOrThrow().toDomain())
            }
        }
        return Result.success(
            TopicReviewResult(
                roadmapId = roadmapId,
                topicId = topicId,
                status = "REVIEWED",
                message = "Learning activity reviewed. Take the assessment to earn verified completion."
            )
        )
    }

    override suspend fun submitTopicAssessment(
        roadmapId: String,
        topicId: String,
        answers: List<Int>,
        hintsUsed: Int,
        solutionRevealed: Boolean
    ): Result<TopicAssessmentResult> {
        if (isOnline) {
            val remoteResult = ChatApiClient.submitTopicAssessment(
                roadmapId = roadmapId,
                topicId = topicId,
                answers = answers,
                hintsUsed = hintsUsed,
                solutionRevealed = solutionRevealed
            )
            if (remoteResult.isSuccess) {
                val res = remoteResult.getOrThrow().toDomain()
                if (res.passed) {
                    val roadmap = cacheDb?.getPersonalizedRoadmapById(roadmapId, currentUserId)?.withSynthesizedTopicsIfEmpty()
                        ?: _roadmapCache.find { it.id == roadmapId }?.withSynthesizedTopicsIfEmpty()
                    if (roadmap != null) {
                        val completed = roadmap.completedTopicIds.toMutableSet().apply { add(topicId) }
                        val inProgress = roadmap.inProgressTopicIds.toMutableSet().apply { remove(topicId) }
                        val updated = roadmap.copy(
                            completedTopicIds = completed,
                            inProgressTopicIds = inProgress,
                            updatedAtMillis = System.currentTimeMillis()
                        ).withRecomputedStatuses()
                        cacheDb?.savePersonalizedRoadmap(updated, currentUserId, syncStatus = "synced")
                        cacheDb?.saveMilestoneProgress(roadmapId, currentUserId, milestoneKey = topicId, isCompleted = true, syncStatus = "synced")
                    }
                }
                return Result.success(res)
            }
        }

        // Offline evaluation fallback
        val correctCount = answers.count { it == 0 }
        val total = maxOf(1, answers.size)
        val scorePct = (correctCount * 100) / total
        val passed = scorePct >= 70
        val finalStatus = if (passed) {
            if (scorePct == 100 && !solutionRevealed && hintsUsed <= 1) "MASTERED" else "VERIFIED_COMPLETE"
        } else {
            "NEEDS_REVISION"
        }

        val feedback = answers.mapIndexed { idx, chosen ->
            AssessmentFeedbackItem(
                question = "Question ${idx + 1}",
                selectedOptionIndex = chosen,
                correctOptionIndex = 0,
                isCorrect = (chosen == 0),
                explanation = if (chosen == 0) "Correct!" else "Review foundational patterns and prerequisites."
            )
        }

        if (passed) {
            val roadmap = cacheDb?.getPersonalizedRoadmapById(roadmapId, currentUserId)?.withSynthesizedTopicsIfEmpty()
                ?: _roadmapCache.find { it.id == roadmapId }?.withSynthesizedTopicsIfEmpty()
            if (roadmap != null) {
                val completed = roadmap.completedTopicIds.toMutableSet().apply { add(topicId) }
                val updated = roadmap.copy(
                    completedTopicIds = completed,
                    updatedAtMillis = System.currentTimeMillis()
                ).withRecomputedStatuses()
                cacheDb?.savePersonalizedRoadmap(updated, currentUserId, syncStatus = "pending_sync")
                cacheDb?.saveMilestoneProgress(roadmapId, currentUserId, milestoneKey = topicId, isCompleted = true, syncStatus = "pending_sync")
            }
        }

        return Result.success(
            TopicAssessmentResult(
                roadmapId = roadmapId,
                topicId = topicId,
                scorePercentage = scorePct,
                passed = passed,
                status = finalStatus,
                feedback = feedback,
                revisionGuidance = if (!passed) "Score was $scorePct%. Review guidance and re-attempt." else null,
                progressPercentage = if (passed) 50 else 20,
                completedTopicIds = if (passed) listOf(topicId) else emptyList()
            )
        )
    }

    override suspend fun completeTopic(
        roadmapId: String,
        topicId: String,
        quizPassed: Boolean
    ): Result<PersonalizedRoadmapDetail> {
        val roadmap = cacheDb?.getPersonalizedRoadmapById(roadmapId, currentUserId)?.withSynthesizedTopicsIfEmpty()
            ?: _roadmapCache.find { it.id == roadmapId }?.withSynthesizedTopicsIfEmpty()
            ?: return Result.failure(IllegalArgumentException("Roadmap $roadmapId not found"))

        val completed = roadmap.completedTopicIds.toMutableSet().apply { add(topicId) }
        val inProgress = roadmap.inProgressTopicIds.toMutableSet().apply { remove(topicId) }

        val updatedRoadmap = roadmap.copy(
            completedTopicIds = completed,
            inProgressTopicIds = inProgress,
            updatedAtMillis = System.currentTimeMillis()
        ).withRecomputedStatuses()

        // Cache locally immediately
        cacheDb?.savePersonalizedRoadmap(updatedRoadmap, currentUserId, syncStatus = "synced")
        cacheDb?.saveMilestoneProgress(roadmapId, currentUserId, milestoneKey = topicId, isCompleted = true, syncStatus = "synced")

        // Sync with backend asynchronously
        runCatching {
            ChatApiClient.syncRoadmapMilestones(roadmapId, milestoneKey = topicId, isCompleted = true)
        }

        return Result.success(updatedRoadmap)
    }


    override suspend fun syncPendingRoadmaps(): Result<Unit> {
        val db = cacheDb ?: return Result.success(Unit)
        val pendingRoadmaps = db.getUnsyncedPersonalizedRoadmaps(currentUserId)
        if (pendingRoadmaps.isEmpty()) return Result.success(Unit)

        for (roadmap in pendingRoadmaps) {
            runCatching {
                val req = roadmap.toSaveRequestDto()
                val resp = ChatApiClient.savePersonalizedRoadmap(req).getOrThrow()
                db.markPersonalizedRoadmapSynced(roadmap.id, currentUserId)
            }
        }
        return Result.success(Unit)
    }

    // --- Offline-First Milestone Progress & Cloud Sync ---

    override suspend fun getCompletedMilestones(roadmapId: String): Set<String> {
        val db = cacheDb ?: return emptySet()
        return db.getCompletedMilestones(roadmapId, currentUserId)
    }

    override suspend fun toggleMilestoneProgress(
        roadmapId: String,
        milestoneKey: String
    ): Result<Set<String>> {
        val db = cacheDb
        val currentSet = db?.getCompletedMilestones(roadmapId, currentUserId) ?: emptySet()
        val isCompleted = !currentSet.contains(milestoneKey)

        // 1. Immediately persist change locally with pending_sync status
        db?.saveMilestoneProgress(
            roadmapId = roadmapId,
            userId = currentUserId,
            milestoneKey = milestoneKey,
            isCompleted = isCompleted,
            syncStatus = "pending_sync"
        )

        val updatedSet = if (isCompleted) currentSet + milestoneKey else currentSet - milestoneKey

        // 2. Attempt immediate cloud synchronization
        runCatching {
            val syncResp = ChatApiClient.syncRoadmapMilestones(
                roadmapId = roadmapId,
                milestoneKey = milestoneKey,
                isCompleted = isCompleted
            ).getOrThrow()
            db?.markMilestonesSynced(roadmapId, currentUserId, listOf(milestoneKey))
            syncResp.completedMilestones.toSet()
        }.onFailure {
            // Remains pending_sync in SQLite and will be synchronized when connectivity returns
        }

        return Result.success(updatedSet)
    }

    override suspend fun syncPendingMilestoneProgress(): Result<Unit> {
        val db = cacheDb ?: return Result.success(Unit)
        val pending = db.getPendingSyncMilestones(currentUserId)
        if (pending.isEmpty()) return Result.success(Unit)

        for ((roadmapId, items) in pending.groupBy { it.roadmapId }) {
            val completedSet = db.getCompletedMilestones(roadmapId, currentUserId)
            runCatching {
                ChatApiClient.syncRoadmapMilestones(
                    roadmapId = roadmapId,
                    completedMilestones = completedSet.toList()
                ).getOrThrow()
                db.markMilestonesSynced(roadmapId, currentUserId, items.map { it.milestoneKey })
            }
        }
        return Result.success(Unit)
    }

    suspend fun syncUnsyncedPersonalizedRoadmaps(): Result<Unit> {
        val db = cacheDb ?: return Result.success(Unit)
        val unsynced = db.getUnsyncedPersonalizedRoadmaps(currentUserId)
        for (roadmap in unsynced) {
            val req = roadmap.toSaveRequestDto()
            val res = ChatApiClient.savePersonalizedRoadmap(req)
            if (res.isSuccess) {
                db.markPersonalizedRoadmapSynced(roadmap.id, currentUserId)
            }
        }
        return Result.success(Unit)
    }

    // -----------------------------------------------------------------------
    // Legacy single-overload (kept for RoadmapBuilderScreen compatibility)
    // -----------------------------------------------------------------------

    override suspend fun generatePersonalizedRoadmap(
        goal: String,
        level: String,
        studyTime: String,
        interest: String
    ): Result<GeneratedRoadmapPreview> {
        val roadmapId = "pers-offline-${System.currentTimeMillis()}"
        val phases = listOf(
            PersonalizedPhase(
                title = "Phase 1: $interest Core Foundations",
                objective = "Master foundational concepts and tools",
                durationWeeks = 2,
                topics = listOf("$interest Basics", "Environment Setup", "Core Syntax"),
                activities = listOf("Set up development workspace", "Complete initial project"),
                resources = listOf("Official Documentation", "Getting Started Guide"),
                milestones = listOf(
                    PersonalizedMilestone(
                        title = "Complete Foundation Lab",
                        completionCriteria = listOf("Build and run starter application"),
                        assessment = "Self Check",
                        passingCriteria = "Application compiles without errors"
                    )
                )
            ),
            PersonalizedPhase(
                title = "Phase 2: Applied Projects & Architecture",
                objective = "Build scalable, production-ready features",
                durationWeeks = 3,
                topics = listOf("Architecture Patterns", "Data Persistence", "API Integration"),
                activities = listOf("Implement offline storage", "Connect API client"),
                resources = listOf("Best Practices Guide"),
                milestones = listOf(
                    PersonalizedMilestone(
                        title = "Implement Offline Persistence",
                        completionCriteria = listOf("Store state durably offline"),
                        assessment = "Code review",
                        passingCriteria = "Pass all offline tests"
                    )
                )
            ),
            PersonalizedPhase(
                title = "Phase 3: Portfolio & Capstone Delivery",
                objective = "Deliver polished, end-to-end capstone application",
                durationWeeks = 3,
                topics = listOf("Testing", "Optimization", "Deployment"),
                activities = listOf("Write automated unit tests", "Prepare portfolio demo"),
                resources = listOf("Deployment Checklist"),
                milestones = listOf(
                    PersonalizedMilestone(
                        title = "Capstone Project Completion",
                        completionCriteria = listOf("Ship complete project with tests"),
                        assessment = "Capstone Evaluation",
                        passingCriteria = "Complete end-to-end user journey"
                    )
                )
            )
        )

        val detail = PersonalizedRoadmapDetail(
            id = roadmapId,
            title = "$interest Mastery Path",
            goal = goal,
            category = interest,
            level = level,
            duration = "8 weeks",
            stages = phases.size,
            icon = "school",
            accentTheme = RoadmapAccentTheme.PRIMARY,
            weeklyHours = 8.0,
            phases = phases,
            weeklySchedule = listOf(
                WeeklyScheduleItem("Week 1-2", "Core Foundations", 8.0, listOf("Set up environment", "Build starter app")),
                WeeklyScheduleItem("Week 3-5", "Applied Projects", 8.0, listOf("Build persistence layer", "Add network sync")),
                WeeklyScheduleItem("Week 6-8", "Capstone & Polish", 8.0, listOf("Run tests", "Deploy final project"))
            ),
            assumptions = listOf("Basic computer literacy"),
            capstoneProject = "$interest Production Showcase App",
            nextAction = "Start Phase 1: $interest Core Foundations",
            completedMilestones = emptyList()
        )

        // Save locally immediately into SQLite database with pending_sync
        cacheDb?.savePersonalizedRoadmap(detail, currentUserId, syncStatus = "pending_sync")

        return Result.success(
            GeneratedRoadmapPreview(
                goal = goal,
                level = level,
                studyTime = studyTime,
                duration = "8 weeks",
                stages = phases.map { it.title }
            )
        )
    }

    // -----------------------------------------------------------------------
    // Saved Roadmaps (System & Personalized)
    // -----------------------------------------------------------------------

    override suspend fun saveRoadmap(roadmapId: String): Result<Boolean> {
        val targetId = if (resolveStaticSlug(roadmapId) != null) resolveStaticBookmarkId(roadmapId) else roadmapId
        val uId = currentUserId
        val isPersonalized = _roadmapCache.any { it.id == targetId } || cacheDb?.getPersonalizedRoadmapById(targetId, uId) != null
        val type = if (isPersonalized) "personalized" else "system"

        // Ensure local_system_roadmaps has metadata for explicitly saved system roadmaps
        if (type == "system" && cacheDb != null) {
            val existing = cacheDb.getSystemRoadmaps(uId).find { it.id == targetId }
            if (existing == null) {
                val fetchedOption = if (isOnline) {
                    ChatApiClient.getRoadmapDetail(targetId).getOrNull()?.toOptionDomain()
                } else {
                    null
                }
                val option = fetchedOption ?: run {
                    val fallbackTitle = targetId.split("-", "_").joinToString(" ") { part ->
                        part.replaceFirstChar { c -> c.uppercase() }
                    }
                    RoadmapOption(
                        id = targetId,
                        title = fallbackTitle,
                        category = "System",
                        description = "$fallbackTitle Learning Path",
                        skills = emptyList(),
                        level = "Intermediate",
                        duration = "8 weeks",
                        stages = 4,
                        icon = "school",
                        accentTheme = RoadmapAccentTheme.PRIMARY,
                        isPersonalized = false
                    )
                }
                cacheDb.upsertSystemRoadmaps(listOf(option), uId)
            }
            val staticSlug = resolveStaticSlug(targetId)
            if (staticSlug != null && isOnline) {
                ChatApiClient.getStaticRoadmap(staticSlug).getOrNull()?.toDomain()?.let { track ->
                    cacheDb.saveStaticRoadmapPayload(uId, targetId, track)
                }
            }
        }

        // 1. Send remote save request if online
        val remoteResult = if (isOnline) {
            ChatApiClient.saveRoadmap(targetId)
        } else {
            Result.failure(java.io.IOException("Offline"))
        }

        // 2. Persist locally in SQLite
        cacheDb?.saveRoadmap(
            userId = uId,
            roadmapId = targetId,
            roadmapType = type,
            downloadStatus = "completed",
            isOfflineReady = true,
            syncStatus = if (remoteResult.isSuccess) "synced" else "pending_sync"
        )

        return Result.success(true)
    }

    override suspend fun unsaveRoadmap(roadmapId: String): Result<Boolean> {
        val targetId = if (resolveStaticSlug(roadmapId) != null) resolveStaticBookmarkId(roadmapId) else roadmapId
        val uId = currentUserId
        val remoteResult = if (isOnline) ChatApiClient.unsaveRoadmap(targetId) else Result.failure(java.io.IOException("Offline"))
        if (remoteResult.isSuccess) {
            cacheDb?.deleteSavedRoadmap(uId, targetId)
            cacheDb?.unsaveRoadmap(uId, targetId)
        } else {
            cacheDb?.queueUnsaveRoadmap(uId, targetId)
        }
        return Result.success(true)
    }

    override suspend fun isRoadmapSaved(roadmapId: String): Boolean {
        val targetId = if (resolveStaticSlug(roadmapId) != null) resolveStaticBookmarkId(roadmapId) else roadmapId
        return cacheDb?.isRoadmapSaved(currentUserId, targetId) ?: false
    }

    override suspend fun isRoadmapOfflineReady(roadmapId: String): Boolean {
        val targetId = if (resolveStaticSlug(roadmapId) != null) resolveStaticBookmarkId(roadmapId) else roadmapId
        return cacheDb?.isRoadmapOfflineReady(currentUserId, targetId) ?: false
    }

    override suspend fun getSavedRoadmaps(): Result<List<RoadmapOption>> {
        val uId = currentUserId
        if (!isOnline) {
            val offlineSaved = cacheDb?.getSavedRoadmaps(uId) ?: emptyList()
            return Result.success(offlineSaved)
        }

        // 1. Try remote fetch
        val remoteResult = ChatApiClient.getSavedRoadmaps()
        if (remoteResult.isSuccess) {
            val dtoList = remoteResult.getOrThrow()
            val domainList = dtoList.map { dto ->
                // Cache roadmap saved state in SQLite
                cacheDb?.saveRoadmap(
                    userId = uId,
                    roadmapId = dto.roadmapId,
                    roadmapType = dto.roadmapType,
                    downloadStatus = "completed",
                    isOfflineReady = true,
                    syncStatus = "synced"
                )
                // Cache system roadmap details if type is system
                if (dto.roadmapType == "system" && cacheDb != null) {
                    val sysOption = RoadmapOption(
                        id = dto.roadmapId,
                        title = dto.title,
                        category = dto.category,
                        description = dto.description,
                        skills = dto.skills,
                        level = dto.level,
                        duration = dto.duration,
                        stages = dto.stages,
                        icon = dto.icon,
                        accentTheme = mapAccentTheme(dto.accentTheme),
                        isPersonalized = false
                    )
                    cacheDb.upsertSystemRoadmaps(listOf(sysOption), uId)
                }

                RoadmapOption(
                    id = dto.roadmapId,
                    title = dto.title,
                    category = dto.category,
                    description = dto.description,
                    skills = dto.skills,
                    level = dto.level,
                    duration = dto.duration,
                    stages = dto.stages,
                    icon = dto.icon,
                    accentTheme = mapAccentTheme(dto.accentTheme),
                    isPersonalized = dto.roadmapType.equals("personalized", ignoreCase = true)
                )
            }
            return Result.success(domainList)
        }

        // 2. Offline fallback: load strictly user-saved roadmaps from SQLite
        val offlineSaved = cacheDb?.getSavedRoadmaps(uId) ?: emptyList()
        return Result.success(offlineSaved)
    }
}


