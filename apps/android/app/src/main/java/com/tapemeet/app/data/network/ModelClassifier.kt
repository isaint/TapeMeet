package com.tapemeet.app.data.network

import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.DiscoveredModel

/**
 * Port of TapeMeet's 4-bucket model classifier (`azure_discovery.py` / `AzureResourceDiscovery.swift`)
 * so Android, Windows, and macOS classify gateway `/v1/models` identically.
 */
object ModelClassifier {

    private val excludedHints = listOf(
        "embedding", "embed-", "text-embedding", "ada-002", "bge-",
        "dall-e", "gpt-image", "mai-image", "flux", "stable-diffusion", "sdxl", "imagen",
        "sora", "veo",
        "tts", "text-to-speech", "audio-preview", "gpt-4o-audio",
        "moderation", "rerank", "content-safety", "document-intelligence",
        "computer-vision", "text-davinci", "babbage", "davinci", "curie",
    )

    private val chatHints = listOf(
        "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
        "o1", "o3", "o4",
        "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
        "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
        "gemini", "qwen", "command-", "jamba", "cohere", "moonshot",
    )

    private val fixedTempRegex = Regex("(^|[^a-z0-9])(o[134]|gpt-5|gpt-6)", RegexOption.IGNORE_CASE)
    private val batchRegex = Regex("(^|[-_ ])batch($|[-_ ])", RegexOption.IGNORE_CASE)
    private val smallerTierRegex = Regex("[-_](mini|nano)(?![a-z0-9])", RegexOption.IGNORE_CASE)

    fun normalizeGatewayBase(endpoint: String): String {
        var text = endpoint.trim()
        if (text.isEmpty()) return ""
        if (!text.contains("://")) text = "https://$text"
        text = text.trimEnd('/')
        for (suffix in listOf("/chat/completions", "/messages", "/audio/transcriptions", "/audio/fast-transcriptions")) {
            if (text.endsWith(suffix)) {
                text = text.removeSuffix(suffix)
                break
            }
        }
        for (suffix in listOf("/openai/v1", "/v1")) {
            if (text.endsWith(suffix)) {
                text = text.removeSuffix(suffix)
                break
            }
        }
        return text.trimEnd('/')
    }

    fun isAnthropicModel(model: String): Boolean =
        model.lowercase().contains("claude")

    fun supportsTemperature(model: String): Boolean =
        !fixedTempRegex.containsMatchIn(model)

    fun classifyGatewayModels(models: List<String>): Map<CapabilityBucket, List<DiscoveredModel>> {
        val result = CapabilityBucket.entries.associateWith { mutableListOf<DiscoveredModel>() }
        for (raw in models) {
            val id = raw.trim()
            if (id.isEmpty()) continue
            for (item in classifyOne(id)) {
                result[item.bucket]?.add(item)
            }
        }
        return result.mapValues { (_, list) ->
            list.distinctBy { "${it.bucket}|${it.id}|${it.wireFormat}" }
                .sortedWith(compareBy<DiscoveredModel> { it.priority }.thenBy { it.id.lowercase() })
        }
    }

    fun classifyOne(modelId: String): List<DiscoveredModel> {
        val n = modelId.lowercase()
        if (excludedHints.any { n.contains(it) }) return emptyList()
        if (batchRegex.containsMatchIn(n)) return emptyList()

        val isMai = n.contains("mai-transcribe") || n.contains("mai_transcribe")
        if (isMai && n.contains("stream")) {
            val prio = if (n.contains("2.5") || n.contains("2-5")) 5 else 8
            return listOf(DiscoveredModel(modelId, CapabilityBucket.SPEECH_STREAMING, "maiRealtime", prio))
        }
        if (n.contains("gpt-live-transcribe") ||
            (n.contains("realtime") && (n.contains("gpt") || n.contains("whisper") || n.contains("transcribe")))
        ) {
            val prio = when {
                n.contains("whisper") -> 18
                n.contains("live-transcribe") -> 22
                else -> 25
            }
            return listOf(DiscoveredModel(modelId, CapabilityBucket.SPEECH_STREAMING, "openaiRealtime", prio))
        }
        if (!n.contains("stream") && !n.contains("realtime") && !n.contains("live-transcribe") &&
            (isMai || n.contains("transcribe") || n.contains("whisper"))
        ) {
            val prio = when {
                n.contains("mai-transcribe-2.5") || n.contains("mai-transcribe-2-5") -> 8
                isMai -> 14
                n.contains("diarize") -> 18
                n.contains("transcribe") -> 22
                else -> 28
            }
            val wire = if (isMai) "fastTranscription" else "openaiAudio"
            return listOf(DiscoveredModel(modelId, CapabilityBucket.FAST_TRANSCRIPTION, wire, prio))
        }
        if (chatHints.none { n.contains(it) }) return emptyList()

        val anthropic = isAnthropicModel(n)
        val wire = if (anthropic) "anthropic" else "openai"
        val tierPenalty = if (smallerTierRegex.containsMatchIn(n)) 3 else 0
        val vision = isVisionCapable(n)
        val matches = mutableListOf(
            DiscoveredModel(modelId, CapabilityBucket.AI_TEXT, wire, textPriority(n, anthropic) + tierPenalty, vision)
        )
        if (vision) {
            matches.add(
                DiscoveredModel(modelId, CapabilityBucket.AI_VISION, wire, visionPriority(n) + tierPenalty, true)
            )
        }
        return matches
    }

    private fun isVisionCapable(n: String): Boolean {
        if (n.contains("claude")) return true
        if ((n.contains("gpt-4o") || n.contains("gpt-4.1") || n.contains("gpt-4-1") ||
                n.contains("gpt-4-turbo") || n.contains("gpt-4-vision") || n.contains("gpt-5") || n.contains("gpt-6")) &&
            !n.contains("codex")
        ) return true
        if ((n.contains("o3") && !n.contains("o3-mini")) || n.contains("o4-mini")) return true
        if (n.contains("gemini")) return true
        return n.contains("pixtral") || n.contains("-vl") || n.contains("grok-2-vision") || n.contains("grok-4")
    }

    private fun textPriority(n: String, anthropic: Boolean): Int = when {
        n.contains("claude-sonnet") -> 10
        n.contains("claude-opus") -> 12
        n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-5.5") || n.contains("gpt-6") -> 15
        n.contains("gpt-5") -> 18
        n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") -> 20
        n.contains("claude-haiku") -> 22
        anthropic -> 24
        n.contains("deepseek") || n.contains("kimi") || n.contains("gemini") || n.contains("grok") -> 28
        else -> 35
    }

    private fun visionPriority(n: String): Int = when {
        n.contains("claude-sonnet") -> 10
        n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-5.5") || n.contains("gpt-6") -> 14
        n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") -> 18
        n.contains("claude-opus") -> 20
        n.contains("gpt-5") -> 22
        n.contains("claude-haiku") -> 24
        n.contains("gemini") -> 26
        else -> 32
    }
}
