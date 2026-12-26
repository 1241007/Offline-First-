package com.offline_First.ui.screens.roadmap

import com.offline_First.data.SessionManager
import com.offline_First.data.local.InMemoryChatCacheDatabase
import com.offline_First.data.local.InMemoryTokenStorage
import com.offline_First.data.remote.AuthenticatedApiClient
import com.offline_First.data.remote.ChatApiClient
import com.offline_First.data.remote.OnlineRoadmapRepository
import com.offline_First.data.repository.RoadmapRepository
import com.offline_First.data.staging.JavaRoadmapStagingData
import com.offline_First.data.staging.MLRoadmapStagingData
import com.offline_First.data.staging.PythonRoadmapStagingData
import com.offline_First.data.staging.SqlRoadmapStagingData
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
        var staticCatalogCall: (() -> Result<StaticRoadmapCatalog>) = {
            Result.success(
                StaticRoadmapCatalog(
                    roleBasedCourses = PythonRoadmapStagingData.ROLE_BASED_COURSES,
                    skillBasedCourses = PythonRoadmapStagingData.SKILL_BASED_COURSES,
                    learningPaths = PythonRoadmapStagingData.LEARNING_PATHS,
                    lessonPacks = PythonRoadmapStagingData.LESSON_PACKS,
                    projects = PythonRoadmapStagingData.PROJECTS
                )
            )
        },
        var staticTrackBySlug: ((slug: String) -> Result<StaticRoadmapTrack>) = { slug ->
            when (slug) {
                "python" -> Result.success(
                    StaticRoadmapTrack(
                        slug = "python",
                        title = "Python Programming",
                        visualNodes = PythonRoadmapStagingData.ALL_VISUAL_NODES,
                        stagingModules = PythonRoadmapStagingData.PYTHON_MODULES,
                        faqs = PythonRoadmapStagingData.FAQS,
                        projects = PythonRoadmapStagingData.PROJECTS
                    )
                )
                "java" -> Result.success(
                    StaticRoadmapTrack(
                        slug = "java",
                        title = "Java",
                        visualNodes = JavaRoadmapStagingData.ALL_VISUAL_NODES,
                        faqs = JavaRoadmapStagingData.JAVA_FAQS,
                        projects = JavaRoadmapStagingData.JAVA_PROJECTS
                    )
                )
                "machine-learning" -> Result.success(
                    StaticRoadmapTrack(
                        slug = "machine-learning",
                        title = "Machine Learning",
                        visualNodes = MLRoadmapStagingData.ALL_VISUAL_NODES,
                        faqs = MLRoadmapStagingData.ML_FAQS,
                        projects = MLRoadmapStagingData.ML_PROJECTS
                    )
                )
                "sql" -> Result.success(
                    StaticRoadmapTrack(
                        slug = "sql",
                        title = "SQL",
                        visualNodes = SqlRoadmapStagingData.ALL_VISUAL_NODES,
                        faqs = SqlRoadmapStagingData.SQL_FAQS,
                        projects = SqlRoadmapStagingData.SQL_PROJECTS
                    )
                )
                else -> Result.failure(NoSuchElementException("Unknown track: $slug"))
            }
        }
    ) : RoadmapRepository {
        val getRoadmapsCalls = mutableListOf<Triple<Int?, Int, String?>>()
        var getCategoriesCallCount = 0
        var getStaticCatalogCallCount = 0
        val getStaticTrackCalls = mutableListOf<String>()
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

        override suspend fun getStaticCatalog(): Result<StaticRoadmapCatalog> {
            getStaticCatalogCallCount += 1
            return staticCatalogCall()
        }

        override suspend fun getStaticRoadmap(slug: String): Result<StaticRoadmapTrack> {
            getStaticTrackCalls.add(slug)
            return staticTrackBySlug(slug)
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
            roadmapsByCall = { _, _, _ -> Result.success(emptyList()) },
            staticCatalogCall = { Result.failure(IllegalStateException("Not seeded")) }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()

        assertTrue(vm.uiState.value.roadmaps is UiState.Empty)
        assertTrue(vm.uiState.value.categories.isEmpty())
        assertTrue(vm.uiState.value.roleBasedCourses.isEmpty())
        assertTrue(vm.uiState.value.skillBasedCourses.isEmpty())
        assertNotNull(vm.uiState.value.staticCatalogError)
    }

    @Test
    fun staticCatalogLoadsOriginalTabs_andRecoversOnRetry_andOpensTracksBySlug() = runTest {
        var failCatalog = true
        val repo = FakeCatalogRoadmapRepository(
            staticCatalogCall = {
                if (failCatalog) Result.failure(RuntimeException("Network timeout"))
                else Result.success(
                    StaticRoadmapCatalog(
                        roleBasedCourses = PythonRoadmapStagingData.ROLE_BASED_COURSES,
                        skillBasedCourses = PythonRoadmapStagingData.SKILL_BASED_COURSES,
                        learningPaths = PythonRoadmapStagingData.LEARNING_PATHS,
                        lessonPacks = PythonRoadmapStagingData.LESSON_PACKS,
                        projects = PythonRoadmapStagingData.PROJECTS
                    )
                )
            }
        )

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()
        assertNotNull(vm.uiState.value.staticCatalogError)
        assertTrue(vm.uiState.value.roleBasedCourses.isEmpty())

        failCatalog = false
        vm.loadStaticCatalog()
        testDispatcher.scheduler.advanceUntilIdle()

        val catState = vm.uiState.value
        assertNull(catState.staticCatalogError)
        assertEquals(18, catState.roleBasedCourses.size)
        assertEquals(21, catState.skillBasedCourses.size)
        assertEquals(4, catState.lessonPacks.size)
        assertEquals(6, catState.catalogProjects.size)

        // Open Python Developer screen
        vm.selectCourseByName("Python Programming", "Skill-based")
        testDispatcher.scheduler.advanceUntilIdle()
        assertEquals(RoadmapSubView.PYTHON_DEVELOPER, vm.uiState.value.currentSubView)
        assertEquals(87, vm.uiState.value.pythonTrack?.visualNodes?.size)
        assertTrue(repo.getStaticTrackCalls.contains("python"))

        // Open Java Developer screen
        vm.selectCourseByName("Java", "Skill-based")
        testDispatcher.scheduler.advanceUntilIdle()
        assertEquals(RoadmapSubView.JAVA_DEVELOPER, vm.uiState.value.currentSubView)
        assertEquals(100, vm.uiState.value.javaTrack?.visualNodes?.size)
        assertTrue(repo.getStaticTrackCalls.contains("java"))

        // Unimplemented track opens CourseOverviewDialog cleanly
        vm.selectCourseByName("System Design", "Skill-based")
        assertEquals(Pair("System Design", "Skill-based"), vm.uiState.value.selectedCourseOverview)
    }

    @Test
    fun frontendDevelopmentBookmarkMapsToWebDevelopmentIdAndRestoresSavedAliases() = runTest {
        val repo = FakeCatalogRoadmapRepository()
        repo.savedOptions.add(sampleOption("web-development", "Frontend Development", "Role-based"))

        val vm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()

        assertEquals("web-development", vm.roadmapIdForCourseName("Frontend Development"))
        assertEquals("web-development", vm.roadmapIdForCourseName("Web Development"))

        vm.toggleBookmarkCourse("Frontend Development")
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(repo.savedIds.contains("web-development"))
        assertTrue(vm.uiState.value.savedRoadmapIds.contains("web-development"))
        assertTrue(vm.uiState.value.bookmarkedCourseNames.contains("Frontend Development"))
        assertTrue(vm.uiState.value.bookmarkedCourseNames.contains("Web Development"))

        // Fresh ViewModel loading saved roadmaps from backend populates Frontend Development alias
        val reloadedVm = RoadmapViewModel(repository = repo, networkMonitor = null)
        testDispatcher.scheduler.advanceUntilIdle()
        assertTrue(reloadedVm.uiState.value.bookmarkedCourseNames.contains("Frontend Development"))

        // Unbookmark removes both ID and alias names cleanly
        reloadedVm.toggleBookmarkCourse("Frontend Development")
        testDispatcher.scheduler.advanceUntilIdle()
        assertFalse(repo.savedIds.contains("web-development"))
        assertFalse(reloadedVm.uiState.value.bookmarkedCourseNames.contains("Frontend Development"))
    }

    @Test
    fun roadmapViewModel_withOnlineRoadmapRepository_fetchesStaticCatalogAndTracksFromMockServer() = runTest {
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
                        .setBody("[]")
                    path == "/api/v1/roadmaps/static-catalog" -> MockResponse()
                        .setResponseCode(200)
                        .setBody(
                            """
                            {
                              "roleBasedCourses": ["Frontend Development", "Backend Development"],
                              "skillBasedCourses": ["Python Programming", "Java"],
                              "learningPaths": [],
                              "lessonPacks": [
                                {"id":"p1","title":"Python Core","description":"Core","lessonCount":5,"durationMinutes":30,"category":"Python"}
                              ],
                              "projects": []
                            }
                            """.trimIndent()
                        )
                    path == "/api/v1/roadmaps/static/python" -> MockResponse()
                        .setResponseCode(200)
                        .setBody(
                            """
                            {
                              "slug": "python",
                              "title": "Python Programming",
                              "description": "Python track",
                              "category": "Skill-based",
                              "visualNodes": [{"id":"basics_center","title":"Learn the Basics","section":"Basics","isMajor":true}],
                              "stagingModules": [],
                              "studyModules": [],
                              "webdevNodes": [],
                              "faqs": [{"id":"f1","question":"Why Python?","answer":"Versatile."}],
                              "projects": []
                            }
                            """.trimIndent()
                        )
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

            val testDb = InMemoryChatCacheDatabase()
            val onlineRepo = OnlineRoadmapRepository(
                context = null,
                userIdProvider = { "user-cdn" },
                cacheDb = testDb
            )
            val vm = RoadmapViewModel(repository = onlineRepo, networkMonitor = null)
            runBlocking {
                var attempts = 0
                while (vm.uiState.value.roleBasedCourses.isEmpty() && attempts < 50) {
                    kotlinx.coroutines.delay(25)
                    testDispatcher.scheduler.advanceUntilIdle()
                    attempts++
                }
            }

            assertEquals(listOf("Frontend Development", "Backend Development"), vm.uiState.value.roleBasedCourses)
            assertEquals(listOf("Python Programming", "Java"), vm.uiState.value.skillBasedCourses)
            assertEquals(1, vm.uiState.value.lessonPacks.size)

            vm.openPythonDeveloperScreen()
            runBlocking {
                var attempts = 0
                while (vm.uiState.value.pythonTrack == null && attempts < 50) {
                    kotlinx.coroutines.delay(25)
                    testDispatcher.scheduler.advanceUntilIdle()
                    attempts++
                }
            }

            assertEquals("basics_center", vm.uiState.value.pythonTrack?.visualNodes?.firstOrNull()?.id)
            assertTrue(requestedPaths.any { it == "GET /api/v1/roadmaps/static-catalog" })
            assertTrue(requestedPaths.any { it == "GET /api/v1/roadmaps/static/python" })
            // Zero automatic SQLite caching for unsaved static tracks
            assertNull(testDb.getSavedStaticRoadmapPayload("user-cdn", "python"))
        } finally {
            server.shutdown()
        }
    }
}
