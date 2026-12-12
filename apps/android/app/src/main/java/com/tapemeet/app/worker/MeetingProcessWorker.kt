package com.tapemeet.app.worker

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.network.TapeMeetApiClient
import com.tapemeet.app.data.storage.MarkdownSummaryFormatter
import com.tapemeet.app.data.storage.MeetingRepository
import com.tapemeet.app.data.storage.SecureCredentialStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.TimeUnit

/**
 * Reliable background transcription + AI summary pipeline driven by WorkManager.
 * Survives screen-off and network drops with exponential backoff, writing both
 * `<stem>_companion.json` and `<stem>_summary.md` locally.
 */
class MeetingProcessWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val stem = inputData.getString(KEY_STEM).orEmpty()
        if (stem.isBlank()) return Result.failure()

        val repo = MeetingRepository(applicationContext)
        val creds = SecureCredentialStore(applicationContext)
        val api = TapeMeetApiClient()

        val record = repo.loadRecord(stem) ?: return Result.failure()
        val existingDoc = repo.loadCompanion(stem)
        val config = creds.loadConfig()
        val apiKey = creds.loadApiKey()

        val isLocal = config.mode == com.tapemeet.app.data.model.ConnectionMode.LOCAL_AI
        if (!isLocal && apiKey.isBlank()) {
            repo.updateStatus(stem, MeetingProcessingStatus.FAILED, "请先在「连接」页填写 API Key")
            return Result.failure()
        }

        val audioFile = repo.audioFile(stem, record.audioFileName.ifBlank { "$stem.m4a" })
        if (!audioFile.exists()) {
            repo.updateStatus(stem, MeetingProcessingStatus.FAILED, "找不到本地录音文件")
            return Result.failure()
        }

        return try {
            repo.updateStatus(stem, MeetingProcessingStatus.TRANSCRIBING, null)
            val rawSegments = api.transcribe(config, apiKey, audioFile)
            val segments = com.tapemeet.app.data.quality.TranscriptHygiene.cleanSegments(rawSegments)
            val shares = MarkdownSummaryFormatter.computeSpeakerShares(segments)

            repo.updateStatus(stem, MeetingProcessingStatus.SUMMARIZING, null)
            val highlights = existingDoc?.highlights.orEmpty()
            val templateKey = existingDoc?.state?.templateKey?.takeIf { it.isNotBlank() }
                ?: com.tapemeet.app.data.quality.MeetingTemplate.guessFromTitle(record.title).key
            val rawBoardState = if (config.aiModel.isNotBlank() && segments.isNotEmpty()) {
                runCatching { api.summarize(config, apiKey, record.title, segments, highlights, templateKey) }
                    .getOrElse { com.tapemeet.app.data.model.MeetingBoardState(brief = "转写已完成，AI 总结暂不可用：${it.message}") }
            } else {
                com.tapemeet.app.data.model.MeetingBoardState()
            }
            val evidence = com.tapemeet.app.data.quality.MinutesEvidenceChecker.score(rawBoardState, segments)
            val boardState = rawBoardState.copy(templateKey = templateKey, evidenceScore = evidence)

            val isoFmt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
                timeZone = TimeZone.getTimeZone("UTC")
            }
            val doc = MeetingCompanionDocument(
                title = boardState.topic.ifBlank { record.title },
                app = "TapeMeet Android",
                started = isoFmt.format(Date(record.startedEpochMs)),
                stem = stem,
                live = false,
                state = boardState,
                speakers = shares,
                highlights = highlights,
                segments = segments,
            )
            repo.saveCompanion(doc)
            repo.saveRecord(
                record.copy(
                    title = doc.title,
                    status = MeetingProcessingStatus.DONE,
                    errorMessage = null,
                    brief = boardState.brief,
                    speakerCount = shares.size,
                    todoCount = boardState.todos.size,
                    highlightCount = highlights.size,
                )
            )
            val syncRules = creds.loadOneDriveRules()
            if (syncRules.enabled && syncRules.autoSyncAfterProcess && creds.hasOneDriveToken()) {
                OneDriveSyncWorker.runNow(applicationContext, wifiOnly = syncRules.wifiOnly)
            }
            Result.success()
        } catch (ex: Exception) {
            val msg = ex.message ?: ex.javaClass.simpleName
            repo.updateStatus(stem, MeetingProcessingStatus.FAILED, msg)
            if (runAttemptCount < 2) Result.retry() else Result.failure()
        }
    }

    companion object {
        const val KEY_STEM = "stem"

        fun enqueue(context: Context, stem: String) {
            val req = OneTimeWorkRequestBuilder<MeetingProcessWorker>()
                .setInputData(Data.Builder().putString(KEY_STEM, stem).build())
                .setConstraints(
                    Constraints.Builder()
                        .setRequiredNetworkType(NetworkType.CONNECTED)
                        .build()
                )
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 15, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(context)
                .enqueueUniqueWork("process_$stem", ExistingWorkPolicy.REPLACE, req)
        }
    }
}
