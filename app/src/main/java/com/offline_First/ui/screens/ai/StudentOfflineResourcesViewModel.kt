package com.offline_First.ui.screens.ai

import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offline_First.data.AppContainer
import com.offline_First.data.local.E5DownloadState
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.E5ModelDownloadManager
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.repository.ProfileRepository
import com.offline_First.data.repository.SyllabusSyncRepository
import com.offline_First.data.repository.SyllabusSyncState
import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.UserProfile
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private const val TAG = "StudentOfflineResources"

enum class SyllabusStatus {
    NOT_DOWNLOADED,
    DOWNLOADING,
    DOWNLOADED,
    UPDATE_AVAILABLE,
    FAILED
}

enum class EmbeddingModelStatus {
    NOT_DOWNLOADED,
    DOWNLOADING,
    READY,
    FAILED
}

data class StudentSyllabusUiState(
    val status: SyllabusStatus = SyllabusStatus.NOT_DOWNLOADED,
    val board: String = "CBSE",
    val classGrade: String = "10",
    val selectedSubject: String = "Science",
    val availableSubjects: List<String> = listOf("Science", "Mathematics", "Social Science", "English"),
    val chunkCount: Int = 0,
    val progress: Float = 0f,
    val statusMessage: String = "",
    val packId: String? = null
)

data class StudentEmbeddingUiState(
    val status: EmbeddingModelStatus = EmbeddingModelStatus.NOT_DOWNLOADED,
    val progress: Int = 0,
    val stage: String = "",
    val statusMessage: String = "",
    val modelId: String = "intfloat/multilingual-e5-small"
)

/**
 * Student-scoped ViewModel managing syllabus curriculum pack and on-device E5 embedding model downloads.
 *
 * Enforces Rule H:
 * - Strictly scoped to student's saved UserProfile (board + standard).
 * - Never downloads all standards (Class 1-12) or background downloads unselected standards.
 * - Subject selection shows only subjects for the student's standard and board.
 * - Preserves installed packs when profile changes.
 * - Lazy initialization: General Mode never initializes E5 or syllabus synchronization.
 */
