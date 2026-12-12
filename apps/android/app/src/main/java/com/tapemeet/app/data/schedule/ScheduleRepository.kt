package com.tapemeet.app.data.schedule

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import androidx.core.content.ContextCompat
import com.tapemeet.app.data.model.LocalReminder
import com.tapemeet.app.data.model.ScheduleEvent
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import java.util.Calendar
import java.util.UUID

/**
 * Pure schedule & recording-to-calendar association helpers (fully JVM unit-testable).
 */
object ScheduleAnalytics {

    data class FreeSlot(val startMs: Long, val endMs: Long) {
        val durationMinutes: Int get() = ((endMs - startMs) / 60_000L).toInt()
    }

    /** Computes free gaps of at least [minSlotMinutes] inside a working day window. */
    fun findFreeSlots(
        events: List<ScheduleEvent>,
        windowStartMs: Long,
        windowEndMs: Long,
        minSlotMinutes: Int = 30,
    ): List<FreeSlot> {
        val busy = events
            .filter { !it.allDay && it.endMs > windowStartMs && it.startMs < windowEndMs }
            .map { maxOf(it.startMs, windowStartMs) to minOf(it.endMs, windowEndMs) }
            .sortedBy { it.first }

        val merged = mutableListOf<Pair<Long, Long>>()
        for ((s, e) in busy) {
            if (merged.isEmpty() || s > merged.last().second) {
                merged += s to e
            } else {
                val prev = merged.removeAt(merged.lastIndex)
                merged += prev.first to maxOf(prev.second, e)
            }
        }

        val minMs = minSlotMinutes * 60_000L
        val free = mutableListOf<FreeSlot>()
        var cursor = windowStartMs
        for ((s, e) in merged) {
            if (s - cursor >= minMs) free += FreeSlot(cursor, s)
            cursor = maxOf(cursor, e)
        }
        if (windowEndMs - cursor >= minMs) free += FreeSlot(cursor, windowEndMs)
        return free
    }

    /**
     * Overlap fraction of a recording covered by a candidate calendar event (0.0..1.0).
     * Mirrors S1 `AssociationScoring.overlapFraction`.
     */
    fun overlapFraction(recordingStartMs: Long, recordingEndMs: Long, event: ScheduleEvent): Double {
        val dur = recordingEndMs - recordingStartMs
        if (dur <= 0 || event.allDay) return 0.0
        val s = maxOf(recordingStartMs, event.startMs)
        val e = minOf(recordingEndMs, event.endMs)
        if (e <= s) return 0.0
        return ((e - s).toDouble() / dur.toDouble()).coerceIn(0.0, 1.0)
    }

    /** Picks the best matching calendar event title when overlap >= 0.50. */
    fun matchRecordingToEvent(
        recordingStartMs: Long,
        recordingDurationMs: Long,
        events: List<ScheduleEvent>,
    ): ScheduleEvent? {
        val recEnd = recordingStartMs + maxOf(recordingDurationMs, 60_000L)
        return events
            .filter { !it.allDay && it.title.isNotBlank() }
            .map { it to overlapFraction(recordingStartMs, recEnd, it) }
            .filter { it.second >= 0.50 }
            .maxByOrNull { it.second }
            ?.first
    }

    fun isMeeting(e: ScheduleEvent): Boolean =
        !e.allDay && (e.endMs - e.startMs) in 60_000L..(6 * 3_600_000L)
}

/**
 * Reads Android system calendar occurrences (when READ_CALENDAR is granted)
 * and persists offline local reminders (`filesDir/schedule/reminders.json`).
 */
class ScheduleRepository(private val context: Context) {

