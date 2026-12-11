package com.offline_First.ui.screens.roadmap

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offline_First.data.AppContainer
import com.offline_First.data.repository.RoadmapRepository
import com.offline_First.domain.model.AssessmentPhase
import com.offline_First.domain.model.AssessmentQuestion
import com.offline_First.domain.model.AssessmentQuestionType
import com.offline_First.domain.model.AssessmentSessionState
import com.offline_First.domain.model.GenerationJobState
import com.offline_First.domain.model.PersonalizedRoadmapDetail
import com.offline_First.domain.model.PersonalizedRoadmapTopic
import com.offline_First.domain.model.PersonalizedTopicStatus
import com.offline_First.domain.model.RoadmapRecommendations
import com.offline_First.domain.model.TopicLearningContent
import com.offline_First.domain.model.TopicAssessmentResult
import com.offline_First.domain.model.TopicReviewResult
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.util.UUID

data class PersonalizedRoadmapUiState(
    val assessmentState: AssessmentSessionState? = null,
    val resumableSession: AssessmentSessionState? = null,
    val activeRoadmap: PersonalizedRoadmapDetail? = null,
    val savedRoadmaps: List<PersonalizedRoadmapDetail> = emptyList(),
    val targetCourseInput: String = "",
    val isValidatingCourse: Boolean = false,
    val courseValidationError: String? = null,
    val isLoading: Boolean = false,
    val isSubmittingAnswer: Boolean = false,
    val isGenerating: Boolean = false,
    val generationJob: GenerationJobState? = null,
    val generationIdempotencyKey: String? = null,
    val errorMessage: String? = null,
    val selectedTopic: PersonalizedRoadmapTopic? = null,
    val explanationMessage: String? = null,
    val activeTopicContent: TopicLearningContent? = null,
    val isLoadingTopicContent: Boolean = false,
    val isCompletingTopic: Boolean = false,
    val topicQuizSelectedIndex: Int? = null,
    val topicQuizAnswerCorrect: Boolean? = null,
    val topicQuizExplanation: String? = null,
    val hintsUnlockedLevel: Int = 0,
    val solutionRevealed: Boolean = false,
    val assessmentAnswers: Map<Int, Int> = emptyMap(),
    val isSubmittingTopicAssessment: Boolean = false,
    val assessmentResult: TopicAssessmentResult? = null,
    val isReviewingTopic: Boolean = false,
    val topicReviewMessage: String? = null,
    val recommendations: RoadmapRecommendations? = null,
    val roadmapJustGenerated: Boolean = false,
    val isStudentMode: Boolean = false,
    val board: String? = null,
    val classGrade: String? = null,
    val subject: String? = null
)

