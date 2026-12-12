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
                    val quote = if (todo.quote.isNotBlank()) " —— 原话：「${todo.quote}」" else ""
                    appendLine("- [$mark] ${todo.text}$owner$due$quote")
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

    /**
     * Renders timed transcript segments as SubRip (`.srt`), matching macOS / Windows conventions.
     */
    fun renderSrt(segments: List<TranscriptSegment>): String {
        val clean = segments.filter { it.text.isNotBlank() }
        if (clean.isEmpty()) return ""
        val blocks = mutableListOf<String>()
        for (i in clean.indices) {
            val seg = clean[i]
            val startMs = (seg.offsetSeconds.coerceAtLeast(0.0) * 1000.0).toLong()
            val endMs = resolveEndMs(clean, i, startMs)
            val body = cleanCueLines(seg.text).let { text ->
                if (seg.speaker.isNotBlank()) "${seg.speaker.trim()}: $text" else text
            }
            blocks += "${blocks.size + 1}\n${formatSubtitleTime(startMs, ',')} --> ${formatSubtitleTime(endMs, ',')}\n$body"
        }
        return blocks.joinToString("\n\n") + "\n"
    }

    /**
     * Renders timed transcript segments as WebVTT (`.vtt`) with `<v Speaker>` voice tags.
     */
    fun renderVtt(segments: List<TranscriptSegment>): String {
        val clean = segments.filter { it.text.isNotBlank() }
        if (clean.isEmpty()) return "WEBVTT\n"
        val blocks = mutableListOf<String>()
        for (i in clean.indices) {
            val seg = clean[i]
            val startMs = (seg.offsetSeconds.coerceAtLeast(0.0) * 1000.0).toLong()
            val endMs = resolveEndMs(clean, i, startMs)
            val safeText = escapeVtt(cleanCueLines(seg.text))
            val body = if (seg.speaker.isNotBlank()) "<v ${escapeVtt(seg.speaker.trim())}>${safeText}" else safeText
            blocks += "${formatSubtitleTime(startMs, '.')} --> ${formatSubtitleTime(endMs, '.')}\n$body"
        }
        return "WEBVTT\n\n" + blocks.joinToString("\n\n") + "\n"
    }

    private fun resolveEndMs(segments: List<TranscriptSegment>, index: Int, startMs: Long): Long {
        val seg = segments[index]
        val estMs = (seg.text.length * 160L).coerceIn(1500L, 8000L)
        var endMs = startMs + estMs
        if (index + 1 < segments.size) {
            val nextMs = (segments[index + 1].offsetSeconds.coerceAtLeast(0.0) * 1000.0).toLong()
            if (nextMs > startMs + 250L) endMs = minOf(endMs, nextMs)
        }
        return if (endMs > startMs) endMs else startMs + 1500L
    }

    private fun cleanCueLines(raw: String): String =
        raw.replace("\r\n", "\n").replace("\r", "\n")
            .split("\n")
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .joinToString("\n")

    private fun escapeVtt(text: String): String =
        text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("-->", "--&gt;")

    private fun formatSubtitleTime(millis: Long, sep: Char): String {
        val v = millis.coerceAtLeast(0L)
        val h = v / 3_600_000L
        val m = (v % 3_600_000L) / 60_000L
        val s = (v % 60_000L) / 1000L
        val ms = v % 1000L
        return String.format(Locale.US, "%02d:%02d:%02d%c%03d", h, m, s, sep, ms)
    }
}
