package com.tapemeet.app.data.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * Schema-compatible with the desktop `aimeetings-companion/1` contract so a meeting
 * recorded on Android can be opened verbatim by TapeMeet Windows / macOS and vice versa.
 */
@Serializable
data class MeetingCompanionDocument(
    val schema: String = "aimeetings-companion/1",
    val title: String = "",
    val app: String = "TapeMeet Android",
    val started: String = "",
    val stem: String = "",
    val live: Boolean = false,
    @SerialName("generated_by") val generatedBy: String = "TapeMeet",
    val state: MeetingBoardState = MeetingBoardState(),
    val speakers: List<SpeakerShare> = emptyList(),
    val highlights: List<MeetingHighlight> = emptyList(),
    val segments: List<TranscriptSegment> = emptyList(),
)

@Serializable
data class MeetingBoardState(
    val topic: String = "",
    val brief: String = "",
    val keywords: List<String> = emptyList(),
    val chapters: List<ChapterItem> = emptyList(),
    val decisions: List<String> = emptyList(),
    val openQuestions: List<String> = emptyList(),
    val todos: List<TodoItem> = emptyList(),
    val points: List<PointItem> = emptyList(),
    val templateKey: String = "general",
    val evidenceScore: EvidenceScore? = null,
)

@Serializable
data class EvidenceScore(
    val totalItems: Int = 0,
    val verifiedItems: Int = 0,
    val quoteMatched: Int = 0,
) {
    val ratio: Double get() = if (totalItems <= 0) 1.0 else verifiedItems.toDouble() / totalItems.toDouble()
}

@Serializable
data class ChapterItem(
    val at: String = "00:00",
    val title: String = "",
    val summary: String = "",
)

@Serializable
data class TodoItem(
    val text: String = "",
    val owner: String = "",
    val due: String = "",
    val done: Boolean = false,
    val quote: String = "",
    val at: String = "",
)

@Serializable
data class PointItem(
    val at: String = "00:00",
    val text: String = "",
)

@Serializable
data class SpeakerShare(
    val speaker: String = "",
    val share: Double = 0.0,
    val count: Int = 0,
)

@Serializable
data class MeetingHighlight(
    val atSeconds: Double = 0.0,
    val note: String = "",
)

@Serializable
data class TranscriptSegment(
    val offsetSeconds: Double = 0.0,
    val durationSeconds: Double = 0.0,
    val speaker: String = "说话人1",
    val text: String = "",
)

@Serializable
enum class MeetingProcessingStatus {
    RECORDED,
    TRANSCRIBING,
    SUMMARIZING,
    DONE,
    FAILED,
}

@Serializable
data class MeetingRecord(
    val stem: String,
    val title: String,
    val startedEpochMs: Long,
    val durationSeconds: Long = 0,
    val source: String = "现场录音",
    val audioFileName: String = "",
    val status: MeetingProcessingStatus = MeetingProcessingStatus.RECORDED,
    val errorMessage: String? = null,
    val brief: String = "",
    val speakerCount: Int = 0,
    val todoCount: Int = 0,
    val highlightCount: Int = 0,
)

enum class ConnectionMode {
    AZURE_SPEECH_DIRECT,
    GATEWAY_KEY,
    LOCAL_AI,
}

@Serializable
data class ConnectionConfig(
    val mode: ConnectionMode = ConnectionMode.GATEWAY_KEY,
    val gatewayEndpoint: String = "",
    val speechEndpoint: String = "",
    val speechRegion: String = "",
    val transcriptionModel: String = "mai-transcribe-2.5",
    val aiEndpoint: String = "",
    val aiModel: String = "gpt-5.4",
    val locale: String = "zh-CN",
)

enum class CapabilityBucket {
    SPEECH_STREAMING,
    FAST_TRANSCRIPTION,
    AI_TEXT,
    AI_VISION,
}

data class DiscoveredModel(
    val id: String,
    val bucket: CapabilityBucket,
    val wireFormat: String,
    val priority: Int,
    val visionCapable: Boolean = false,
)
