package com.tapemeet.app.data.quicknote

import com.tapemeet.app.data.model.QuickNoteKind
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * Voice-activity endpointer for Quick Note (速记) mode:
 * - No speech within [noSpeechMs] → [Decision.EMPTY] (discard accidental tap)
 * - Speech detected, then [silenceMs] of silence → [Decision.DONE] (auto-finish)
 * - [maxMs] reached → [Decision.MAX] (cap at 5 min so long meetings use Long Recording)
 */
class QuickNoteEndpointer(
    private val noSpeechMs: Long = 8_000L,
    private val silenceMs: Long = 2_000L,
    private val hesitantSilenceMs: Long = 2_600L,
    private val sentenceSilenceMs: Long = 1_500L,
    private val confidentSpeechMs: Long = 1_500L,
    private val resumeMs: Long = 90L,
    private val maxMs: Long = 5 * 60_000L,
    private val sentenceDone: () -> Boolean = { false },
) {
    enum class Decision { CONTINUE, DONE, EMPTY, MAX }

    var elapsedMs: Long = 0L
        private set
    var speechMs: Long = 0L
        private set
    private var runMs: Long = 0L
    private var silentRunMs: Long = 0L

    val hasSpeech: Boolean get() = speechMs >= MIN_SPEECH_MS

    fun feed(frameMs: Long, speech: Boolean): Decision {
        elapsedMs += frameMs
        if (speech) {
            runMs += frameMs
            if (runMs >= resumeMs) {
                speechMs += if (runMs - frameMs < resumeMs) runMs else frameMs
                silentRunMs = 0L
            } else {
                silentRunMs += frameMs
            }
        } else {
            runMs = 0L
            silentRunMs += frameMs
        }
        val limit = when {
            speechMs < confidentSpeechMs -> hesitantSilenceMs
            silentRunMs >= sentenceSilenceMs && sentenceDone() -> sentenceSilenceMs
            else -> silenceMs
        }
        return when {
            elapsedMs >= maxMs -> Decision.MAX
            !hasSpeech && elapsedMs >= noSpeechMs -> Decision.EMPTY
            hasSpeech && silentRunMs >= limit -> Decision.DONE
            else -> Decision.CONTINUE
        }
    }

    companion object {
        const val MIN_SPEECH_MS = 300L
    }
}

/**
 * Deterministic offline cleanup for spoken quick notes.
 * Removes universal filler words and stutters while preserving numbers, dates, and intentional CJK reduplication.
 */
object QuickNoteCleaner {
    private const val HAN = "\\u4e00-\\u9fff&&[^〇零一二三四五六七八九十百千万亿两幺]"
    private const val PUNCT = "，。！？、；：,.!?;:"

    private val hesitation = Regex(
        """(^|[$PUNCT\s])(?:嗯+|呃+|额+|啊+|哦+|唔+|uh+|um+|er+|erm|hmm+)(?=$|[$PUNCT\s])""",
        RegexOption.IGNORE_CASE,
    )
    private val leadFiller = Regex(
        """(^|[$PUNCT]\s*)(?:那个|就是说|然后呢|怎么说呢|你知道吧|对吧|you know)[，,\s]+""",
        RegexOption.IGNORE_CASE,
    )
    private val cjkRepeat = Regex("""([$HAN])\1{2,}|([$HAN]{2,3})\2+""")
    private val dashStutter = Regex("""([一-鿿]{1,2})-\1""")
    private val wordRepeat = Regex("""\b([A-Za-z]+)(\s+\1\b)+""", RegexOption.IGNORE_CASE)
    private val punctRun = Regex("""([$PUNCT])[$PUNCT\s]*([$PUNCT])""")

    private val keepRepeats = setOf(
        "研究研究", "讨论讨论", "考虑考虑", "商量商量", "休息休息",
        "学习学习", "了解了解", "认识认识", "打听打听", "整理整理", "收拾收拾",
    )

