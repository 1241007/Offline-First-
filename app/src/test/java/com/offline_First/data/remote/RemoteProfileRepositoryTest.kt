package com.offline_First.data.remote

import com.offline_First.data.SessionManager
import com.offline_First.data.local.InMemoryTokenStorage
import com.offline_First.domain.model.EducationMode
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class RemoteProfileRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var tokenStorage: InMemoryTokenStorage
    private lateinit var sessionManager: SessionManager
    private lateinit var authenticatedApiClient: AuthenticatedApiClient
    private lateinit var baseUrl: String

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        baseUrl = server.url("").toString().removeSuffix("/")
        tokenStorage = InMemoryTokenStorage()
        tokenStorage.saveTokens("test_access_token", "test_refresh_token")
        sessionManager = SessionManager(tokenStorage)
        val publicClient = OkHttpClient.Builder().build()
        authenticatedApiClient = AuthenticatedApiClient(
            tokenStorage = tokenStorage,
            sessionManager = sessionManager,
            publicClient = { publicClient },
            baseUrl = baseUrl
        )
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun getProfile_202_with_retryAfter_retries_and_returns_200_profile() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(202)
                .addHeader("Retry-After", "2")
                .setBody("""{"code":"PROFILE_PROVISIONING","message":"Provisioning","retryAfterSeconds":2}""")
        )
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "fullName": "Neha Verma",
                        "email": "neha@example.com",
                        "mobile": "9998887776",
                        "interests": "Physics",
                        "level": "Class 11",
                        "educationMode": "school",
                        "board": "CBSE",
                        "classGrade": "11",
                        "subject": "Physics",
                        "preferredLanguage": "en"
                    }
                """.trimIndent())
        )

        val delays = mutableListOf<Long>()
        var simulatedClock = 0L
        val repo = RemoteProfileRepository(
            context = null,
            authenticatedApiClient = authenticatedApiClient,
            baseUrl = baseUrl,
            sleepFn = { ms ->
                delays.add(ms)
                simulatedClock += ms
            },
            elapsedTimeProvider = { simulatedClock }
        )

        val result = repo.getUserProfile()
        assertTrue("Expected eventual 200 success after 202 retry", result.isSuccess)
        val profile = result.getOrThrow()!!
        assertEquals("Neha Verma", profile.fullName)
        assertEquals("neha@example.com", profile.email)
        assertEquals(EducationMode.SCHOOL, profile.educationMode)
        assertEquals(listOf(2000L), delays)
        assertEquals(2, server.requestCount)
        assertTrue(repo.provisioningState.value is ProfileFetchState.Ready)
    }

    @Test
    fun getProfile_202_exhausting_retry_budget_fails_with_pending_exception() = runTest {
        repeat(3) {
            server.enqueue(
                MockResponse()
                    .setResponseCode(202)
                    .addHeader("Retry-After", "1")
                    .setBody("""{"code":"PROFILE_PROVISIONING","message":"Still provisioning","retryAfterSeconds":1}""")
            )
        }

        val delays = mutableListOf<Long>()
        var simulatedClock = 0L
        val repo = RemoteProfileRepository(
            context = null,
            authenticatedApiClient = authenticatedApiClient,
            baseUrl = baseUrl,
            maxProvisioningAttempts = 3,
            maxProvisioningElapsedMs = 10_000L,
            sleepFn = { ms ->
                delays.add(ms)
                simulatedClock += ms
            },
            elapsedTimeProvider = { simulatedClock }
        )

        val result = repo.getUserProfile()
        assertTrue("Exhausted 202 budget must fail rather than return empty profile", result.isFailure)
        val err = result.exceptionOrNull()
        assertTrue(err is ProfileProvisioningPendingException)
        assertEquals(1L, (err as ProfileProvisioningPendingException).retryAfterSeconds)
        assertEquals(listOf(1000L, 2000L), delays)
        assertEquals(3, server.requestCount)
        assertNull(repo.currentProfile)
        assertTrue(repo.provisioningState.value is ProfileFetchState.Provisioning)
    }

    @Test
    fun getProfile_direct_200_succeeds_without_retries() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "fullName": "Rohan Nair",
                        "email": "rohan@example.com",
                        "level": "Beginner",
                        "educationMode": "general"
                    }
                """.trimIndent())
        )

        val delays = mutableListOf<Long>()
        val repo = RemoteProfileRepository(
            context = null,
            authenticatedApiClient = authenticatedApiClient,
            baseUrl = baseUrl,
            sleepFn = { delays.add(it) }
        )

        val result = repo.getUserProfile()
        assertTrue(result.isSuccess)
        assertEquals("Rohan Nair", result.getOrThrow()?.fullName)
        assertTrue(delays.isEmpty())
        assertEquals(1, server.requestCount)
    }

    @Test
    fun getProfile_401_and_500_are_non_retryable() = runTest {
        server.enqueue(MockResponse().setResponseCode(401).setBody("Unauthorized"))
        server.enqueue(MockResponse().setResponseCode(401).setBody("Refresh rejected"))
        val delays = mutableListOf<Long>()
        val repo = RemoteProfileRepository(
            context = null,
            authenticatedApiClient = authenticatedApiClient,
            baseUrl = baseUrl,
            sleepFn = { delays.add(it) }
        )

        val res401 = repo.getUserProfile()
        assertTrue(res401.isFailure)
        assertTrue(res401.exceptionOrNull() is ProfileHttpException)
        assertEquals(401, (res401.exceptionOrNull() as ProfileHttpException).statusCode)
        assertTrue(delays.isEmpty())

        server.enqueue(MockResponse().setResponseCode(500).setBody("Internal Server Error"))
        val res500 = repo.getUserProfile()
        assertTrue(res500.isFailure)
        assertTrue(res500.exceptionOrNull() is ProfileHttpException)
        assertEquals(500, (res500.exceptionOrNull() as ProfileHttpException).statusCode)
        assertTrue(delays.isEmpty())
    }

    @Test
    fun getProfile_404_clears_stale_cache_and_rethrows() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""
                    {
                        "fullName": "Cached User",
                        "email": "cached@example.com",
                        "level": "Beginner",
                        "educationMode": "general"
                    }
                """.trimIndent())
        )

        val repo = RemoteProfileRepository(
            context = null,
            authenticatedApiClient = authenticatedApiClient,
            baseUrl = baseUrl,
            sleepFn = {}
        )
        assertTrue(repo.getUserProfile().isSuccess)
        assertEquals("Cached User", repo.currentProfile?.fullName)

        // Deleted profile on server returns 404 -> must clear cached profile and fail loudly
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Profile not found"}"""))
        val deletedRes = repo.getUserProfile()
        assertTrue(deletedRes.isFailure)
        assertTrue(deletedRes.exceptionOrNull() is ProfileHttpException)
        assertEquals(404, (deletedRes.exceptionOrNull() as ProfileHttpException).statusCode)
        assertNull(repo.currentProfile)
        assertNull(repo.provisioningState.value)
    }
}
