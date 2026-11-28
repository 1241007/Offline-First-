package com.offline_First.data

import android.content.Context
import com.offline_First.data.local.E5EmbeddingService
import com.offline_First.data.local.E5ModelDownloadManager
import com.offline_First.data.local.EncryptedTokenStorage
import com.offline_First.data.local.LocalAIRepository
import com.offline_First.data.local.LocalCourseRepository
import com.offline_First.data.local.LocalLearningRepository
import com.offline_First.data.local.LocalProfileRepository
import com.offline_First.data.local.LocalRoadmapRepository
import com.offline_First.data.local.OfflineSyllabusRepository
import com.offline_First.data.local.SyllabusDatabase
import com.offline_First.data.local.TokenStorage
import com.offline_First.data.remote.AuthApiClient
import com.offline_First.data.remote.AuthenticatedApiClient
import com.offline_First.data.remote.ChatApiClient
import com.offline_First.data.remote.OnlineAIRepository
import com.offline_First.data.remote.OnlineCourseRepository
import com.offline_First.data.remote.OnlineRoadmapRepository
import com.offline_First.data.remote.RemoteSyllabusSyncClient
import com.offline_First.data.remote.SupabaseAuthRepository
import com.offline_First.data.repository.SyllabusSyncRepository
import com.offline_First.BuildConfig
import com.offline_First.data.repository.AIRepository
import com.offline_First.data.repository.AuthRepository
import com.offline_First.data.repository.BackendNotConfiguredRepositories
import com.offline_First.data.repository.CourseRepository
import com.offline_First.data.repository.LearningRepository
import com.offline_First.data.repository.ModeAwareAIRepository
import com.offline_First.data.repository.ProfileRepository
import com.offline_First.data.repository.RemoteAuthRepository
import com.offline_First.data.repository.RoadmapRepository
import java.io.File

object AppContainer {
    val localCourseRepository = LocalCourseRepository()
    val localLearningRepository = LocalLearningRepository()
    val localProfileRepository = LocalProfileRepository()

    private val defaultRepositories = BackendNotConfiguredRepositories()
    private var aiRepoOverride: com.offline_First.data.repository.AIRepository? = null
    private var authRepoOverride: SupabaseAuthRepository? = null

    private var _tokenStorage: TokenStorage? = null
    private var _sessionManager: SessionManager? = null
    private var _authApiClient: AuthApiClient? = null
    private var _authenticatedApiClient: AuthenticatedApiClient? = null
    private var _authRepository: AuthRepository? = null
    private var _profileRepository: ProfileRepository? = null
    private var _learningRepository: LearningRepository? = null
    private var _courseRepository: CourseRepository? = null
    private var _roadmapRepository: RoadmapRepository? = null
    private var _networkMonitor: com.offline_First.data.sync.NetworkMonitor? = null
    private var _syncManager: com.offline_First.data.sync.EduNovaSyncManager? = null
    private var _appContext: Context? = null
    private var _sharedE5Service: E5EmbeddingService? = null
    private var _e5ModelDownloadManager: E5ModelDownloadManager? = null
    private var _syllabusDatabase: SyllabusDatabase? = null
    private var _syllabusSyncRepository: SyllabusSyncRepository? = null

    fun initialize(context: Context) {
        val appContext = context.applicationContext
        _appContext = appContext

        val tokenStorage = EncryptedTokenStorage(appContext)
        val sessionManager = SessionManager(tokenStorage)
        val authApiClient = AuthApiClient()
        val authenticatedApiClient = AuthenticatedApiClient(
            tokenStorage = tokenStorage,
            sessionManager = sessionManager,
            publicClient = { authApiClient.okHttpClient }
        )
        ChatApiClient.initialize(authenticatedApiClient.okHttpClient)
        val networkMonitor = com.offline_First.data.sync.ConnectivityNetworkMonitor(appContext)
        val remoteAuthRepo = RemoteAuthRepository(
            authApiClient = authApiClient,
            authenticatedApiClient = authenticatedApiClient,
            sessionManager = sessionManager,
            tokenStorage = tokenStorage,
            isOnlineProvider = { networkMonitor.isOnline.value }
        )
        val remoteProfileRepo = com.offline_First.data.remote.RemoteProfileRepository(
            context = appContext,
            authenticatedApiClient = authenticatedApiClient
        )
        val remoteLearningRepo = com.offline_First.data.remote.RemoteLearningRepository(
            context = appContext,
            authenticatedApiClient = authenticatedApiClient
        )
        val onlineCourseRepo = OnlineCourseRepository(
            context = appContext,
            localFallback = localCourseRepository,
            userIdProvider = {
                (sessionManager.authState.value as? AuthState.Authenticated)?.userId
                    ?: tokenStorage.getUserIdentity()?.userId
                    ?: "default_user"
            },
            isOnlineProvider = {
                networkMonitor.isOnline.value
            }
        )
        val storageFile = File(appContext.filesDir, "edunova_course_storage.json")
        onlineCourseRepo.bindStorageFile(storageFile)
        localCourseRepository.bindStorageFile(storageFile)

        val onlineRoadmapRepo = OnlineRoadmapRepository(
            context = appContext,
            userIdProvider = {
                (sessionManager.authState.value as? AuthState.Authenticated)?.userId
                    ?: tokenStorage.getUserIdentity()?.userId
                    ?: "default_user"
            },
            tokenProvider = {
                tokenStorage.getAccessToken()
            },
            isOnlineProvider = {
                networkMonitor.isOnline.value
            }
        )

        val syncManager = com.offline_First.data.sync.EduNovaSyncManager(
            context = appContext,
            networkMonitor = networkMonitor,
            sessionManager = sessionManager,
            cacheDb = onlineCourseRepo.cacheDb,
            onlineCourseRepository = onlineCourseRepo,
            onlineRoadmapRepository = onlineRoadmapRepo
        )

        _tokenStorage = tokenStorage
        _sessionManager = sessionManager
        _authApiClient = authApiClient
        _authenticatedApiClient = authenticatedApiClient
        _authRepository = remoteAuthRepo
        _profileRepository = remoteProfileRepo
        _learningRepository = remoteLearningRepo
        _courseRepository = onlineCourseRepo
        _roadmapRepository = onlineRoadmapRepo
        _networkMonitor = networkMonitor
        _syncManager = syncManager

        val localRepository = LocalAIRepository(appContext)
        val onlineRepository = OnlineAIRepository(
            context = appContext,
            delegate = localRepository,
            userIdProvider = {
                (sessionManager.authState.value as? AuthState.Authenticated)?.userId
                    ?: tokenStorage.getUserIdentity()?.userId
                    ?: "default_user"
            },
            offlineSyllabusRepositoryProvider = {
                OfflineSyllabusRepository(appContext, syllabusDatabase)
            },
            e5EmbeddingServiceProvider = { sharedE5Service }
        )
        aiRepoOverride = ModeAwareAIRepository(localRepository, onlineRepository)
        authRepoOverride = SupabaseAuthRepository(
            context.applicationContext,
            BuildConfig.SUPABASE_URL,
            BuildConfig.SUPABASE_ANON_KEY
        )
    }

