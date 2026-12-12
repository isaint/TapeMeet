package com.tapemeet.app.data.quality

import com.tapemeet.app.data.model.EvidenceScore
import com.tapemeet.app.data.model.MeetingBoardState
import com.tapemeet.app.data.model.TranscriptSegment

/**
 * Deterministic, zero-LLM transcript hygiene, meeting templates, and quote-grounded evidence checker.
 * Incorporates proven patterns from S1 (`TranscriptHygiene`, `MinutesEvidence`, `MinutesStandard`)
 * and mature mobile AI recorders (Plaud / Granola / Otter / Tingwu).
 */
object TranscriptHygiene {

    private val HALLUCINATION_CONTAINS = listOf(
        "请不吝点赞订阅转发打赏",
        "字幕由 Amara.org 社区提供",
        "Subtitles by the Amara.org community",
        "请订阅我们的频道",
        "明镜与点点栏目",
    )

    private val HALLUCINATION_EXACT = setOf(
        "谢谢观看",
        "感谢观看",
        "谢谢大家",
        "thank you for watching",
        "thanks for watching",
        "subscribe",
    )

    private val SOUND_TAG = Regex("""\[(?:音乐|掌声|笑声|静音|Music|Applause|Silence)]|\((?:Music|Applause|Laughter)\)""", RegexOption.IGNORE_CASE)
    private val LOOP_UNIT = Regex("""(.{1,8})\1{5,}""")

    fun cleanText(raw: String): String {
        var s = raw.trim()
        if (s.isEmpty()) return ""
        if (HALLUCINATION_CONTAINS.any { s.contains(it, ignoreCase = true) }) return ""
        s = SOUND_TAG.replace(s, "").trim()
        if (s.isEmpty()) return ""
        val bare = s.trim('。', '！', '!', '.', '，', ',', ' ')
        if (bare.lowercase() in HALLUCINATION_EXACT) return ""
        s = LOOP_UNIT.replace(s) { m -> m.groupValues[1] + m.groupValues[1] }
        return s.trim()
    }

    /** Cleans a transcript segment list, dropping hallucinations and collapsing 3+ identical adjacent lines. */
    fun cleanSegments(segments: List<TranscriptSegment>): List<TranscriptSegment> {
        val out = mutableListOf<TranscriptSegment>()
        var lastText = ""
        var repeatCount = 0
        for (seg in segments) {
            val cleaned = cleanText(seg.text)
            if (cleaned.isEmpty()) continue
            if (cleaned == lastText) {
                repeatCount++
                if (repeatCount >= 2) continue
            } else {
                lastText = cleaned
                repeatCount = 0
            }
            out += seg.copy(text = cleaned)
        }
        return out
    }
}

/**
 * Data-driven meeting templates (Plaud / Granola / S1 MinutesStandard) so users pick a template
 * that matches the conversation instead of one generic summary format.
 */
enum class MeetingTemplate(
    val key: String,
    val label: String,
    val focusPrompt: String,
) {
    GENERAL(
        key = "general",
        label = "通用会议",
        focusPrompt = "提炼核心议题、已达成决议、明确待办（含负责人与截止时间）与待确认事项。",
    ),
    CUSTOMER(
        key = "customer",
        label = "客户沟通",
        focusPrompt = "重点提炼客户明确表达的需求与顾虑、双方共识与分歧、以及明确说出的商机或下一步承诺。",
    ),
    STANDUP(
        key = "standup",
        label = "团队例会",
        focusPrompt = "重点提炼各方进展、阻塞与风险、以及责任到人的行动项。",
    ),
    ONE_ON_ONE(
        key = "one_on_one",
        label = "1:1 沟通",
        focusPrompt = "重点提炼双方关注点、反馈建议、对齐目标与后续跟进；涉及敏感私人事项仅概述，不展开细节。",
    ),
    INTERVIEW(
        key = "interview",
        label = "访谈 / 面试",
        focusPrompt = "重点提炼受访者核心观点、事实证据、亮点与风险点（不下主观录用结论）。",
    ),
    LECTURE(
        key = "lecture",
        label = "课堂 / 分享",
        focusPrompt = "重点提炼知识框架、关键概念与术语、可复用方法论以及现场问答要点。",
    );

    companion object {
        fun fromKey(key: String?): MeetingTemplate =
            entries.firstOrNull { it.key.equals(key, ignoreCase = true) } ?: GENERAL

        fun guessFromTitle(title: String): MeetingTemplate {
            val t = title.lowercase()
            return when {
                listOf("客户", "拜访", "方案", "报价", "商务", "sales", "client", "customer").any { it in t } -> CUSTOMER
                listOf("例会", "站会", "周会", "同步", "standup", "weekly", "sync").any { it in t } -> STANDUP
                listOf("1:1", "1on1", "一对一", "复盘", "面谈").any { it in t } -> ONE_ON_ONE
                listOf("面试", "访谈", "调研", "interview").any { it in t } -> INTERVIEW
                listOf("培训", "讲座", "课堂", "分享", "workshop", "training").any { it in t } -> LECTURE
                else -> GENERAL
            }
        }
    }
}

/**
 * Deterministic quote-grounded verification of AI-generated decisions and to-dos against the raw transcript.
 * Inspired by S1 `MinutesEvidence`: zero LLM calls, pure substring & numeric anchor verification.
 */
object MinutesEvidenceChecker {

    private val NON_WORD = Regex("""[\s\p{P}，。！？、；：“”‘’（）【】《》—…·\-]+""")
    private val NUMBER_TOKEN = Regex("""\d+(?:\.\d+)?%?""")

    internal fun normalize(s: String): String =
        NON_WORD.replace(s.lowercase(), "")

    fun score(state: MeetingBoardState, segments: List<TranscriptSegment>): EvidenceScore {
        if (segments.isEmpty()) return EvidenceScore(0, 0, 0)
        val whole = normalize(segments.joinToString(" ") { it.speaker + " " + it.text })
        var total = 0
        var verified = 0
        var quoteMatched = 0

        for (todo in state.todos) {
            total++
            val q = normalize(todo.quote)
            if (q.length >= 3 && q in whole) {
                verified++
                quoteMatched++
                continue
            }
            if (isTextSupported(todo.text, whole)) verified++
        }

        for (dec in state.decisions) {
            total++
            if (isTextSupported(dec, whole)) verified++
        }

        return EvidenceScore(
            totalItems = total,
            verifiedItems = verified,
            quoteMatched = quoteMatched,
        )
    }

    private fun isTextSupported(itemText: String, normalizedWhole: String): Boolean {
        val normItem = normalize(itemText)
        if (normItem.length < 3) return true
        // Every Arabic number cited in the decision/todo must appear in the transcript
        val nums = NUMBER_TOKEN.findAll(itemText).map { it.value }.toList()
        if (nums.isNotEmpty() && nums.any { normalize(it) !in normalizedWhole }) return false
        // Check 3-char CJK/ASCII shingle overlap (>= 35% of distinct 3-grams appear verbatim)
        val grams = (0..(normItem.length - 3)).map { normItem.substring(it, it + 3) }.distinct()
        if (grams.isEmpty()) return normItem in normalizedWhole
        val hits = grams.count { it in normalizedWhole }
        return hits.toDouble() / grams.size.toDouble() >= 0.30
    }
}
