package com.offline_First.data.remote

import android.content.Context
import android.content.SharedPreferences
import com.offline_First.data.repository.ProfileRepository
import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.UserProfile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException

class RemoteProfileRepository(
    context: Context? = null,
    private val authenticatedApiClient: AuthenticatedApiClient,
    private val baseUrl: String = ChatApiConfig.BASE_URL,
    private val maxProvisioningAttempts: Int = DEFAULT_MAX_PROVISIONING_ATTEMPTS,
    private val maxProvisioningElapsedMs: Long = DEFAULT_MAX_PROVISIONING_ELAPSED_MS,
    private val sleepFn: suspend (Long) -> Unit = { ms -> delay(ms) },
    private val elapsedTimeProvider: () -> Long = { System.currentTimeMillis() }
) : ProfileRepository {

    private val prefs: SharedPreferences? = context?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    private val _profileState = MutableStateFlow<UserProfile?>(loadCachedProfile())
    override val currentProfile: UserProfile? get() = _profileState.value

    private val _provisioningState = MutableStateFlow<ProfileFetchState?>(
        _profileState.value?.let { ProfileFetchState.Ready(it) }
    )
    val provisioningState: StateFlow<ProfileFetchState?> = _provisioningState.asStateFlow()

    override fun observeUserProfile(): Flow<UserProfile?> = _profileState.asStateFlow()

    private fun loadCachedProfile(): UserProfile? {
        val sp = prefs ?: return null
        val email = sp.getString(KEY_EMAIL, null) ?: return null
        val fullName = sp.getString(KEY_FULL_NAME, "") ?: ""
        val mobile = sp.getString(KEY_MOBILE, "") ?: ""
        val interests = sp.getString(KEY_INTERESTS, "") ?: ""
        val level = sp.getString(KEY_LEVEL, "Beginner") ?: "Beginner"
        val modeStr = sp.getString(KEY_MODE, "general") ?: "general"
        val board = sp.getString(KEY_BOARD, null)
        val classGrade = sp.getString(KEY_CLASS_GRADE, null)
        val subject = sp.getString(KEY_SUBJECT, null)
        val preferredLanguage = sp.getString(KEY_LANGUAGE, "en") ?: "en"
        val educationMode = if (modeStr.equals("school", ignoreCase = true)) {
            EducationMode.SCHOOL
        } else {
            EducationMode.GENERAL
        }
        return UserProfile(
            fullName = fullName,
            email = email,
            mobile = mobile,
            interests = interests,
            level = level,
            educationMode = educationMode,
            board = board,
            classGrade = classGrade,
            subject = subject,
            preferredLanguage = preferredLanguage
        )
    }

    private fun saveCachedProfile(profile: UserProfile) {
        prefs?.edit()
            ?.putString(KEY_FULL_NAME, profile.fullName)
            ?.putString(KEY_EMAIL, profile.email)
            ?.putString(KEY_MOBILE, profile.mobile)
            ?.putString(KEY_INTERESTS, profile.interests)
            ?.putString(KEY_LEVEL, profile.level)
            ?.putString(
                KEY_MODE,
                if (profile.educationMode == EducationMode.SCHOOL) "school" else "general"
            )
            ?.putString(KEY_BOARD, profile.board)
            ?.putString(KEY_CLASS_GRADE, profile.classGrade)
            ?.putString(KEY_SUBJECT, profile.subject)
            ?.putString(KEY_LANGUAGE, profile.preferredLanguage)
            ?.apply()
    }

    fun clearCachedProfile() {
        prefs?.edit()?.clear()?.apply()
        _profileState.value = null
        _provisioningState.value = null
    }

    private sealed class FetchAttemptOutcome {
        data class Success(val profile: UserProfile) : FetchAttemptOutcome()
        data class Pending(val retryAfterSeconds: Long, val message: String) : FetchAttemptOutcome()
    }

    private fun parsePendingInfo(retryHeader: String?, body: String): Pair<Long, String> {
        val dto = body.takeIf { it.isNotBlank() }?.let { raw ->
            runCatching { json.decodeFromString(ProfileProvisioningDto.serializer(), raw) }.getOrNull()
        }
        val rawDelay = retryHeader?.trim()?.toLongOrNull() ?: dto?.retryAfterSeconds ?: 1L
        val clampedDelay = rawDelay.coerceIn(1L, MAX_RETRY_DELAY_SECONDS)
        val message = dto?.message?.takeIf { it.isNotBlank() }
            ?: "Learner profile provisioning in progress."
        return clampedDelay to message
    }

    override suspend fun getUserProfile(): Result<UserProfile?> = withContext(Dispatchers.IO) {
        if (isPendingSync()) {
            val pendingProfile = _profileState.value ?: loadCachedProfile()
            if (pendingProfile != null) {
                runCatching { pushProfileToRemote(pendingProfile) }
            }
        }

        val startedAtMs = elapsedTimeProvider()
        val attemptsBudget = maxProvisioningAttempts.coerceAtLeast(1)

        runCatching {
            var attempt = 1
            while (true) {
                val request = Request.Builder()
                    .url("$baseUrl/api/v1/profile")
                    .get()
                    .build()

                val outcome = authenticatedApiClient.okHttpClient.newCall(request).execute().use { response ->
                    val rawBody = response.body?.string().orEmpty()
                    // Explicit 202 branch MUST precede response.isSuccessful (202 is 2xx in OkHttp)
                    if (response.code == HTTP_ACCEPTED) {
                        val (retrySec, msg) = parsePendingInfo(response.header("Retry-After"), rawBody)
                        FetchAttemptOutcome.Pending(retrySec, msg)
                    } else if (!response.isSuccessful) {
                        throw ProfileHttpException(
                            statusCode = response.code,
                            message = "HTTP ${response.code}: Failed to fetch user profile"
                        )
                    } else {
                        if (rawBody.isBlank()) {
                            throw IOException("Empty profile response body")
                        }
                        val dto = json.decodeFromString(ProfileResponseDto.serializer(), rawBody)
                        val domainProfile = UserProfile(
                            fullName = dto.fullName,
                            email = dto.email,
                            mobile = dto.mobile.orEmpty(),
                            interests = dto.interests.orEmpty(),
                            level = dto.level,
                            educationMode = if (dto.educationMode.equals("school", ignoreCase = true)) {
                                EducationMode.SCHOOL
                            } else {
                                EducationMode.GENERAL
                            },
                            board = dto.board,
                            classGrade = dto.classGrade,
                            subject = dto.subject,
                            preferredLanguage = dto.preferredLanguage ?: "en"
                        )
                        FetchAttemptOutcome.Success(domainProfile)
                    }
                }

                when (outcome) {
                    is FetchAttemptOutcome.Success -> {
                        saveCachedProfile(outcome.profile)
                        markPendingSync(false)
                        _profileState.value = outcome.profile
                        _provisioningState.value = ProfileFetchState.Ready(outcome.profile)
                        return@runCatching outcome.profile
                    }
                    is FetchAttemptOutcome.Pending -> {
                        _provisioningState.value = ProfileFetchState.Provisioning(
                            retryAfterSeconds = outcome.retryAfterSeconds,
                            message = outcome.message
                        )
                        if (attempt >= attemptsBudget) {
                            throw ProfileProvisioningPendingException(
                                retryAfterSeconds = outcome.retryAfterSeconds,
                                message = outcome.message
                            )
                        }
                        val backoffSec = (outcome.retryAfterSeconds * (1L shl (attempt - 1).coerceAtMost(3)))
                            .coerceAtMost(MAX_RETRY_DELAY_SECONDS)
                        val delayMs = backoffSec * 1000L
                        val elapsedMs = elapsedTimeProvider() - startedAtMs
                        if (elapsedMs + delayMs > maxProvisioningElapsedMs) {
                            throw ProfileProvisioningPendingException(
                                retryAfterSeconds = outcome.retryAfterSeconds,
                                message = outcome.message
                            )
                        }
                        sleepFn(delayMs)
                        attempt += 1
                    }
                }
            }
            @Suppress("UNREACHABLE_CODE")
            throw IllegalStateException("Unreachable profile fetch state")
        }.recoverCatching { error ->
            // Do not mask pending provisioning, explicit HTTP auth rejections, or deleted profiles (404)
            if (error is ProfileProvisioningPendingException) {
                throw error
            }
            if (error is ProfileHttpException && error.statusCode in setOf(401, 403, 404)) {
                if (error.statusCode == 404) {
                    clearCachedProfile()
                }
                throw error
            }
            val cached = _profileState.value ?: loadCachedProfile()
            if (cached != null) {
                cached
            } else {
                throw error
            }
        }
    }

    private fun pushProfileToRemote(profile: UserProfile): UserProfile {
        val dto = ProfileUpdateRequestDto(
            fullName = profile.fullName,
            email = profile.email,
            mobile = profile.mobile.ifBlank { null },
            interests = profile.interests.ifBlank { null },
            level = profile.level,
            educationMode = if (profile.educationMode == EducationMode.SCHOOL) "school" else "general",
            board = profile.board,
            classGrade = profile.classGrade,
            subject = profile.subject,
            preferredLanguage = profile.preferredLanguage
        )

        val payload = json.encodeToString(ProfileUpdateRequestDto.serializer(), dto)
        val request = Request.Builder()
            .url("$baseUrl/api/v1/profile")
            .put(payload.toRequestBody("application/json".toMediaType()))
            .build()

        return authenticatedApiClient.okHttpClient.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                val errBody = response.body?.string()
                throw IOException("HTTP ${response.code}: ${errBody ?: "Failed to update profile"}")
            }
            val body = response.body?.string() ?: ""
            val updatedDto = json.decodeFromString(ProfileResponseDto.serializer(), body)

            val updatedProfile = UserProfile(
                fullName = updatedDto.fullName,
                email = updatedDto.email,
                mobile = updatedDto.mobile.orEmpty(),
                interests = updatedDto.interests.orEmpty(),
                level = updatedDto.level,
                educationMode = if (updatedDto.educationMode.equals("school", ignoreCase = true)) {
                    EducationMode.SCHOOL
                } else {
                    EducationMode.GENERAL
                },
                board = updatedDto.board,
                classGrade = updatedDto.classGrade,
                subject = updatedDto.subject,
                preferredLanguage = updatedDto.preferredLanguage ?: "en"
            )
            saveCachedProfile(updatedProfile)
            markPendingSync(false)
            _profileState.value = updatedProfile
            _provisioningState.value = ProfileFetchState.Ready(updatedProfile)
            updatedProfile
        }
    }

    override suspend fun updateUserProfile(profile: UserProfile): Result<Unit> = withContext(Dispatchers.IO) {
        saveCachedProfile(profile)
        _profileState.value = profile

        runCatching {
            pushProfileToRemote(profile)
            Unit
        }.recoverCatching { error ->
            if (error is IOException) {
                markPendingSync(true)
                Unit
            } else {
                throw error
            }
        }
    }

    private fun isPendingSync(): Boolean =
        prefs?.getBoolean(KEY_PENDING_SYNC, false) ?: false

    private fun markPendingSync(pending: Boolean) {
        prefs?.edit()?.putBoolean(KEY_PENDING_SYNC, pending)?.apply()
    }

    companion object {
        private const val HTTP_ACCEPTED = 202
        const val DEFAULT_MAX_PROVISIONING_ATTEMPTS = 4
        const val DEFAULT_MAX_PROVISIONING_ELAPSED_MS = 12_000L
        const val MAX_RETRY_DELAY_SECONDS = 5L
        private const val PREFS_NAME = "edunova_user_profile_cache"
        private const val KEY_FULL_NAME = "profile_full_name"
        private const val KEY_EMAIL = "profile_email"
        private const val KEY_MOBILE = "profile_mobile"
        private const val KEY_INTERESTS = "profile_interests"
        private const val KEY_LEVEL = "profile_level"
        private const val KEY_MODE = "profile_education_mode"
        private const val KEY_BOARD = "profile_board"
        private const val KEY_CLASS_GRADE = "profile_class_grade"
        private const val KEY_SUBJECT = "profile_subject"
        private const val KEY_LANGUAGE = "profile_language"
        private const val KEY_PENDING_SYNC = "profile_pending_sync"
    }
}
