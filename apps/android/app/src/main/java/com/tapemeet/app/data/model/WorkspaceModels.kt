package com.tapemeet.app.data.model

import kotlinx.serialization.Serializable

/**
 * Quick voice note (速记): 5s–5min fast capture designed for ideas, tasks, and fleeting thoughts,
 * cleanly separated from long-form meeting recordings.
 */
@Serializable
enum class QuickNoteKind {
    NOTE,
    TODO,
    IDEA,
}

@Serializable
enum class QuickNoteStatus {
    RECORDED,
    PROCESSING,
    READY,
    FAILED,
}

@Serializable
data class QuickNote(
    val id: String,
    val createdEpochMs: Long,
    val durationSeconds: Long = 0,
    val audioFileName: String? = null,
    val status: QuickNoteStatus = QuickNoteStatus.RECORDED,
    val rawTranscript: String = "",
    val title: String = "",
    val text: String = "",
    val kind: QuickNoteKind = QuickNoteKind.NOTE,
    val dueDate: String? = null,
    val dueTime: String? = null,
    val tags: List<String> = emptyList(),
    val summary: List<String> = emptyList(),
    val done: Boolean = false,
    val errorMessage: String? = null,
) {
    val kindLabel: String
        get() = when (kind) {
            QuickNoteKind.NOTE -> "笔记"
            QuickNoteKind.TODO -> "待办"
            QuickNoteKind.IDEA -> "想法"
        }
}

/**
 * Persisted SAF directory URI watched for system/call recordings.
 */
@Serializable
data class WatchedFolder(
    val treeUri: String,
    val displayName: String,
    val autoTranscribe: Boolean = true,
    val addedEpochMs: Long = 0L,
    val lastScanEpochMs: Long = 0L,
    val importedCount: Int = 0,
)

@Serializable
data class AutoImportConfig(
    val enabled: Boolean = false,
    val wifiOnlyTranscribe: Boolean = true,
    val intervalMinutes: Int = 30,
    val folders: List<WatchedFolder> = emptyList(),
)

/**
 * OneDrive sync rules (Microsoft Graph AppFolder via OAuth 2.0 Device Code flow).
 * Refresh tokens are never stored here; they live exclusively in Android Keystore.
 */
@Serializable
data class OneDriveSyncRules(
    val enabled: Boolean = false,
    val clientId: String = DEFAULT_GRAPH_CLIENT_ID,
    val remoteRoot: String = "TapeMeet",
    val syncSummaries: Boolean = true,
    val syncSubtitles: Boolean = true,
    val syncQuickNotes: Boolean = true,
    val syncAudio: Boolean = false,
    val wifiOnly: Boolean = true,
    val chargingOnlyForAudio: Boolean = true,
    val autoSyncAfterProcess: Boolean = true,
    val intervalMinutes: Int = 60,
    val lastSyncEpochMs: Long = 0L,
    val lastSyncSummary: String = "",
) {
    companion object {
        /** Microsoft's first-party public Graph CLI client ID; works with personal accounts with zero Azure setup. */
        const val DEFAULT_GRAPH_CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"
    }
}

/**
 * Calendar occurrence (from Android system calendar or local TapeMeet reminder).
 */
@Serializable
data class ScheduleEvent(
    val id: String,
    val title: String,
    val startMs: Long,
    val endMs: Long,
    val allDay: Boolean = false,
    val location: String = "",
    val calendarName: String = "",
    val attendees: List<String> = emptyList(),
)

@Serializable
data class LocalReminder(
    val id: String,
    val title: String,
    val dueEpochMs: Long,
    val done: Boolean = false,
    val source: String = "日程",
)
