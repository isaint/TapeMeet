package com.tapemeet.app.data.storage

import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.SpeakerShare
import com.tapemeet.app.data.model.TranscriptSegment
import java.util.Locale
import kotlin.math.roundToInt

/**
 * Renders a TapeMeet `<stem>_summary.md` matching the Windows/macOS local summary format
 * (`generated_by: TapeMeet`, speaker share breakdown, structured AI summary, full transcript).
 */
object MarkdownSummaryFormatter {

    fun formatDuration(seconds: Long): String {
        val clamped = seconds.coerceAtLeast(0)
        val h = clamped / 3600
        val m = (clamped % 3600) / 60
        val s = clamped % 60
        return if (h > 0) String.format(Locale.US, "%02d:%02d:%02d", h, m, s)
        else String.format(Locale.US, "%02d:%02d", m, s)
    }

    fun computeSpeakerShares(segments: List<TranscriptSegment>): List<SpeakerShare> {
        if (segments.isEmpty()) return emptyList()
        val bySpeaker = segments.groupBy { it.speaker.ifBlank { "说话人1" } }
        val totalChars = segments.sumOf { it.text.length.coerceAtLeast(1) }.toDouble()
        return bySpeaker.map { (name, list) ->
            val chars = list.sumOf { it.text.length.coerceAtLeast(1) }
            SpeakerShare(speaker = name, share = chars / totalChars, count = list.size)
        }.sortedByDescending { it.share }
    }

    fun render(doc: MeetingCompanionDocument): String = buildString {
        val datePart = doc.started.take(10).ifBlank { "1970-01-01" }
        val timePart = doc.started.drop(11).take(5).ifBlank { "00:00" }
        appendLine("---")
        appendLine("title: \"${doc.title.replace("\"", "\\\"")}\"")
        appendLine("date: $datePart")
        appendLine("start: \"$timePart\"")
        appendLine("app: \"${doc.app}\"")
        appendLine("recording: \"${doc.stem}\"")
        appendLine("transcript: post-transcript")
        appendLine("generated_by: TapeMeet")
        appendLine("---")
        appendLine()
        appendLine("# ${doc.title.ifBlank { doc.stem }}")
        appendLine()
        appendLine("$datePart $timePart · ${doc.app}")
        appendLine()

        if (doc.speakers.isNotEmpty()) {
            appendLine("## 谁说了多少")
            appendLine()
            for (sp in doc.speakers) {
                val pct = (sp.share * 100.0).roundToInt()
                appendLine("- ${sp.speaker}：${pct}%（${sp.count} 句）")
            }
            appendLine()
        }

        val st = doc.state
        if (st.brief.isNotBlank() || st.decisions.isNotEmpty() || st.todos.isNotEmpty() || st.chapters.isNotEmpty()) {
            appendLine("## AI 总结（按会后转写整理，待核对）")
            appendLine()
            if (st.brief.isNotBlank()) {
                appendLine("> ${st.brief}")
                appendLine()
            }
            if (st.keywords.isNotEmpty()) {
                appendLine("关键词：${st.keywords.joinToString(" · ")}")
                appendLine()
            }
            if (st.decisions.isNotEmpty()) {
                appendLine("### 已定")
                st.decisions.forEach { appendLine("- $it") }
                appendLine()
            }
            if (st.openQuestions.isNotEmpty()) {
                appendLine("### 未定")
                st.openQuestions.forEach { appendLine("- $it") }
                appendLine()
            }
            if (st.todos.isNotEmpty()) {
                appendLine("### 待办")
                for (todo in st.todos) {
                    val mark = if (todo.done) "x" else " "
                    val owner = if (todo.owner.isNotBlank()) "（${todo.owner}）" else ""
                    val due = if (todo.due.isNotBlank()) "，截止：${todo.due}" else ""
                    appendLine("- [$mark] ${todo.text}$owner$due")
                }
                appendLine()
            }
            if (st.chapters.isNotEmpty()) {
                appendLine("### 章节")
                for (ch in st.chapters) {
                    appendLine("- `${ch.at}` **${ch.title}**：${ch.summary}")
                }
                appendLine()
            }
        }

        if (doc.highlights.isNotEmpty()) {
            appendLine("## 会中重点标记")
            appendLine()
            for (hl in doc.highlights) {
                val note = hl.note.ifBlank { "重点标记" }
                appendLine("- `${formatDuration(hl.atSeconds.toLong())}` $note")
            }
            appendLine()
        }

        if (doc.segments.isNotEmpty()) {
            appendLine("## 全文（会后转写，说话人由模型自动区分）")
            appendLine()
            for (seg in doc.segments) {
                appendLine("- `${formatDuration(seg.offsetSeconds.toLong())}` **${seg.speaker}**：${seg.text}")
            }
        }
    }
}