open class StudentOfflineResourcesViewModel(
    private val profileRepository: ProfileRepository = AppContainer.profileRepository,
    private val syllabusSyncRepositoryProvider: () -> SyllabusSyncRepository = { AppContainer.syllabusSyncRepository },
    private val syllabusDatabaseProvider: () -> SyllabusDatabase = { AppContainer.syllabusDatabase },
    private val e5DownloadManagerProvider: () -> E5ModelDownloadManager = { AppContainer.e5ModelDownloadManager },
    private val e5ServiceProvider: () -> E5EmbeddingService = { AppContainer.sharedE5Service },
    scopeOverride: CoroutineScope? = null
) : ViewModel() {

    private val activeScope: CoroutineScope = scopeOverride ?: viewModelScope
    private val ioDispatcher = if (scopeOverride != null) Dispatchers.Unconfined else Dispatchers.IO

    private val _isStudentMode = MutableStateFlow(false)
    val isStudentMode: StateFlow<Boolean> = _isStudentMode.asStateFlow()

    private val _syllabusUiState = MutableStateFlow(StudentSyllabusUiState())
    val syllabusUiState: StateFlow<StudentSyllabusUiState> = _syllabusUiState.asStateFlow()

    private val _embeddingUiState = MutableStateFlow(StudentEmbeddingUiState())
    val embeddingUiState: StateFlow<StudentEmbeddingUiState> = _embeddingUiState.asStateFlow()

    private var currentProfile: UserProfile? = null

    init {
        observeProfile()
    }

    private fun observeProfile() {
        activeScope.launch {
            try {
                profileRepository.observeUserProfile().collectLatest { profile ->
                    currentProfile = profile
                    val isStudent = profile?.educationMode == EducationMode.SCHOOL
                    _isStudentMode.value = isStudent

                    if (isStudent) {
                        val board = profile?.board?.ifBlank { "CBSE" } ?: "CBSE"
                        val grade = normalizeGrade(profile?.classGrade ?: "10")
                        val defaultSubjects = getDefaultSubjectsForGrade(grade)
                        _syllabusUiState.update { current ->
                            val subjects = if (current.classGrade != grade || current.availableSubjects.isEmpty()) {
                                defaultSubjects
                            } else {
                                current.availableSubjects
                            }
                            val currentSubject = if (subjects.contains(current.selectedSubject)) {
                                current.selectedSubject
                            } else {
                                subjects.firstOrNull() ?: defaultSubjects.first()
                            }
                            current.copy(
                                board = board,
                                classGrade = grade,
                                availableSubjects = subjects,
                                selectedSubject = currentSubject
                            )
                        }
                        fetchAvailableSubjects(board, grade)
                        refreshResources()
                        observeEmbeddingState()
                    }
                }
            } catch (e: Throwable) {
                Log.w(TAG, "Error observing user profile: ${e.message}")
            }
        }
    }

    private fun observeEmbeddingState() {
        activeScope.launch {
            try {
                val manager = e5DownloadManagerProvider()
                manager.downloadState.collectLatest { state ->
                    when (state) {
                        is E5DownloadState.NotDownloaded -> {
                            _embeddingUiState.update {
                                it.copy(
                                    status = EmbeddingModelStatus.NOT_DOWNLOADED,
                                    progress = 0,
                                    stage = "",
                                    statusMessage = "Not downloaded"
                                )
                            }
                        }
                        is E5DownloadState.Downloading -> {
                            _embeddingUiState.update {
                                it.copy(
                                    status = EmbeddingModelStatus.DOWNLOADING,
                                    progress = state.progress,
                                    stage = state.stage,
                                    statusMessage = "${state.progress}% - ${state.stage}"
                                )
                            }
                        }
                        is E5DownloadState.Ready -> {
                            _embeddingUiState.update {
                                it.copy(
                                    status = EmbeddingModelStatus.READY,
                                    progress = 100,
                                    stage = "Ready",
                                    statusMessage = "Downloaded & verified (~129 MB)"
                                )
                            }
                        }
                        is E5DownloadState.Error -> {
                            _embeddingUiState.update {
                                it.copy(
                                    status = EmbeddingModelStatus.FAILED,
                                    statusMessage = state.message
                                )
                            }
                        }
                    }
                }
            } catch (e: Throwable) {
                Log.w(TAG, "Error observing E5 download state: ${e.message}")
            }
        }
    }

    fun selectSubject(subject: String) {
        _syllabusUiState.update { it.copy(selectedSubject = subject) }
        checkLocalPackStatus()
    }

    fun refreshResources() {
        if (!_isStudentMode.value) return
        activeScope.launch {
            val state = _syllabusUiState.value
            fetchAvailableSubjects(state.board, state.classGrade)
            checkLocalPackStatus()
            checkEmbeddingStatus()
        }
    }

    fun fetchAvailableSubjects(board: String, grade: String) {
        activeScope.launch {
            try {
                val syncRepo = syllabusSyncRepositoryProvider()
                val packs = syncRepo.getAvailablePacks()
                val serverSubjects = packs
                    .filter { p ->
                        p.board.equals(board, ignoreCase = true) &&
                        normalizeGrade(p.classGrade) == normalizeGrade(grade)
                    }
                    .map { it.subject }
                    .distinct()

                if (serverSubjects.isNotEmpty()) {
                    _syllabusUiState.update { current ->
                        val selected = if (serverSubjects.contains(current.selectedSubject)) {
                            current.selectedSubject
                        } else {
                            serverSubjects.first()
                        }
                        current.copy(
                            availableSubjects = serverSubjects,
                            selectedSubject = selected
                        )
                    }
                    checkLocalPackStatus()
                }
            } catch (e: Throwable) {
                Log.d(TAG, "Could not fetch dynamic subjects from server: ${e.message}")
            }
        }
    }

    private fun checkLocalPackStatus() {
        if (!_isStudentMode.value) return
        activeScope.launch {
            try {
                val state = _syllabusUiState.value
                val installed = withContext(ioDispatcher) {
                    syllabusDatabaseProvider().getInstalledPack(state.board, state.classGrade, state.selectedSubject)
                }
                if (installed != null) {
                    _syllabusUiState.update {
                        it.copy(
                            status = SyllabusStatus.DOWNLOADED,
                            chunkCount = installed.chunkCount,
                            progress = 1f,
                            packId = installed.packId,
                            statusMessage = "${installed.chunkCount} curriculum chunks ready"
                        )
                    }
                } else {
                    _syllabusUiState.update {
                        it.copy(
                            status = SyllabusStatus.NOT_DOWNLOADED,
                            chunkCount = 0,
                            progress = 0f,
                            packId = null,
                            statusMessage = "Not downloaded"
                        )
                    }
                }
            } catch (e: Throwable) {
                Log.w(TAG, "Error checking pack status: ${e.message}")
            }
        }
    }

    private fun checkEmbeddingStatus() {
        if (!_isStudentMode.value) return
        try {
            val e5 = e5ServiceProvider()
            if (e5.isModelReady()) {
                _embeddingUiState.update {
                    it.copy(
                        status = EmbeddingModelStatus.READY,
                        progress = 100,
                        stage = "Ready",
                        statusMessage = "Downloaded & verified (~129 MB)"
                    )
                }
            }
        } catch (e: Throwable) {
            Log.w(TAG, "Error checking embedding status: ${e.message}")
        }
    }

    fun downloadSyllabus() {
        if (!_isStudentMode.value) return
        val state = _syllabusUiState.value
        if (state.status == SyllabusStatus.DOWNLOADING) return
        activeScope.launch {
            _syllabusUiState.update {
                it.copy(
                    status = SyllabusStatus.DOWNLOADING,
                    progress = 0f,
                    statusMessage = "Starting download..."
                )
            }
            try {
                val syncRepo = syllabusSyncRepositoryProvider()

                // Observe sync progress
                val syncJob = launch {
                    syncRepo.syncState.collectLatest { syncState ->
                        when (syncState) {
                            is SyllabusSyncState.Syncing -> {
                                _syllabusUiState.update {
                                    it.copy(
                                        status = SyllabusStatus.DOWNLOADING,
                                        progress = syncState.progress,
                                        statusMessage = "Downloading: ${syncState.downloadedChunks}/${syncState.totalChunks} chunks"
                                    )
                                }
                            }
                            is SyllabusSyncState.Success -> {
                                _syllabusUiState.update {
                                    it.copy(
                                        status = SyllabusStatus.DOWNLOADED,
                                        progress = 1f,
                                        chunkCount = syncState.totalChunks,
                                        packId = syncState.packId,
                                        statusMessage = "${syncState.totalChunks} curriculum chunks downloaded"
                                    )
                                }
                            }
                            is SyllabusSyncState.Error -> {
                                _syllabusUiState.update {
                                    it.copy(
                                        status = SyllabusStatus.FAILED,
                                        statusMessage = syncState.message
                                    )
                                }
                            }
                            is SyllabusSyncState.IncompatibleModel -> {
                                _syllabusUiState.update {
                                    it.copy(
                                        status = SyllabusStatus.FAILED,
                                        statusMessage = "Incompatible model: ${syncState.message}"
                                    )
                                }
                            }
                            else -> {}
                        }
                    }
                }

                val result = syncRepo.syncCurriculumPack(state.board, state.classGrade, state.selectedSubject)
                syncJob.cancel()

                if (result.isSuccess) {
                    checkLocalPackStatus()
                } else {
                    val err = result.exceptionOrNull()?.message ?: "Syllabus download failed"
                    _syllabusUiState.update {
                        it.copy(
                            status = SyllabusStatus.FAILED,
                            statusMessage = err
                        )
                    }
                }
            } catch (e: Throwable) {
                _syllabusUiState.update {
                    it.copy(
                        status = SyllabusStatus.FAILED,
                        statusMessage = e.message ?: "Download failed"
                    )
                }
            }
        }
    }

    fun deleteSyllabus() {
        if (!_isStudentMode.value) return
        activeScope.launch {
            try {
                val state = _syllabusUiState.value
                val deleted = withContext(ioDispatcher) {
                    val db = syllabusDatabaseProvider()
                    val packId = state.packId ?: db.getInstalledPack(state.board, state.classGrade, state.selectedSubject)?.packId
                    if (packId != null) db.deletePack(packId) else false
                }
                if (deleted) {
                    _syllabusUiState.update {
                        it.copy(
                            status = SyllabusStatus.NOT_DOWNLOADED,
                            chunkCount = 0,
                            progress = 0f,
                            packId = null,
                            statusMessage = "Not downloaded"
                        )
                    }
                }
            } catch (e: Throwable) {
                Log.e(TAG, "Failed to delete syllabus pack: ${e.message}", e)
            }
        }
    }

    fun downloadEmbeddingModel() {
        if (!_isStudentMode.value) return
        activeScope.launch {
            try {
                val manager = e5DownloadManagerProvider()
                val result = manager.downloadModel()
                if (result.isSuccess) {
                    _embeddingUiState.update {
                        it.copy(
                            status = EmbeddingModelStatus.READY,
                            progress = 100,
                            stage = "Ready",
                            statusMessage = "Downloaded & verified (~129 MB)"
                        )
                    }
                }
            } catch (e: Throwable) {
                _embeddingUiState.update {
                    it.copy(
                        status = EmbeddingModelStatus.FAILED,
                        statusMessage = e.message ?: "Model download failed"
                    )
                }
            }
        }
    }

    fun deleteEmbeddingModel() {
        if (!_isStudentMode.value) return
        activeScope.launch {
            try {
                val manager = e5DownloadManagerProvider()
                manager.deleteModel()
                _embeddingUiState.update {
                    it.copy(
                        status = EmbeddingModelStatus.NOT_DOWNLOADED,
                        progress = 0,
                        stage = "",
                        statusMessage = "Not downloaded"
                    )
                }
            } catch (e: Throwable) {
                Log.e(TAG, "Failed to delete embedding model: ${e.message}", e)
            }
        }
    }

    private fun normalizeGrade(grade: String): String {
        val trimmed = grade.trim()
        val digits = trimmed.filter { it.isDigit() }
        return if (digits.isNotEmpty()) digits else trimmed
    }

    companion object {
        fun getDefaultSubjectsForGrade(grade: String): List<String> {
            val gradeNum = grade.filter { it.isDigit() }.toIntOrNull() ?: 10
            return when (gradeNum) {
                11, 12 -> listOf(
                    "Physics",
                    "Chemistry",
                    "Mathematics",
                    "Biology",
                    "Computer Science",
                    "Economics",
                    "Business Studies",
                    "Accountancy"
                )
                else -> listOf("Science", "Mathematics", "Social Science", "English")
            }
        }
    }
}
