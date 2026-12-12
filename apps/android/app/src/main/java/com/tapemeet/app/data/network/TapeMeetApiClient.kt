package com.tapemeet.app.data.network

import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.ChapterItem
import com.tapemeet.app.data.model.ConnectionConfig
import com.tapemeet.app.data.model.ConnectionMode
import com.tapemeet.app.data.model.DiscoveredModel
import com.tapemeet.app.data.model.MeetingBoardState
import com.tapemeet.app.data.model.MeetingHighlight
import com.tapemeet.app.data.model.PointItem
import com.tapemeet.app.data.model.TodoItem
import com.tapemeet.app.data.model.TranscriptSegment
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

data class GatewayDiscoveryResult(
    val ok: Boolean,
    val message: String,
    val totalModels: Int = 0,
    val buckets: Map<CapabilityBucket, List<DiscoveredModel>> = emptyMap(),
)

/**
 * Direct HTTP client for TapeMeet's two cloud paths (no Python daemon needed on Android):
 * 1. Gateway Key (OpenAI-compatible `/v1/models`, `/v1/audio/fast-transcriptions`,
 *    `/v1/audio/transcriptions`, `/v1/chat/completions`, `/v1/messages`).
 * 2. Direct Azure Speech (`MAI-Transcribe-2.5` Enhanced Mode on `/speechtotext/transcriptions:transcribe`).
 */
