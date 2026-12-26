package com.offline_First.ui.screens.roadmap

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offline_First.data.AppContainer
import com.offline_First.data.repository.RoadmapRepository
import com.offline_First.data.staging.LearningPathItem
import com.offline_First.data.staging.LessonPackItem
import com.offline_First.data.staging.RoadmapLessonTopic
import com.offline_First.data.staging.RoadmapProjectItem
import com.offline_First.domain.model.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

enum class RoadmapSubView {
    CATALOG,
    PYTHON_DEVELOPER,
    JAVA_DEVELOPER,
    MACHINE_LEARNING,
    SQL_ROADMAP,
    TOPIC_DETAIL
}

data class RoadmapUiState(
    val roadmaps: UiState<List<RoadmapOption>> = UiState.Loading,
    val isOffline: Boolean = false,
    val savedRoadmaps: List<RoadmapOption> = emptyList(),
    val categories: List<String> = emptyList(),
    val selectedCategory: String = "All",
    val dashboardTab: String = "All", // "All", "In Progress", "Completed", "Catalog"
    val isLoadingMore: Boolean = false,
    val hasMore: Boolean = true,
    // Personalized Roadmaps
    val myPersonalizedRoadmaps: List<PersonalizedRoadmapDetail> = emptyList(),
    val selectedPersonalizedRoadmap: PersonalizedRoadmapDetail? = null,
    // Assessment State Machine
    val isAssessmentLoading: Boolean = false,
    val isSendingAssessmentMessage: Boolean = false,
    val assessmentSession: AssessmentSessionState? = null,
    val assessmentMessages: List<AssessmentMessage> = emptyList(),
    val selectedQuizIndex: Int? = null,
    val isGenerating: Boolean = false,
    val generatedPersonalizedRoadmap: PersonalizedRoadmapDetail? = null,
    val generatedRoadmap: GeneratedRoadmapPreview? = null,
    val completedMilestones: Set<String> = emptySet(),
    val errorMessage: String? = null,
    val assessmentError: String? = null,

    // Roadmap.sh Journey Extensions
    val currentSubView: RoadmapSubView = RoadmapSubView.CATALOG,
    val selectedLearningPathId: String? = null,
    val selectedTopic: RoadmapLessonTopic? = null,
    val selectedProject: RoadmapProjectItem? = null,
    val selectedUpcomingPath: LearningPathItem? = null,
    val expandedModules: Set<String> = setOf("mod_1_basics"),
    val completedTopicIds: Set<String> = emptySet(),
    val completedProjectIds: Set<String> = emptySet(),
    val completedJavaTopicIds: Set<String> = emptySet(),
    val completedMlTopicIds: Set<String> = emptySet(),
    val completedSqlTopicIds: Set<String> = emptySet(),
    val catalogSearchQuery: String = "",
    val catalogFilterTab: String = "All", // "All", "Role-based", "Skill-based", "My Roadmaps"
    val pythonCourseTab: String = "Roadmap", // "Roadmap", "Projects", "AI Tutor"
    val javaCourseTab: String = "Roadmap", // "Roadmap", "Projects", "AI Tutor"
    val mlCourseTab: String = "Roadmap", // "Roadmap", "Projects", "AI Tutor"
    val sqlCourseTab: String = "Roadmap", // "Roadmap", "Projects", "AI Tutor"
    val aiTutorTopicPrompt: String? = null,
    val roadmapMainTab: String = "Roadmaps", // "Roadmaps", "Lesson Packs", "Project Ideas"
    val bookmarkedCourseNames: Set<String> = emptySet(),
    val savedRoadmapIds: Set<String> = emptySet(),
    val selectedCourseOverview: Pair<String, String>? = null, // (courseName, category)

    // DB/CDN Static Catalog & Track State
    val roleBasedCourses: List<String> = emptyList(),
    val skillBasedCourses: List<String> = emptyList(),
    val learningPaths: List<LearningPathItem> = emptyList(),
    val lessonPacks: List<LessonPackItem> = emptyList(),
    val catalogProjects: List<RoadmapProjectItem> = emptyList(),
    val isStaticCatalogLoading: Boolean = false,
    val staticCatalogError: String? = null,
    val pythonTrack: StaticRoadmapTrack? = null,
    val javaTrack: StaticRoadmapTrack? = null,
    val mlTrack: StaticRoadmapTrack? = null,
    val sqlTrack: StaticRoadmapTrack? = null,
    val loadingTrackSlug: String? = null,
    val trackError: String? = null
)

