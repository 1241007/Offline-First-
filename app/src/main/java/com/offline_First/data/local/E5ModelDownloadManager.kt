package com.offline_First.data.local

import android.content.Context
import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import kotlin.coroutines.coroutineContext

private const val TAG = "E5ModelDownloadManager"

/**
 * Download state for the on-device multilingual-e5-small embedding model artifacts.
 */
sealed class E5DownloadState {
    object NotDownloaded : E5DownloadState()
    data class Downloading(
        val progress: Int,
        val stage: String,
        val bytesDownloaded: Long,
        val totalBytes: Long
    ) : E5DownloadState()
    object Ready : E5DownloadState()
    data class Error(val message: String) : E5DownloadState()
}

/**
 * Dedicated download manager for the intfloat/multilingual-e5-small ONNX model and tokenizer.
 *
 * Guarantees:
 * - Dedicated unauthenticated OkHttpClient (never forwards auth headers to Hugging Face).
 * - Shares the exact application-scoped E5EmbeddingService instance.
 * - Minimum 250 MB free disk space check before download.
 * - Incremental SHA-256 verification during download stream.
 * - Crash-safe atomic directory swapping (staging -> active with rollback via backup).
 * - Automatic startup recovery if a crash occurred during previous swap.
 * - Safe model deletion and active ONNX session teardown.
 */
