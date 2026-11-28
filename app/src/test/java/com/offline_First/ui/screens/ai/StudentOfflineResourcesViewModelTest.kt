package com.offline_First.ui.screens.ai

import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.E5ModelDownloadManager
import com.offline_First.data.local.InstalledPackRecord
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.repository.ProfileRepository
import com.offline_First.domain.model.ChatMessage
import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.UserProfile
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FakeProfileRepository(initialProfile: UserProfile? = null) : ProfileRepository {
    private val _profile = MutableStateFlow(initialProfile)
    override var currentProfile: UserProfile?
        get() = _profile.value
        set(value) {
            _profile.value = value
        }

    override fun observeUserProfile(): Flow<UserProfile?> = _profile.asStateFlow()
    override suspend fun getUserProfile(): Result<UserProfile?> = Result.success(_profile.value)
    override suspend fun updateUserProfile(profile: UserProfile): Result<Unit> {
        _profile.value = profile
        return Result.success(Unit)
    }
}

class StudentOfflineResourcesViewModelTest {

    @Test
    fun testStudentModeDetectionStrictlyViaEducationMode() = runBlocking {
        val studentProfile = UserProfile(
            fullName = "Test Student",
            email = "student@edunova.com",
            mobile = "9876543210",
            interests = "Science",
            level = "Secondary",
            educationMode = EducationMode.SCHOOL,
            board = "CBSE",
            classGrade = "10th"
        )
        val profileRepo = FakeProfileRepository(studentProfile)

        val vm = StudentOfflineResourcesViewModel(
            profileRepository = profileRepo,
            syllabusSyncRepositoryProvider = { throw IllegalStateException("Should not be called in init") },
            syllabusDatabaseProvider = {
                object : SyllabusDatabase(android.content.ContextWrapper(null)) {
                    override fun getInstalledPack(board: String, classGrade: String, subject: String): InstalledPackRecord? = null
                }
            },
            e5DownloadManagerProvider = {
                object : E5ModelDownloadManager(android.content.ContextWrapper(null), E5EmbeddingService(readyOverride = false)) {
                }
            },
            e5ServiceProvider = { E5EmbeddingService(readyOverride = false) },
            scopeOverride = CoroutineScope(Dispatchers.Unconfined)
        )

        assertTrue(vm.isStudentMode.value)
        val syllabusState = vm.syllabusUiState.value
        assertEquals("CBSE", syllabusState.board)
        assertEquals("10", syllabusState.classGrade)
    }

    @Test
    fun testGeneralModeIsolation_NeverCallsStudentServices() = runBlocking {
        val generalProfile = UserProfile(
            fullName = "Test General User",
            email = "general@edunova.com",
            mobile = "9876543211",
            interests = "Technology",
            level = "Graduate",
            educationMode = EducationMode.GENERAL
        )
        val profileRepo = FakeProfileRepository(generalProfile)

        var e5ProviderCalled = false
        var syncProviderCalled = false

        val vm = StudentOfflineResourcesViewModel(
            profileRepository = profileRepo,
            syllabusSyncRepositoryProvider = {
                syncProviderCalled = true
                throw AssertionError("General Mode must never access SyllabusSyncRepository")
            },
            syllabusDatabaseProvider = {
                throw AssertionError("General Mode must never access SyllabusDatabase")
            },
            e5DownloadManagerProvider = {
                e5ProviderCalled = true
                throw AssertionError("General Mode must never access E5ModelDownloadManager")
            },
            e5ServiceProvider = {
                e5ProviderCalled = true
                throw AssertionError("General Mode must never access E5EmbeddingService")
            },
            scopeOverride = CoroutineScope(Dispatchers.Unconfined)
        )

        assertFalse(vm.isStudentMode.value)

        // Calling actions in general mode should immediately return without invoking providers
        vm.downloadSyllabus()
        vm.deleteSyllabus()
        vm.downloadEmbeddingModel()
        vm.deleteEmbeddingModel()

        assertFalse("E5 must not be touched in General Mode", e5ProviderCalled)
        assertFalse("Sync repo must not be touched in General Mode", syncProviderCalled)
    }