class RoadmapViewModel(
    private val repository: RoadmapRepository = AppContainer.roadmapRepository,
    private val networkMonitor: com.offline_First.data.sync.NetworkMonitor? = AppContainer.networkMonitor
) : ViewModel() {

    private val _uiState = MutableStateFlow(
        RoadmapUiState(isOffline = !(networkMonitor?.isOnline?.value ?: true))
    )
    val uiState: StateFlow<RoadmapUiState> = _uiState.asStateFlow()

    init {
        observeNetworkChanges()
        loadStaticCatalog()
        loadData()
        loadSavedRoadmaps()
        loadMyPersonalizedRoadmaps()
        loadPythonProgress()
        loadJavaProgress()
        loadMlProgress()
        loadSqlProgress()
    }

    private fun observeNetworkChanges() {
        viewModelScope.launch {
            networkMonitor?.isOnline?.collect { online ->
                val wasOffline = _uiState.value.isOffline
                val isNowOffline = !online
                _uiState.value = _uiState.value.copy(isOffline = isNowOffline)
                if (wasOffline != isNowOffline) {
                    loadStaticCatalog()
                    loadData()
                    loadSavedRoadmaps()
                    loadMyPersonalizedRoadmaps()
                }
            }
        }
    }

    fun loadStaticCatalog() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                isStaticCatalogLoading = true,
                staticCatalogError = null
            )
            repository.getStaticCatalog().fold(
                onSuccess = { catalog ->
                    _uiState.value = _uiState.value.copy(
                        roleBasedCourses = catalog.roleBasedCourses,
                        skillBasedCourses = catalog.skillBasedCourses,
                        learningPaths = catalog.learningPaths,
                        lessonPacks = catalog.lessonPacks,
                        catalogProjects = catalog.projects,
                        isStaticCatalogLoading = false,
                        staticCatalogError = null
                    )
                },
                onFailure = { error ->
                    _uiState.value = _uiState.value.copy(
                        isStaticCatalogLoading = false,
                        staticCatalogError = error.localizedMessage ?: "Failed to load roadmaps catalog"
                    )
                }
            )
        }
    }

    fun loadStaticTrack(slug: String) {
        val canonical = when (slug.trim().lowercase()) {
            "python", "python-developer", "python-programming" -> "python"
            "java", "java-developer", "java-programming" -> "java"
            "machine-learning", "ml" -> "machine-learning"
            "sql", "sql-databases", "sql-roadmap" -> "sql"
            else -> slug.trim().lowercase()
        }
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                loadingTrackSlug = canonical,
                trackError = null
            )
            repository.getStaticRoadmap(canonical).fold(
                onSuccess = { track ->
                    _uiState.value = when (canonical) {
                        "python" -> _uiState.value.copy(
                            pythonTrack = track,
                            loadingTrackSlug = null,
                            trackError = null
                        )
                        "java" -> _uiState.value.copy(
                            javaTrack = track,
                            loadingTrackSlug = null,
                            trackError = null
                        )
                        "machine-learning" -> _uiState.value.copy(
                            mlTrack = track,
                            loadingTrackSlug = null,
                            trackError = null
                        )
                        "sql" -> _uiState.value.copy(
                            sqlTrack = track,
                            loadingTrackSlug = null,
                            trackError = null
                        )
                        else -> _uiState.value.copy(
                            loadingTrackSlug = null,
                            trackError = null
                        )
                    }
                },
                onFailure = { error ->
                    _uiState.value = _uiState.value.copy(
                        loadingTrackSlug = null,
                        trackError = error.localizedMessage ?: "Failed to load $canonical roadmap"
                    )
                }
            )
        }
    }

    fun loadData() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                roadmaps = UiState.Loading,
                errorMessage = null
            )
            val categories = repository.getCategories()
            val categoryFilter = if (_uiState.value.selectedCategory == "All") null else _uiState.value.selectedCategory
            val result = repository.getRoadmaps(limit = 10, offset = 0, category = categoryFilter)
            result.fold(
                onSuccess = { list ->
                    _uiState.value = _uiState.value.copy(
                        roadmaps = if (list.isEmpty()) UiState.Empty else UiState.Success(list),
                        categories = categories,
                        hasMore = list.size >= 10
                    )
                },
                onFailure = { error ->
                    _uiState.value = _uiState.value.copy(
                        roadmaps = UiState.Error(error.localizedMessage ?: "Failed to load roadmaps"),
                        categories = categories,
                        errorMessage = error.localizedMessage ?: "Failed to load roadmaps."
                    )
                }
            )
        }
    }

    fun loadMyPersonalizedRoadmaps() {
        // 1. Immediately load durable cached roadmaps so screen displays with zero latency
        val cached = repository.getMyPersonalizedRoadmapsCached()
        if (cached.isNotEmpty()) {
            _uiState.value = _uiState.value.copy(myPersonalizedRoadmaps = cached)
        }

        // 2. Fetch and merge cloud data asynchronously
        viewModelScope.launch {
            repository.getMyPersonalizedRoadmaps().onSuccess { list ->
                _uiState.value = _uiState.value.copy(myPersonalizedRoadmaps = list)
            }
        }
    }

    fun loadSavedRoadmaps() {
        viewModelScope.launch {
            repository.getSavedRoadmaps().onSuccess { savedList ->
                val ids = savedList.map { it.id }.toSet()
                val bookmarked = _uiState.value.bookmarkedCourseNames.toMutableSet()
                savedList.forEach { option ->
                    bookmarked.add(option.title)
                    if (option.id == "python-developer") {
                        bookmarked.add("Python")
                        bookmarked.add("Python Programming")
                        bookmarked.add("Python Developer")
                    } else if (option.id == "java-developer") {
                        bookmarked.add("Java")
                        bookmarked.add("Java Programming")
                        bookmarked.add("Java Developer")
                    } else if (option.id == "machine-learning") {
                        bookmarked.add("Machine Learning")
                        bookmarked.add("Machine Learning Engineer")
                    } else if (option.id == "sql-databases") {
                        bookmarked.add("SQL")
                        bookmarked.add("SQL & Database Management")
                        bookmarked.add("SQL Roadmap")
                    }
                }
                _uiState.value = _uiState.value.copy(
                    savedRoadmaps = savedList,
                    savedRoadmapIds = ids,
                    bookmarkedCourseNames = bookmarked
                )
            }
        }
    }

    fun toggleSaveRoadmap(roadmapId: String) {
        val currentSaved = _uiState.value.savedRoadmapIds.contains(roadmapId)
        viewModelScope.launch {
            if (currentSaved) {
                repository.unsaveRoadmap(roadmapId)
                _uiState.value = _uiState.value.copy(
                    savedRoadmapIds = _uiState.value.savedRoadmapIds - roadmapId
                )
            } else {
                repository.saveRoadmap(roadmapId)
                _uiState.value = _uiState.value.copy(
                    savedRoadmapIds = _uiState.value.savedRoadmapIds + roadmapId
                )
            }
            loadSavedRoadmaps()
        }
    }

    fun savePersonalizedRoadmap(roadmap: PersonalizedRoadmapDetail) {
        viewModelScope.launch {
            repository.savePersonalizedRoadmap(roadmap).onSuccess { saved ->
                val current = _uiState.value.myPersonalizedRoadmaps
                val updated = (listOf(saved) + current).distinctBy { it.id }
                _uiState.value = _uiState.value.copy(
                    myPersonalizedRoadmaps = updated,
                    selectedPersonalizedRoadmap = saved
                )
            }
        }
    }

    fun deletePersonalizedRoadmap(roadmapId: String) {
        viewModelScope.launch {
            repository.deletePersonalizedRoadmap(roadmapId).onSuccess {
                val updated = _uiState.value.myPersonalizedRoadmaps.filter { it.id != roadmapId }
                _uiState.value = _uiState.value.copy(
                    myPersonalizedRoadmaps = updated,
                    selectedPersonalizedRoadmap = if (_uiState.value.selectedPersonalizedRoadmap?.id == roadmapId) null else _uiState.value.selectedPersonalizedRoadmap
                )
            }
        }
    }

    fun renamePersonalizedRoadmap(roadmapId: String, newTitle: String) {
        viewModelScope.launch {
            repository.renamePersonalizedRoadmap(roadmapId, newTitle).onSuccess { updatedItem ->
                val updatedList = _uiState.value.myPersonalizedRoadmaps.map {
                    if (it.id == roadmapId) updatedItem else it
                }
                _uiState.value = _uiState.value.copy(
                    myPersonalizedRoadmaps = updatedList,
                    selectedPersonalizedRoadmap = if (_uiState.value.selectedPersonalizedRoadmap?.id == roadmapId) updatedItem else _uiState.value.selectedPersonalizedRoadmap
                )
            }
        }
    }

    fun setDashboardTab(tab: String) {
        _uiState.value = _uiState.value.copy(dashboardTab = tab)
    }

    fun calculateRoadmapProgress(roadmap: PersonalizedRoadmapDetail, completedSet: Set<String>? = null): Int {
        val totalMilestones = roadmap.phases.flatMap { it.milestones }
        val totalTasks = roadmap.phases.flatMap { it.tasks }
        val totalItems = totalMilestones.size + totalTasks.size
        if (totalItems == 0) return 0

        val completedKeys = completedSet ?: if (_uiState.value.completedMilestones.isNotEmpty()) _uiState.value.completedMilestones else roadmap.completedMilestones.toSet()
        var completedCount = 0

        roadmap.phases.forEachIndexed { pIdx, phase ->
            phase.milestones.forEachIndexed { mIdx, m ->
                val key = "${roadmap.id}_${pIdx}_${mIdx}_${m.title}"
                if (completedKeys.contains(key) || completedKeys.contains(m.title) || m.isCompleted) {
                    completedCount++
                }
            }
            phase.tasks.forEach { t ->
                val key = "${roadmap.id}_task_${t.id}"
                if (completedKeys.contains(key) || completedKeys.contains(t.id) || t.isCompleted) {
                    completedCount++
                }
            }
        }
        return ((completedCount.toFloat() / totalItems.toFloat()) * 100).toInt().coerceIn(0, 100)
    }

    fun isTaskCompleted(roadmapId: String, taskId: String, completedSet: Set<String>? = null): Boolean {
        val keys = completedSet ?: _uiState.value.completedMilestones
        return keys.contains("${roadmapId}_task_${taskId}") || keys.contains(taskId)
    }

    fun isMilestoneCompleted(roadmapId: String, pIdx: Int, mIdx: Int, title: String, completedSet: Set<String>? = null): Boolean {
        val keys = completedSet ?: _uiState.value.completedMilestones
        val key = "${roadmapId}_${pIdx}_${mIdx}_${title}"
        return keys.contains(key) || keys.contains(title)
    }

    fun getNextActionableMilestone(roadmap: PersonalizedRoadmapDetail, completedSet: Set<String>? = null): String {
        val completedKeys = completedSet ?: roadmap.completedMilestones.toSet()
        for ((pIdx, phase) in roadmap.phases.withIndex()) {
            for (task in phase.tasks) {
                val tKey = "${roadmap.id}_task_${task.id}"
                val isDone = completedKeys.contains(tKey) || completedKeys.contains(task.id) || task.isCompleted
                if (!isDone) {
                    return task.title
                }
            }
            for ((mIdx, milestone) in phase.milestones.withIndex()) {
                val key = "${roadmap.id}_${pIdx}_${mIdx}_${milestone.title}"
                val isDone = completedKeys.contains(key) || completedKeys.contains(milestone.title) || milestone.isCompleted
                if (!isDone) {
                    return milestone.title
                }
            }
        }
        return "All milestones completed!"
    }

    fun loadMoreRoadmaps() {
        val current = _uiState.value
        val currentList = (current.roadmaps as? UiState.Success)?.data ?: return
        if (current.isLoadingMore || !current.hasMore) return

        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(isLoadingMore = true)
            val categoryFilter = if (current.selectedCategory == "All") null else current.selectedCategory
            val result = repository.getRoadmaps(limit = 10, offset = currentList.size, category = categoryFilter)
            result.fold(
                onSuccess = { newItems ->
                    val combined = (currentList + newItems).distinctBy { it.id }
                    _uiState.value = _uiState.value.copy(
                        roadmaps = UiState.Success(combined),
                        hasMore = newItems.size >= 10,
                        isLoadingMore = false
                    )
                },
                onFailure = {
                    _uiState.value = _uiState.value.copy(isLoadingMore = false)
                }
            )
        }
    }

    fun selectCategory(category: String) {
        if (_uiState.value.selectedCategory == category) return
        _uiState.value = _uiState.value.copy(selectedCategory = category)
        loadData()
    }

    // --- Interactive Assessment Advisor Actions ---

    fun startOrResumeAssessment(forceNew: Boolean = false) {
        if (_uiState.value.isOffline) {
            _uiState.value = _uiState.value.copy(
                isAssessmentLoading = false,
                errorMessage = "Creating custom roadmaps with AI requires an internet connection."
            )
            return
        }

        if (!forceNew && _uiState.value.assessmentSession != null && _uiState.value.assessmentSession?.state != "COMPLETED") {
            _uiState.value = _uiState.value.copy(
                isAssessmentLoading = false,
                assessmentError = null,
                errorMessage = null
            )
            return
        }

        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                isAssessmentLoading = true,
                assessmentError = null,
                errorMessage = null
            )

            if (!forceNew) {
                val activeResult = repository.getActiveAssessmentSession()
                val activeSession = activeResult.getOrNull()
                if (activeSession != null && activeSession.state != "COMPLETED") {
                    _uiState.value = _uiState.value.copy(
                        isAssessmentLoading = false,
                        assessmentError = null,
                        assessmentSession = activeSession,
                        assessmentMessages = activeSession.messages,
                        selectedQuizIndex = null
                    )
                    return@launch
                }
            }

            // Start fresh session
            val startResult = repository.startPersonalizedAssessment()
            startResult.fold(
                onSuccess = { session ->
                    _uiState.value = _uiState.value.copy(
                        isAssessmentLoading = false,
                        assessmentError = null,
                        assessmentSession = session,
                        assessmentMessages = session.messages,
                        generatedPersonalizedRoadmap = null,
                        selectedQuizIndex = null
                    )
                },
                onFailure = { err ->
                    val friendlyMsg = when {
                        err.message?.contains("500") == true -> "Server temporarily unavailable. Please tap Retry to reconnect."
                        err.message?.contains("401") == true -> "Session expired. Please sign in again."
                        err.message?.contains("Unable to resolve host") == true -> "Network connection unavailable. Please check your internet connection."
                        else -> err.localizedMessage ?: "Failed to connect to EduNova AI Advisor."
                    }
                    _uiState.value = _uiState.value.copy(
                        isAssessmentLoading = false,
                        assessmentError = friendlyMsg,
                        errorMessage = friendlyMsg
                    )
                }
            )
        }
    }

    fun startNewAssessment() {
        _uiState.value = _uiState.value.copy(
            assessmentSession = null,
            assessmentMessages = emptyList(),
            generatedPersonalizedRoadmap = null,
            generatedRoadmap = null,
            selectedQuizIndex = null
        )
        startOrResumeAssessment(forceNew = true)
    }

    fun retryAssessment() {
        startOrResumeAssessment(forceNew = false)
    }

    fun selectQuizOption(index: Int) {
        _uiState.value = _uiState.value.copy(selectedQuizIndex = index)
    }

    fun submitAssessmentAnswer(
        answer: String,
        quizSelectedIndex: Int? = null,
        onComplete: ((Boolean) -> Unit)? = null
    ) {
        val currentSession = _uiState.value.assessmentSession ?: return
        if (_uiState.value.isSendingAssessmentMessage) return

        val text = answer.trim()
        if (text.isEmpty() && quizSelectedIndex == null) return

        val previousMessages = _uiState.value.assessmentMessages
        val localStudentMsg = AssessmentMessage(
            speaker = AssessmentSpeaker.LEARNER,
            text = text,
            stepId = currentSession.currentStepId
        )

        // Optimistically add user turn to message list
        val updatedList = previousMessages + localStudentMsg
        _uiState.value = _uiState.value.copy(
            assessmentMessages = updatedList,
            isSendingAssessmentMessage = true,
            selectedQuizIndex = null,
            errorMessage = null
        )

        viewModelScope.launch {
            val result = repository.submitAssessmentAnswer(
                sessionId = currentSession.id,
                answer = text,
                quizSelectedIndex = quizSelectedIndex
            )
            result.fold(
                onSuccess = { updatedSession ->
                    _uiState.value = _uiState.value.copy(
                        isSendingAssessmentMessage = false,
                        assessmentSession = updatedSession,
                        assessmentMessages = updatedSession.messages,
                        selectedQuizIndex = null
                    )
                    onComplete?.invoke(true)
                },
                onFailure = { err ->
                    // Roll back optimistic message to prevent duplicate ghost messages
                    _uiState.value = _uiState.value.copy(
                        isSendingAssessmentMessage = false,
                        assessmentMessages = previousMessages,
                        errorMessage = err.localizedMessage ?: "Unable to send message to advisor."
                    )
                    onComplete?.invoke(false)
                }
            )
        }
    }

    fun generatePersonalizedRoadmap() {
        val currentSession = _uiState.value.assessmentSession ?: return
        if (_uiState.value.isGenerating) return

        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                isGenerating = true,
                errorMessage = null
            )
            val result = repository.generatePersonalizedRoadmap(currentSession.id)
            result.fold(
                onSuccess = { roadmapDetail ->
                    val legacyPreview = GeneratedRoadmapPreview(
                        goal = roadmapDetail.goal,
                        level = roadmapDetail.level,
                        studyTime = "${roadmapDetail.weeklyHours} hrs/week",
                        duration = roadmapDetail.duration,
                        stages = roadmapDetail.phases.map { it.title }
                    )
                    _uiState.value = _uiState.value.copy(
                        isGenerating = false,
                        generatedPersonalizedRoadmap = roadmapDetail,
                        generatedRoadmap = legacyPreview,
                        selectedPersonalizedRoadmap = roadmapDetail,
                        completedMilestones = roadmapDetail.completedMilestones.toSet()
                    )
                    loadMyPersonalizedRoadmaps()
                },
                onFailure = { err ->
                    _uiState.value = _uiState.value.copy(
                        isGenerating = false,
                        errorMessage = err.localizedMessage ?: "Failed to generate personalized roadmap."
                    )
                }
            )
        }
    }

    fun selectPersonalizedRoadmap(roadmap: PersonalizedRoadmapDetail?) {
        _uiState.value = _uiState.value.copy(selectedPersonalizedRoadmap = roadmap)
        if (roadmap != null) {
            viewModelScope.launch {
                val completed = repository.getCompletedMilestones(roadmap.id)
                _uiState.value = _uiState.value.copy(
                    completedMilestones = if (completed.isNotEmpty()) completed else roadmap.completedMilestones.toSet()
                )
            }
        }
    }

    fun toggleMilestone(milestoneKey: String) {
        val currentRoadmap = _uiState.value.selectedPersonalizedRoadmap ?: _uiState.value.generatedPersonalizedRoadmap
        val current = _uiState.value.completedMilestones
        val updated = if (current.contains(milestoneKey)) {
            current - milestoneKey
        } else {
            current + milestoneKey
        }
        _uiState.value = _uiState.value.copy(completedMilestones = updated)

        if (currentRoadmap != null) {
            viewModelScope.launch {
                repository.toggleMilestoneProgress(currentRoadmap.id, milestoneKey)
                    .onSuccess { newSet ->
                        _uiState.value = _uiState.value.copy(completedMilestones = newSet)
                    }
            }
        }
    }

    fun toggleTask(taskId: String) {
        val currentRoadmap = _uiState.value.selectedPersonalizedRoadmap ?: _uiState.value.generatedPersonalizedRoadmap ?: return
        val taskKey = "${currentRoadmap.id}_task_${taskId}"
        toggleMilestone(taskKey)
    }

    fun correctProfileField(field: String, value: Any, onComplete: ((Boolean) -> Unit)? = null) {
        val currentSession = _uiState.value.assessmentSession ?: return
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(isSendingAssessmentMessage = true, errorMessage = null)
            repository.correctProfileField(currentSession.id, field, value.toString()).fold(
                onSuccess = { updatedSession ->
                    _uiState.value = _uiState.value.copy(
                        isSendingAssessmentMessage = false,
                        assessmentSession = updatedSession,
                        assessmentMessages = updatedSession.messages
                    )
                    onComplete?.invoke(true)
                },
                onFailure = { err ->
                    _uiState.value = _uiState.value.copy(
                        isSendingAssessmentMessage = false,
                        errorMessage = err.localizedMessage ?: "Failed to update profile field."
                    )
                    onComplete?.invoke(false)
                }
            )
        }
    }

    fun syncPendingChanges() {
        viewModelScope.launch {
            repository.syncPendingRoadmaps()
            repository.syncPendingMilestoneProgress()
            loadMyPersonalizedRoadmaps()
        }
    }

    fun resetAssessment() {
        _uiState.value = _uiState.value.copy(
            assessmentSession = null,
            assessmentMessages = emptyList(),
            generatedPersonalizedRoadmap = null,
            generatedRoadmap = null,
            selectedQuizIndex = null
        )
        startOrResumeAssessment(forceNew = true)
    }

    fun clearGeneratedRoadmap() {
        _uiState.value = _uiState.value.copy(
            generatedRoadmap = null,
            generatedPersonalizedRoadmap = null
        )
    }

    fun clearError() {
        _uiState.value = _uiState.value.copy(errorMessage = null)
    }

    // --- Roadmap.sh Journey Extensions ---

    fun loadPythonProgress() {
        viewModelScope.launch {
            val completed = repository.getCompletedMilestones("python-developer")
            _uiState.value = _uiState.value.copy(completedTopicIds = completed)
        }
    }

    fun setCatalogSearchQuery(query: String) {
        _uiState.value = _uiState.value.copy(catalogSearchQuery = query)
    }

    fun setCatalogFilterTab(tab: String) {
        _uiState.value = _uiState.value.copy(catalogFilterTab = tab)
    }

    fun selectLearningPath(path: LearningPathItem) {
        if (path.id == "java-programming" || path.id == "java-developer") {
            openJavaDeveloperScreen()
            return
        }
        if (path.id == "machine-learning" || path.id == "machine-learning-engineer") {
            openMachineLearningScreen()
            return
        }
        if (path.id == "sql-databases" || path.id == "sql-roadmap") {
            openSqlScreen()
            return
        }
        if (path.id == "python-developer" || path.id == "python-programming") {
            openPythonDeveloperScreen()
            return
        }
        if (path.isImplemented) {
            _uiState.value = _uiState.value.copy(
                selectedLearningPathId = path.id,
                currentSubView = RoadmapSubView.PYTHON_DEVELOPER
            )
        } else {
            _uiState.value = _uiState.value.copy(selectedUpcomingPath = path)
        }
    }

    fun dismissUpcomingPathDialog() {
        _uiState.value = _uiState.value.copy(selectedUpcomingPath = null)
    }

    fun setRoadmapMainTab(tab: String) {
        _uiState.value = _uiState.value.copy(roadmapMainTab = tab)
    }

    fun roadmapIdForCourseName(courseName: String): String {
        return when (courseName.trim().lowercase()) {
            "python", "python programming", "python developer" -> "python-developer"
            "java", "java programming", "java developer" -> "java-developer"
            "machine learning", "machine learning engineer" -> "machine-learning"
            "sql", "sql roadmap", "sql & database management", "sql databases" -> "sql-databases"
            else -> courseName.trim().lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-')
        }
    }

    fun toggleBookmarkCourse(courseName: String) {
        val roadmapId = roadmapIdForCourseName(courseName)
        val isCurrentlySaved = _uiState.value.savedRoadmapIds.contains(roadmapId) || _uiState.value.bookmarkedCourseNames.contains(courseName)
        viewModelScope.launch {
            if (isCurrentlySaved) {
                repository.unsaveRoadmap(roadmapId)
                _uiState.value = _uiState.value.copy(
                    bookmarkedCourseNames = _uiState.value.bookmarkedCourseNames - courseName,
                    savedRoadmapIds = _uiState.value.savedRoadmapIds - roadmapId
                )
            } else {
                repository.saveRoadmap(roadmapId)
                _uiState.value = _uiState.value.copy(
                    bookmarkedCourseNames = _uiState.value.bookmarkedCourseNames + courseName,
                    savedRoadmapIds = _uiState.value.savedRoadmapIds + roadmapId
                )
            }
            loadSavedRoadmaps()
        }
    }

    fun selectCourseByName(courseName: String, category: String) {
        val roadmapId = roadmapIdForCourseName(courseName)
        val isSaved = _uiState.value.savedRoadmapIds.contains(roadmapId) || _uiState.value.bookmarkedCourseNames.contains(courseName)

        if (courseName.equals("Python", ignoreCase = true) || courseName.equals("Python Programming", ignoreCase = true) || courseName.equals("Python Developer", ignoreCase = true)) {
            if (_uiState.value.isOffline && !isSaved) {
                _uiState.value = _uiState.value.copy(errorMessage = "This roadmap isn't available offline. Connect to the internet and save it first.")
                return
            }
            openPythonDeveloperScreen()
            return
        }
        if (courseName.equals("Java", ignoreCase = true) || courseName.equals("Java Developer", ignoreCase = true) || courseName.equals("Java Programming", ignoreCase = true)) {
            if (_uiState.value.isOffline && !isSaved) {
                _uiState.value = _uiState.value.copy(errorMessage = "This roadmap isn't available offline. Connect to the internet and save it first.")
                return
            }
            openJavaDeveloperScreen()
            return
        }
        if (courseName.equals("Machine Learning", ignoreCase = true) || courseName.equals("Machine Learning Engineer", ignoreCase = true)) {
            if (_uiState.value.isOffline && !isSaved) {
                _uiState.value = _uiState.value.copy(errorMessage = "This roadmap isn't available offline. Connect to the internet and save it first.")
                return
            }
            openMachineLearningScreen()
            return
        }
        if (courseName.equals("SQL", ignoreCase = true) || courseName.equals("SQL & Database Management", ignoreCase = true) || courseName.equals("SQL Roadmap", ignoreCase = true)) {
            if (_uiState.value.isOffline && !isSaved) {
                _uiState.value = _uiState.value.copy(errorMessage = "This roadmap isn't available offline. Connect to the internet and save it first.")
                return
            }
            openSqlScreen()
            return
        }
        if (_uiState.value.isOffline && !isSaved) {
            _uiState.value = _uiState.value.copy(errorMessage = "This roadmap isn't available offline. Connect to the internet and save it first.")
            return
        }
        _uiState.value = _uiState.value.copy(selectedCourseOverview = Pair(courseName, category))
    }

    fun dismissCourseOverviewDialog() {
        _uiState.value = _uiState.value.copy(selectedCourseOverview = null)
    }

    fun setPythonCourseTab(tab: String) {
        _uiState.value = _uiState.value.copy(pythonCourseTab = tab)
    }

    fun toggleModuleExpansion(moduleId: String) {
        val current = _uiState.value.expandedModules
        val updated = if (current.contains(moduleId)) current - moduleId else current + moduleId
        _uiState.value = _uiState.value.copy(expandedModules = updated)
    }

    fun selectTopic(topic: RoadmapLessonTopic) {
        _uiState.value = _uiState.value.copy(
            selectedTopic = topic,
            currentSubView = RoadmapSubView.TOPIC_DETAIL
        )
    }

    fun selectProject(project: RoadmapProjectItem?) {
        _uiState.value = _uiState.value.copy(selectedProject = project)
    }

    fun toggleTopicCompletion(topicId: String) {
        val current = _uiState.value.completedTopicIds
        val updated = if (current.contains(topicId)) current - topicId else current + topicId
        _uiState.value = _uiState.value.copy(completedTopicIds = updated)

        viewModelScope.launch {
            repository.toggleMilestoneProgress("python-developer", topicId)
                .onSuccess { newSet ->
                    _uiState.value = _uiState.value.copy(completedTopicIds = newSet)
                }
        }
    }

    fun toggleProjectCompletion(projectId: String) {
        val current = _uiState.value.completedProjectIds
        val updated = if (current.contains(projectId)) current - projectId else current + projectId
        _uiState.value = _uiState.value.copy(completedProjectIds = updated)
        toggleTopicCompletion("project_$projectId")
    }

    fun navigateToNextTopic() {
        val current = _uiState.value.selectedTopic ?: return
        val allTopics = _uiState.value.pythonTrack?.stagingModules.orEmpty().flatMap { it.topics }
        val idx = allTopics.indexOfFirst { it.id == current.id }
        if (idx in 0 until allTopics.lastIndex) {
            _uiState.value = _uiState.value.copy(selectedTopic = allTopics[idx + 1])
        }
    }

    fun navigateToPrevTopic() {
        val current = _uiState.value.selectedTopic ?: return
        val allTopics = _uiState.value.pythonTrack?.stagingModules.orEmpty().flatMap { it.topics }
        val idx = allTopics.indexOfFirst { it.id == current.id }
        if (idx > 0) {
            _uiState.value = _uiState.value.copy(selectedTopic = allTopics[idx - 1])
        }
    }

    fun setAiTutorTopicPrompt(prompt: String?) {
        _uiState.value = _uiState.value.copy(aiTutorTopicPrompt = prompt)
    }

    fun setAiTutorPrompt(prompt: String?) {
        setAiTutorTopicPrompt(prompt)
    }

    fun calculatePythonProgress(): Int {
        val nodes = _uiState.value.pythonTrack?.visualNodes.orEmpty()
        val total = nodes.size
        if (total == 0) return 0
        val completed = _uiState.value.completedTopicIds.count { id ->
            nodes.any { it.id == id }
        }
        return ((completed.toFloat() / total.toFloat()) * 100).toInt().coerceIn(0, 100)
    }

    // --- Java Roadmap Journey Support ---

    fun loadJavaProgress() {
        viewModelScope.launch {
            val completed = repository.getCompletedMilestones("java-developer")
            _uiState.value = _uiState.value.copy(completedJavaTopicIds = completed)
        }
    }

    fun calculateJavaProgress(): Int {
        val nodes = _uiState.value.javaTrack?.visualNodes.orEmpty()
        val total = nodes.size
        if (total == 0) return 0
        val completedCount = _uiState.value.completedJavaTopicIds.count { id ->
            nodes.any { it.id == id }
        }
        return ((completedCount.toFloat() / total.toFloat()) * 100).toInt().coerceIn(0, 100)
    }

    fun setJavaCourseTab(tab: String) {
        _uiState.value = _uiState.value.copy(javaCourseTab = tab)
    }

    fun toggleJavaTopicCompletion(topicId: String) {
        val current = _uiState.value.completedJavaTopicIds
        val updated = if (current.contains(topicId)) current - topicId else current + topicId
        _uiState.value = _uiState.value.copy(completedJavaTopicIds = updated)

        viewModelScope.launch {
            repository.toggleMilestoneProgress("java-developer", topicId)
                .onSuccess { newSet ->
                    _uiState.value = _uiState.value.copy(completedJavaTopicIds = newSet)
                }
        }
    }

    fun openPythonDeveloperScreen() {
        _uiState.value = _uiState.value.copy(
            currentSubView = RoadmapSubView.PYTHON_DEVELOPER,
            selectedLearningPathId = "python-developer"
        )
        if (_uiState.value.pythonTrack == null && _uiState.value.loadingTrackSlug != "python") {
            loadStaticTrack("python")
        }
    }

    fun openJavaDeveloperScreen() {
        _uiState.value = _uiState.value.copy(
            currentSubView = RoadmapSubView.JAVA_DEVELOPER,
            selectedLearningPathId = "java-developer"
        )
        if (_uiState.value.javaTrack == null && _uiState.value.loadingTrackSlug != "java") {
            loadStaticTrack("java")
        }
    }

    fun openMachineLearningScreen() {
        _uiState.value = _uiState.value.copy(
            currentSubView = RoadmapSubView.MACHINE_LEARNING,
            selectedLearningPathId = "machine-learning"
        )
        if (_uiState.value.mlTrack == null && _uiState.value.loadingTrackSlug != "machine-learning") {
            loadStaticTrack("machine-learning")
        }
    }

    fun openSqlScreen() {
        _uiState.value = _uiState.value.copy(
            currentSubView = RoadmapSubView.SQL_ROADMAP,
            selectedLearningPathId = "sql-databases"
        )
        if (_uiState.value.sqlTrack == null && _uiState.value.loadingTrackSlug != "sql") {
            loadStaticTrack("sql")
        }
    }

    // --- Machine Learning Support ---

    fun loadMlProgress() {
        viewModelScope.launch {
            val completed = repository.getCompletedMilestones("machine-learning")
            _uiState.value = _uiState.value.copy(completedMlTopicIds = completed)
        }
    }

    fun calculateMlProgress(): Int {
        val nodes = _uiState.value.mlTrack?.visualNodes.orEmpty()
        val total = nodes.size
        if (total == 0) return 0
        val completedCount = _uiState.value.completedMlTopicIds.count { id ->
            nodes.any { it.id == id }
        }
        return ((completedCount.toFloat() / total.toFloat()) * 100).toInt().coerceIn(0, 100)
    }

    fun setMlCourseTab(tab: String) {
        _uiState.value = _uiState.value.copy(mlCourseTab = tab)
    }

    fun toggleMlTopicCompletion(topicId: String) {
        val current = _uiState.value.completedMlTopicIds
        val updated = if (current.contains(topicId)) current - topicId else current + topicId
        _uiState.value = _uiState.value.copy(completedMlTopicIds = updated)

        viewModelScope.launch {
            repository.toggleMilestoneProgress("machine-learning", topicId)
                .onSuccess { newSet ->
                    _uiState.value = _uiState.value.copy(completedMlTopicIds = newSet)
                }
        }
    }

    // --- SQL Support ---

    fun loadSqlProgress() {
        viewModelScope.launch {
            val completed = repository.getCompletedMilestones("sql-databases")
            _uiState.value = _uiState.value.copy(completedSqlTopicIds = completed)
        }
    }

    fun calculateSqlProgress(): Int {
        val nodes = _uiState.value.sqlTrack?.visualNodes.orEmpty()
        val total = nodes.size
        if (total == 0) return 0
        val completedCount = _uiState.value.completedSqlTopicIds.count { id ->
            nodes.any { it.id == id }
        }
        return ((completedCount.toFloat() / total.toFloat()) * 100).toInt().coerceIn(0, 100)
    }

    fun setSqlCourseTab(tab: String) {
        _uiState.value = _uiState.value.copy(sqlCourseTab = tab)
    }

    fun toggleSqlTopicCompletion(topicId: String) {
        val current = _uiState.value.completedSqlTopicIds
        val updated = if (current.contains(topicId)) current - topicId else current + topicId
        _uiState.value = _uiState.value.copy(completedSqlTopicIds = updated)

        viewModelScope.launch {
            repository.toggleMilestoneProgress("sql-databases", topicId)
                .onSuccess { newSet ->
                    _uiState.value = _uiState.value.copy(completedSqlTopicIds = newSet)
                }
        }
    }

    fun navigateBackInRoadmap(): Boolean {
        val current = _uiState.value.currentSubView
        return when (current) {
            RoadmapSubView.TOPIC_DETAIL -> {
                _uiState.value = _uiState.value.copy(
                    currentSubView = RoadmapSubView.PYTHON_DEVELOPER,
                    selectedTopic = null
                )
                true
            }
            RoadmapSubView.JAVA_DEVELOPER,
            RoadmapSubView.PYTHON_DEVELOPER,
            RoadmapSubView.MACHINE_LEARNING,
            RoadmapSubView.SQL_ROADMAP -> {
                _uiState.value = _uiState.value.copy(
                    currentSubView = RoadmapSubView.CATALOG,
                    selectedLearningPathId = null
                )
                true
            }
            RoadmapSubView.CATALOG -> false
        }
    }
}


