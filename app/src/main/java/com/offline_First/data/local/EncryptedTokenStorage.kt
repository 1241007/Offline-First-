package com.offline_First.data.local

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKeys
import java.io.File

class EncryptedTokenStorage(context: Context) : TokenStorage {

    private val sharedPreferences: SharedPreferences = createSharedPreferencesSafely(context)

    companion object {
        private const val TAG = "EncryptedTokenStorage"
        private const val PREFS_FILENAME = "edunova_encrypted_tokens"
        private const val KEY_ACCESS_TOKEN = "access_token"
        private const val KEY_REFRESH_TOKEN = "refresh_token"
        private const val KEY_USER_ID = "cached_user_id"
        private const val KEY_USER_EMAIL = "cached_user_email"
        private const val KEY_USER_FULL_NAME = "cached_user_full_name"

        private fun createSharedPreferencesSafely(context: Context): SharedPreferences {
            return try {
                val masterKeyAlias = MasterKeys.getOrCreate(MasterKeys.AES256_GCM_SPEC)
                EncryptedSharedPreferences.create(
                    PREFS_FILENAME,
                    masterKeyAlias,
                    context,
                    EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                    EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
                )
            } catch (e: Exception) {
                Log.e(TAG, "EncryptedSharedPreferences creation failed. Re-creating prefs file.", e)
                try {
                    val prefFile = File(context.filesDir.parent, "shared_prefs/$PREFS_FILENAME.xml")
                    if (prefFile.exists()) {
                        prefFile.delete()
                    }
                    val masterKeyAlias = MasterKeys.getOrCreate(MasterKeys.AES256_GCM_SPEC)
                    EncryptedSharedPreferences.create(
                        PREFS_FILENAME,
                        masterKeyAlias,
                        context,
                        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
                    )
                } catch (e2: Exception) {
                    Log.e(TAG, "Fallback to standard SharedPreferences due to KeyStore error", e2)
                    context.getSharedPreferences(PREFS_FILENAME, Context.MODE_PRIVATE)
                }
            }
        }
    }

    override fun saveTokens(accessToken: String, refreshToken: String) {
        runCatching {
            sharedPreferences.edit()
                .putString(KEY_ACCESS_TOKEN, accessToken)
                .putString(KEY_REFRESH_TOKEN, refreshToken)
                .apply()
        }
    }

    override fun getAccessToken(): String? {
        return runCatching { sharedPreferences.getString(KEY_ACCESS_TOKEN, null) }.getOrNull()
    }

    override fun getRefreshToken(): String? {
        return runCatching { sharedPreferences.getString(KEY_REFRESH_TOKEN, null) }.getOrNull()
    }

    override fun clearTokens() {
        runCatching {
            sharedPreferences.edit()
                .remove(KEY_ACCESS_TOKEN)
                .remove(KEY_REFRESH_TOKEN)
                .apply()
        }
    }

    override fun hasTokens(): Boolean {
        return !getAccessToken().isNullOrBlank() && !getRefreshToken().isNullOrBlank()
    }

    override fun saveUserIdentity(userId: String, email: String, fullName: String) {
        runCatching {
            sharedPreferences.edit()
                .putString(KEY_USER_ID, userId)
                .putString(KEY_USER_EMAIL, email)
                .putString(KEY_USER_FULL_NAME, fullName)
                .apply()
        }
    }

    override fun getUserIdentity(): CachedUserIdentity? {
        return runCatching {
            val uid = sharedPreferences.getString(KEY_USER_ID, null) ?: return null
            val email = sharedPreferences.getString(KEY_USER_EMAIL, "") ?: ""
            val fullName = sharedPreferences.getString(KEY_USER_FULL_NAME, "") ?: ""
            CachedUserIdentity(userId = uid, email = email, fullName = fullName)
        }.getOrNull()
    }

    override fun clearUserIdentity() {
        runCatching {
            sharedPreferences.edit()
                .remove(KEY_USER_ID)
                .remove(KEY_USER_EMAIL)
                .remove(KEY_USER_FULL_NAME)
                .apply()
        }
    }
}
