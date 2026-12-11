package com.tapemeet.app.data.network

import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.DiscoveredModel

/**
 * Port of TapeMeet's 4-gate + 4-bucket model classifier (`azure_discovery.py` /
 * `AzureResourceDiscovery.swift`), verified against `tests/fixtures/azure_discovery_parity.json`
 * so Android, Windows, and macOS stay strictly aligned.
 */
object ModelClassifier {

    private val excludedHints = listOf(
        "embedding", "embed-", "text-embedding", "ada-002", "bge-",
        "dall-e", "gpt-image", "mai-image", "flux", "stable-diffusion", "sdxl", "imagen",
        "sora", "veo",
        "tts", "text-to-speech", "audio-preview", "gpt-4o-audio",
        "moderation", "rerank", "content-safety", "document-intelligence",
        "computer-vision", "text-davinci", "babbage", "davinci", "curie",
        "-ocr", "ocr-", "decision-", "microsoft-decision",
    )

    private val chatHints = listOf(
        "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
        "o1", "o3", "o4",
        "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
        "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
        "gemini", "qwen", "command-", "jamba", "cohere", "moonshot", "glm-", "fw-glm",
    )

    private val chatFormats = listOf(
        "anthropic", "openai", "deepseek", "mistral", "meta", "xai", "moonshot", "cohere", "google", "fireworks", "microsoft",
    )

    private val fixedTempRegex = Regex("(^|[^a-z0-9])(o[134]|gpt-5|gpt-6)", RegexOption.IGNORE_CASE)
    private val batchRegex = Regex("(^|[-_ ])batch($|[-_ ])", RegexOption.IGNORE_CASE)
    private val smallerTierRegex = Regex("[-_](mini|nano)(?![a-z0-9])", RegexOption.IGNORE_CASE)