open class E5ModelDownloadManager(
    private val context: Context,
    private val e5EmbeddingService: E5EmbeddingService,
    unauthenticatedClient: OkHttpClient? = null
) {
    private val httpClient: OkHttpClient = unauthenticatedClient ?: OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    val activeDir: File = e5EmbeddingService.modelDir
    val stagingDir: File = File(activeDir.parentFile ?: context.filesDir, "e5_small_quantized_staging")
    val backupDir: File = File(activeDir.parentFile ?: context.filesDir, "e5_small_quantized_backup")

    private val _downloadState = MutableStateFlow<E5DownloadState>(
        if (isModelReady()) E5DownloadState.Ready else E5DownloadState.NotDownloaded
    )
    val downloadState: StateFlow<E5DownloadState> = _downloadState.asStateFlow()

    init {
        checkAndRecover()
    }

    /**
     * Checks if the active directory contains fully verified model and tokenizer files.
     */
    fun isModelReady(): Boolean {
        return e5EmbeddingService.isModelReady()
    }

    /**
     * Startup recovery:
     * 1. Cleans leftover staging directory.
     * 2. If active directory is incomplete/corrupted but backup directory is valid, restores backup.
     * 3. If active directory is valid, deletes leftover backup directory.
     */
    fun checkAndRecover() {
        try {
            if (stagingDir.exists()) {
                stagingDir.deleteRecursively()
            }

            val activeValid = isModelReady()
            val backupModel = File(backupDir, E5EmbeddingService.MODEL_FILE_NAME)
            val backupTok = File(backupDir, E5EmbeddingService.TOKENIZER_FILE_NAME)
            val backupValid = E5EmbeddingService.verifySha256(backupModel, E5EmbeddingService.MODEL_SHA256) &&
                    E5EmbeddingService.verifySha256(backupTok, E5EmbeddingService.TOKENIZER_SHA256)

            if (!activeValid && backupValid) {
                Log.w(TAG, "Active model corrupted or missing. Restoring from verified backup.")
                if (activeDir.exists()) {
                    activeDir.deleteRecursively()
                }
                backupDir.renameTo(activeDir)
            } else if (activeValid && backupDir.exists()) {
                backupDir.deleteRecursively()
            }

            _downloadState.value = if (isModelReady()) E5DownloadState.Ready else E5DownloadState.NotDownloaded
        } catch (e: Throwable) {
            Log.e(TAG, "Error during startup recovery: ${e.message}", e)
        }
    }

    /**
     * Downloads tokenizer.json and model_quantized.onnx into staging, verifies checksums,
     * unloads active session, and atomically swaps directories.
     */
    suspend fun downloadModel(): Result<Unit> = withContext(Dispatchers.IO) {
        val storageRoot = activeDir.parentFile ?: context.filesDir
        val requiredBytes = 250L * 1024L * 1024L // 250 MB
        if (storageRoot.usableSpace < requiredBytes) {
            val err = "Insufficient storage space. At least 250 MB free space required."
            _downloadState.value = E5DownloadState.Error(err)
            return@withContext Result.failure(IllegalStateException(err))
        }

        try {
            _downloadState.value = E5DownloadState.Downloading(
                progress = 0,
                stage = "Preparing download...",
                bytesDownloaded = 0L,
                totalBytes = 129_120_000L // Approx total bytes
            )

            if (stagingDir.exists()) {
                stagingDir.deleteRecursively()
            }
            if (!stagingDir.mkdirs()) {
                throw IllegalStateException("Failed to create staging directory: ${stagingDir.absolutePath}")
            }

            // 1. Download Tokenizer (~16.3 MB)
            val stagingTokenizer = File(stagingDir, E5EmbeddingService.TOKENIZER_FILE_NAME)
            val stagingTokenizerTmp = File(stagingDir, "${E5EmbeddingService.TOKENIZER_FILE_NAME}.tmp")
            downloadArtifact(
                url = E5EmbeddingService.TOKENIZER_URL,
                destination = stagingTokenizerTmp,
                expectedSha256 = E5EmbeddingService.TOKENIZER_SHA256,
                stageLabel = "Downloading tokenizer...",
                progressOffset = 0,
                progressWeight = 0.15f
            )
            if (!stagingTokenizerTmp.renameTo(stagingTokenizer)) {
                throw IllegalStateException("Failed to finalize tokenizer file.")
            }

            // 2. Download Model (~112.8 MB)
            val stagingModel = File(stagingDir, E5EmbeddingService.MODEL_FILE_NAME)
            val stagingModelTmp = File(stagingDir, "${E5EmbeddingService.MODEL_FILE_NAME}.tmp")
            downloadArtifact(
                url = E5EmbeddingService.MODEL_URL,
                destination = stagingModelTmp,
                expectedSha256 = E5EmbeddingService.MODEL_SHA256,
                stageLabel = "Downloading model...",
                progressOffset = 15,
                progressWeight = 0.80f
            )
            if (!stagingModelTmp.renameTo(stagingModel)) {
                throw IllegalStateException("Failed to finalize ONNX model file.")
            }

            // 3. Final Verification in staging
            _downloadState.value = E5DownloadState.Downloading(
                progress = 98,
                stage = "Verifying checksums...",
                bytesDownloaded = 129_120_000L,
                totalBytes = 129_120_000L
            )

            val tokenizerVerified = E5EmbeddingService.verifySha256(stagingTokenizer, E5EmbeddingService.TOKENIZER_SHA256)
            val modelVerified = E5EmbeddingService.verifySha256(stagingModel, E5EmbeddingService.MODEL_SHA256)

            if (!tokenizerVerified || !modelVerified) {
                stagingDir.deleteRecursively()
                throw IllegalStateException("SHA-256 validation failed for downloaded artifacts.")
            }

            // 4. Atomic directory swap
            _downloadState.value = E5DownloadState.Downloading(
                progress = 99,
                stage = "Installing model...",
                bytesDownloaded = 129_120_000L,
                totalBytes = 129_120_000L
            )

            // Safely close active inference session before file operations
            e5EmbeddingService.closeSessionOnly()

            if (backupDir.exists()) {
                backupDir.deleteRecursively()
            }

            val hasActive = activeDir.exists()
            if (hasActive) {
                if (!activeDir.renameTo(backupDir)) {
                    throw IllegalStateException("Could not move existing model to backup directory.")
                }
            }

            if (!stagingDir.renameTo(activeDir)) {
                // Rollback if active move failed
                if (hasActive && backupDir.exists()) {
                    backupDir.renameTo(activeDir)
                }
                throw IllegalStateException("Could not move staged model to active directory.")
            }

            // Successful swap -> remove backup
            if (backupDir.exists()) {
                backupDir.deleteRecursively()
            }

            _downloadState.value = E5DownloadState.Ready
            Log.i(TAG, "Embedding model successfully downloaded, verified, and installed.")
            Result.success(Unit)

        } catch (cancelled: CancellationException) {
            stagingDir.deleteRecursively()
            _downloadState.value = if (isModelReady()) E5DownloadState.Ready else E5DownloadState.NotDownloaded
            throw cancelled
        } catch (e: Throwable) {
            Log.e(TAG, "Model download failed: ${e.message}", e)
            stagingDir.deleteRecursively()
            _downloadState.value = E5DownloadState.Error(
                when (e) {
                    is java.net.UnknownHostException -> "No internet connection. Check connection and retry."
                    is java.net.SocketTimeoutException -> "Download timed out. Check connection and retry."
                    else -> e.message ?: "Download failed."
                }
            )
            Result.failure(e)
        }
    }

    private suspend fun downloadArtifact(
        url: String,
        destination: File,
        expectedSha256: String,
        stageLabel: String,
        progressOffset: Int,
        progressWeight: Float
    ) {
        val jobContext = coroutineContext
        val request = Request.Builder().url(url).build()

        val response = httpClient.newCall(request).execute()
        response.use { res ->
            if (!res.isSuccessful) {
                throw IllegalStateException("Download failed with HTTP ${res.code} from $url")
            }
            val body = res.body ?: throw IllegalStateException("Empty response body from $url")
            val totalBytes = body.contentLength()

            val digest = MessageDigest.getInstance("SHA-256")
            body.byteStream().use { input ->
                FileOutputStream(destination).use { output ->
                    val buffer = ByteArray(64 * 1024)
                    var bytesRead = 0L
                    while (true) {
                        jobContext.ensureActive()
                        val read = input.read(buffer)
                        if (read < 0) break
                        output.write(buffer, 0, read)
                        digest.update(buffer, 0, read)
                        bytesRead += read

                        val stepProgress = if (totalBytes > 0) {
                            (bytesRead.toFloat() / totalBytes.toFloat()) * progressWeight * 100f
                        } else 0f
                        val currentProgress = (progressOffset + stepProgress.toInt()).coerceIn(0, 99)

                        _downloadState.value = E5DownloadState.Downloading(
                            progress = currentProgress,
                            stage = stageLabel,
                            bytesDownloaded = bytesRead,
                            totalBytes = totalBytes
                        )
                    }
                    output.fd.sync()
                }
            }

            val hex = digest.digest().joinToString("") { "%02x".format(it) }
            if (!hex.equals(expectedSha256, ignoreCase = true)) {
                destination.delete()
                throw IllegalStateException("Checksum mismatch for $url. Expected $expectedSha256, got $hex")
            }
        }
    }

    /**
     * Safely deletes the downloaded embedding model and tokenizer.
     */
    suspend fun deleteModel(): Result<Unit> = withContext(Dispatchers.IO) {
        try {
            e5EmbeddingService.closeSessionOnly()
            if (activeDir.exists()) {
                activeDir.deleteRecursively()
            }
            if (stagingDir.exists()) {
                stagingDir.deleteRecursively()
            }
            if (backupDir.exists()) {
                backupDir.deleteRecursively()
            }
            _downloadState.value = E5DownloadState.NotDownloaded
            Log.i(TAG, "Embedding model successfully deleted.")
            Result.success(Unit)
        } catch (e: Throwable) {
            Log.e(TAG, "Failed to delete embedding model: ${e.message}", e)
            Result.failure(e)
        }
    }
}
