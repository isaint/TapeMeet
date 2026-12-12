package com.tapemeet.app.recording

import android.content.Context
import com.tapemeet.app.data.model.MeetingHighlight
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.model.MeetingRecord
import com.tapemeet.app.data.storage.MeetingRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File

/**
 * Atomic live session sidecar (`<stem>_session.json`) written during recording so highlights,
 * template choice, and recording metadata survive process kill or OS low-memory reclamation
 * (adapted from S1 `MeetingLog` + `RecordingRecovery` for standard Android MediaRecorder `.m4a`).
 */
@Serializable
data class ActiveRecordingSession(
    val stem: String,
    val title: String,
    val audioFileName: String,
    val startedEpochMs: Long,
    val templateKey: String = "general",
    val highlights: List<MeetingHighlight> = emptyList(),
)

object RecordingCrashRecovery {

    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
    private const val SESSION_FILE = "_active_session.json"

    fun sessionFile(context: Context): File = File(context.filesDir, "meetings/$SESSION_FILE")

    @Synchronized
    fun persistActive(context: Context, session: ActiveRecordingSession) {
        val target = sessionFile(context)
        target.parentFile?.mkdirs()
        val tmp = File(target.parentFile, "$SESSION_FILE.tmp")
        runCatching {
            tmp.writeText(json.encodeToString(session), Charsets.UTF_8)
            if (!tmp.renameTo(target)) {
                target.writeText(tmp.readText(Charsets.UTF_8), Charsets.UTF_8)
                tmp.delete()
            }
        }
    }

    @Synchronized
    fun clearActive(context: Context) {
        runCatching { sessionFile(context).delete() }
    }

    /**
     * Called on app launch when no active recording is running.
     * If a previous recording was killed before graceful stop and its audio file is non-empty,
     * rescues the audio + highlights into [MeetingRepository] so zero user recordings are lost.
     */
    suspend fun recoverIfNeeded(
        context: Context,
        repo: MeetingRepository,
        nowMs: Long = System.currentTimeMillis(),
    ): MeetingRecord? = withContext(Dispatchers.IO) {
        val file = sessionFile(context)
        if (!file.isFile) return@withContext null
        val session = runCatching {
            json.decodeFromString<ActiveRecordingSession>(file.readText(Charsets.UTF_8))
        }.getOrNull()
        if (session == null) {
            file.delete()
            return@withContext null
        }

        val audio = repo.audioFile(session.stem, session.audioFileName)
        if (!audio.isFile || audio.length() < 2048L) {
            file.delete()
            return@withContext null
        }

        // Repair unclosed WAV header in-place (O(1), zero heap load) for dual-source captures
        if (audio.name.endsWith(".wav", ignoreCase = true)) {
            DualSourceAudioRecorder.repairWavHeaderIfNeeded(audio)
        }

        // Wait until the file is no longer actively modified (symmetric 5s guard against clock skew)
        val age = kotlin.math.abs(nowMs - audio.lastModified())
        if (age < 5_000L && RecordingSessionBus.state.value.isRecording) {
            return@withContext null
        }

        val existing = repo.loadRecord(session.stem)
        if (existing != null) {
            file.delete()
            return@withContext null
        }

        val estDurationSec = ((audio.lastModified().takeIf { it > session.startedEpochMs } ?: nowMs) - session.startedEpochMs)
            .coerceAtLeast(1000L) / 1000L

        val rescued = MeetingRecord(
            stem = session.stem,
            title = "${session.title}（已恢复）",
            startedEpochMs = session.startedEpochMs,
            durationSeconds = estDurationSec,
            source = "崩溃自动恢复",
            audioFileName = session.audioFileName,
            status = MeetingProcessingStatus.RECORDED,
            highlightCount = session.highlights.size,
        )
        repo.saveRecord(rescued)
        if (session.highlights.isNotEmpty()) {
            repo.saveCompanion(
                com.tapemeet.app.data.model.MeetingCompanionDocument(
                    title = rescued.title,
                    stem = session.stem,
                    highlights = session.highlights,
                    state = com.tapemeet.app.data.model.MeetingBoardState(templateKey = session.templateKey),
                )
            )
        }
        file.delete()
        rescued
    }
}