    @Test
    fun testRuleH_StandardOnlySyllabusSelectionAndPreservation() = runBlocking {
        val profileRepo = FakeProfileRepository(
            UserProfile(
                fullName = "Aarav",
                email = "aarav@edunova.com",
                mobile = "9876543212",
                interests = "Science",
                level = "Secondary",
                educationMode = EducationMode.SCHOOL,
                board = "CBSE",
                classGrade = "10"
            )
        )

        val installedPacks = mutableMapOf<String, InstalledPackRecord>(
            "cbse_10_science" to InstalledPackRecord(
                packId = "cbse_10_science",
                board = "CBSE",
                classGrade = "10",
                subject = "Science",
                academicYear = "2024-2025",
                corpusVersion = "1.0",
                chunkCount = 145,
                contentHash = "hash123"
            )
        )

        val fakeDb = object : SyllabusDatabase(android.content.ContextWrapper(null)) {
            override fun getInstalledPack(board: String, classGrade: String, subject: String): InstalledPackRecord? {
                return installedPacks.values.firstOrNull {
                    it.board.equals(board, ignoreCase = true) &&
                    it.classGrade.equals(classGrade, ignoreCase = true) &&
                    it.subject.equals(subject, ignoreCase = true)
                }
            }

            override fun deletePack(packId: String): Boolean {
                return installedPacks.remove(packId) != null
            }
        }

        val vm = StudentOfflineResourcesViewModel(
            profileRepository = profileRepo,
            syllabusDatabaseProvider = { fakeDb },
            syllabusSyncRepositoryProvider = { throw UnsupportedOperationException() },
            e5DownloadManagerProvider = {
                object : E5ModelDownloadManager(android.content.ContextWrapper(null), E5EmbeddingService(readyOverride = true)) {
                }
            },
            e5ServiceProvider = { E5EmbeddingService(readyOverride = true) },
            scopeOverride = CoroutineScope(Dispatchers.Unconfined)
        )

        // Should initially find the installed Class 10 Science pack
        vm.selectSubject("Science")
        assertEquals(SyllabusStatus.DOWNLOADED, vm.syllabusUiState.value.status)
        assertEquals(145, vm.syllabusUiState.value.chunkCount)
        assertEquals("cbse_10_science", vm.syllabusUiState.value.packId)

        // Switching subject to Mathematics (not installed)
        vm.selectSubject("Mathematics")
        assertEquals(SyllabusStatus.NOT_DOWNLOADED, vm.syllabusUiState.value.status)
        assertEquals(0, vm.syllabusUiState.value.chunkCount)

        // Deleting Science pack
        vm.selectSubject("Science")
        vm.deleteSyllabus()
        assertEquals(SyllabusStatus.NOT_DOWNLOADED, vm.syllabusUiState.value.status)
        assertFalse(installedPacks.containsKey("cbse_10_science"))
    }

    @Test
    fun testChatMessageActionTypePropagation() {
        val normalMsg = ChatMessage(
            id = "msg1",
            text = "Hello",
            fromUser = true,
            timestamp = 1000L
        )
        assertNull(normalMsg.actionType)

        val missingSyllabusMsg = ChatMessage(
            id = "msg2",
            text = "Curriculum materials not downloaded. Download syllabus pack from Settings.",
            fromUser = false,
            timestamp = 2000L,
            actionType = "DOWNLOAD_SYLLABUS"
        )
        assertEquals("DOWNLOAD_SYLLABUS", missingSyllabusMsg.actionType)
    }

    @Test
    fun testGradeAdaptiveSubjects_Class12SeniorSecondary() = runBlocking {
        val class12Profile = UserProfile(
            fullName = "Senior Student",
            email = "senior@edunova.com",
            mobile = "9876543219",
            interests = "Science",
            level = "Senior Secondary",
            educationMode = EducationMode.SCHOOL,
            board = "CBSE",
            classGrade = "12"
        )
        val profileRepo = FakeProfileRepository(class12Profile)

        val vm = StudentOfflineResourcesViewModel(
            profileRepository = profileRepo,
            syllabusSyncRepositoryProvider = { throw IllegalStateException("Network disabled") },
            syllabusDatabaseProvider = {
                object : SyllabusDatabase(android.content.ContextWrapper(null)) {
                    override fun getInstalledPack(board: String, classGrade: String, subject: String): InstalledPackRecord? = null
                }
            },
            e5DownloadManagerProvider = {
                object : E5ModelDownloadManager(android.content.ContextWrapper(null), E5EmbeddingService(readyOverride = false)) {}
            },
            e5ServiceProvider = { E5EmbeddingService(readyOverride = false) },
            scopeOverride = CoroutineScope(Dispatchers.Unconfined)
        )

        val state = vm.syllabusUiState.value
        assertEquals("CBSE", state.board)
        assertEquals("12", state.classGrade)
        assertTrue("Class 12 must contain Physics", state.availableSubjects.contains("Physics"))
        assertTrue("Class 12 must contain Chemistry", state.availableSubjects.contains("Chemistry"))
        assertTrue("Class 12 must contain Mathematics", state.availableSubjects.contains("Mathematics"))
        assertFalse("Class 12 must not contain generic Science", state.availableSubjects.contains("Science"))
        assertEquals("Physics", state.selectedSubject)
    }

    @Test
    fun testGradeAdaptiveSubjects_Class10Secondary() = runBlocking {
        val class10Profile = UserProfile(
            fullName = "Secondary Student",
            email = "student@edunova.com",
            mobile = "9876543210",
            interests = "Science",
            level = "Secondary",
            educationMode = EducationMode.SCHOOL,
            board = "CBSE",
            classGrade = "10"
        )
        val profileRepo = FakeProfileRepository(class10Profile)

        val vm = StudentOfflineResourcesViewModel(
            profileRepository = profileRepo,
            syllabusSyncRepositoryProvider = { throw IllegalStateException("Network disabled") },
            syllabusDatabaseProvider = {
                object : SyllabusDatabase(android.content.ContextWrapper(null)) {
                    override fun getInstalledPack(board: String, classGrade: String, subject: String): InstalledPackRecord? = null
                }
            },
            e5DownloadManagerProvider = {
                object : E5ModelDownloadManager(android.content.ContextWrapper(null), E5EmbeddingService(readyOverride = false)) {}
            },
            e5ServiceProvider = { E5EmbeddingService(readyOverride = false) },
            scopeOverride = CoroutineScope(Dispatchers.Unconfined)
        )

        val state = vm.syllabusUiState.value
        assertEquals("CBSE", state.board)
        assertEquals("10", state.classGrade)
        assertTrue("Class 10 must contain Science", state.availableSubjects.contains("Science"))
        assertTrue("Class 10 must contain Mathematics", state.availableSubjects.contains("Mathematics"))
        assertEquals("Science", state.selectedSubject)
    }
}
