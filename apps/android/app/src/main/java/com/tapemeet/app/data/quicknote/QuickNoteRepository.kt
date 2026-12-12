package com.tapemeet.app.data.quicknote

import android.content.Context
import com.tapemeet.app.data.model.QuickNote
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
 * Local-first Quick Note store under `filesDir/quick_notes/`.
 * Writes both structured JSON (`notes.json`) and clean Markdown (`<id>.md`) for OneDrive / desktop sync.
 */
class QuickNoteRepository(context: Context) {

    private val dir = File(context.filesDir, "quick_notes").apply { mkdirs() }
    private val indexFile = File(dir, "notes.json")
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true; encodeDefaults = true }

    private val _notes = MutableStateFlow<List<QuickNote>>(emptyList())
    val notes: StateFlow<List<QuickNote>> = _notes.asStateFlow()

    fun newId(): String = "qn_" + SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
    fun audioFile(id: String): File = File(dir, "$id.m4a")
    fun markdownFile(id: String): File = File(dir, "$id.md")
    fun notesDir(): File = dir

    suspend fun refresh() = withContext(Dispatchers.IO) {
        val loaded = runCatching {
            if (!indexFile.isFile) emptyList()
            else json.decodeFromString<List<QuickNote>>(indexFile.readText(Charsets.UTF_8))
        }.getOrDefault(emptyList()).sortedByDescending { it.createdEpochMs }
        _notes.value = loaded
    }

    suspend fun upsert(note: QuickNote) = withContext(Dispatchers.IO) {
        val current = _notes.value.toMutableList()
        val idx = current.indexOfFirst { it.id == note.id }
        if (idx >= 0) current[idx] = note else current.add(0, note)
        val sorted = current.sortedByDescending { it.createdEpochMs }
        writeIndex(sorted)
        markdownFile(note.id).writeText(renderMarkdown(note), Charsets.UTF_8)
        _notes.value = sorted
    }

    suspend fun toggleDone(id: String) {
        val target = _notes.value.firstOrNull { it.id == id } ?: return
        upsert(target.copy(done = !target.done))
    }

    suspend fun delete(id: String) = withContext(Dispatchers.IO) {
        val next = _notes.value.filterNot { it.id == id }
        writeIndex(next)
        audioFile(id).delete()
        markdownFile(id).delete()
        _notes.value = next
    }

    fun knownTags(): List<String> =
        _notes.value.flatMap { it.tags }.groupingBy { it }.eachCount()
            .entries.sortedByDescending { it.value }.map { it.key }.take(12)

    private fun writeIndex(list: List<QuickNote>) {
        val tmp = File(dir, ".notes.json.tmp")
        tmp.writeText(json.encodeToString(list), Charsets.UTF_8)
        if (!tmp.renameTo(indexFile)) {
            indexFile.writeText(tmp.readText(Charsets.UTF_8), Charsets.UTF_8)
            tmp.delete()
        }
    }

    companion object {
        fun renderMarkdown(note: QuickNote): String {
            val fmt = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US)
            val created = fmt.format(Date(note.createdEpochMs))
            return buildString {
                appendLine("---")
                appendLine("generated_by: TapeMeet")
                appendLine("type: quick_note")
                appendLine("kind: ${note.kind.name.lowercase(Locale.US)}")
                appendLine("created: $created")
                if (!note.dueDate.isNullOrBlank()) {
                    appendLine("due: ${note.dueDate}${note.dueTime?.let { " $it" }.orEmpty()}")
                }
                if (note.tags.isNotEmpty()) {
                    appendLine("tags: [${note.tags.joinToString(", ")}]")
                }
                appendLine("---")
                appendLine()
                appendLine("# ${note.title.ifBlank { "语音速记" }}")
                appendLine()
                if (note.kind == com.tapemeet.app.data.model.QuickNoteKind.TODO) {
                    val mark = if (note.done) "x" else " "
                    val dueSuffix = listOfNotNull(note.dueDate, note.dueTime).joinToString(" ").takeIf { it.isNotBlank() }?.let { "（截止：$it）" }.orEmpty()
                    appendLine("- [$mark] ${note.text}$dueSuffix")
                } else {
                    appendLine(note.text.ifBlank { note.rawTranscript })
                }
                if (note.summary.isNotEmpty()) {
                    appendLine()
                    appendLine("## 要点")
                    note.summary.forEach { appendLine("- $it") }
                }
            }
        }
    }
}
