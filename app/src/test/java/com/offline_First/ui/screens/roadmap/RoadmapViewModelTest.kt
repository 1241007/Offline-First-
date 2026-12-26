package com.offline_First.ui.screens.roadmap

import com.offline_First.data.SessionManager
import com.offline_First.data.local.InMemoryTokenStorage
import com.offline_First.data.remote.AuthenticatedApiClient
import com.offline_First.data.remote.ChatApiClient
import com.offline_First.data.remote.OnlineRoadmapRepository
import com.offline_First.data.repository.RoadmapRepository
import com.offline_First.domain.model.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class RoadmapViewModelTest {

    private val testDispatcher = StandardTestDispatcher()

    private class FakeCatalogRoadmapRepository(
        var categoriesResponse: List<String> = listOf("Mobile Development", "Data Science", "Cloud Computing"),
        var roadmapsByCall: ((limit: Int?, offset: Int, category: String?) -> Result<List<RoadmapOption>>) = { _, _, _ ->
            Result.success(emptyList())
        },
        var detailById: ((roadmapId: String) -> Result<RoadmapDetail>) = { id ->
            Result.failure(NoSuchElementException("Not found: $id"))
        }
    ) : RoadmapRepository {
        val getRoadmapsCalls = mutableListOf<Triple<Int?, Int, String?>>()
        var getCategoriesCallCount = 0
        val savedIds = mutableSetOf<String>()
        val savedOptions = mutableListOf<RoadmapOption>()

        override suspend fun getRoadmaps(
            limit: Int?,
            offset: Int,
            category: String?
        ): Result<List<RoadmapOption>> {
            getRoadmapsCalls.add(Triple(limit, offset, category))
            return roadmapsByCall(limit, offset, category)
        }

        override suspend fun getCategories(): List<String> {
            getCategoriesCallCount += 1
            return categoriesResponse
        }

        override suspend fun getRoadmapDetail(roadmapId: String): Result<RoadmapDetail> {
            return detailById(roadmapId)
        }

        override suspend fun saveRoadmap(roadmapId: String): Result<Boolean> {
            savedIds.add(roadmapId)
            return Result.success(true)
        }

        override suspend fun unsaveRoadmap(roadmapId: String): Result<Boolean> {
            savedIds.remove(roadmapId)
            return Result.success(true)
        }

        override suspend fun getSavedRoadmaps(): Result<List<RoadmapOption>> {
            return Result.success(savedOptions.filter { savedIds.contains(it.id) })
        }

        override suspend fun validateSubject(subject: String): Result<Pair<Boolean, String>> =
            Result.success(Pair(true, subject))

        override suspend fun startPersonalizedAssessment(domain: String): Result<AssessmentSessionState> =
            Result.failure(UnsupportedOperationException())

        override suspend fun getActiveAssessmentSession(): Result<AssessmentSessionState?> =
            Result.success(null)

        override suspend fun getAssessmentSession(sessionId: String): Result<AssessmentSessionState> =
            Result.failure(UnsupportedOperationException())

        override suspend fun submitAssessmentAnswer(
            sessionId: String,
            answer: String,
            quizSelectedIndex: Int?
        ): Result<AssessmentSessionState> = Result.failure(UnsupportedOperationException())

        override suspend fun correctProfileField(
            sessionId: String,
            field: String,
            value: String
        ): Result<AssessmentSessionState> = Result.failure(UnsupportedOperationException())

        override suspend fun generatePersonalizedRoadmap(sessionId: String): Result<PersonalizedRoadmapDetail> =
            Result.failure(UnsupportedOperationException())

        override suspend fun getMyPersonalizedRoadmaps(limit: Int?, offset: Int): Result<List<PersonalizedRoadmapDetail>> =
            Result.success(emptyList())

        override fun getMyPersonalizedRoadmapsCached(): List<PersonalizedRoadmapDetail> = emptyList()

        override suspend fun getPersonalizedRoadmapDetail(roadmapId: String): Result<PersonalizedRoadmapDetail> =
            Result.failure(UnsupportedOperationException())

        override suspend fun savePersonalizedRoadmap(roadmap: PersonalizedRoadmapDetail): Result<PersonalizedRoadmapDetail> =
            Result.success(roadmap)

        override suspend fun deletePersonalizedRoadmap(roadmapId: String): Result<Unit> = Result.success(Unit)

        override suspend fun renamePersonalizedRoadmap(roadmapId: String, newTitle: String): Result<PersonalizedRoadmapDetail> =
            Result.failure(UnsupportedOperationException())

        override suspend fun getCompletedMilestones(roadmapId: String): Set<String> = emptySet()

        override suspend fun toggleMilestoneProgress(roadmapId: String, milestoneKey: String): Result<Set<String>> =
            Result.success(emptySet())

        override suspend fun syncPendingMilestoneProgress(): Result<Unit> = Result.success(Unit)

        override suspend fun syncPendingRoadmaps(): Result<Unit> = Result.success(Unit)

        override suspend fun getTopicLearningContent(roadmapId: String, topicId: String): Result<TopicLearningContent> =
            Result.failure(UnsupportedOperationException())

        override suspend fun completeTopic(roadmapId: String, topicId: String, quizPassed: Boolean): Result<PersonalizedRoadmapDetail> =
            Result.failure(UnsupportedOperationException())

        override suspend fun generatePersonalizedRoadmap(
            goal: String,
            level: String,
            studyTime: String,
            interest: String
        ): Result<GeneratedRoadmapPreview> = Result.failure(UnsupportedOperationException())
    }

    private fun sampleOption(id: String, title: String, category: String) = RoadmapOption(
        id = id,
        title = title,
        category = category,
        description = "Backend DB roadmap for $title",
        skills = emptyList(),
        level = "Intermediate",
        duration = "6-8 months",
        stages = 4,
        icon = "mobile_development",
        accentTheme = RoadmapAccentTheme.SUCCESS
    )

    @Before
    fun setUp() {
        Dispatchers.setMain(testDispatcher)
    }

    @After
    fun tearDown() {
        ChatApiClient.customBaseUrl = null
        Dispatchers.resetMain()
    }

    @Test
    fun loadsSystemRoadmapsAndCategoriesIntoUiStateWithoutHardcodedFallback() = runTest {
        val dbRoadmaps = listOf(
            sampleOption("rm-1", "Mobile App Developer Roadmap", "Mobile Development"),
            sampleOption("rm-2", "Data Scientist Roadmap", "Data Science"),
            sampleOption("rm-3", "Cloud Engineer Roadmap", "Cloud Computing")
        )
        val repo = FakeCatalogRoadmapRepository(
            roadmapsByCall = { _, _, _ -> Result.success(dbRoadmaps) }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()

        val state = vm.uiState.value
        assertEquals(listOf("Mobile Development", "Data Science", "Cloud Computing"), state.categories)
        assertTrue(state.roadmaps is UiState.Success)
        assertEquals(dbRoadmaps, (state.roadmaps as UiState.Success).data)
        assertFalse(state.hasMore)
        assertEquals(Triple(10, 0, null), repo.getRoadmapsCalls.first())
    }

    @Test
    fun emptyDatabaseReturnsUiStateEmptyWithoutStagingDataFallback() = runTest {
        val repo = FakeCatalogRoadmapRepository(
            categoriesResponse = emptyList(),
            roadmapsByCall = { _, _, _ -> Result.success(emptyList()) }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()

        assertTrue(vm.uiState.value.roadmaps is UiState.Empty)
        assertTrue(vm.uiState.value.categories.isEmpty())
    }

    @Test
    fun selectCategoryFiltersViaRepositoryAndHandlesEmptyCategory() = runTest {
        val allRoadmaps = listOf(
            sampleOption("rm-1", "Mobile App Developer Roadmap", "Mobile Development"),
            sampleOption("rm-2", "Data Scientist Roadmap", "Data Science")
        )
        val repo = FakeCatalogRoadmapRepository(
            roadmapsByCall = { _, _, category ->
                when (category) {
                    null -> Result.success(allRoadmaps)
                    "Mobile Development" -> Result.success(listOf(allRoadmaps[0]))
                    else -> Result.success(emptyList())
                }
            }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()
        assertEquals(2, (vm.uiState.value.roadmaps as UiState.Success).data.size)

        vm.selectCategory("Mobile Development")
        testDispatcher.scheduler.advanceUntilIdle()
        assertEquals("Mobile Development", vm.uiState.value.selectedCategory)
        val filtered = (vm.uiState.value.roadmaps as UiState.Success).data
        assertEquals(1, filtered.size)
        assertEquals("Mobile App Developer Roadmap", filtered[0].title)
        assertEquals(1, repo.getCategoriesCallCount) // Reuses cached categories on category switch

        vm.selectCategory("Cloud Computing")
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.uiState.value.roadmaps is UiState.Empty)
    }

    @Test
    fun loadMoreRoadmapsPaginatesAndDeduplicates() = runTest {
        val page1 = (1..10).map { i -> sampleOption("rm-$i", "Roadmap $i", "Engineering") }
        val page2 = listOf(
            sampleOption("rm-10", "Roadmap 10", "Engineering"), // overlap should deduplicate
            sampleOption("rm-11", "Roadmap 11", "Engineering"),
            sampleOption("rm-12", "Roadmap 12", "Engineering")
        )
        val repo = FakeCatalogRoadmapRepository(
            roadmapsByCall = { _, offset, _ ->
                if (offset == 0) Result.success(page1) else Result.success(page2)
            }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.uiState.value.hasMore)
        assertEquals(10, (vm.uiState.value.roadmaps as UiState.Success).data.size)

        vm.loadMoreRoadmaps()
        testDispatcher.scheduler.advanceUntilIdle()

        val combined = (vm.uiState.value.roadmaps as UiState.Success).data
        assertEquals(12, combined.size)
        assertEquals("rm-12", combined.last().id)
        assertFalse(vm.uiState.value.hasMore)
        assertFalse(vm.uiState.value.isLoadingMore)
        assertEquals(Triple(10, 10, null), repo.getRoadmapsCalls.last())
    }

    @Test
    fun errorStateRecoversOnRetry_andOpenRoadmapDetailLoadsItems_andBookmarkToggles() = runTest {
        var failNext = true
        val option = sampleOption("rm-sys-1", "Cybersecurity Roadmap", "Cybersecurity")
        val detail = RoadmapDetail(
            id = "rm-sys-1",
            title = "Cybersecurity Roadmap",
            category = "Cybersecurity",
            description = "Build security fundamentals",
            level = "Beginner",
            duration = "8-10 months",
            stages = 2,
            icon = "cybersecurity",
            accentTheme = RoadmapAccentTheme.ACCENT,
            items = listOf(
                RoadmapStageItem(
                    id = "st-1",
                    title = "Networking Fundamentals",
                    description = "TCP/IP, DNS, HTTP",
                    skills = listOf("TCP/IP", "DNS"),
                    duration = "2 months"
                ),
                RoadmapStageItem(
                    id = "st-2",
                    title = "Application Security",
                    description = "OWASP Top 10",
                    skills = listOf("OWASP", "TLS"),
                    duration = "2 months"
                )
            )
        )
        val repo = FakeCatalogRoadmapRepository(
            roadmapsByCall = { _, _, _ ->
                if (failNext) Result.failure(RuntimeException("Network timeout"))
                else Result.success(listOf(option))
            },
            detailById = { Result.success(detail) }
        )
        repo.savedOptions.add(option)

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.uiState.value.roadmaps is UiState.Error)

        failNext = false
        vm.loadData()
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.uiState.value.roadmaps is UiState.Success)

        vm.openRoadmapDetail(option)
        testDispatcher.scheduler.advanceUntilIdle()
        assertFalse(vm.uiState.value.isRoadmapDetailLoading)
        assertEquals(2, vm.uiState.value.selectedRoadmapDetail?.items?.size)
        assertEquals("Networking Fundamentals", vm.uiState.value.selectedRoadmapDetail?.items?.first()?.title)

        vm.toggleSaveRoadmap(option.id)
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.uiState.value.savedRoadmapIds.contains(option.id))

        vm.toggleSaveRoadmap(option.id)
        testDispatcher.scheduler.advanceUntilIdle()
        assertFalse(vm.uiState.value.savedRoadmapIds.contains(option.id))

        vm.dismissRoadmapDetail()
        assertNull(vm.uiState.value.selectedRoadmapDetail)
    }

    @Test
    fun roadmapViewModel_withOnlineRoadmapRepository_fetchesLiveDbJsonFromMockServer() = runTest {
        val server = MockWebServer()
        val requestedPaths = mutableListOf<String>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path ?: ""
                requestedPaths.add("${request.method} $path")
                return when {
                    path.startsWith("/api/v1/roadmaps/categories") -> MockResponse()
                        .setResponseCode(200)
                        .setBody("""["Mobile Development","Data Science"]""")
                    path == "/api/v1/roadmaps?limit=10" -> MockResponse()
                        .setResponseCode(200)
                        .setBody("""
                            [
                                {
                                    "id": "8bb87bae-552e-5e9e-9475-d65022e62554",
                                    "title": "Mobile App Developer Roadmap",
                                    "category": "Mobile Development",
                                    "description": "Build Android applications with Kotlin",
                                    "skills": [],
                                    "level": "Intermediate",
                                    "duration": "6-8 months",
                                    "stages": 4,
                                    "icon": "mobile_development",
                                    "accentTheme": "green"
                                }
                            ]
                        """.trimIndent())
                    path == "/api/v1/roadmaps?category=Mobile%20Development&limit=10" ||
                        path == "/api/v1/roadmaps?category=Mobile Development&limit=10" -> MockResponse()
                        .setResponseCode(200)
                        .setBody("""
                            [
                                {
                                    "id": "8bb87bae-552e-5e9e-9475-d65022e62554",
                                    "title": "Mobile App Developer Roadmap",
                                    "category": "Mobile Development",
                                    "description": "Build Android applications with Kotlin",
                                    "skills": [],
                                    "level": "Intermediate",
                                    "duration": "6-8 months",
                                    "stages": 4,
                                    "icon": "mobile_development",
                                    "accentTheme": "green"
                                }
                            ]
                        """.trimIndent())
                    path == "/api/v1/roadmaps/8bb87bae-552e-5e9e-9475-d65022e62554" -> MockResponse()
                        .setResponseCode(200)
                        .setBody("""
                            {
                                "id": "8bb87bae-552e-5e9e-9475-d65022e62554",
                                "title": "Mobile App Developer Roadmap",
                                "category": "Mobile Development",
                                "description": "Build Android applications with Kotlin",
                                "level": "Intermediate",
                                "duration": "6-8 months",
                                "stages": 1,
                                "icon": "mobile_development",
                                "accentTheme": "green",
                                "items": [
                                    {
                                        "id": "stage-1",
                                        "title": "Kotlin Foundations",
                                        "description": "Master Kotlin syntax",
                                        "courseId": null,
                                        "skills": ["Kotlin", "Coroutines"],
                                        "duration": "2 months"
                                    }
                                ]
                            }
                        """.trimIndent())
                    path == "/api/v1/roadmaps/saved" -> MockResponse()
                        .setResponseCode(200)
                        .setBody("[]")
                    path == "/api/v1/roadmaps/personalized/my-roadmaps" -> MockResponse()
                        .setResponseCode(200)
                        .setBody("[]")
                    else -> MockResponse().setResponseCode(200).setBody("[]")
                }
            }
        }
        server.start()
        try {
            val tokenStorage = InMemoryTokenStorage().apply {
                saveTokens("access-123", "refresh-456")
            }
            val apiClient = AuthenticatedApiClient(
                tokenStorage = tokenStorage,
                sessionManager = SessionManager(tokenStorage),
                publicClient = { OkHttpClient.Builder().build() },
                baseUrl = server.url("").toString().removeSuffix("/")
            )
            ChatApiClient.initialize(apiClient.okHttpClient)
            ChatApiClient.customBaseUrl = server.url("").toString().removeSuffix("/")

            val onlineRepo = OnlineRoadmapRepository(
                context = null,
                userIdProvider = { "user-cdn" }
            )
            val vm = RoadmapViewModel(repository = onlineRepo, networkMonitor = null)
            testDispatcher.scheduler.advanceUntilIdle()
            // Allow IO-dispatched OkHttp calls inside OnlineRoadmapRepository to finish cleanly
            runBlocking {
                var attempts = 0
                while (vm.uiState.value.roadmaps is UiState.Loading && attempts < 40) {
                    kotlinx.coroutines.delay(25)
                    testDispatcher.scheduler.advanceUntilIdle()
                    attempts++
                }
            }

            val successList = (vm.uiState.value.roadmaps as UiState.Success).data
            assertEquals(1, successList.size)
            assertEquals("Mobile App Developer Roadmap", successList[0].title)
            assertEquals(listOf("Mobile Development", "Data Science"), vm.uiState.value.categories)

            vm.openRoadmapDetail(successList[0])
            runBlocking {
                var attempts = 0
                while (vm.uiState.value.isRoadmapDetailLoading && attempts < 40) {
                    kotlinx.coroutines.delay(25)
                    testDispatcher.scheduler.advanceUntilIdle()
                    attempts++
                }
            }
            assertEquals(1, vm.uiState.value.selectedRoadmapDetail?.items?.size)
            assertEquals("Kotlin Foundations", vm.uiState.value.selectedRoadmapDetail?.items?.first()?.title)
            assertTrue(requestedPaths.any { it == "GET /api/v1/roadmaps/8bb87bae-552e-5e9e-9475-d65022e62554" })
        } finally {
            server.shutdown()
        }
    }
}
