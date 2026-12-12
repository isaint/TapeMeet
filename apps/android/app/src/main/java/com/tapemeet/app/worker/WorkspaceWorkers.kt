package com.tapemeet.app.worker

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.tapemeet.app.data.importer.SafRecordingScanner
import com.tapemeet.app.data.model.ConnectionMode
import com.tapemeet.app.data.quicknote.QuickNoteRepository
import com.tapemeet.app.data.schedule.ScheduleAnalytics
import com.tapemeet.app.data.schedule.ScheduleRepository
import com.tapemeet.app.data.storage.MeetingRepository
import com.tapemeet.app.data.storage.SecureCredentialStore
import com.tapemeet.app.data.sync.OneDriveDeviceAuth
import com.tapemeet.app.data.sync.OneDriveGraphClient
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * Periodic / on-demand WorkManager job that scans user-authorized SAF system recording folders,
 * deduplicates via ImportDedupeLedger, matches calendar titles, and enqueues transcription.
 */
class FolderImportWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val creds = SecureCredentialStore(applicationContext)
        val cfg = creds.loadAutoImportConfig()
        if (cfg.folders.isEmpty()) return Result.success()

        val meetingRepo = MeetingRepository(applicationContext)
        val scheduleRepo = ScheduleRepository(applicationContext)
        scheduleRepo.refresh(daysAhead = 2)
        val events = scheduleRepo.events.value
        val scanner = SafRecordingScanner(applicationContext, meetingRepo)

        val now = System.currentTimeMillis()
        val connCfg = creds.loadConfig()
        val canTranscribe = creds.hasApiKey() || connCfg.mode == ConnectionMode.LOCAL_AI
        val updatedFolders = cfg.folders.map { folder ->
            val res = runCatching {
                scanner.scanFolder(
                    folder = folder,
                    titleMatcher = { startMs, durMs ->
                        ScheduleAnalytics.matchRecordingToEvent(startMs, durMs, events)?.title
                    },
                    nowMs = now,
                )
            }.getOrNull()
            if (res != null && folder.autoTranscribe && canTranscribe) {
                for (stem in res.importedStems) {
                    MeetingProcessWorker.enqueue(applicationContext, stem)
                }
            }
            folder.copy(
                lastScanEpochMs = now,
                importedCount = folder.importedCount + (res?.importedStems?.size ?: 0),
            )
        }
        creds.saveAutoImportConfig(cfg.copy(folders = updatedFolders))
        return Result.success()
    }

    companion object {
        private const val UNIQUE_PERIODIC = "tapemeet_saf_folder_import_periodic"
        private const val UNIQUE_NOW = "tapemeet_saf_folder_import_now"

        fun schedule(context: Context, enabled: Boolean, intervalMinutes: Int) {
            val wm = WorkManager.getInstance(context)
            if (!enabled) {
                wm.cancelUniqueWork(UNIQUE_PERIODIC)
                return
            }
            val period = intervalMinutes.coerceIn(15, 360).toLong()
            val req = PeriodicWorkRequestBuilder<FolderImportWorker>(period, TimeUnit.MINUTES)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 5, TimeUnit.MINUTES)
                .build()
            wm.enqueueUniquePeriodicWork(UNIQUE_PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, req)
        }

        fun runNow(context: Context) {
            val req = OneTimeWorkRequestBuilder<FolderImportWorker>().build()
            WorkManager.getInstance(context).enqueueUniqueWork(UNIQUE_NOW, ExistingWorkPolicy.REPLACE, req)
        }
    }
}

/**
 * Uploads TapeMeet Markdown summaries, companion JSON, SRT/VTT subtitles, Quick Notes, and
 * optionally M4A audio into the user's OneDrive AppFolder (`<remoteRoot>/...`) honoring sync rules.
 */
class OneDriveSyncWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val creds = SecureCredentialStore(applicationContext)
        val rules = creds.loadOneDriveRules()
        val refresh = creds.loadOneDriveRefreshToken()
        if (refresh.isBlank()) return Result.success()

        val auth = OneDriveDeviceAuth(clientId = rules.clientId)
        val graph = OneDriveGraphClient(
            tokenProvider = { auth.accessToken(creds.loadOneDriveRefreshToken()) { rotated -> creds.saveOneDriveRefreshToken(rotated) } }
        )

        val meetingRepo = MeetingRepository(applicationContext)
        val noteRepo = QuickNoteRepository(applicationContext)
        meetingRepo.refresh()
        noteRepo.refresh()

        val root = rules.remoteRoot.trim('/').ifBlank { "TapeMeet" }
        var uploaded = 0
        var failed = 0

        try {
            for (rec in meetingRepo.meetings.value) {
                val base = "$root/meetings/${rec.stem}"
                if (rules.syncSummaries) {
                    uploadIfPresent(graph, "$base/${rec.stem}_summary.md", meetingRepo.summaryFile(rec.stem))?.let { if (it) uploaded++ else failed++ }
                    uploadIfPresent(graph, "$base/${rec.stem}_companion.json", meetingRepo.companionFile(rec.stem))?.let { if (it) uploaded++ else failed++ }
                }
                if (rules.syncSubtitles) {
                    uploadIfPresent(graph, "$base/${rec.stem}.srt", meetingRepo.srtFile(rec.stem))?.let { if (it) uploaded++ else failed++ }
                    uploadIfPresent(graph, "$base/${rec.stem}.vtt", meetingRepo.vttFile(rec.stem))?.let { if (it) uploaded++ else failed++ }
                }
                if (rules.syncAudio && rec.audioFileName.isNotBlank()) {
                    uploadIfPresent(graph, "$base/${rec.audioFileName}", meetingRepo.audioFile(rec.stem, rec.audioFileName))?.let { if (it) uploaded++ else failed++ }
                }
            }
            if (rules.syncQuickNotes) {
                for (note in noteRepo.notes.value) {
                    val md = noteRepo.markdownFile(note.id)
                    uploadIfPresent(graph, "$root/quick-notes/${note.id}.md", md)?.let { if (it) uploaded++ else failed++ }
                }
            }
            val summary = if (failed == 0) "已同步 $uploaded 个文件到 OneDrive/$root" else "已同步 $uploaded 个，$failed 个失败"
            creds.saveOneDriveRules(rules.copy(lastSyncEpochMs = System.currentTimeMillis(), lastSyncSummary = summary))
            return Result.success()
        } catch (ex: Exception) {
            creds.saveOneDriveRules(rules.copy(lastSyncSummary = "同步异常：${ex.message ?: ex.javaClass.simpleName}"))
            return if (runAttemptCount < 2) Result.retry() else Result.failure()
        }
    }

    private suspend fun uploadIfPresent(graph: OneDriveGraphClient, remotePath: String, file: File): Boolean? {
        if (!file.isFile || file.length() == 0L) return null
        return runCatching {
            graph.uploadFile(remotePath, file)
            true
        }.getOrDefault(false)
    }

    companion object {
        private const val UNIQUE_PERIODIC = "tapemeet_onedrive_sync_periodic"
        private const val UNIQUE_NOW = "tapemeet_onedrive_sync_now"

        private fun buildConstraints(wifiOnly: Boolean, requiresCharging: Boolean): Constraints =
            Constraints.Builder()
                .setRequiredNetworkType(if (wifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED)
                .setRequiresCharging(requiresCharging)
                .build()

        fun schedule(context: Context, enabled: Boolean, wifiOnly: Boolean, intervalMinutes: Int) {
            val wm = WorkManager.getInstance(context)
            if (!enabled) {
                wm.cancelUniqueWork(UNIQUE_PERIODIC)
                return
            }
            val period = intervalMinutes.coerceIn(15, 720).toLong()
            val req = PeriodicWorkRequestBuilder<OneDriveSyncWorker>(period, TimeUnit.MINUTES)
                .setConstraints(buildConstraints(wifiOnly, requiresCharging = false))
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 5, TimeUnit.MINUTES)
                .build()
            wm.enqueueUniquePeriodicWork(UNIQUE_PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, req)
        }

        fun runNow(context: Context, wifiOnly: Boolean = false) {
            val req = OneTimeWorkRequestBuilder<OneDriveSyncWorker>()
                .setConstraints(buildConstraints(wifiOnly, requiresCharging = false))
                .build()
            WorkManager.getInstance(context).enqueueUniqueWork(UNIQUE_NOW, ExistingWorkPolicy.REPLACE, req)
        }
    }
}
