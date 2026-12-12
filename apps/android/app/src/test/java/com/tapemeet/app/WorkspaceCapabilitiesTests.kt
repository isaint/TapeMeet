package com.tapemeet.app

import com.tapemeet.app.data.importer.ImportDedupeLedger
import com.tapemeet.app.data.importer.RecorderFilenameParser
import com.tapemeet.app.data.model.MeetingBoardState
import com.tapemeet.app.data.model.QuickNoteKind
import com.tapemeet.app.data.model.ScheduleEvent
import com.tapemeet.app.data.model.TodoItem
import com.tapemeet.app.data.model.TranscriptSegment
import com.tapemeet.app.data.quality.MeetingTemplate
import com.tapemeet.app.data.quality.MinutesEvidenceChecker
import com.tapemeet.app.data.quality.TranscriptHygiene
import com.tapemeet.app.data.quicknote.QuickNoteCleaner
import com.tapemeet.app.data.quicknote.QuickNoteEndpointer
import com.tapemeet.app.data.quicknote.QuickNoteTidyParser
import com.tapemeet.app.data.schedule.ScheduleAnalytics
import com.tapemeet.app.data.sync.OneDriveGraphClient
import com.tapemeet.app.recording.DualSourceAudioRecorder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.TimeZone

class WorkspaceCapabilitiesTests {

    @Test
    fun quick_note_endpointer_discards_empty_and_finishes_after_silence() {
        val epEmpty = QuickNoteEndpointer(noSpeechMs = 8000, silenceMs = 3000)
        repeat(7) { assertEquals(QuickNoteEndpointer.Decision.CONTINUE, epEmpty.feed(1000, false)) }
        assertEquals(QuickNoteEndpointer.Decision.EMPTY, epEmpty.feed(1000, false))

        val epOk = QuickNoteEndpointer(noSpeechMs = 8000, silenceMs = 2000, hesitantSilenceMs = 2600, sentenceSilenceMs = 1500, sentenceDone = { true })
        // Brief 60ms click below resumeMs=90ms does not count as speech
        assertEquals(QuickNoteEndpointer.Decision.CONTINUE, epOk.feed(60, true))
        assertFalse(epOk.hasSpeech)
        // Confident 1600ms speech then 1500ms silence with completed sentence -> DONE
        assertEquals(QuickNoteEndpointer.Decision.CONTINUE, epOk.feed(1600, true))
        assertTrue(epOk.hasSpeech)
        assertEquals(QuickNoteEndpointer.Decision.CONTINUE, epOk.feed(1000, false))
        assertEquals(QuickNoteEndpointer.Decision.DONE, epOk.feed(500, false))
    }

    @Test
    fun transcript_hygiene_filters_hallucinations_and_loops() {
        val segs = listOf(
            TranscriptSegment(0.0, 2.0, "说话人1", "请不吝点赞订阅转发打赏"),
            TranscriptSegment(2.0, 2.0, "说话人1", "[音乐] 谢谢观看。"),
            TranscriptSegment(4.0, 3.0, "说话人1", "我们定下周五发布版本"),
            TranscriptSegment(7.0, 1.0, "说话人1", "好的好的好的好的好的好的好的"),
            TranscriptSegment(8.0, 1.0, "说话人1", "收到"),
            TranscriptSegment(9.0, 1.0, "说话人1", "收到"),
            TranscriptSegment(10.0, 1.0, "说话人1", "收到"),
        )
        val cleaned = TranscriptHygiene.cleanSegments(segs)
        assertEquals(4, cleaned.size)
        assertEquals("我们定下周五发布版本", cleaned[0].text)
        assertEquals("好的好的", cleaned[1].text)
        assertEquals("收到", cleaned[2].text)
        assertEquals("收到", cleaned[3].text)
    }

    @Test
    fun minutes_evidence_checker_verifies_quotes_and_flags_hallucinated_numbers() {
        val segs = listOf(
            TranscriptSegment(0.0, 5.0, "说话人1", "预算总额 120 万已经确定，下周五前发方案。"),
            TranscriptSegment(6.0, 4.0, "说话人2", "好的，我来跟进测试清单。"),
        )
        val state = MeetingBoardState(
            decisions = listOf("预算总额 120 万已确定", "预算上调到 999 万"),
            todos = listOf(
                TodoItem(text = "下周五前发方案", owner = "说话人1", due = "下周五", quote = "下周五前发方案"),
                TodoItem(text = "跟进测试清单", owner = "说话人2", quote = "不存在的原话"),
            ),
        )
        val score = MinutesEvidenceChecker.score(state, segs)
        assertEquals(4, score.totalItems)
        assertEquals(3, score.verifiedItems) // 999 万 fails numeric anchor check
        assertEquals(1, score.quoteMatched)
    }

    @Test
    fun meeting_template_guesses_sensible_defaults_from_title() {
        assertEquals(MeetingTemplate.CUSTOMER, MeetingTemplate.guessFromTitle("Contoso 客户方案报价沟通"))
        assertEquals(MeetingTemplate.STANDUP, MeetingTemplate.guessFromTitle("每周研发同步例会"))
        assertEquals(MeetingTemplate.INTERVIEW, MeetingTemplate.guessFromTitle("前端工程师二面面试"))
        assertEquals(MeetingTemplate.GENERAL, MeetingTemplate.guessFromTitle("随机讨论"))
    }

