package com.offline_First.data.remote

import com.offline_First.data.SessionManager
import com.offline_First.data.local.InMemoryTokenStorage
import com.offline_First.domain.model.*
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

class OnlineRoadmapRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var tokenStorage: InMemoryTokenStorage
    private lateinit var sessionManager: SessionManager
    private lateinit var authenticatedApiClient: AuthenticatedApiClient
    private lateinit var repository: OnlineRoadmapRepository

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        tokenStorage = InMemoryTokenStorage()
        tokenStorage.saveTokens("test_access_token_123", "test_refresh_token_456")
        sessionManager = SessionManager(tokenStorage)

        val publicClient = OkHttpClient.Builder().build()
        authenticatedApiClient = AuthenticatedApiClient(
            tokenStorage = tokenStorage,
            sessionManager = sessionManager,
            publicClient = { publicClient },
            baseUrl = server.url("").toString().removeSuffix("/")
        )

        ChatApiClient.initialize(authenticatedApiClient.okHttpClient)
        ChatApiClient.customBaseUrl = server.url("").toString().removeSuffix("/")

        repository = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" }
        )
    }

    @After
    fun tearDown() {
        ChatApiClient.customBaseUrl = null
        server.shutdown()
    }

    @Test
    fun getRoadmaps_fetchesSuccessfullyFromServer() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    [
                        {
                            "id": "sys-1",
                            "title": "Android Developer",
                            "category": "Mobile",
                            "description": "Master Android and Kotlin",
                            "skills": ["Kotlin", "Compose"],
                            "level": "Intermediate",
                            "duration": "10 weeks",
                            "stages": 4,
                            "icon": "phone",
                            "accentTheme": "primary"
                        }
                    ]
                """.trimIndent())
        )

        val result = repository.getRoadmaps()
        assertTrue(result.isSuccess)
        val list = result.getOrThrow()
        assertEquals(1, list.size)
        assertEquals("Android Developer", list[0].title)
        assertEquals("Mobile", list[0].category)
        assertEquals(listOf("Kotlin", "Compose"), list[0].skills)
    }

    @Test
    fun getCategories_fetchesSuccessfullyFromServer() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""["Mobile", "Web", "AI", "Cloud"]""")
        )

        val categories = repository.getCategories()
        assertEquals(listOf("Mobile", "Web", "AI", "Cloud"), categories)
    }

    @Test
    fun getMyPersonalizedRoadmaps_fetchesSuccessfullyFromServer() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    [
                        {
                            "id": "pers-101",
                            "title": "Custom Android Mastery",
                            "goal": "Build offline-first apps",
                            "category": "Mobile Development",
                            "level": "Advanced",
                            "duration": "6 weeks",
                            "stages": 2,
                            "icon": "school",
                            "accentTheme": "primary",
                            "structure": {
                                "title": "Custom Android Mastery",
                                "goal": "Build offline-first apps",
                                "startingLevel": "Advanced",
                                "category": "Mobile Development",
                                "estimatedDuration": "6 weeks",
                                "weeklyHours": 12.0,
                                "assessmentSummary": {
                                    "strengths": ["Kotlin Coroutines"],
                                    "skillGaps": ["SQLite sync"],
                                    "verifiedEvidence": [],
                                    "selfReportedInformation": [],
                                    "unknowns": []
                                },
                                "phases": [
                                    {
                                        "title": "Phase 1: Local Storage",
                                        "objective": "Build SQLite schema",
                                        "durationWeeks": 3,
                                        "topics": ["SQLiteOpenHelper", "Transactions"],
                                        "activities": ["Build local DB"],
                                        "resources": ["Android Docs"],
                                        "milestones": [
                                            {
                                                "title": "Create SQLite tables",
                                                "completionCriteria": ["Implement migrations"],
                                                "assessment": "Code review",
                                                "passingCriteria": "All queries run cleanly"
                                            }
                                        ],
                                        "recommendedCourseIds": []
                                    }
                                ],
                                "weeklySchedule": [],
                                "assumptions": [],
                                "capstoneProject": "Offline Chat App",
                                "nextAction": "Start Phase 1",
                                "completedMilestones": ["Phase 1_M1"]
                            },
                            "items": [],
                            "createdAt": "2026-10-09T12:00:00Z"
                        }
                    ]
                """.trimIndent())
        )

        val result = repository.getMyPersonalizedRoadmaps()
        assertTrue(result.isSuccess)
        val list = result.getOrThrow()
        assertEquals(1, list.size)
        assertEquals("Custom Android Mastery", list[0].title)
        assertEquals(1, list[0].phases.size)
        assertEquals(listOf("Phase 1_M1"), list[0].completedMilestones)
    }

    @Test
    fun getRoadmapMilestones_and_syncRoadmapMilestones_success() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "roadmapId": "pers-101",
                        "completedMilestones": ["Phase 1_M1"]
                    }
                """.trimIndent())
        )

        val milestonesResp = ChatApiClient.getRoadmapMilestones("pers-101").getOrThrow()
        assertEquals("pers-101", milestonesResp.roadmapId)
        assertEquals(listOf("Phase 1_M1"), milestonesResp.completedMilestones)

        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "roadmapId": "pers-101",
                        "completedMilestones": ["Phase 1_M1", "Phase 1_M2"]
                    }
                """.trimIndent())
        )

        val syncResp = ChatApiClient.syncRoadmapMilestones(
            roadmapId = "pers-101",
            milestoneKey = "Phase 1_M2",
            isCompleted = true
        ).getOrThrow()

        assertEquals("pers-101", syncResp.roadmapId)
        assertEquals(listOf("Phase 1_M1", "Phase 1_M2"), syncResp.completedMilestones)
    }

    @Test
    fun savePersonalizedRoadmap_postsToServerSuccessfully() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(201)
                .setBody("""
                    {
                        "id": "pers-saved-102",
                        "title": "Offline-First Mobile Dev",
                        "goal": "Build robust offline apps",
                        "category": "Mobile Development",
                        "level": "Intermediate",
                        "duration": "8 weeks",
                        "stages": 1,
                        "icon": "school",
                        "accentTheme": "primary",
                        "structure": {
                            "title": "Offline-First Mobile Dev",
                            "goal": "Build robust offline apps",
                            "startingLevel": "Intermediate",
                            "category": "Mobile Development",
                            "estimatedDuration": "8 weeks",
                            "weeklyHours": 10.0,
                            "assessmentSummary": {
                                "strengths": ["Kotlin"],
                                "skillGaps": ["Sync Queue"],
                                "verifiedEvidence": [],
                                "selfReportedInformation": [],
                                "unknowns": []
                            },
                            "phases": [],
                            "weeklySchedule": [],
                            "assumptions": [],
                            "capstoneProject": "Offline App",
                            "nextAction": "Start",
                            "completedMilestones": ["Phase 1_M1"]
                        },
                        "items": [],
                        "createdAt": "2026-10-09T14:00:00Z"
                    }
                """.trimIndent())
        )

        val roadmap = PersonalizedRoadmapDetail(
            id = "pers-saved-102",
            title = "Offline-First Mobile Dev",
            goal = "Build robust offline apps",
            category = "Mobile Development",
            level = "Intermediate",
            duration = "8 weeks",
            stages = 1,
            icon = "school",
            accentTheme = RoadmapAccentTheme.PRIMARY,
            weeklyHours = 10.0,
            phases = emptyList(),
            weeklySchedule = emptyList(),
            assessmentSummary = AssessmentSummary(strengths = listOf("Kotlin"), skillGaps = listOf("Sync Queue")),
            assumptions = emptyList(),
            capstoneProject = "Offline App",
            nextAction = "Start",
            completedMilestones = listOf("Phase 1_M1")
        )

        val result = repository.savePersonalizedRoadmap(roadmap)
        assertTrue(result.isSuccess)
        val saved = result.getOrThrow()
        assertEquals("pers-saved-102", saved.id)
        assertEquals("Offline-First Mobile Dev", saved.title)

        val recorded = server.takeRequest()
        assertEquals("/api/v1/roadmaps/personalized/save", recorded.path)
        assertEquals("POST", recorded.method)
    }

    @Test
    fun savePersonalizedRoadmap_handlesCloudFailureGracefully() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(500)
                .setBody("""{"detail": "Internal Server Error"}""")
        )

        val roadmap = PersonalizedRoadmapDetail(
            id = "pers-local-only-103",
            title = "Local Resilient Roadmap",
            goal = "Survive cloud downtime",
            category = "Mobile",
            level = "Beginner",
            duration = "4 weeks",
            stages = 1,
            icon = "school",
            accentTheme = RoadmapAccentTheme.PRIMARY,
            weeklyHours = 6.0,
            phases = emptyList(),
            weeklySchedule = emptyList(),
            assessmentSummary = AssessmentSummary(),
            assumptions = emptyList(),
            capstoneProject = "",
            nextAction = "",
            completedMilestones = emptyList()
        )

        // Must succeed locally even if server returns 500 error!
        val result = repository.savePersonalizedRoadmap(roadmap)
        assertTrue(result.isSuccess)
        val returned = result.getOrThrow()
        assertEquals("pers-local-only-103", returned.id)
        assertEquals("Local Resilient Roadmap", returned.title)
    }

    @Test
    fun generatePersonalizedRoadmapOffline_createsValidRoadmapPreview() = runBlocking {
        val result = repository.generatePersonalizedRoadmap(
            goal = "Build Android apps",
            level = "Beginner",
            studyTime = "1 hour/day",
            interest = "Android"
        )
        assertTrue(result.isSuccess)
        val preview = result.getOrThrow()
        assertEquals("Build Android apps", preview.goal)
        assertEquals("Beginner", preview.level)
        assertEquals("1 hour/day", preview.studyTime)
        assertEquals(3, preview.stages.size)
    }

    @Test
    fun startPersonalizedAssessment_synthesizesCurrentQuestionAndPhase() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(201)
                .setBody("""
                    {
                        "id": "sess-start-1",
                        "state": "COLLECTING_GOALS",
                        "currentStepId": null,
                        "completedSteps": [],
                        "goal": null,
                        "targetLevel": null,
                        "targetTimeline": null,
                        "weeklyHours": null,
                        "latestMessage": null,
                        "options": ["Option A", "Option B"],
                        "quiz": null,
                        "completenessPercentage": 20,
                        "roadmapId": null,
                        "messages": [
                            {
                                "sender": "mentor",
                                "text": "What is your primary learning goal?",
                                "options": ["Option A", "Option B"],
                                "quiz": null,
                                "stepId": "STEP_GOAL",
                                "timestamp": null
                            }
                        ]
                    }
                """.trimIndent())
        )

        val result = repository.startPersonalizedAssessment()
        assertTrue(result.isSuccess)
        val session = result.getOrThrow()
        assertEquals("sess-start-1", session.id)
        assertEquals(AssessmentPhase.PROFILE_COLLECTION, session.phase)
        assertNotNull(session.currentQuestion)
        assertEquals("What is your primary learning goal?", session.currentQuestion!!.prompt)
        assertEquals(listOf("Option A", "Option B"), session.currentQuestion!!.options)
        assertEquals(1, session.questionNumber)
        assertEquals(5, session.totalQuestions)
        assertFalse(session.isComplete)
    }

    @Test
    fun submitAssessmentAnswer_withQuiz_mapsDiagnosticQuizCorrectly() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "id": "sess-start-1",
                        "state": "ASSESSING_SKILLS",
                        "currentStepId": "STAGE_SKILLS",
                        "completedSteps": ["STAGE_GOAL", "STAGE_BASELINE", "STAGE_CONSTRAINTS"],
                        "goal": "Python",
                        "targetLevel": "Beginner",
                        "targetTimeline": "6 months",
                        "weeklyHours": 10.0,
                        "latestMessage": null,
                        "options": [],
                        "quiz": {
                            "question": "What does GIL stand for in CPython?",
                            "options": ["Global Interpreter Lock", "General Interface Layer"],
                            "skillTested": "Python Concurrency",
                            "difficulty": "Intermediate",
                            "selectionRationale": "Assesses knowledge of Python execution model"
                        },
                        "completenessPercentage": 75,
                        "roadmapId": null,
                        "messages": []
                    }
                """.trimIndent())
        )

        val result = repository.submitAssessmentAnswer(
            sessionId = "sess-start-1",
            answer = "Global Interpreter Lock",
            quizSelectedIndex = 0
        )
        assertTrue(result.isSuccess)
        val session = result.getOrThrow()
        assertEquals(AssessmentPhase.DIAGNOSTIC, session.phase)
        assertNotNull(session.currentQuestion)
        assertEquals("What does GIL stand for in CPython?", session.currentQuestion!!.prompt)
        assertEquals(listOf("Global Interpreter Lock", "General Interface Layer"), session.currentQuestion!!.options)
        assertEquals("Python Concurrency", session.currentQuestion!!.topicTag)
        assertEquals(2, session.currentQuestion!!.difficultyLevel)
        assertEquals("Assesses knowledge of Python execution model", session.currentQuestion!!.explanation)
    }

    @Test
    fun saveRoadmap_sendsPostRequest_andReturnsSuccess() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "success": true,
                        "message": "Roadmap saved successfully",
                        "roadmapId": "sys-1",
                        "isSaved": true
                    }
                """.trimIndent())
        )

        val result = repository.saveRoadmap("sys-1")
        assertTrue(result.isSuccess)
        assertTrue(result.getOrThrow())

        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/v1/roadmaps/sys-1/save", request.path)
    }

    @Test
    fun unsaveRoadmap_sendsDeleteRequest_andReturnsSuccess() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "success": true,
                        "message": "Roadmap unsaved successfully",
                        "roadmapId": "sys-1",
                        "isSaved": false
                    }
                """.trimIndent())
        )

        val result = repository.unsaveRoadmap("sys-1")
        assertTrue(result.isSuccess)
        assertTrue(result.getOrThrow())

        val request = server.takeRequest()
        assertEquals("DELETE", request.method)
        assertEquals("/api/v1/roadmaps/sys-1/save", request.path)
    }

    @Test
    fun getSavedRoadmaps_fetchesSuccessfullyFromServer() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    [
                        {
                            "id": "saved-1",
                            "userId": "test-user-123",
                            "roadmapId": "sys-1",
                            "roadmapType": "system",
                            "savedAt": "2026-10-17T03:00:00Z",
                            "title": "Saved Android Developer",
                            "category": "Mobile",
                            "description": "Master Android",
                            "skills": ["Kotlin"],
                            "level": "Intermediate",
                            "duration": "10 weeks",
                            "stages": 4,
                            "icon": "phone",
                            "accentTheme": "primary"
                        }
                    ]
                """.trimIndent())
        )

        val result = repository.getSavedRoadmaps()
        assertTrue(result.isSuccess)
        val savedList = result.getOrThrow()
        assertEquals(1, savedList.size)
        assertEquals("sys-1", savedList[0].id)
        assertEquals("Saved Android Developer", savedList[0].title)

        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("/api/v1/roadmaps/saved", request.path)
    }

    @Test
    fun getRoadmaps_offline_doesNotCallNetwork() = runBlocking {
        val offlineRepo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" },
            isOnlineProvider = { false }
        )

        val result = offlineRepo.getRoadmaps()
        assertTrue(result.isSuccess)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun getSavedRoadmaps_offline_doesNotCallNetwork() = runBlocking {
        val offlineRepo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" },
            isOnlineProvider = { false }
        )

        val result = offlineRepo.getSavedRoadmaps()
        assertTrue(result.isSuccess)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun saveRoadmap_offline_succeedsWithoutCallingNetwork() = runBlocking {
        val offlineRepo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" },
            isOnlineProvider = { false }
        )

        val result = offlineRepo.saveRoadmap("python-developer")
        assertTrue(result.isSuccess)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun enqueueGenerationJobAndEditAnswerAndRecommendations_parseV2Contracts() = runBlocking {
        // 1. Edit answer endpoint
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "id": "sess-1",
                        "state": "ASSESSING_AVAILABILITY",
                        "domain": "Backend Developer",
                        "targetLevel": "Intermediate",
                        "completenessPercentage": 50,
                        "allowFreeText": true,
                        "coveredDimensions": ["goal", "baseline_proficiency"],
                        "missingDimensions": ["availability", "prerequisites"]
                    }
                """.trimIndent())
        )
        val editRes = repository.editAssessmentAnswer("sess-1", dimension = "baseline_proficiency", newAnswer = "Intermediate")
        assertTrue(editRes.isSuccess)
        assertEquals("Intermediate", editRes.getOrThrow().targetLevel)

        // 2. Enqueue 202 job -> COMPLETED poll
        server.enqueue(
            MockResponse()
                .setResponseCode(202)
                .setBody("""
                    {
                        "jobId": "job-v2-1",
                        "sessionId": "sess-1",
                        "idempotencyKey": "idem-1",
                        "status": "QUEUED",
                        "stage": "ANALYZING_CONTEXT",
                        "stageLabel": "Queued",
                        "progressPct": 5,
                        "attemptCount": 0,
                        "maxAttempts": 3,
                        "isRetryable": true
                    }
                """.trimIndent())
        )
        val enqueueRes = repository.enqueueRoadmapGeneration("sess-1", idempotencyKey = "idem-1")
        assertTrue(enqueueRes.isSuccess)
        assertEquals("QUEUED", enqueueRes.getOrThrow().status)

        // 3. Adaptive topic progress + recommendations
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "roadmapId": "rm-v2",
                        "recommendedNextTopics": [
                            {"id": "t2", "title": "PostgreSQL Indexing", "reason": "Unlocked prerequisite completed", "nodeType": "topic", "estimatedHours": 4.0, "classification": "mandatory"}
                        ],
                        "revisionRequiredTopics": [],
                        "weakPrerequisiteTopics": [],
                        "newlyUnlockedBranches": [],
                        "scheduleAdjustment": "On track at 8h/week"
                    }
                """.trimIndent())
        )
        val recRes = repository.updateTopicProgress("rm-v2", "t1", status = "COMPLETED", timeSpentMinutes = 45)
        assertTrue(recRes.isSuccess)
        assertEquals("PostgreSQL Indexing", recRes.getOrThrow().recommendedNextTopics.first().title)
    }

    @Test
    fun enqueueRoadmapGeneration_handlesLegacySynchronousRoadmapResponseWithoutMissingFieldCrash() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(201)
                .setBody("""
                    {
                        "id": "rm-legacy-sync-1",
                        "title": "LLM Evals Roadmap",
                        "goal": "I Have To Create Roadmap For Llm Evals",
                        "category": "AI",
                        "level": "Intermediate",
                        "duration": "6 weeks",
                        "stages": 1,
                        "icon": "school",
                        "accentTheme": "primary",
                        "structure": {
                            "title": "LLM Evals Roadmap",
                            "goal": "LLM Evals",
                            "startingLevel": "Intermediate",
                            "estimatedDuration": "6 weeks",
                            "weeklyHours": 6.0,
                            "phases": [
                                {
                                    "title": "Phase 1: Eval Foundations",
                                    "objective": "Learn eval metrics",
                                    "durationWeeks": 3,
                                    "topics": ["Precision & Recall", "LLM-as-a-Judge"],
                                    "tasks": [
                                        {"id": "eval-1", "title": "Evaluation Harness Setup", "dependencies": []}
                                    ]
                                }
                            ]
                        }
                    }
                """.trimIndent())
        )

        val res = repository.enqueueRoadmapGeneration("sess-legacy-1")
        assertTrue(res.isSuccess)
        val job = res.getOrThrow()
        assertEquals("COMPLETED", job.status)
        assertEquals("rm-legacy-sync-1", job.roadmapId)
        assertNotNull(job.roadmap)
        assertEquals("LLM Evals Roadmap", job.roadmap?.title)
    }

    @Test
    fun startPersonalizedAssessment_propagatesStudentModeEducationContext_andAdaptivePollBackoff() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "id": "sess-stu-1",
                        "state": "DIAGNOSTIC",
                        "domain": "Science",
                        "app_mode": "student",
                        "education_mode": "school",
                        "board": "CBSE",
                        "class_grade": "10",
                        "subject": "Science"
                    }
                """.trimIndent())
        )

        val res = repository.startPersonalizedAssessment(
            domain = "Science",
            goal = "Board Exam Prep",
            level = "Intermediate",
            weeklyHours = 6.0,
            appMode = "student",
            educationMode = "school",
            board = "CBSE",
            classGrade = "10",
            subject = "Science"
        )
        assertTrue(res.isSuccess)
        val req = server.takeRequest()
        val reqBody = req.body.readUtf8()
        assertTrue(reqBody.contains("\"app_mode\":\"student\""))
        assertTrue(reqBody.contains("\"board\":\"CBSE\""))
        assertTrue(reqBody.contains("\"class_grade\":\"10\""))
        assertTrue(reqBody.contains("\"subject\":\"Science\""))

        assertEquals(1500L, repository.adaptivePollDelayMs(0))
        assertEquals(2500L, repository.adaptivePollDelayMs(6))
        assertEquals(4000L, repository.adaptivePollDelayMs(15))
        assertEquals(5000L, repository.adaptivePollDelayMs(30))
    }

    @Test
    fun getRoadmaps_and_getCategories_doNotCacheUnsavedCatalogInSqlite() = runBlocking {
        val testDb = com.offline_First.data.local.InMemoryChatCacheDatabase()
        val repoWithDb = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" },
            cacheDb = testDb
        )

        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    [
                        {
                            "id": "sys-uncached-1",
                            "title": "System Roadmap",
                            "category": "Systems",
                            "description": "CDN only",
                            "skills": ["Linux"],
                            "level": "Beginner",
                            "duration": "4 weeks",
                            "stages": 3,
                            "icon": "code",
                            "accentTheme": "primary"
                        }
                    ]
                """.trimIndent())
        )
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""["Systems", "AI"]""")
        )

        val roadmaps = repoWithDb.getRoadmaps().getOrThrow()
        assertEquals(1, roadmaps.size)
        assertTrue(
            "getRoadmaps() must not persist unsaved system roadmaps into SQLite",
            testDb.getSystemRoadmaps("test-user-123", null).isEmpty()
        )

        val categories = repoWithDb.getCategories()
        assertEquals(listOf("Systems", "AI"), categories)
    }

    @Test
    fun getRoadmapDetail_fetchesFromServerAndMapsItems() = runBlocking {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "id": "8bb87bae-552e-5e9e-9475-d65022e62554",
                        "title": "Mobile App Developer Roadmap",
                        "category": "Mobile Development",
                        "description": "Build Android applications with Kotlin",
                        "level": "Intermediate",
                        "duration": "6-8 months",
                        "stages": 2,
                        "icon": "mobile_development",
                        "accentTheme": "green",
                        "items": [
                            {
                                "id": "item-1",
                                "title": "Kotlin Foundations",
                                "description": "Master Kotlin syntax",
                                "courseId": null,
                                "skills": ["Kotlin", "OOP"],
                                "duration": "2 months"
                            },
                            {
                                "id": "item-2",
                                "title": "Jetpack Compose",
                                "description": "Modern Android UI",
                                "courseId": "fe8ccf7f-ed5a-50ec-946c-9aaf8ccdfe55",
                                "skills": ["Compose", "Material3"],
                                "duration": "2 months"
                            }
                        ]
                    }
                """.trimIndent())
        )

        val result = repository.getRoadmapDetail("8bb87bae-552e-5e9e-9475-d65022e62554")
        assertTrue(result.isSuccess)
        val detail = result.getOrThrow()
        assertEquals("8bb87bae-552e-5e9e-9475-d65022e62554", detail.id)
        assertEquals("Mobile App Developer Roadmap", detail.title)
        assertEquals(RoadmapAccentTheme.SUCCESS, detail.accentTheme)
        assertEquals(2, detail.items.size)
        assertEquals("Kotlin Foundations", detail.items[0].title)
        assertEquals(listOf("Kotlin", "OOP"), detail.items[0].skills)
        assertEquals("fe8ccf7f-ed5a-50ec-946c-9aaf8ccdfe55", detail.items[1].courseId)

        val req = server.takeRequest()
        assertEquals("GET", req.method)
        assertEquals("/api/v1/roadmaps/8bb87bae-552e-5e9e-9475-d65022e62554", req.path)
    }

    @Test
    fun getRoadmapDetail_offlineRespectsSavedOnly() = runBlocking {
        val testDb = com.offline_First.data.local.InMemoryChatCacheDatabase()
        val offlineRepo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "test-user-123" },
            cacheDb = testDb,
            isOnlineProvider = { false }
        )

        val unsavedRes = offlineRepo.getRoadmapDetail("unsaved-rm-id")
        assertTrue(unsavedRes.isFailure)

        val savedOption = RoadmapOption(
            id = "saved-rm-id",
            title = "Cloud Engineer Roadmap",
            category = "Cloud Computing",
            description = "Learn cloud architecture",
            skills = listOf("Containers", "Linux"),
            level = "Intermediate",
            duration = "7-9 months",
            stages = 5,
            icon = "cloud_computing",
            accentTheme = RoadmapAccentTheme.PRIMARY
        )
        testDb.upsertSystemRoadmaps(listOf(savedOption), "test-user-123")
        testDb.saveRoadmap(
            userId = "test-user-123",
            roadmapId = "saved-rm-id",
            roadmapType = "system",
            downloadStatus = "completed",
            isOfflineReady = true,
            syncStatus = "synced"
        )

        val savedRes = offlineRepo.getRoadmapDetail("saved-rm-id")
        assertTrue(savedRes.isSuccess)
        assertEquals("Cloud Engineer Roadmap", savedRes.getOrThrow().title)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun getStaticCatalogAndTrack_neverAutomaticallyCacheOffline_untilUserExplicitlySaves() = runBlocking {
        val testDb = com.offline_First.data.local.InMemoryChatCacheDatabase()
        var isOnline = true
        val repo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "user-static" },
            cacheDb = testDb,
            isOnlineProvider = { isOnline }
        )

        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "roleBasedCourses": ["Frontend Development"],
                      "skillBasedCourses": ["Python Programming"],
                      "learningPaths": [],
                      "lessonPacks": [],
                      "projects": []
                    }
                    """.trimIndent()
                )
        )
        val catOnline = repo.getStaticCatalog()
        assertTrue(catOnline.isSuccess)
        assertEquals(listOf("Frontend Development"), catOnline.getOrThrow().roleBasedCourses)

        server.enqueue(
            MockResponse()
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
                      "faqs": [],
                      "projects": []
                    }
                    """.trimIndent()
                )
        )
        val pyOnline = repo.getStaticRoadmap("python")
        assertTrue(pyOnline.isSuccess)
        assertEquals(1, pyOnline.getOrThrow().visualNodes.size)
        // Must NOT auto-cache unsaved static track in SQLite
        assertNull(testDb.getSavedStaticRoadmapPayload("user-static", "python"))

        // Switching offline when unsaved must fail cleanly for both catalog and track
        isOnline = false
        assertTrue(repo.getStaticCatalog().isFailure)
        assertTrue(repo.getStaticRoadmap("python").isFailure)

        // Switching online and explicitly bookmarking persists static payload for offline viewing
        isOnline = true
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"id":"python-developer","title":"Python Programming","category":"Skill-based","description":"Python","level":"All Levels","duration":"12 weeks","stages":1,"icon":"code","accentTheme":"primary","items":[]}""")
        )
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"slug":"python","title":"Python Programming","description":"Python","category":"Skill-based","visualNodes":[{"id":"basics_center","title":"Learn the Basics","section":"Basics","isMajor":true}],"stagingModules":[],"studyModules":[],"webdevNodes":[],"faqs":[],"projects":[]}""")
        )
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"id":"saved-1","userId":"user-static","roadmapId":"python-developer","roadmapType":"system","savedAt":"2026-12-26T00:00:00Z","title":"Python Programming","category":"Skill-based","description":"Python","skills":[],"level":"All Levels","duration":"12 weeks","stages":1,"icon":"code","accentTheme":"primary"}""")
        )
        assertTrue(repo.saveRoadmap("python-developer").isSuccess)

        isOnline = false
        val pyOfflineAfterSave = repo.getStaticRoadmap("python")
        assertTrue(pyOfflineAfterSave.isSuccess)
        assertEquals("basics_center", pyOfflineAfterSave.getOrThrow().visualNodes.first().id)

        // Unsave removes offline static payload cleanly
        assertTrue(repo.unsaveRoadmap("python-developer").isSuccess)
        assertTrue(repo.getStaticRoadmap("python").isFailure)
    }

    @Test
    fun saveAndUnsaveFrontendDevelopment_hitsWebDevelopmentEndpointAndPersistsOffline() = runBlocking {
        val testDb = com.offline_First.data.local.InMemoryChatCacheDatabase()
        var isOnline = true
        val repo = OnlineRoadmapRepository(
            context = null,
            userIdProvider = { "user-webdev" },
            cacheDb = testDb,
            isOnlineProvider = { isOnline }
        )

        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"id":"web-development","title":"Frontend Development","category":"Role-based","description":"Frontend","level":"All Levels","duration":"16 weeks","stages":1,"icon":"web","accentTheme":"primary","items":[]}""")
        )
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"slug":"web-development","title":"Web Development","description":"Web","category":"Role-based","visualNodes":[],"stagingModules":[],"studyModules":[],"webdevNodes":[{"id":"core_internet","label":"Internet","nodeType":"CORE_MILESTONE"}],"faqs":[],"projects":[]}""")
        )
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"id":"saved-web","userId":"user-webdev","roadmapId":"web-development","roadmapType":"system","savedAt":"2026-12-26T00:00:00Z","title":"Frontend Development","category":"Role-based","description":"Frontend","skills":[],"level":"All Levels","duration":"16 weeks","stages":1,"icon":"web","accentTheme":"primary"}""")
        )

        assertTrue(repo.saveRoadmap("Frontend Development").isSuccess)
        val detailReq = server.takeRequest()
        val staticReq = server.takeRequest()
        val saveReq = server.takeRequest()
        assertEquals("/api/v1/roadmaps/web-development", detailReq.path)
        assertEquals("/api/v1/roadmaps/static/web-development", staticReq.path)
        assertEquals("/api/v1/roadmaps/web-development/save", saveReq.path)

        isOnline = false
        assertTrue(repo.isRoadmapSaved("Frontend Development"))
        val offlineTrack = repo.getStaticRoadmap("web-development")
        assertTrue(offlineTrack.isSuccess)
        assertEquals("core_internet", offlineTrack.getOrThrow().webdevNodes.first().id)

        isOnline = true
        server.enqueue(
            MockResponse().setResponseCode(200).setBody("""{"success":true,"message":"unsaved","roadmapId":"web-development","isSaved":false}""")
        )
        assertTrue(repo.unsaveRoadmap("Frontend Development").isSuccess)
        val unsaveReq = server.takeRequest()
        assertEquals("DELETE", unsaveReq.method)
        assertEquals("/api/v1/roadmaps/web-development/save", unsaveReq.path)

        isOnline = false
        assertTrue(repo.getStaticRoadmap("web-development").isFailure)
    }
}