    val tokenStorage: TokenStorage
        get() = _tokenStorage ?: throw IllegalStateException("AppContainer must be initialized before use")

    val sessionManager: SessionManager
        get() = _sessionManager ?: throw IllegalStateException("AppContainer must be initialized before use")

    val authApiClient: AuthApiClient
        get() = _authApiClient ?: throw IllegalStateException("AppContainer must be initialized before use")

    val authenticatedApiClient: AuthenticatedApiClient
        get() = _authenticatedApiClient ?: throw IllegalStateException("AppContainer must be initialized before use")

    val authRepository: AuthRepository
        get() = _authRepository ?: defaultRepositories

    val aiRepository: AIRepository
        get() = aiRepoOverride ?: defaultRepositories

    val courseRepository: CourseRepository
        get() = _courseRepository ?: OnlineCourseRepository(localFallback = localCourseRepository)

    val onlineCourseRepository: OnlineCourseRepository
        get() = (_courseRepository as? OnlineCourseRepository) ?: OnlineCourseRepository(localFallback = localCourseRepository)

    val learningRepository: LearningRepository
        get() = _learningRepository ?: localLearningRepository

    val profileRepository: ProfileRepository
        get() = _profileRepository ?: localProfileRepository

    val roadmapRepository: RoadmapRepository
        get() = _roadmapRepository ?: OnlineRoadmapRepository()
    val onlineRoadmapRepository: OnlineRoadmapRepository
        get() = (_roadmapRepository as? OnlineRoadmapRepository) ?: OnlineRoadmapRepository()

    val networkMonitor: com.offline_First.data.sync.NetworkMonitor?
        get() = _networkMonitor

    val syncManager: com.offline_First.data.sync.EduNovaSyncManager?
        get() = _syncManager

    val sharedE5Service: E5EmbeddingService
        get() {
            if (_sharedE5Service == null) {
                val ctx = _appContext ?: throw IllegalStateException("AppContainer must be initialized before use")
                synchronized(this) {
                    if (_sharedE5Service == null) {
                        _sharedE5Service = E5EmbeddingService(ctx)
                    }
                }
            }
            return _sharedE5Service!!
        }

    val syllabusDatabase: SyllabusDatabase
        get() {
            if (_syllabusDatabase == null) {
                val ctx = _appContext ?: throw IllegalStateException("AppContainer must be initialized before use")
                synchronized(this) {
                    if (_syllabusDatabase == null) {
                        _syllabusDatabase = SyllabusDatabase(ctx)
                    }
                }
            }
            return _syllabusDatabase!!
        }

    val syllabusSyncRepository: SyllabusSyncRepository
        get() {
            if (_syllabusSyncRepository == null) {
                synchronized(this) {
                    if (_syllabusSyncRepository == null) {
                        val client = RemoteSyllabusSyncClient(authenticatedApiClient)
                        _syllabusSyncRepository = SyllabusSyncRepository(client, syllabusDatabase)
                    }
                }
            }
            return _syllabusSyncRepository!!
        }

    val e5ModelDownloadManager: E5ModelDownloadManager
        get() {
            if (_e5ModelDownloadManager == null) {
                val ctx = _appContext ?: throw IllegalStateException("AppContainer must be initialized before use")
                synchronized(this) {
                    if (_e5ModelDownloadManager == null) {
                        _e5ModelDownloadManager = E5ModelDownloadManager(
                            context = ctx,
                            e5EmbeddingService = sharedE5Service
                        )
                    }
                }
            }
            return _e5ModelDownloadManager!!
        }
}
