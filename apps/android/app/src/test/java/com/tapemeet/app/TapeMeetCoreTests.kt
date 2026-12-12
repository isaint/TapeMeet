package com.tapemeet.app

import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.ChapterItem
import com.tapemeet.app.data.model.MeetingBoardState
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingHighlight
import com.tapemeet.app.data.model.TodoItem
import com.tapemeet.app.data.model.TranscriptSegment
import com.tapemeet.app.data.network.ModelClassifier
import com.tapemeet.app.data.network.TapeMeetApiClient
import com.tapemeet.app.data.storage.MarkdownSummaryFormatter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TapeMeetCoreTests {

    @Test
    fun gateway_base_normalizes_pasted_urls() {
        assertEquals("https://gw.contoso.example", ModelClassifier.normalizeGatewayBase("gw.contoso.example/v1/chat/completions"))
        assertEquals("https://gw.contoso.example", ModelClassifier.normalizeGatewayBase("https://gw.contoso.example/openai/v1/"))
        assertEquals("http://127.0.0.1:11434", ModelClassifier.normalizeGatewayBase("127.0.0.1:11434/api/tags"))
        assertEquals("http://192.168.1.10:8000", ModelClassifier.normalizeGatewayBase("192.168.1.10:8000/v1"))
        assertTrue(ModelClassifier.isLocalAddress("http://localhost:8000"))
        assertFalse(ModelClassifier.isLocalAddress("https://gw.contoso.example"))
        assertEquals("", ModelClassifier.normalizeGatewayBase("   "))
    }

    @Test
    fun model_classifier_matches_desktop_four_buckets() {
        val buckets = ModelClassifier.classifyGatewayModels(
            listOf(
                "mai-transcribe-2.5",
                "mai-transcribe-2.5-streaming",
                "whisper-1",
                "claude-sonnet-5",
                "gpt-6-luna",
                "gpt-5.4-mini-batch",
                "text-embedding-3-large",
                "mai-image-2.6",
            )
        )
        assertEquals("mai-transcribe-2.5-streaming", buckets[CapabilityBucket.SPEECH_STREAMING]?.first()?.id)
        assertEquals("mai-transcribe-2.5", buckets[CapabilityBucket.FAST_TRANSCRIPTION]?.first()?.id)
        assertEquals("claude-sonnet-5", buckets[CapabilityBucket.AI_TEXT]?.first()?.id)
        assertTrue(buckets[CapabilityBucket.AI_VISION]?.any { it.id == "gpt-6-luna" } == true)
        assertFalse(buckets.values.flatten().any { it.id.contains("batch") || it.id.contains("embed") || it.id.contains("image") })
    }

    @Test
    fun reasoning_models_omit_temperature() {
        assertFalse(ModelClassifier.supportsTemperature("gpt-6-luna"))
        assertFalse(ModelClassifier.supportsTemperature("gpt-5.4"))
        assertFalse(ModelClassifier.supportsTemperature("o4-mini"))
        assertTrue(ModelClassifier.supportsTemperature("claude-sonnet-5"))
        assertTrue(ModelClassifier.supportsTemperature("gpt-4.1"))
    }

    @Test
    fun api_client_parses_azure_fast_transcription_and_openai_segments() {
        val client = TapeMeetApiClient()
        val azure = client.parseTranscriptResponse(
            """
            {"phrases":[
              {"speaker":0,"offsetMilliseconds":1000,"durationMilliseconds":4000,"text":"大家好，今天评审发布计划。"},
              {"speaker":1,"offsetMilliseconds":5500,"durationMilliseconds":3000,"text":"收到，周五前完成测试。"}
            ]}
            """.trimIndent()
        )
        assertEquals(2, azure.size)
        assertEquals("说话人1", azure[0].speaker)
        assertEquals("说话人2", azure[1].speaker)
        assertEquals(1.0, azure[0].offsetSeconds, 0.01)

        val openai = client.parseTranscriptResponse(
            """{"segments":[{"start":0.5,"end":2.5,"speaker":"A","text":"Hello TapeMeet"}]}"""
        )
        assertEquals(1, openai.size)
        assertEquals("Hello TapeMeet", openai[0].text)
    }

    @Test
    fun api_client_extracts_anthropic_and_openai_board_json() {
        val client = TapeMeetApiClient()
        val raw = """
            {"content":[{"type":"text","text":"```json\n{\"topic\":\"发布评审\",\"brief\":\"周五上线\",\"decisions\":[\"采用 MAI-Transcribe-2.5\"],\"todos\":[{\"text\":\"完成测试\",\"owner\":\"我\",\"due\":\"周四\"}]}\n```"}]}
        """.trimIndent()
        val state = client.parseBoardState(client.extractCompletionText(raw))
        assertEquals("发布评审", state.topic)
        assertEquals("周五上线", state.brief)
        assertEquals(listOf("采用 MAI-Transcribe-2.5"), state.decisions)
        assertEquals(1, state.todos.size)
        assertEquals("我", state.todos[0].owner)
    }

    @Test
    fun markdown_summary_matches_desktop_frontmatter_and_sections() {
        val segments = listOf(
            TranscriptSegment(0.0, 5.0, "说话人1", "今天同步 TapeMeet 进度"),
            TranscriptSegment(6.0, 4.0, "说话人2", "收到，周四前完成回归"),
        )
        val doc = MeetingCompanionDocument(
            title = "TapeMeet 同步会",
            started = "2026-12-10T09:00:00Z",
            stem = "20261210_090000",
            state = MeetingBoardState(
                topic = "TapeMeet 同步会",
                brief = "同步发布进度并确认周四回归。",
                keywords = listOf("TapeMeet", "Android"),
                decisions = listOf("首版聚焦线下录音"),
                todos = listOf(TodoItem("完成 Android MVP", "我", "本周")),
                chapters = listOf(ChapterItem("00:00", "进度同步", "确认里程碑")),
            ),
            speakers = MarkdownSummaryFormatter.computeSpeakerShares(segments),
            highlights = listOf(MeetingHighlight(5.0, "关键结论")),
            segments = segments,
        )
        val md = MarkdownSummaryFormatter.render(doc)
        assertTrue(md.contains("generated_by: TapeMeet"))
        assertTrue(md.contains("## 谁说了多少"))
        assertTrue(md.contains("### 已定"))
        assertTrue(md.contains("- [ ] 完成 Android MVP（我），截止：本周"))
        assertTrue(md.contains("## 会中重点标记"))
        assertTrue(md.contains("## 全文"))
    }

    @Test
    fun shared_azure_discovery_parity_fixture_matches_macos_and_windows() {
        val fixtureFile = listOf(
            java.io.File("../../../tests/fixtures/azure_discovery_parity.json"),
            java.io.File("../../tests/fixtures/azure_discovery_parity.json"),
        ).firstOrNull { it.exists() } ?: error("Shared parity fixture not found")

        val json = kotlinx.serialization.json.Json { ignoreUnknownKeys = true }
        val root = json.parseToJsonElement(fixtureFile.readText(Charsets.UTF_8)).let { it as kotlinx.serialization.json.JsonObject }
        val deploymentsByAccount = root["deployments"] as kotlinx.serialization.json.JsonObject
        val expected = root["expected"] as kotlinx.serialization.json.JsonObject

        val aiText = mutableSetOf<String>()
        val aiVision = mutableSetOf<String>()
        val filtered = mutableMapOf<String, String>()

        for ((_, accBlock) in deploymentsByAccount) {
            val values = (accBlock as kotlinx.serialization.json.JsonObject)["value"] as kotlinx.serialization.json.JsonArray
            for (itemEl in values) {
                val item = itemEl as kotlinx.serialization.json.JsonObject
                val depName = (item["name"] as kotlinx.serialization.json.JsonPrimitive).content
                val skuName = ((item["sku"] as? kotlinx.serialization.json.JsonObject)?.get("name") as? kotlinx.serialization.json.JsonPrimitive)?.content.orEmpty()
                val props = item["properties"] as kotlinx.serialization.json.JsonObject
                val provState = (props["provisioningState"] as? kotlinx.serialization.json.JsonPrimitive)?.content ?: "Succeeded"
                val model = props["model"] as kotlinx.serialization.json.JsonObject
                val modelName = (model["name"] as? kotlinx.serialization.json.JsonPrimitive)?.content ?: depName
                val format = (model["format"] as? kotlinx.serialization.json.JsonPrimitive)?.content.orEmpty()
                val capsObj = props["capabilities"] as? kotlinx.serialization.json.JsonObject
                val caps = capsObj?.mapValues { (_, v) -> (v as? kotlinx.serialization.json.JsonPrimitive)?.content.orEmpty() }.orEmpty()

                val (matches, reason) = ModelClassifier.classifyOne(
                    deploymentId = depName,
                    modelName = modelName,
                    format = format,
                    capabilities = caps,
                    provisioningState = provState,
                    skuName = skuName,
                )
                if (reason != null) filtered[depName] = reason
                for (m in matches) {
                    if (m.bucket == CapabilityBucket.AI_TEXT) aiText.add(m.id)
                    if (m.bucket == CapabilityBucket.AI_VISION) aiVision.add(m.id)
                }
            }
        }

        val expectedText = (expected["aiTextModels"] as kotlinx.serialization.json.JsonArray).map { (it as kotlinx.serialization.json.JsonPrimitive).content }.toSet()
        val expectedVision = (expected["aiVisionModels"] as kotlinx.serialization.json.JsonArray).map { (it as kotlinx.serialization.json.JsonPrimitive).content }.toSet()
        val expectedFiltered = (expected["filteredDeployments"] as kotlinx.serialization.json.JsonObject).mapValues { (_, v) -> (v as kotlinx.serialization.json.JsonPrimitive).content }

        assertEquals(expectedText, aiText)
        assertEquals(expectedVision, aiVision)
        for ((name, expectedReason) in expectedFiltered) {
            assertEquals("Filter mismatch for $name", expectedReason, filtered[name])
        }
    }

    @Test
    fun mai_and_openai_audio_edge_cases_match_macos() {
        // gpt-4o-transcribe carries BOTH audioTranscriptions=true and realtime=true in Azure ARM
        val (gptTr, gptTrReason) = ModelClassifier.classifyOne(
            deploymentId = "gpt-4o-transcribe",
            modelName = "gpt-4o-transcribe",
            format = "OpenAI",
            capabilities = mapOf("audioTranscriptions" to "true", "realtime" to "true"),
        )
        assertEquals(null, gptTrReason)
        assertEquals(CapabilityBucket.FAST_TRANSCRIPTION, gptTr.first().bucket)
        assertEquals("openaiAudio", gptTr.first().wireFormat)

        // Deployed MAI-Transcribe-2-Streaming via realtimeTranscription capability
        val (maiStream, maiStreamReason) = ModelClassifier.classifyOne(
            deploymentId = "my-mai-stream",
            modelName = "MAI-Transcribe-2-Streaming",
            format = "Microsoft",
            capabilities = mapOf("realtimeTranscription" to "true"),
        )
        assertEquals(null, maiStreamReason)
        assertEquals(CapabilityBucket.SPEECH_STREAMING, maiStream.first().bucket)
        assertEquals("maiRealtime", maiStream.first().wireFormat)

        // MAI-Thinking-1 chat model
        val (maiThink, maiThinkReason) = ModelClassifier.classifyOne(
            deploymentId = "MAI-Thinking-1",
            modelName = "MAI-Thinking-1",
            format = "Microsoft",
            capabilities = mapOf("chatCompletion" to "true"),
        )
        assertEquals(null, maiThinkReason)
        assertEquals(CapabilityBucket.AI_TEXT, maiThink.first().bucket)
        assertEquals(23, maiThink.first().priority)

        // Conversational / live realtime filtered out
        val (_, liveReason) = ModelClassifier.classifyOne(
            deploymentId = "gpt-live-1.1",
            modelName = "gpt-live-1.1",
            format = "OpenAI",
            capabilities = mapOf("realtimeLive" to "true"),
        )
        assertEquals("conversationalRealtime", liveReason)

        // OpenAI Audio response_format rules
        val client = TapeMeetApiClient()
        assertEquals("diarized_json", client.openAIAudioResponseFormat("gpt-4o-transcribe-diarize"))
        assertEquals("json", client.openAIAudioResponseFormat("gpt-4o-transcribe"))
        assertEquals("json", client.openAIAudioResponseFormat("gpt-transcribe"))
        assertEquals("verbose_json", client.openAIAudioResponseFormat("whisper-1"))
    }

    @Test
    fun subtitleExportsRenderValidSrtAndVtt() {
        val segs = listOf(
            TranscriptSegment(speaker = "Speaker 1", text = "Hello & <team>", offsetSeconds = 1.5),
            TranscriptSegment(speaker = "Speaker 2", text = "Next --> step", offsetSeconds = 4.0)
        )
        val srt = MarkdownSummaryFormatter.renderSrt(segs)
        assertTrue(srt.startsWith("1\n00:00:01,500 --> "))
        assertTrue(srt.contains("Speaker 1: Hello & <team>"))
        assertTrue(srt.contains("2\n00:00:04,000 --> "))

        val vtt = MarkdownSummaryFormatter.renderVtt(segs)
        assertTrue(vtt.startsWith("WEBVTT\n\n"))
        assertTrue(vtt.contains("00:00:01.500 --> "))
        assertTrue(vtt.contains("<v Speaker 1>Hello &amp; &lt;team&gt;"))
        assertTrue(vtt.contains("<v Speaker 2>Next --&gt; step"))

        assertEquals("", MarkdownSummaryFormatter.renderSrt(emptyList()))
        assertEquals("WEBVTT\n", MarkdownSummaryFormatter.renderVtt(emptyList()))
    }
}
