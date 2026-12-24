package com.offline_First.data.remote

import com.offline_First.domain.model.UserProfile
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.io.IOException

@Serializable
data class ProfileResponseDto(
    @SerialName("fullName") val fullName: String,
    @SerialName("email") val email: String,
    @SerialName("mobile") val mobile: String? = null,
    @SerialName("interests") val interests: String? = null,
    @SerialName("level") val level: String,
    @SerialName("educationMode") val educationMode: String,
    @SerialName("board") val board: String? = null,
    @SerialName("classGrade") val classGrade: String? = null,
    @SerialName("subject") val subject: String? = null,
    @SerialName("preferredLanguage") val preferredLanguage: String? = "en"
)

@Serializable
data class ProfileUpdateRequestDto(
    @SerialName("fullName") val fullName: String,
    @SerialName("email") val email: String,
    @SerialName("mobile") val mobile: String? = null,
    @SerialName("interests") val interests: String? = null,
    @SerialName("level") val level: String,
    @SerialName("educationMode") val educationMode: String,
    @SerialName("board") val board: String? = null,
    @SerialName("classGrade") val classGrade: String? = null,
    @SerialName("subject") val subject: String? = null,
    @SerialName("preferredLanguage") val preferredLanguage: String? = "en"
)

@Serializable
data class ProfileProvisioningDto(
    @SerialName("code") val code: String = "PROFILE_PROVISIONING",
    @SerialName("message") val message: String = "Learner profile provisioning in progress.",
    @SerialName("retryAfterSeconds") val retryAfterSeconds: Long = 1L
)

sealed class ProfileFetchState {
    data class Ready(val profile: UserProfile) : ProfileFetchState()
    data class Provisioning(
        val retryAfterSeconds: Long,
        val message: String
    ) : ProfileFetchState()
}

class ProfileProvisioningPendingException(
    val retryAfterSeconds: Long,
    message: String = "Learner profile provisioning in progress."
) : IOException(message)

class ProfileHttpException(
    val statusCode: Int,
    message: String
) : IOException(message)