    private val dir = File(context.filesDir, "schedule").apply { mkdirs() }
    private val reminderFile = File(dir, "reminders.json")
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true; encodeDefaults = true }

    private val _events = MutableStateFlow<List<ScheduleEvent>>(emptyList())
    val events: StateFlow<List<ScheduleEvent>> = _events.asStateFlow()

    private val _reminders = MutableStateFlow<List<LocalReminder>>(emptyList())
    val reminders: StateFlow<List<LocalReminder>> = _reminders.asStateFlow()

    fun hasCalendarPermission(): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CALENDAR) == PackageManager.PERMISSION_GRANTED

    suspend fun refresh(daysAhead: Int = 7) = withContext(Dispatchers.IO) {
        _reminders.value = loadReminders()
        if (!hasCalendarPermission()) {
            _events.value = emptyList()
            return@withContext
        }
        val cal = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, 0)
            set(Calendar.MINUTE, 0)
            set(Calendar.SECOND, 0)
            set(Calendar.MILLISECOND, 0)
        }
        val fromMs = cal.timeInMillis - 24 * 3_600_000L // include yesterday for late-imported recordings
        val toMs = cal.timeInMillis + daysAhead * 24 * 3_600_000L
        _events.value = queryCalendarInstances(fromMs, toMs)
    }

    suspend fun addReminder(title: String, dueEpochMs: Long, source: String = "日程") = withContext(Dispatchers.IO) {
        val clean = title.trim()
        if (clean.isEmpty()) return@withContext
        val next = (loadReminders() + LocalReminder(
            id = UUID.randomUUID().toString().take(8),
            title = clean,
            dueEpochMs = dueEpochMs,
            done = false,
            source = source,
        )).sortedBy { it.dueEpochMs }
        saveReminders(next)
        _reminders.value = next
    }

    suspend fun toggleReminder(id: String) = withContext(Dispatchers.IO) {
        val next = loadReminders().map { if (it.id == id) it.copy(done = !it.done) else it }
        saveReminders(next)
        _reminders.value = next
    }

    suspend fun deleteReminder(id: String) = withContext(Dispatchers.IO) {
        val next = loadReminders().filterNot { it.id == id }
        saveReminders(next)
        _reminders.value = next
    }

    private fun loadReminders(): List<LocalReminder> = runCatching {
        if (!reminderFile.isFile) emptyList()
        else json.decodeFromString<List<LocalReminder>>(reminderFile.readText(Charsets.UTF_8))
    }.getOrDefault(emptyList()).sortedBy { it.dueEpochMs }

    private fun saveReminders(list: List<LocalReminder>) {
        val tmp = File(dir, ".reminders.json.tmp")
        tmp.writeText(json.encodeToString(list), Charsets.UTF_8)
        if (!tmp.renameTo(reminderFile)) {
            reminderFile.writeText(tmp.readText(Charsets.UTF_8), Charsets.UTF_8)
            tmp.delete()
        }
    }

    private fun queryCalendarInstances(fromMs: Long, toMs: Long): List<ScheduleEvent> {
        val uriBuilder = CalendarContract.Instances.CONTENT_URI.buildUpon()
        ContentUris.appendId(uriBuilder, fromMs)
        ContentUris.appendId(uriBuilder, toMs)
        val projection = arrayOf(
            CalendarContract.Instances.EVENT_ID,
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.EVENT_LOCATION,
            CalendarContract.Instances.CALENDAR_DISPLAY_NAME,
        )
        val out = mutableListOf<ScheduleEvent>()
        runCatching {
            context.contentResolver.query(
                uriBuilder.build(),
                projection,
                null,
                null,
                "${CalendarContract.Instances.BEGIN} ASC",
            )?.use { c ->
                while (c.moveToNext()) {
                    val eventId = c.getLong(0)
                    val title = c.getString(1)?.trim().orEmpty()
                    if (title.isEmpty()) continue
                    val start = c.getLong(2)
                    val end = c.getLong(3)
                    val allDay = c.getInt(4) == 1
                    val loc = c.getString(5)?.trim().orEmpty()
                    val calName = c.getString(6)?.trim().orEmpty()
                    out += ScheduleEvent(
                        id = "${eventId}_$start",
                        title = title,
                        startMs = start,
                        endMs = end,
                        allDay = allDay,
                        location = loc,
                        calendarName = calName,
                    )
                }
            }
        }
        return out
    }
}