    fun normalizeGatewayBase(endpoint: String): String {
        var text = endpoint.trim()
        if (text.isEmpty()) return ""
        if (!text.contains("://")) {
            val isLocal = isLocalAddress(text)
            text = (if (isLocal) "http://" else "https://") + text
        }
        text = text.trimEnd('/')
        for (suffix in listOf("/chat/completions", "/messages", "/audio/transcriptions", "/audio/fast-transcriptions", "/api/tags")) {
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

    fun isLocalAddress(endpoint: String): Boolean {
        val cleaned = endpoint.trim().lowercase()
            .removePrefix("http://").removePrefix("https://")
            .substringBefore("/").substringBefore(":")
        return cleaned == "localhost" || cleaned == "127.0.0.1" || cleaned == "10.0.2.2" ||
            cleaned.startsWith("192.168.") || cleaned.startsWith("10.") || cleaned.endsWith(".local")
    }

    fun isAnthropicModel(model: String, format: String = ""): Boolean =
        model.lowercase().contains("claude") || format.lowercase().contains("anthropic")

    fun supportsTemperature(model: String): Boolean =
        !fixedTempRegex.containsMatchIn(model)

    fun classifyGatewayModels(models: List<String>): Map<CapabilityBucket, List<DiscoveredModel>> {
        val result = CapabilityBucket.entries.associateWith { mutableListOf<DiscoveredModel>() }
        for (raw in models) {
            val id = raw.trim()
            if (id.isEmpty()) continue
            for (item in classifyOne(id).first) {
                result[item.bucket]?.add(item)
            }
        }
        return result.mapValues { (_, list) ->
            list.distinctBy { "${it.bucket}|${it.id}|${it.wireFormat}" }
                .sortedWith(compareBy<DiscoveredModel> { it.priority }.thenBy { it.id.lowercase() })
        }
    }

    /**
     * 4-gate classifier matching `azure_discovery.py` and `AzureResourceDiscovery.swift`.
     * Returns `(matches, filterReasonOrNull)` where filterReason is one of
     * `notReady`, `batchSku`, `excludedTask`, `conversationalRealtime`, `nonChatCapability`.
     */
    fun classifyOne(
        deploymentId: String,
        modelName: String = deploymentId,
        format: String = "",
        capabilities: Map<String, String> = emptyMap(),
        provisioningState: String = "Succeeded",
        skuName: String = "",
    ): Pair<List<DiscoveredModel>, String?> {
        // Gate 1: provisioningState must be ready
        val st = provisioningState.lowercase()
        if (st.isNotEmpty() && st !in setOf("succeeded", "accepted", "updating")) {
            return emptyList<DiscoveredModel>() to "notReady"
        }
        // Gate 2: Batch SKUs are non-interactive
        val n = "$deploymentId $modelName".lowercase()
        val fmt = format.lowercase()
        if (skuName.lowercase().contains("batch") || batchRegex.containsMatchIn(n)) {
            return emptyList<DiscoveredModel>() to "batchSku"
        }
        // Gate 3: Excluded task families (embeddings, image gen, OCR, rerank, decision, TTS)
        if (excludedHints.any { n.contains(it) }) {
            return emptyList<DiscoveredModel>() to "excludedTask"
        }

        // Speech streaming bucket
        val isMai = n.contains("mai-transcribe") || n.contains("mai_transcribe")
        val rtSttCap = capabilities["realtimeTranscription"].equals("true", ignoreCase = true)
        if (isMai && (n.contains("stream") || rtSttCap)) {
            val prio = if (n.contains("2.5") || n.contains("2-5")) 5 else 8
            return listOf(DiscoveredModel(deploymentId, CapabilityBucket.SPEECH_STREAMING, "maiRealtime", prio)) to null
        }
        if (rtSttCap || n.contains("gpt-live-transcribe") || (n.contains("realtime") && (n.contains("whisper") || n.contains("transcribe")))) {
            val prio = if (n.contains("whisper")) 18 else 22
            return listOf(DiscoveredModel(deploymentId, CapabilityBucket.SPEECH_STREAMING, "openaiRealtime", prio)) to null
        }

        // Fast transcription / audio bucket (matched BEFORE conversational realtime:
        // gpt-4o-transcribe / gpt-transcribe carry both audioTranscriptions=true and realtime=true in ARM)
        val audioSttCap = capabilities["audioTranscriptions"].equals("true", ignoreCase = true)
        if (!n.contains("stream") && !n.contains("realtime") && !n.contains("live-transcribe") &&
            (audioSttCap || isMai || n.contains("transcribe") || n.contains("whisper"))
        ) {
            val prio = when {
                n.contains("mai-transcribe-2.5") || n.contains("mai-transcribe-2-5") -> 8
                isMai -> 14
                n.contains("diarize") -> 18
                n.contains("transcribe") -> 22
                else -> 28
            }
            val wire = if (isMai) "fastTranscription" else "openaiAudio"
            return listOf(DiscoveredModel(deploymentId, CapabilityBucket.FAST_TRANSCRIPTION, wire, prio)) to null
        }

        // Conversational / live / translation realtime models (e.g. gpt-realtime-mini, gpt-live-1) are NOT STT models
        if (n.contains("realtime") ||
            n.contains("gpt-live") ||
            capabilities["realtime"].equals("true", ignoreCase = true) ||
            capabilities["realtimeLive"].equals("true", ignoreCase = true) ||
            capabilities["realtimeTranslation"].equals("true", ignoreCase = true)
        ) {
            return emptyList<DiscoveredModel>() to "conversationalRealtime"
        }

        // Gate 4: Explicit non-chat capability (e.g. codex with chatCompletion=false)
        val chatCap = capabilities["chatCompletion"]
        if (chatCap.equals("false", ignoreCase = true)) {
            return emptyList<DiscoveredModel>() to "nonChatCapability"
        }
        if (n.contains("codex") && !chatCap.equals("true", ignoreCase = true)) {
            return emptyList<DiscoveredModel>() to "nonChatCapability"
        }

        if (chatHints.none { n.contains(it) } && chatFormats.none { fmt.contains(it) }) {
            return emptyList<DiscoveredModel>() to "excludedTask"
        }

        val anthropic = isAnthropicModel(n, fmt)
        val wire = if (anthropic) "anthropic" else "openai"
        val tierPenalty = if (smallerTierRegex.containsMatchIn(n)) 3 else 0
        val vision = isVisionCapable(n, fmt, capabilities)
        val matches = mutableListOf(
            DiscoveredModel(deploymentId, CapabilityBucket.AI_TEXT, wire, textPriority(n, anthropic) + tierPenalty, vision)
        )
        if (vision) {
            matches.add(
                DiscoveredModel(deploymentId, CapabilityBucket.AI_VISION, wire, visionPriority(n) + tierPenalty, true)
            )
        }
        return matches to null
    }

    private fun isVisionCapable(n: String, fmt: String, capabilities: Map<String, String>): Boolean {
        if (capabilities["vision"].equals("true", ignoreCase = true)) return true
        if (n.contains("claude") || fmt.contains("anthropic")) return true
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
        n.contains("mai-thinking") || n.contains("mai-ds") || n.contains("mai-1") || n.contains("mai-2") -> 23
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
