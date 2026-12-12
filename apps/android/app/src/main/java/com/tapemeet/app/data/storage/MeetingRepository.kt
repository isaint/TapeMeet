package com.tapemeet.app.data.storage

import android.content.Context
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.model.MeetingRecord
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Local-first meeting store under `filesDir/meetings/<stem>/`.
 * Keeps audio (`.m4a`), `<stem>_record.json`, `<stem>_companion.json`, and `<stem>_summary.md`
 * in the exact naming layout understood by TapeMeet Windows / macOS.
 */
class MeetingRepository(context: Context) {

    private val meetingsDir = File(context.filesDir, "meetings").apply { mkdirs() }
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true; encodeDefaults = true }

    private val _meetings = MutableStateFlow<List<MeetingRecord>>(emptyList())
    val meetings: StateFlow<List<MeetingRecord>> = _meetings.asStateFlow()

    suspend fun refresh() = withContext(Dispatchers.IO) {
        val loaded = meetingsDir.listFiles()
            ?.filter { it.isDirectory }
            ?.mapNotNull { dir ->
                val recFile = File(dir, "${dir.name}_record.json")
                if (!recFile.exists()) return@mapNotNull null
                runCatching { json.decodeFromString<MeetingRecord>(recFile.readText(Charsets.UTF_8)) }.getOrNull()
            }
            ?.sortedByDescending { it.startedEpochMs }
            ?: emptyList()
        _meetings.value = loaded
    }

    fun newStem(): String {
        val fmt = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US)
        return fmt.format(Date())
    }

    fun meetingDir(stem: String): File = File(meetingsDir, stem).apply { mkdirs() }
    fun audioFile(stem: String, fileName: String = "$stem.m4a"): File = File(meetingDir(stem), fileName)
    fun companionFile(stem: String): File = File(meetingDir(stem), "${stem}_companion.json")
    fun summaryFile(stem: String): File = File(meetingDir(stem), "${stem}_summary.md")
    fun srtFile(stem: String): File = File(meetingDir(stem), "${stem}.srt")
    fun vttFile(stem: String): File = File(meetingDir(stem), "${stem}.vtt")
    private fun recordFile(stem: String): File = File(meetingDir(stem), "${stem}_record.json")

    suspend fun saveRecord(record: MeetingRecord) = withContext(Dispatchers.IO) {
        val target = recordFile(record.stem)
        val tmp = File(target.parentFile, ".${target.name}.tmp")
        tmp.writeText(json.encodeToString(record), Charsets.UTF_8)
        tmp.renameTo(target)
        refresh()
    }

    suspend fun loadRecord(stem: String): MeetingRecord? = withContext(Dispatchers.IO) {
        val file = recordFile(stem)
        if (!file.exists()) return@withContext null
        runCatching { json.decodeFromString<MeetingRecord>(file.readText(Charsets.UTF_8)) }.getOrNull()
    }

    suspend fun saveCompanion(doc: MeetingCompanionDocument) = withContext(Dispatchers.IO) {
        val compTarget = companionFile(doc.stem)
        compTarget.writeText(json.encodeToString(doc), Charsets.UTF_8)
        summaryFile(doc.stem).writeText(MarkdownSummaryFormatter.render(doc), Charsets.UTF_8)
        if (doc.segments.isNotEmpty()) {
            srtFile(doc.stem).writeText(MarkdownSummaryFormatter.renderSrt(doc.segments), Charsets.UTF_8)
            vttFile(doc.stem).writeText(MarkdownSummaryFormatter.renderVtt(doc.segments), Charsets.UTF_8)
        }
    }

    suspend fun loadCompanion(stem: String): MeetingCompanionDocument? = withContext(Dispatchers.IO) {
        val file = companionFile(stem)
        if (!file.exists()) return@withContext null
        runCatching { json.decodeFromString<MeetingCompanionDocument>(file.readText(Charsets.UTF_8)) }.getOrNull()
    }

    suspend fun updateStatus(stem: String, status: MeetingProcessingStatus, error: String? = null) {
        val existing = loadRecord(stem) ?: return
        saveRecord(existing.copy(status = status, errorMessage = error))
    }

    suspend fun deleteMeeting(stem: String) = withContext(Dispatchers.IO) {
        File(meetingsDir, stem).deleteRecursively()
        refresh()
    }
}
