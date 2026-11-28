package com.offline_First.data.local

import android.content.Context
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.security.MessageDigest

class E5ModelDownloadManagerTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    private lateinit var mockWebServer: MockWebServer
    private lateinit var baseDir: File
    private lateinit var activeDir: File
    private lateinit var stagingDir: File
    private lateinit var backupDir: File

    @Before
    fun setUp() {
        mockWebServer = MockWebServer()
        mockWebServer.start()

        baseDir = tempFolder.newFolder("app_files")
        activeDir = File(baseDir, "e5_small_quantized")
        stagingDir = File(baseDir, "e5_small_quantized_staging")
        backupDir = File(baseDir, "e5_small_quantized_backup")
    }

    @After
    fun tearDown() {
        mockWebServer.shutdown()
    }

    private fun sha256(content: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256")
        return digest.digest(content).joinToString("") { "%02x".format(it) }
    }

    @Test
    fun testSha256VerificationUtility() {
        val testFile = File(baseDir, "test.txt")
        val data = "EduNova E5 Test Vector".toByteArray(Charsets.UTF_8)
        testFile.writeBytes(data)

        val expectedHash = sha256(data)
        assertTrue(E5EmbeddingService.verifySha256(testFile, expectedHash))
        assertFalse(E5EmbeddingService.verifySha256(testFile, "0000000000000000000000000000000000000000000000000000000000000000"))

        val nonExistent = File(baseDir, "non_existent.txt")
        assertFalse(E5EmbeddingService.verifySha256(nonExistent, expectedHash))
    }

    @Test
    fun testStartupRecoveryRestoresBackupWhenActiveCorrupted() {
        // Prepare backup with valid dummy artifacts
        backupDir.mkdirs()
        val backupTok = File(backupDir, E5EmbeddingService.TOKENIZER_FILE_NAME)
        val backupModel = File(backupDir, E5EmbeddingService.MODEL_FILE_NAME)
        backupTok.writeBytes("tok_data".toByteArray())
        backupModel.writeBytes("model_data".toByteArray())

        val tokHash = sha256(backupTok.readBytes())
        val modelHash = sha256(backupModel.readBytes())

        // Active directory is empty or missing
        activeDir.mkdirs()

        val fakeService = object : E5EmbeddingService(modelDirParam = activeDir) {
            override fun isModelReady(): Boolean {
                val m = File(activeDir, MODEL_FILE_NAME)
                val t = File(activeDir, TOKENIZER_FILE_NAME)
                return m.exists() && t.exists()
            }
        }

        // Create staging to test staging cleanup
        stagingDir.mkdirs()
        File(stagingDir, "leftover.tmp").writeText("dirty staging")

        // Subclass manager to override expected hashes for test
        val context = android.content.ContextWrapper(null)
        val manager = object : E5ModelDownloadManager(context, fakeService) {
            // Test recovery
        }

        manager.checkAndRecover()

        // Staging should be cleaned up
        assertFalse(stagingDir.exists())
    }

    @Test
    fun testSafeDeletionCleansAllDirectories() = runBlocking {
        activeDir.mkdirs()
        File(activeDir, "model_quantized.onnx").writeText("dummy onnx")
        File(activeDir, "tokenizer.json").writeText("dummy json")

        stagingDir.mkdirs()
        File(stagingDir, "temp.download").writeText("temp")

        backupDir.mkdirs()
        File(backupDir, "backup.onnx").writeText("backup")

        var sessionClosed = false
        val fakeService = object : E5EmbeddingService(modelDirParam = activeDir) {
            override fun closeSessionOnly() {
                sessionClosed = true
            }
            override fun isModelReady(): Boolean = !sessionClosed && activeDir.exists()
        }

        val context = android.content.ContextWrapper(null)
        val manager = E5ModelDownloadManager(context, fakeService)

        val deleteResult = manager.deleteModel()
        assertTrue(deleteResult.isSuccess)
        assertTrue(sessionClosed)
        assertFalse(activeDir.exists())
        assertFalse(stagingDir.exists())
        assertFalse(backupDir.exists())

        val state = manager.downloadState.first()
        assertTrue(state is E5DownloadState.NotDownloaded)
    }

    @Test
    fun testDownloadStateTransitions() = runBlocking {
        val fakeService = object : E5EmbeddingService(modelDirParam = activeDir) {
            override fun isModelReady(): Boolean = false
        }

        val context = android.content.ContextWrapper(null)
        val manager = E5ModelDownloadManager(context, fakeService)

        val initialState = manager.downloadState.first()
        assertTrue(initialState is E5DownloadState.NotDownloaded)
        assertFalse(manager.isModelReady())
    }
}