    fun clean(raw: String): String {
        var s = raw.trim()
        if (s.isEmpty()) return s
        s = hesitation.replace(s) { it.groupValues[1] }
        s = leadFiller.replace(s) { it.groupValues[1] }
        s = dashStutter.replace(s) { it.groupValues[1] }
        s = cjkRepeat.replace(s) { m ->
            if (m.value in keepRepeats) m.value else m.groupValues[1].ifEmpty { m.groupValues[2] }
        }
        s = wordRepeat.replace(s) { it.groupValues[1] }
        s = punctRun.replace(s) { m -> if (m.groupValues[2] in "。！？.!?") m.groupValues[2] else m.groupValues[1] }
        s = s.trimStart(*PUNCT.toCharArray(), ' ')
        return s.ifBlank { raw.trim() }
    }
}

/**
 * Structured parser for AI quick-note tidying output (with deterministic offline fallback).
 */
object QuickNoteTidyParser {
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }
    const val SUMMARY_MIN_CHARS = 120

    data class Tidied(
        val title: String,
        val text: String,
        val kind: QuickNoteKind,
        val dueDate: String? = null,
        val dueTime: String? = null,
        val summary: List<String> = emptyList(),
        val tags: List<String> = emptyList(),
    )

    fun buildPrompt(todayIso: String, knownTags: List<String>): String = """
        你是一个精准的语音速记整理助手。今天是 $todayIso。
        仅输出合法 JSON，不要附带任何额外说明：
        {"title":"不超过16字的标题","text":"保留全部事实、数字、人名、日期的干净书面语（去除口语填充词和重复）","summary":["仅当正文>=120字时给1-3条要点，否则空数组"],"tags":["0-3个短主题标签"],"kind":"note|todo|idea","due":"yyyy-MM-dd或空字符串","time":"HH:mm或空字符串"}
        已有常用标签（优先复用）：${knownTags.joinToString("、").ifBlank { "无" }}
        判定规则：包含待办承诺或提醒动作 → kind="todo"；灵感/创意/想法 → kind="idea"；其他 → kind="note"。
    """.trimIndent()

    fun parse(modelOutput: String, rawTranscript: String): Tidied {
        val cleaned = QuickNoteCleaner.clean(rawTranscript)
        val fallback = Tidied(headline(cleaned), cleaned, QuickNoteKind.NOTE)
        val start = modelOutput.indexOf('{')
        val end = modelOutput.lastIndexOf('}')
        if (start < 0 || end <= start) return fallback

        val obj = runCatching {
            json.parseToJsonElement(modelOutput.substring(start, end + 1)) as JsonObject
        }.getOrNull() ?: return fallback

        fun str(key: String): String =
            runCatching { obj[key]?.jsonPrimitive?.contentOrNull }.getOrNull()?.trim().orEmpty()

        fun strList(key: String, max: Int, maxLen: Int): List<String> =
            runCatching {
                (obj[key] as? JsonArray).orEmpty().mapNotNull { it.jsonPrimitive.contentOrNull?.trim() }
            }.getOrDefault(emptyList())
                .filter { it.isNotBlank() }
                .map { it.take(maxLen) }
                .distinct()
                .take(max)

        val text = str("text").ifBlank { cleaned }
        val kind = when (str("kind").lowercase()) {
            "todo", "task" -> QuickNoteKind.TODO
            "idea" -> QuickNoteKind.IDEA
            else -> QuickNoteKind.NOTE
        }
        val due = str("due").takeIf { kind == QuickNoteKind.TODO && Regex("""\d{4}-\d{2}-\d{2}""").matches(it) }
        val time = str("time").takeIf { due != null && Regex("""([01]\d|2[0-3]):[0-5]\d""").matches(it) }
        val summary = if (text.length >= SUMMARY_MIN_CHARS) strList("summary", 3, 80) else emptyList()
        val tags = strList("tags", 3, 16).map { it.removePrefix("#") }

        return Tidied(
            title = str("title").ifBlank { headline(text) }.take(40),
            text = text,
            kind = kind,
            dueDate = due,
            dueTime = time,
            summary = summary,
            tags = tags,
        )
    }

    fun headline(text: String): String {
        val t = text.trim()
        val stop = t.indexOfFirst { it in "。！？!?.，,；;\n" }
        val cut = if (stop in 1..22) stop else minOf(t.length, 16)
        return t.take(cut).ifBlank { "语音速记" }
    }
}