    @Test
    fun quick_note_cleaner_strips_fillers_but_keeps_numbers_and_reduplication() {
        assertEquals("明天下午三点发报价", QuickNoteCleaner.clean("嗯，那个，明天下午三点发报价"))
        assertEquals("我们研究研究这个方案", QuickNoteCleaner.clean("我们研究研究这个方案"))
        assertEquals("一三三三三", QuickNoteCleaner.clean("一三三三三"))
        assertEquals("我想要确认预算", QuickNoteCleaner.clean("我我我想要确认预算"))
    }

    @Test
    fun quick_note_tidy_parser_extracts_todo_due_and_tags_or_falls_back() {
        val raw = "嗯，明天下午三点前给客户回复报价"
        val jsonOut = """{"title":"回复客户报价","text":"明天下午三点前给客户回复报价","kind":"todo","due":"2026-12-13","time":"15:00","tags":["#报价","客户"],"summary":[]}"""
        val parsed = QuickNoteTidyParser.parse(jsonOut, raw)
        assertEquals("回复客户报价", parsed.title)
        assertEquals(QuickNoteKind.TODO, parsed.kind)
        assertEquals("2026-12-13", parsed.dueDate)
        assertEquals("15:00", parsed.dueTime)
        assertEquals(listOf("报价", "客户"), parsed.tags)

        val fallback = QuickNoteTidyParser.parse("not json", raw)
        assertEquals(QuickNoteKind.NOTE, fallback.kind)
        assertEquals("明天下午三点前给客户回复报价", fallback.text)
    }

    @Test
    fun recorder_filename_parser_handles_oem_voice_and_call_names() {
        val tz = TimeZone.getTimeZone("Asia/Shanghai")
        val call = RecorderFilenameParser.parse("13800138000_20261212103000.m4a", tz)
        assertNotNull(call.startedAtMs)
        assertEquals("13800138000", call.contactOrPhone)

        val voice = RecorderFilenameParser.parse("客户评审_2026-12-12 14-05-00.wav", tz)
        assertNotNull(voice.startedAtMs)
        assertEquals("客户评审", voice.cleanTitle)
        assertTrue(RecorderFilenameParser.isAudioFile("demo.m4a"))
        assertFalse(RecorderFilenameParser.isAudioFile("notes.txt"))
    }

    @Test
    fun import_dedupe_ledger_persists_fast_and_sha_keys() {
        val tmp = File.createTempFile("tapemeet-ledger", ".json")
        try {
            tmp.delete()
            val ledger = ImportDedupeLedger(tmp)
            val k1 = ImportDedupeLedger.safKey("content://tree/doc1", 4096, 1700000000L)
            val k2 = ImportDedupeLedger.shaKey("abc123")
            assertFalse(ledger.contains(k1))
            ledger.record(k1, k2)
            assertTrue(ImportDedupeLedger(tmp).contains(k1))
            assertTrue(ImportDedupeLedger(tmp).contains(k2))
        } finally {
            tmp.delete()
        }
    }

    @Test
    fun onedrive_graph_client_encodes_approot_paths_safely() {
        val client = OneDriveGraphClient(tokenProvider = { "unused" })
        assertEquals(
            "https://graph.microsoft.com/v1.0/me/drive/special/approot:/TapeMeet/meetings/20261212_100000/summary%20v1.md:/content",
            client.itemUrl("TapeMeet/meetings/20261212_100000/summary v1.md", "/content"),
        )
    }

    @Test
    fun schedule_analytics_computes_free_slots_and_matches_recordings() {
        val base = 1_797_000_000_000L
        val h = 3_600_000L
        val ev1 = ScheduleEvent("1", "Q1 规划会", base + h, base + 2 * h)
        val ev2 = ScheduleEvent("2", "架构评审", base + 4 * h, base + 5 * h)
        val free = ScheduleAnalytics.findFreeSlots(listOf(ev1, ev2), base, base + 6 * h, minSlotMinutes = 30)
        assertEquals(3, free.size)
        assertEquals(60, free[0].durationMinutes)
        assertEquals(120, free[1].durationMinutes)
        assertEquals(60, free[2].durationMinutes)

        val matched = ScheduleAnalytics.matchRecordingToEvent(base + h + 300_000L, 45 * 60_000L, listOf(ev1, ev2))
        assertEquals("Q1 规划会", matched?.title)

        val unmatched = ScheduleAnalytics.matchRecordingToEvent(base + 2 * h + 600_000L, 45 * 60_000L, listOf(ev1, ev2))
        assertNull(unmatched)
    }

    @Test
    fun dual_source_mixer_soft_clips_and_wav_header_repairs_in_place() {
        assertEquals(32767, DualSourceAudioRecorder.mixSample(25000, 20000))
        assertEquals(-32768, DualSourceAudioRecorder.mixSample(-25000, -20000))
        assertEquals(500, DualSourceAudioRecorder.mixSample(300, 200))

        val tmp = File.createTempFile("tapemeet-wav-repair", ".wav")
        try {
            // Simulate a crashed WAV: 44-byte header with dataSize=0 + 3201 bytes (with 1 torn trailing byte)
            val payload = ByteArray(3201) { 0x12 }
            tmp.outputStream().use { out ->
                out.write(DualSourceAudioRecorder.buildWavHeader(0L))
                out.write(payload)
            }
            assertTrue(DualSourceAudioRecorder.repairWavHeaderIfNeeded(tmp))
            assertEquals(44L + 3200L, tmp.length())
            // Second pass is a no-op because header already matches actual data size
            assertFalse(DualSourceAudioRecorder.repairWavHeaderIfNeeded(tmp))
        } finally {
            tmp.delete()
        }
    }
}