class TapeMeetApiClient(
    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .build(),
) {
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()

    suspend fun discoverGateway(
        endpoint: String,
        apiKey: String,
        requireKey: Boolean = true,
    ): GatewayDiscoveryResult = withContext(Dispatchers.IO) {
        val base = ModelClassifier.normalizeGatewayBase(endpoint)
        if (base.isEmpty()) return@withContext GatewayDiscoveryResult(false, "请先填写有效的服务地址")
        if (requireKey && apiKey.isBlank()) return@withContext GatewayDiscoveryResult(false, "请先填写 API Key")

        val reqBuilder = Request.Builder().url("$base/v1/models").get()
        if (apiKey.isNotBlank()) {
            reqBuilder.header("Authorization", "Bearer ${apiKey.trim()}")
        }
        val req = reqBuilder.build()

        try {
            http.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val hint = when (resp.code) {
                        401, 403 -> "Key 无效或无权限（HTTP ${resp.code}）"
                        404 -> "找不到 /v1/models（请检查网关地址）"
                        else -> "连接失败（HTTP ${resp.code}）"
                    }
                    return@withContext GatewayDiscoveryResult(false, hint)
                }
                val root = json.parseToJsonElement(body).jsonObject
                val ids = root["data"]?.jsonArray
                    ?.mapNotNull { it.jsonObject["id"]?.jsonPrimitive?.contentOrNull }
                    ?.distinct()
                    ?.sorted()
                    .orEmpty()
                if (ids.isEmpty()) {
                    return@withContext GatewayDiscoveryResult(false, "网关响应不包含模型列表")
                }
                val buckets = ModelClassifier.classifyGatewayModels(ids)
                GatewayDiscoveryResult(
                    ok = true,
                    message = "已连接 · 发现 ${ids.size} 个模型",
                    totalModels = ids.size,
                    buckets = buckets,
                )
            }
        } catch (ex: Exception) {
            GatewayDiscoveryResult(false, "网络异常：${ex.message ?: ex.javaClass.simpleName}")
        }
    }

    suspend fun transcribe(
        config: ConnectionConfig,
        apiKey: String,
        audioFile: File,
    ): List<TranscriptSegment> = withContext(Dispatchers.IO) {
        if (!audioFile.exists()) throw IOException("录音文件不存在")
        val isLocal = config.mode == ConnectionMode.LOCAL_AI
        if (!isLocal && apiKey.isBlank()) throw IOException("未配置 API Key，请先到「连接」页完成配置")

        val isDirectAzure = config.mode == ConnectionMode.AZURE_SPEECH_DIRECT
        val model = config.transcriptionModel.trim()
        val isMai = !isLocal && (model.lowercase().contains("mai-transcribe") || model.lowercase().contains("mai_transcribe"))

        val mime = when (audioFile.extension.lowercase()) {
            "wav" -> "audio/wav"
            "flac" -> "audio/flac"
            "mp3" -> "audio/mpeg"
            else -> "audio/mp4"
        }.toMediaType()

        val (url, requestBody, headerName, headerValue) = if (isDirectAzure) {
            val base = config.speechEndpoint.trim().trimEnd('/')
            if (base.isEmpty()) throw IOException("未填写 Azure Speech Endpoint")
            val def = if (isMai || model.isEmpty()) {
                buildJsonObject {
                    put("enhancedMode", buildJsonObject {
                        put("enabled", true)
                        put("model", model.ifEmpty { "MAI-Transcribe-2.5" })
                        put("modelOptions", buildJsonObject {
                            put("timestamps", "segment")
                            put("transcribeStyle", "clean")
                        })
                    })
                    put("diarization", buildJsonObject { put("enabled", true) })
                }.toString()
            } else {
                buildJsonObject {
                    put("locales", buildJsonArray { add(JsonPrimitive(config.locale.ifBlank { "zh-CN" })) })
                    put("diarization", buildJsonObject { put("enabled", true) })
                }.toString()
            }
            val mp = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("definition", def)
                .addFormDataPart("audio", audioFile.name, audioFile.asRequestBody(mime))
                .build()
            val isBearer = apiKey.trim().startsWith("ey")
            Quad(
                "$base/speechtotext/transcriptions:transcribe?api-version=2025-10-15",
                mp,
                if (isBearer) "Authorization" else "Ocp-Apim-Subscription-Key",
                if (isBearer) "Bearer ${apiKey.trim()}" else apiKey.trim(),
            )
        } else {
            val base = ModelClassifier.normalizeGatewayBase(config.gatewayEndpoint)
            if (base.isEmpty()) throw IOException("未填写网关地址")
            if (isMai) {
                val def = buildJsonObject {
                    put("locales", buildJsonArray { add(JsonPrimitive(config.locale.ifBlank { "zh-CN" })) })
                    put("diarization", buildJsonObject { put("enabled", true) })
                }.toString()
                val mp = MultipartBody.Builder().setType(MultipartBody.FORM)
                    .addFormDataPart("model", model)
                    .addFormDataPart("definition", def)
                    .addFormDataPart("audio", audioFile.name, audioFile.asRequestBody(mime))
                    .build()
                Quad("$base/v1/audio/fast-transcriptions", mp, "Authorization", "Bearer ${apiKey.trim()}")
            } else {
                val resolvedModel = model.ifBlank { "whisper-1" }
                val respFmt = openAIAudioResponseFormat(resolvedModel)
                val mpBuilder = MultipartBody.Builder().setType(MultipartBody.FORM)
                    .addFormDataPart("model", resolvedModel)
                    .addFormDataPart("response_format", respFmt)
                if (resolvedModel.lowercase().contains("diarize")) {
                    // gpt-4o-transcribe-diarize rejects prompt and requires chunking_strategy=auto for >30s audio
                    mpBuilder.addFormDataPart("chunking_strategy", "auto")
                }
                val mp = mpBuilder
                    .addFormDataPart("file", audioFile.name, audioFile.asRequestBody(mime))
                    .build()
                Quad("$base/v1/audio/transcriptions", mp, "Authorization", "Bearer ${apiKey.trim()}")
            }
        }

        val reqBuilder = Request.Builder()
            .url(url)
            .post(requestBody)
        if (headerName.isNotBlank() && headerValue.isNotBlank() && headerValue != "Bearer ") {
            reqBuilder.header(headerName, headerValue)
        }
        val req = reqBuilder.build()

        http.newCall(req).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw IOException("转写失败（HTTP ${resp.code}）：${raw.take(220)}")
            }
            parseTranscriptResponse(raw)
        }
    }

    internal fun openAIAudioResponseFormat(model: String): String {
        val low = model.lowercase()
        return when {
            low.contains("diarize") -> "diarized_json"
            low.contains("gpt") && low.contains("transcribe") -> "json"
            else -> "verbose_json"
        }
    }

    internal fun parseTranscriptResponse(rawJson: String): List<TranscriptSegment> {
        val obj = json.parseToJsonElement(rawJson).jsonObject
        // 1) Azure Speech Fast Transcription (`phrases`)
        val phrases = obj["phrases"] as? JsonArray
        if (phrases != null && phrases.isNotEmpty()) {
            val speakerNumbers = mutableMapOf<String, Int>()
            return phrases.mapNotNull { elem ->
                val item = elem.jsonObject
                val text = item["text"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
                if (text.isEmpty()) return@mapNotNull null
                val offsetMs = item["offsetMilliseconds"]?.jsonPrimitive?.doubleOrNull ?: 0.0
                val durMs = item["durationMilliseconds"]?.jsonPrimitive?.doubleOrNull ?: 0.0
                val rawSpk = item["speaker"]?.jsonPrimitive?.contentOrNull.orEmpty()
                val spkLabel = if (rawSpk.isBlank()) "说话人1" else {
                    val idx = speakerNumbers.getOrPut(rawSpk) { speakerNumbers.size + 1 }
                    "说话人$idx"
                }
                TranscriptSegment(
                    offsetSeconds = offsetMs / 1000.0,
                    durationSeconds = durMs / 1000.0,
                    speaker = spkLabel,
                    text = text,
                )
            }
        }
        // 2) OpenAI verbose_json / diarized_json (`segments`)
        val segments = obj["segments"] as? JsonArray
        if (segments != null && segments.isNotEmpty()) {
            val speakerNumbers = mutableMapOf<String, Int>()
            return segments.mapNotNull { elem ->
                val item = elem.jsonObject
                val text = item["text"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
                if (text.isEmpty()) return@mapNotNull null
                val start = item["start"]?.jsonPrimitive?.doubleOrNull ?: 0.0
                val end = item["end"]?.jsonPrimitive?.doubleOrNull ?: start
                val rawSpk = item["speaker"]?.jsonPrimitive?.contentOrNull.orEmpty()
                val spkLabel = if (rawSpk.isBlank()) "说话人1" else {
                    val idx = speakerNumbers.getOrPut(rawSpk) { speakerNumbers.size + 1 }
                    "说话人$idx"
                }
                TranscriptSegment(start, (end - start).coerceAtLeast(0.0), spkLabel, text)
            }
        }
        // 3) Plain combinedPhrases / text fallback
        val combined = (obj["combinedPhrases"] as? JsonArray)
            ?.mapNotNull { it.jsonObject["text"]?.jsonPrimitive?.contentOrNull?.trim() }
            ?.filter { it.isNotEmpty() }
            ?.joinToString("\n")
            ?: obj["text"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        return if (combined.isBlank()) emptyList()
        else listOf(TranscriptSegment(0.0, 0.0, "说话人1", combined))
    }

    suspend fun summarize(
        config: ConnectionConfig,
        apiKey: String,
        title: String,
        segments: List<TranscriptSegment>,
        highlights: List<MeetingHighlight>,
        templateKey: String = "general",
    ): MeetingBoardState = withContext(Dispatchers.IO) {
        val model = config.aiModel.trim()
        if (model.isEmpty()) throw IOException("未配置 AI 文本模型")
        val rawEndpoint = config.aiEndpoint.ifBlank { config.gatewayEndpoint }
        val base = ModelClassifier.normalizeGatewayBase(rawEndpoint)
        if (base.isEmpty()) throw IOException("未配置 AI 模型地址")

        val anthropic = ModelClassifier.isAnthropicModel(model)
        val url = when {
            rawEndpoint.contains("/chat/completions") || rawEndpoint.contains("/messages") -> rawEndpoint.trim()
            anthropic -> "$base/v1/messages"
            else -> "$base/v1/chat/completions"
        }

        val template = com.tapemeet.app.data.quality.MeetingTemplate.fromKey(templateKey)
        val fullTranscript = buildString {
            appendLine("会议标题：$title")
            appendLine("纪要模板：${template.label}（${template.focusPrompt}）")
            if (highlights.isNotEmpty()) {
                appendLine("会中重点标记时间点（务必优先在纪要与待办中覆盖）：${highlights.joinToString(", ") { "${it.atSeconds.toInt()}s(${it.note.ifBlank { "重点" }})" }}")
            }
            appendLine()
            for (seg in segments) {
                val mm = (seg.offsetSeconds.toInt() / 60).toString().padStart(2, '0')
                val ss = (seg.offsetSeconds.toInt() % 60).toString().padStart(2, '0')
                appendLine("[$mm:$ss] ${seg.speaker}: ${seg.text}")
            }
        }
        // Honest truncation notice (S1 rule: never silently clip long transcripts without telling the model)
        val transcriptText = if (fullTranscript.length > 60_000) {
            val omitted = fullTranscript.length - 60_000
            fullTranscript.take(60_000) + "\n\n[注：会议较长，后续约 $omitted 字符未完整传入，请勿编造未出现内容]"
        } else fullTranscript

        val systemPrompt = """
            你是 TapeMeet 会议纪要助手。请严格输出一个合法 JSON 对象（不要用 markdown 代码块包裹），结构如下：
            {
              "topic": "会议主题（15字以内，禁止直接抄第一句原话）",
              "brief": "一句话核心结论（60字以内）",
              "keywords": ["关键词1", "关键词2"],
              "chapters": [{"at": "00:00", "title": "章节名", "summary": "本段要点"}],
              "decisions": ["已达成决议1（仅保留最终定论；若后面推翻前面只写后者）"],
              "openQuestions": ["待确认事项1"],
              "todos": [{"text": "明确承诺或对参会人的行动请求", "owner": "负责人（不清写待确认）", "due": "截止时间", "quote": "原话摘录(<=30字)", "at": "mm:ss"}],
              "points": [{"at": "00:00", "text": "关键观点"}]
            }
            严格遵守事实可信度规则：
            1. 模板侧重：${template.focusPrompt}
            2. 待办只收「明确承诺」和「对他人的行动请求」，不要收录泛泛想法、客观叙述或无人认领的愿望；每条待办必须先摘出原话 quote（<=30字），抄不出原话就不写。
            3. 数字、金额、人名、日期严格忠于转写原话，绝不猜测或补造。
        """.trimIndent()

        val payload = if (anthropic) {
            buildJsonObject {
                put("model", model)
                put("max_tokens", 2400)
                put("system", systemPrompt)
                put("messages", buildJsonArray {
                    add(buildJsonObject {
                        put("role", "user")
                        put("content", transcriptText)
                    })
                })
                if (ModelClassifier.supportsTemperature(model)) put("temperature", 0.2)
            }
        } else {
            buildJsonObject {
                put("model", model)
                put("messages", buildJsonArray {
                    add(buildJsonObject { put("role", "system"); put("content", systemPrompt) })
                    add(buildJsonObject { put("role", "user"); put("content", transcriptText) })
                })
                if (ModelClassifier.supportsTemperature(model)) put("temperature", 0.2)
            }
        }

        val reqBuilder = Request.Builder()
            .url(url)
            .header("Content-Type", "application/json")
            .post(payload.toString().toRequestBody(jsonMedia))
        if (apiKey.isNotBlank()) reqBuilder.header("Authorization", "Bearer ${apiKey.trim()}")
        if (anthropic) reqBuilder.header("anthropic-version", "2023-06-01")

        http.newCall(reqBuilder.build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw IOException("AI 总结失败（HTTP ${resp.code}）：${raw.take(220)}")
            }
            val text = extractCompletionText(raw)
            parseBoardState(text)
        }
    }

    suspend fun tidyQuickNote(
        config: ConnectionConfig,
        apiKey: String,
        transcript: String,
        todayIso: String,
        knownTags: List<String>,
    ): com.tapemeet.app.data.quicknote.QuickNoteTidyParser.Tidied = withContext(Dispatchers.IO) {
        val model = config.aiModel.trim()
        val rawEndpoint = config.aiEndpoint.ifBlank { config.gatewayEndpoint }
        val base = ModelClassifier.normalizeGatewayBase(rawEndpoint)
        if (model.isEmpty() || base.isEmpty()) {
            return@withContext com.tapemeet.app.data.quicknote.QuickNoteTidyParser.parse("", transcript)
        }
        val anthropic = ModelClassifier.isAnthropicModel(model)
        val url = when {
            rawEndpoint.contains("/chat/completions") || rawEndpoint.contains("/messages") -> rawEndpoint.trim()
            anthropic -> "$base/v1/messages"
            else -> "$base/v1/chat/completions"
        }
        val systemPrompt = com.tapemeet.app.data.quicknote.QuickNoteTidyParser.buildPrompt(todayIso, knownTags)
        val payload = if (anthropic) {
            buildJsonObject {
                put("model", model)
                put("max_tokens", 800)
                put("system", systemPrompt)
                put("messages", buildJsonArray {
                    add(buildJsonObject { put("role", "user"); put("content", transcript.take(6_000)) })
                })
                if (ModelClassifier.supportsTemperature(model)) put("temperature", 0.2)
            }
        } else {
            buildJsonObject {
                put("model", model)
                put("messages", buildJsonArray {
                    add(buildJsonObject { put("role", "system"); put("content", systemPrompt) })
                    add(buildJsonObject { put("role", "user"); put("content", transcript.take(6_000)) })
                })
                if (ModelClassifier.supportsTemperature(model)) put("temperature", 0.2)
            }
        }
        val reqBuilder = Request.Builder()
            .url(url)
            .header("Content-Type", "application/json")
            .post(payload.toString().toRequestBody(jsonMedia))
        if (apiKey.isNotBlank()) reqBuilder.header("Authorization", "Bearer ${apiKey.trim()}")
        if (anthropic) reqBuilder.header("anthropic-version", "2023-06-01")
        http.newCall(reqBuilder.build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                return@withContext com.tapemeet.app.data.quicknote.QuickNoteTidyParser.parse("", transcript)
            }
            com.tapemeet.app.data.quicknote.QuickNoteTidyParser.parse(extractCompletionText(raw), transcript)
        }
    }

    internal fun extractCompletionText(rawJson: String): String {
        val root = json.parseToJsonElement(rawJson).jsonObject
        // Anthropic `/v1/messages`
        (root["content"] as? JsonArray)?.let { blocks ->
            val joined = blocks.mapNotNull { it.jsonObject["text"]?.jsonPrimitive?.contentOrNull }.joinToString("\n").trim()
            if (joined.isNotEmpty()) return joined
        }
        // OpenAI `/v1/chat/completions`
        (root["choices"] as? JsonArray)?.firstOrNull()?.jsonObject
            ?.get("message")?.jsonObject
            ?.get("content")?.jsonPrimitive?.contentOrNull
            ?.let { return it.trim() }
        return rawJson.trim()
    }

    internal fun parseBoardState(rawText: String): MeetingBoardState {
        val cleaned = rawText
            .removePrefix("```json").removePrefix("```")
            .removeSuffix("```").trim()
        val start = cleaned.indexOf('{')
        val end = cleaned.lastIndexOf('}')
        if (start < 0 || end <= start) {
            return MeetingBoardState(brief = cleaned.take(240))
        }
        val slice = cleaned.substring(start, end + 1)
        val obj = runCatching { json.parseToJsonElement(slice).jsonObject }.getOrNull()
            ?: return MeetingBoardState(brief = cleaned.take(240))

        fun strList(key: String): List<String> =
            (obj[key] as? JsonArray)?.mapNotNull { it.jsonPrimitive.contentOrNull?.trim() }?.filter { it.isNotEmpty() }.orEmpty()

        val chapters = (obj["chapters"] as? JsonArray)?.mapNotNull { el ->
            val o = el as? JsonObject ?: return@mapNotNull null
            ChapterItem(
                at = o["at"]?.jsonPrimitive?.contentOrNull ?: "00:00",
                title = o["title"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                summary = o["summary"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            )
        }.orEmpty()

        val todos = (obj["todos"] as? JsonArray)?.mapNotNull { el ->
            when (el) {
                is JsonObject -> TodoItem(
                    text = el["text"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    owner = el["owner"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    due = el["due"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    done = el["done"]?.jsonPrimitive?.booleanOrNull ?: false,
                    quote = el["quote"]?.jsonPrimitive?.contentOrNull.orEmpty().take(60),
                    at = el["at"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                ).takeIf { it.text.isNotBlank() }
                is JsonPrimitive -> el.contentOrNull?.takeIf { it.isNotBlank() }?.let { TodoItem(text = it) }
                else -> null
            }
        }.orEmpty()

        val points = (obj["points"] as? JsonArray)?.mapNotNull { el ->
            val o = el as? JsonObject ?: return@mapNotNull null
            PointItem(
                at = o["at"]?.jsonPrimitive?.contentOrNull ?: "00:00",
                text = o["text"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            ).takeIf { it.text.isNotBlank() }
        }.orEmpty()

        return MeetingBoardState(
            topic = obj["topic"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            brief = obj["brief"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            keywords = strList("keywords"),
            chapters = chapters,
            decisions = strList("decisions"),
            openQuestions = strList("openQuestions"),
            todos = todos,
            points = points,
        )
    }

    private data class Quad<A, B, C, D>(val first: A, val second: B, val third: C, val fourth: D)
}