class PersonalizedRoadmapViewModel(
    private val repository: RoadmapRepository = AppContainer.roadmapRepository
) : ViewModel() {

    private val _uiState = MutableStateFlow(PersonalizedRoadmapUiState())
    val uiState: StateFlow<PersonalizedRoadmapUiState> = _uiState.asStateFlow()
    private var pollingJob: Job? = null

    init {
        loadSavedRoadmaps()
    }

    fun updateCourseInput(input: String) {
        _uiState.update { it.copy(targetCourseInput = input, courseValidationError = null) }
    }

    // -----------------------------------------------------------------------
    // Assessment Session Management
    // -----------------------------------------------------------------------

    fun validateAndStartAssessment(subject: String, onStarted: () -> Unit = {}) {
        val trimmed = subject.trim()
        if (trimmed.length < 2) {
            _uiState.update { it.copy(courseValidationError = "Please enter a valid course name (e.g., Python, React, Java, SQL, DSA).") }
            return
        }

        viewModelScope.launch {
            _uiState.update { it.copy(isValidatingCourse = true, courseValidationError = null) }
            repository.validateSubject(trimmed)
                .onSuccess { (isValid, stdName) ->
                    _uiState.update { it.copy(isValidatingCourse = false) }
                    if (isValid) {
                        startAssessment(stdName)
                        onStarted()
                    } else {
                        _uiState.update {
                            it.copy(
                                courseValidationError = "'$trimmed' is not recognized as a valid technology or curriculum topic. Please enter a specific subject like Python, React, Java, SQL, DSA, or Machine Learning."
                            )
                        }
                    }
                }
                .onFailure {
                    // Fallback to starting assessment directly with user entered name
                    _uiState.update { it.copy(isValidatingCourse = false) }
                    startAssessment(trimmed)
                    onStarted()
                }
        }
    }

    fun startAssessment(
        domain: String = "Python",
        goal: String? = null,
        level: String? = null,
        weeklyHours: Double? = null
    ) {
        pollingJob?.cancel()
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    isLoading = true,
                    errorMessage = null,
                    generationJob = null,
                    generationIdempotencyKey = null,
                    resumableSession = null
                )
            }
            val state = _uiState.value
            val result = if (repository is com.offline_First.data.remote.OnlineRoadmapRepository && state.isStudentMode) {
                repository.startPersonalizedAssessment(
                    domain = domain,
                    goal = goal,
                    level = level,
                    weeklyHours = weeklyHours,
                    appMode = "student",
                    educationMode = "school",
                    board = state.board,
                    classGrade = state.classGrade,
                    subject = state.subject ?: domain
                )
            } else {
                repository.startPersonalizedAssessment(domain, goal, level, weeklyHours)
            }
            result
                .onSuccess { session ->
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            assessmentState = session,
                            activeRoadmap = null
                        )
                    }
                }
                .onFailure { error ->
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            errorMessage = error.localizedMessage ?: "Failed to start assessment"
                        )
                    }
                }
        }
    }

    fun checkActiveAssessmentSession() {
        viewModelScope.launch {
            repository.getActiveAssessmentSession()
                .onSuccess { active ->
                    if (active != null && active.roadmapId == null) {
                        _uiState.update { it.copy(resumableSession = active) }
                        repository.getSessionGenerationJob(active.sessionId)
                            .onSuccess { existingJob ->
                                if (existingJob != null && (existingJob.status == "QUEUED" || existingJob.status == "RUNNING")) {
                                    _uiState.update {
                                        it.copy(
                                            assessmentState = active,
                                            isGenerating = true,
                                            generationJob = existingJob
                                        )
                                    }
                                    startJobPolling(existingJob.jobId)
                                }
                            }
                    }
                }
        }
    }

    fun resumeActiveSession() {
        val resumable = _uiState.value.resumableSession ?: return
        _uiState.update {
            it.copy(
                assessmentState = resumable,
                resumableSession = null,
                errorMessage = null
            )
        }
    }

    fun dismissResumableSession() {
        _uiState.update { it.copy(resumableSession = null) }
    }

    fun editAssessmentAnswer(
        turnIndex: Int? = null,
        dimension: String? = null,
        newAnswer: String
    ) {
        val currentSession = _uiState.value.assessmentState ?: return
        val clean = newAnswer.trim()
        if (clean.isEmpty()) return
        _uiState.update { it.copy(isSubmittingAnswer = true, errorMessage = null) }
        viewModelScope.launch {
            repository.editAssessmentAnswer(
                sessionId = currentSession.sessionId,
                turnIndex = turnIndex,
                dimension = dimension,
                newAnswer = clean
            ).onSuccess { updated ->
                _uiState.update {
                    it.copy(
                        isSubmittingAnswer = false,
                        assessmentState = updated,
                        generationIdempotencyKey = null
                    )
                }
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isSubmittingAnswer = false,
                        errorMessage = err.localizedMessage ?: "Failed to update answer"
                    )
                }
            }
        }
    }

    fun submitAnswer(answer: String, quizSelectedIndex: Int? = null) {
        val currentSession = _uiState.value.assessmentState ?: return
        _uiState.update { it.copy(isSubmittingAnswer = true, errorMessage = null) }

        viewModelScope.launch {
            repository.submitAssessmentAnswer(
                sessionId = currentSession.sessionId,
                answer = answer,
                quizSelectedIndex = quizSelectedIndex
            ).onSuccess { updatedSession ->
                _uiState.update {
                    it.copy(
                        isSubmittingAnswer = false,
                        assessmentState = updatedSession
                    )
                }
            }.onFailure { error ->
                _uiState.update {
                    it.copy(
                        isSubmittingAnswer = false,
                        errorMessage = error.localizedMessage ?: "Failed to submit answer"
                    )
                }
            }
        }
    }

    fun correctProfileField(field: String, value: String) {
        val currentSession = _uiState.value.assessmentState ?: return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, errorMessage = null) }
            repository.correctProfileField(currentSession.sessionId, field, value)
                .onSuccess { updatedSession ->
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            assessmentState = updatedSession
                        )
                    }
                }
                .onFailure { error ->
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            errorMessage = error.localizedMessage ?: "Failed to correct field"
                        )
                    }
                }
        }
    }

    fun dismissCorrectionPrompt() {
        _uiState.update { state ->
            state.copy(
                assessmentState = state.assessmentState?.copy(correctionPrompt = null)
            )
        }
    }

    // -----------------------------------------------------------------------
    // Roadmap Generation & CRUD
    // -----------------------------------------------------------------------

    fun resetAssessment() {
        pollingJob?.cancel()
        _uiState.update {
            it.copy(
                assessmentState = null,
                resumableSession = null,
                targetCourseInput = "",
                courseValidationError = null,
                generationJob = null,
                generationIdempotencyKey = null,
                isGenerating = false,
                roadmapJustGenerated = false
            )
        }
    }

    fun consumeRoadmapGenerated() {
        _uiState.update { it.copy(roadmapJustGenerated = false) }
    }

    fun generateRoadmap() {
        val currentSession = _uiState.value.assessmentState ?: return
        val idemKey = _uiState.value.generationIdempotencyKey
            ?: "idem_${currentSession.sessionId}_${UUID.randomUUID()}"
        pollingJob?.cancel()
        _uiState.update {
            it.copy(
                isGenerating = true,
                errorMessage = null,
                generationIdempotencyKey = idemKey
            )
        }

        viewModelScope.launch {
            val enqueueRes = repository.enqueueRoadmapGeneration(
                sessionId = currentSession.sessionId,
                idempotencyKey = idemKey
            )
            if (enqueueRes.isSuccess) {
                val job = enqueueRes.getOrThrow()
                _uiState.update { it.copy(generationJob = job) }
                handleJobSnapshot(job)
                if (job.status == "QUEUED" || job.status == "RUNNING") {
                    startJobPolling(job.jobId)
                }
                return@launch
            }

            val enqueueErr = enqueueRes.exceptionOrNull()
            if (enqueueErr is UnsupportedOperationException) {
                repository.generatePersonalizedRoadmap(currentSession.sessionId)
                    .onSuccess { roadmap -> onRoadmapGeneratedSuccess(roadmap) }
                    .onFailure { error ->
                        _uiState.update {
                            it.copy(
                                isGenerating = false,
                                errorMessage = error.localizedMessage ?: "Failed to generate roadmap"
                            )
                        }
                    }
            } else {
                _uiState.update {
                    it.copy(
                        isGenerating = false,
                        errorMessage = enqueueErr?.localizedMessage ?: "Failed to start roadmap generation"
                    )
                }
            }
        }
    }

    fun updateEducationContext(
        isStudentMode: Boolean,
        board: String?,
        classGrade: String?,
        subject: String?
    ) {
        _uiState.update {
            it.copy(
                isStudentMode = isStudentMode,
                board = board,
                classGrade = classGrade,
                subject = subject
            )
        }
    }

    fun retryGeneration() {
        val currentJob = _uiState.value.generationJob
        if (currentJob == null) {
            generateRoadmap()
            return
        }
        // Block retry while job is actively QUEUED or RUNNING; resume polling instead
        if (currentJob.status == "QUEUED" || currentJob.status == "RUNNING") {
            _uiState.update { it.copy(isGenerating = true, errorMessage = null) }
            if (pollingJob?.isActive != true) {
                startJobPolling(currentJob.jobId)
            }
            return
        }
        pollingJob?.cancel()
        _uiState.update { it.copy(isGenerating = true, errorMessage = null) }
        viewModelScope.launch {
            repository.retryGenerationJob(currentJob.jobId)
                .onSuccess { retried ->
                    _uiState.update { it.copy(generationJob = retried) }
                    if (retried.status == "QUEUED" || retried.status == "RUNNING") {
                        startJobPolling(retried.jobId)
                    } else {
                        handleJobSnapshot(retried)
                    }
                }
                .onFailure { err ->
                    _uiState.update {
                        it.copy(
                            isGenerating = false,
                            errorMessage = err.localizedMessage ?: "Retry failed"
                        )
                    }
                }
        }
    }

    private fun startJobPolling(jobId: String) {
        pollingJob?.cancel()
        pollingJob = viewModelScope.launch {
            val maxWaitMs = 180_000L
            var elapsedMs = 0L
            var pollIndex = 0
            while (elapsedMs < maxWaitMs) {
                val delayMs = adaptivePollDelayMs(pollIndex++)
                delay(delayMs)
                elapsedMs += delayMs
                val res = repository.getGenerationJob(jobId)
                if (res.isSuccess) {
                    val job = res.getOrThrow()
                    _uiState.update { it.copy(generationJob = job) }
                    if (job.status == "COMPLETED" || job.status == "FAILED") {
                        handleJobSnapshot(job)
                        return@launch
                    }
                }
            }
            _uiState.update {
                it.copy(
                    isGenerating = false,
                    errorMessage = "Generation is taking longer than expected. Your job is saved—tap Retry to check status."
                )
            }
        }
    }

    internal fun adaptivePollDelayMs(pollIndex: Int): Long = when {
        pollIndex < 5 -> 1500L
        pollIndex < 12 -> 2500L
        pollIndex < 25 -> 4000L
        else -> 5000L
    }

    private fun handleJobSnapshot(job: GenerationJobState) {
        when (job.status) {
            "COMPLETED" -> {
                val ready = job.roadmap
                if (ready != null) {
                    onRoadmapGeneratedSuccess(ready)
                } else if (!job.roadmapId.isNullOrBlank()) {
                    viewModelScope.launch {
                        repository.getPersonalizedRoadmapDetail(job.roadmapId)
                            .onSuccess { onRoadmapGeneratedSuccess(it) }
                            .onFailure { err ->
                                _uiState.update {
                                    it.copy(
                                        isGenerating = false,
                                        errorMessage = err.localizedMessage ?: "Roadmap ready, but failed to fetch detail"
                                    )
                                }
                            }
                    }
                }
            }
            "FAILED" -> {
                _uiState.update {
                    it.copy(
                        isGenerating = false,
                        errorMessage = job.errorMessage ?: "Roadmap generation failed"
                    )
                }
            }
        }
    }

    private fun onRoadmapGeneratedSuccess(roadmap: PersonalizedRoadmapDetail) {
        _uiState.update { state ->
            state.copy(
                isGenerating = false,
                generationJob = null,
                generationIdempotencyKey = null,
                activeRoadmap = roadmap,
                savedRoadmaps = listOf(roadmap) + state.savedRoadmaps.filter { it.id != roadmap.id },
                assessmentState = null,
                resumableSession = null,
                roadmapJustGenerated = true
            )
        }
        loadRecommendations(roadmap.id)
    }

    fun loadRecommendations(roadmapId: String) {
        viewModelScope.launch {
            repository.getRoadmapRecommendations(roadmapId)
                .onSuccess { recs ->
                    _uiState.update { it.copy(recommendations = recs) }
                }
        }
    }

    fun loadSavedRoadmaps() {
        viewModelScope.launch {
            repository.getMyPersonalizedRoadmaps()
                .onSuccess { roadmaps ->
                    _uiState.update { state ->
                        state.copy(
                            savedRoadmaps = roadmaps,
                            activeRoadmap = state.activeRoadmap ?: roadmaps.firstOrNull()
                        )
                    }
                }
        }
    }

    fun openRoadmap(roadmap: PersonalizedRoadmapDetail) {
        _uiState.update { it.copy(activeRoadmap = roadmap, assessmentState = null) }
        loadRecommendations(roadmap.id)
    }

    // -----------------------------------------------------------------------
    // Dedicated Topic Learning Content & Completion
    // -----------------------------------------------------------------------

    fun loadTopicContent(roadmapId: String, topicId: String) {
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    isLoadingTopicContent = true,
                    activeTopicContent = null,
                    topicQuizSelectedIndex = null,
                    topicQuizAnswerCorrect = null,
                    topicQuizExplanation = null,
                    hintsUnlockedLevel = 0,
                    solutionRevealed = false,
                    assessmentAnswers = emptyMap(),
                    assessmentResult = null,
                    topicReviewMessage = null,
                    errorMessage = null
                )
            }
            repository.getTopicLearningContent(roadmapId, topicId)
                .onSuccess { content ->
                    _uiState.update {
                        it.copy(
                            isLoadingTopicContent = false,
                            activeTopicContent = content
                        )
                    }
                }
                .onFailure { error ->
                    _uiState.update {
                        it.copy(
                            isLoadingTopicContent = false,
                            errorMessage = error.localizedMessage ?: "Failed to load topic lessons"
                        )
                    }
                }
        }
    }

    fun unlockNextHint() {
        _uiState.update {
            it.copy(hintsUnlockedLevel = (it.hintsUnlockedLevel + 1).coerceAtMost(3))
        }
    }

    fun revealSolution() {
        _uiState.update {
            it.copy(solutionRevealed = true)
        }
    }

    fun selectAssessmentAnswer(questionIndex: Int, optionIndex: Int) {
        _uiState.update {
            val updated = it.assessmentAnswers.toMutableMap()
            updated[questionIndex] = optionIndex
            it.copy(assessmentAnswers = updated)
        }
    }

    fun resetAssessmentState() {
        _uiState.update {
            it.copy(
                assessmentAnswers = emptyMap(),
                assessmentResult = null
            )
        }
    }

    fun reviewTopic(roadmapId: String, topicId: String, onReviewed: () -> Unit = {}) {
        viewModelScope.launch {
            _uiState.update { it.copy(isReviewingTopic = true, errorMessage = null) }
            repository.reviewTopic(roadmapId, topicId)
                .onSuccess { reviewResult ->
                    _uiState.update { state ->
                        val updatedRoadmap = state.activeRoadmap?.let { r ->
                            val updatedTopics = r.topics.map { t ->
                                if (t.id == topicId && !t.status.isDone) {
                                    t.copy(status = PersonalizedTopicStatus.REVIEWED)
                                } else t
                            }
                            r.copy(topics = updatedTopics)
                        }
                        state.copy(
                            isReviewingTopic = false,
                            topicReviewMessage = reviewResult.message,
                            activeRoadmap = updatedRoadmap ?: state.activeRoadmap
                        )
                    }
                    onReviewed()
                }
                .onFailure { err ->
                    _uiState.update {
                        it.copy(
                            isReviewingTopic = false,
                            errorMessage = err.localizedMessage ?: "Failed to record topic review"
                        )
                    }
                }
        }
    }

    fun submitTopicAssessment(
        roadmapId: String,
        topicId: String,
        onEvaluated: (TopicAssessmentResult) -> Unit = {}
    ) {
        val state = _uiState.value
        val questions = state.activeTopicContent?.assessmentQuestions ?: emptyList()
        val answersList = (0 until questions.size).map { idx ->
            state.assessmentAnswers[idx] ?: -1
        }

        viewModelScope.launch {
            _uiState.update { it.copy(isSubmittingTopicAssessment = true, errorMessage = null) }
            repository.submitTopicAssessment(
                roadmapId = roadmapId,
                topicId = topicId,
                answers = answersList,
                hintsUsed = state.hintsUnlockedLevel,
                solutionRevealed = state.solutionRevealed
            ).onSuccess { res ->
                _uiState.update { curr ->
                    val updatedRoadmap = curr.activeRoadmap?.let { r ->
                        val completedSet = r.completedTopicIds.toMutableSet()
                        val inProgressSet = r.inProgressTopicIds.toMutableSet()
                        if (res.passed) {
                            completedSet.add(topicId)
                            inProgressSet.remove(topicId)
                        }
                        val status = when (res.status) {
                            "MASTERED" -> PersonalizedTopicStatus.MASTERED
                            "VERIFIED_COMPLETE" -> PersonalizedTopicStatus.VERIFIED_COMPLETE
                            else -> PersonalizedTopicStatus.NEEDS_REVISION
                        }
                        val updatedTopics = r.topics.map { t ->
                            if (t.id == topicId) t.copy(status = status) else t
                        }
                        r.copy(
                            topics = updatedTopics,
                            completedTopicIds = completedSet,
                            inProgressTopicIds = inProgressSet,
                            updatedAtMillis = System.currentTimeMillis()
                        ).withRecomputedStatuses()
                    }
                    curr.copy(
                        isSubmittingTopicAssessment = false,
                        assessmentResult = res,
                        activeRoadmap = updatedRoadmap ?: curr.activeRoadmap,
                        savedRoadmaps = if (updatedRoadmap != null) {
                            curr.savedRoadmaps.map { if (it.id == updatedRoadmap.id) updatedRoadmap else it }
                        } else curr.savedRoadmaps
                    )
                }
                loadRecommendations(roadmapId)
                onEvaluated(res)
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isSubmittingTopicAssessment = false,
                        errorMessage = err.localizedMessage ?: "Failed to evaluate assessment"
                    )
                }
            }
        }
    }

    fun submitTopicQuizAnswer(selectedIndex: Int) {
        val quiz = _uiState.value.activeTopicContent?.practiceQuiz ?: return
        val isCorrect = selectedIndex == quiz.correctOptionIndex
        _uiState.update {
            it.copy(
                topicQuizSelectedIndex = selectedIndex,
                topicQuizAnswerCorrect = isCorrect,
                topicQuizExplanation = quiz.explanation
            )
        }
    }

    fun completeTopic(
        roadmapId: String,
        topicId: String,
        quizPassed: Boolean = true,
        onCompleted: () -> Unit = {}
    ) {
        viewModelScope.launch {
            _uiState.update { it.copy(isCompletingTopic = true, errorMessage = null) }
            repository.completeTopic(roadmapId, topicId, quizPassed)
                .onSuccess { updatedRoadmap ->
                    _uiState.update { state ->
                        state.copy(
                            isCompletingTopic = false,
                            activeRoadmap = updatedRoadmap,
                            savedRoadmaps = state.savedRoadmaps.map { if (it.id == updatedRoadmap.id) updatedRoadmap else it }
                        )
                    }
                    loadRecommendations(roadmapId)
                    onCompleted()
                }
                .onFailure { error ->
                    _uiState.update {
                        it.copy(
                            isCompletingTopic = false,
                            errorMessage = error.localizedMessage ?: "Failed to save topic completion"
                        )
                    }
                }
        }
    }

    fun clearActiveTopicContent() {
        _uiState.update {
            it.copy(
                activeTopicContent = null,
                topicQuizSelectedIndex = null,
                topicQuizAnswerCorrect = null,
                topicQuizExplanation = null,
                hintsUnlockedLevel = 0,
                solutionRevealed = false,
                assessmentAnswers = emptyMap(),
                assessmentResult = null,
                topicReviewMessage = null
            )
        }
    }

    fun toggleTopicCompleted(topicId: String) {
        val roadmap = _uiState.value.activeRoadmap ?: return
        val isAlreadyCompleted = roadmap.completedTopicIds.contains(topicId)
        completeTopic(roadmap.id, topicId, quizPassed = !isAlreadyCompleted)
    }

    fun setTopicInProgress(topicId: String) {
        val roadmap = _uiState.value.activeRoadmap ?: return
        val currentCompleted = roadmap.completedTopicIds.toMutableSet().apply { remove(topicId) }
        val currentInProgress = roadmap.inProgressTopicIds.toMutableSet().apply { add(topicId) }

        val updated = roadmap.copy(
            completedTopicIds = currentCompleted,
            inProgressTopicIds = currentInProgress,
            updatedAtMillis = System.currentTimeMillis()
        ).withRecomputedStatuses()

        updateRoadmapLocallyAndPersist(updated, topicId to "IN_PROGRESS")
    }

    fun skipTopic(topicId: String) {
        val roadmap = _uiState.value.activeRoadmap ?: return
        val updatedTopics = roadmap.topics.map {
            if (it.id == topicId) it.copy(status = PersonalizedTopicStatus.SKIPPED) else it
        }
        val updated = roadmap.copy(
            topics = updatedTopics,
            updatedAtMillis = System.currentTimeMillis()
        ).withRecomputedStatuses()
        updateRoadmapLocallyAndPersist(updated, topicId to "SKIPPED")
    }

    fun resetTopicStatus(topicId: String) {
        val roadmap = _uiState.value.activeRoadmap ?: return
        val currentCompleted = roadmap.completedTopicIds.toMutableSet().apply { remove(topicId) }
        val currentInProgress = roadmap.inProgressTopicIds.toMutableSet().apply { remove(topicId) }
        val updated = roadmap.copy(
            completedTopicIds = currentCompleted,
            inProgressTopicIds = currentInProgress,
            updatedAtMillis = System.currentTimeMillis()
        ).withRecomputedStatuses()
        updateRoadmapLocallyAndPersist(updated, topicId to "UNLOCKED")
    }

    private fun updateRoadmapLocallyAndPersist(
        updated: PersonalizedRoadmapDetail,
        progressSync: Pair<String, String>? = null
    ) {
        _uiState.update { state ->
            state.copy(
                activeRoadmap = updated,
                savedRoadmaps = state.savedRoadmaps.map { if (it.id == updated.id) updated else it }
            )
        }
        viewModelScope.launch {
            repository.savePersonalizedRoadmap(updated)
            if (progressSync != null) {
                repository.updateTopicProgress(
                    roadmapId = updated.id,
                    topicId = progressSync.first,
                    status = progressSync.second
                ).onSuccess { recs ->
                    _uiState.update { it.copy(recommendations = recs) }
                }
            }
        }
    }

    fun renameRoadmap(roadmapId: String, newTitle: String) {
        viewModelScope.launch {
            repository.renamePersonalizedRoadmap(roadmapId, newTitle)
                .onSuccess { renamed ->
                    _uiState.update { state ->
                        state.copy(
                            activeRoadmap = if (state.activeRoadmap?.id == roadmapId) renamed else state.activeRoadmap,
                            savedRoadmaps = state.savedRoadmaps.map { if (it.id == roadmapId) renamed else it }
                        )
                    }
                }
        }
    }

    fun deleteRoadmap(roadmapId: String) {
        viewModelScope.launch {
            repository.deletePersonalizedRoadmap(roadmapId)
                .onSuccess {
                    _uiState.update { state ->
                        state.copy(
                            activeRoadmap = if (state.activeRoadmap?.id == roadmapId) null else state.activeRoadmap,
                            savedRoadmaps = state.savedRoadmaps.filter { it.id != roadmapId }
                        )
                    }
                }
        }
    }

    fun selectTopic(topic: PersonalizedRoadmapTopic?) {
        _uiState.update { it.copy(selectedTopic = topic) }
    }

    fun clearError() {
        _uiState.update { it.copy(errorMessage = null) }
    }
}
