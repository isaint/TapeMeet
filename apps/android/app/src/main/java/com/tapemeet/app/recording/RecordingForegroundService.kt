package com.tapemeet.app.recording

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.MediaRecorder
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import com.tapemeet.app.MainActivity
import com.tapemeet.app.R
import com.tapemeet.app.data.model.MeetingHighlight
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File
import kotlin.math.log10

data class RecordingUiState(
    val isRecording: Boolean = false,
    val isPaused: Boolean = false,
    val stem: String = "",
    val title: String = "",
    val templateKey: String = "general",
    val systemAudioEnabled: Boolean = false,
    val systemAudioBlockedHint: Boolean = false,
    val elapsedSeconds: Long = 0,
    val amplitudeLevel: Float = 0f,
    val silenceSeconds: Int = 0,
    val highlights: List<MeetingHighlight> = emptyList(),
    val waveform: List<Float> = List(36) { 0.08f },
    val error: String? = null,
)

/**
 * Shared live-recording state holder updated by [RecordingForegroundService] and observed by Compose UI.
 */
object RecordingSessionBus {
    private val _state = MutableStateFlow(RecordingUiState())
    val state: StateFlow<RecordingUiState> = _state.asStateFlow()

    var onRecordingFinished: ((stem: String, title: String, audioPath: String, durationSec: Long, highlights: List<MeetingHighlight>, templateKey: String) -> Unit)? = null

    fun update(transform: (RecordingUiState) -> RecordingUiState) {
        _state.value = transform(_state.value)
    }

    fun reset() {
        _state.value = RecordingUiState()
    }
}

/**
 * Android 14/15-compliant microphone foreground service (`foregroundServiceType="microphone"`).
 * Records 16 kHz mono AAC-LC (`.m4a`, ~32 kbps — 1 hour ≈ 14 MB) directly to local app storage,
 * monitors silence (warns after 20s, aligned with macOS `RecorderIcon`), and supports one-tap
 * highlights with timestamps.
 */
class RecordingForegroundService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var recorder: MediaRecorder? = null
    private var dualRecorder: DualSourceAudioRecorder? = null
    @Volatile private var dualLastDbfs: Double = -96.0
    @Volatile private var dualBlockedHint: Boolean = false
    private var tickerJob: Job? = null
    private var currentOutputPath: String = ""
    private var currentStem: String = ""
    private var currentTitle: String = ""
    private var currentTemplateKey: String = "general"
    private var startedEpochMs: Long = 0L
    private var lastHighlightMs: Long = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val stem = intent.getStringExtra(EXTRA_STEM).orEmpty()
                val title = intent.getStringExtra(EXTRA_TITLE).orEmpty()
                val outputPath = intent.getStringExtra(EXTRA_OUTPUT_PATH).orEmpty()
                val templateKey = intent.getStringExtra(EXTRA_TEMPLATE_KEY).orEmpty()
                val projCode = intent.getIntExtra(EXTRA_PROJECTION_RESULT_CODE, Activity.RESULT_CANCELED)
                val projData = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(EXTRA_PROJECTION_DATA, Intent::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(EXTRA_PROJECTION_DATA)
                }
                if (stem.isNotBlank() && outputPath.isNotBlank()) {
                    startRecording(stem, title, outputPath, templateKey, projCode, projData)
                }
            }
            ACTION_PAUSE_TOGGLE -> togglePause()
            ACTION_HIGHLIGHT -> addHighlight(intent.getStringExtra(EXTRA_NOTE).orEmpty())
            ACTION_SET_TEMPLATE -> setTemplate(intent.getStringExtra(EXTRA_TEMPLATE_KEY).orEmpty())
            ACTION_STOP -> stopRecording()
        }
        return START_NOT_STICKY
    }

    private fun startRecording(
        stem: String,
        title: String,
        outputPath: String,
        templateKey: String,
        projectionResultCode: Int,
        projectionData: Intent?,
    ) {
        if (recorder != null || dualRecorder != null) return
        ensureChannel()
        currentStem = stem
        currentTitle = title.ifBlank { "现场会议" }
        val wantsSystemAudio = projectionResultCode == Activity.RESULT_OK && projectionData != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
        currentOutputPath = if (wantsSystemAudio && outputPath.endsWith(".m4a", ignoreCase = true)) {
            outputPath.dropLast(4) + ".wav"
        } else outputPath
        currentTemplateKey = templateKey.ifBlank { com.tapemeet.app.data.quality.MeetingTemplate.guessFromTitle(currentTitle).key }
        startedEpochMs = System.currentTimeMillis()
        lastHighlightMs = 0L
        dualLastDbfs = -96.0
        dualBlockedHint = false

        val notification = buildNotification(currentTitle, "00:00", paused = false)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val fgsType = if (wantsSystemAudio) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            } else {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            }
            startForeground(NOTIF_ID, notification, fgsType)
        } else {
            startForeground(NOTIF_ID, notification)
        }

        try {
            File(currentOutputPath).parentFile?.mkdirs()
            if (wantsSystemAudio) {
                val projIntent = projectionData!!
                // Android 14+ requires getMediaProjection() AFTER startForeground(MEDIA_PROJECTION)
                val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                val projection = mpm.getMediaProjection(projectionResultCode, projIntent)
                val dual = DualSourceAudioRecorder(
                    outputWav = File(currentOutputPath),
                    mediaProjection = projection,
                    onLevel = { dbfs, _, blocked ->
                        dualLastDbfs = dbfs
                        dualBlockedHint = blocked
                    },
                    onStoppedUnexpectedly = { reason ->
                        scope.launch {
                            RecordingSessionBus.update { it.copy(error = reason) }
                            stopRecording()
                        }
                    },
                )
                dual.start()
                dualRecorder = dual
            } else {
                fun openRecorder(source: Int): MediaRecorder {
                    val mr = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                        MediaRecorder(this)
                    } else {
                        @Suppress("DEPRECATION")
                        MediaRecorder()
                    }
                    try {
                        mr.setAudioSource(source)
                        mr.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                        mr.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                        mr.setAudioSamplingRate(16000)
                        mr.setAudioChannels(1)
                        mr.setAudioEncodingBitRate(32000)
                        mr.setOutputFile(currentOutputPath)
                        mr.prepare()
                        mr.start()
                        return mr
                    } catch (ex: Exception) {
                        runCatching { mr.release() }
                        throw ex
                    }
                }
                // Prefer VOICE_RECOGNITION (raw speech path without aggressive OEM noise suppression);
                // fall back cleanly to MIC if prepare()/start() rejects VOICE_RECOGNITION on this device.
                recorder = runCatching { openRecorder(MediaRecorder.AudioSource.VOICE_RECOGNITION) }
                    .getOrElse { openRecorder(MediaRecorder.AudioSource.MIC) }
            }

            RecordingSessionBus.update {
                RecordingUiState(
                    isRecording = true,
                    isPaused = false,
                    stem = currentStem,
                    title = currentTitle,
                    templateKey = currentTemplateKey,
                    systemAudioEnabled = dualRecorder?.hasSystemAudio == true,
                )
            }
            persistSession()
            startTicker()
        } catch (ex: Exception) {
            RecordingCrashRecovery.clearActive(this)
            RecordingSessionBus.update {
                it.copy(isRecording = false, error = "录音启动失败：${ex.message ?: ex.javaClass.simpleName}")
            }
            stopSelf()
        }
    }

    private fun persistSession() {
        val st = RecordingSessionBus.state.value
        RecordingCrashRecovery.persistActive(
            this,
            ActiveRecordingSession(
                stem = currentStem,
                title = currentTitle,
                audioFileName = File(currentOutputPath).name,
                startedEpochMs = startedEpochMs,
                templateKey = currentTemplateKey,
                highlights = st.highlights,
            ),
        )
    }

    private fun startTicker() {
        tickerJob?.cancel()
        var subTicks = 0
        tickerJob = scope.launch {
            while (isActive) {
                delay(200)
                val st = RecordingSessionBus.state.value
                if (!st.isRecording || st.isPaused) continue
                val normalized: Float
                val hasSignal: Boolean
                if (dualRecorder != null) {
                    val db = dualLastDbfs
                    normalized = ((db + 55.0) / 55.0).toFloat().coerceIn(0.06f, 1.0f)
                    hasSignal = db > -52.0
                } else {
                    val ampRaw = runCatching { recorder?.maxAmplitude ?: 0 }.getOrDefault(0)
                    normalized = if (ampRaw <= 0) 0.05f else {
                        val db = 20.0 * log10(ampRaw / 32767.0)
                        ((db + 55.0) / 55.0).toFloat().coerceIn(0.06f, 1.0f)
                    }
                    hasSignal = ampRaw > 300
                }
                subTicks++
                val addSecond = (subTicks % 5 == 0)
                val newElapsed = if (addSecond) st.elapsedSeconds + 1 else st.elapsedSeconds
                val newSilence = when {
                    hasSignal -> 0
                    addSecond -> st.silenceSeconds + 1
                    else -> st.silenceSeconds
                }
                val nextWave = (st.waveform.drop(1) + normalized)
                RecordingSessionBus.update {
                    it.copy(
                        elapsedSeconds = newElapsed,
                        amplitudeLevel = normalized,
                        silenceSeconds = newSilence,
                        systemAudioBlockedHint = dualBlockedHint,
                        waveform = nextWave,
                    )
                }
                if (addSecond) {
                    val mm = (newElapsed / 60).toString().padStart(2, '0')
                    val ss = (newElapsed % 60).toString().padStart(2, '0')
                    val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                    nm.notify(NOTIF_ID, buildNotification(currentTitle, "$mm:$ss", paused = false))
                }
            }
        }
    }

    private fun togglePause() {
        val st = RecordingSessionBus.state.value
        val dual = dualRecorder
        if (dual != null) {
            val nextPaused = !st.isPaused
            dual.setPaused(nextPaused)
            RecordingSessionBus.update { it.copy(isPaused = nextPaused, amplitudeLevel = if (nextPaused) 0.05f else it.amplitudeLevel) }
            return
        }
        val mr = recorder ?: return
        runCatching {
            if (st.isPaused) {
                mr.resume()
                RecordingSessionBus.update { it.copy(isPaused = false) }
            } else {
                mr.pause()
                RecordingSessionBus.update { it.copy(isPaused = true, amplitudeLevel = 0.05f) }
            }
        }
    }

    private fun addHighlight(note: String) {
        val st = RecordingSessionBus.state.value
        if (!st.isRecording) return
        // Debounce accidental double-tap on highlight button within 3 seconds (S1 MeetingLog rule)
        val now = System.currentTimeMillis()
        if (note.isBlank() && now - lastHighlightMs < 3_000L) return
        lastHighlightMs = now
        val item = MeetingHighlight(atSeconds = st.elapsedSeconds.toDouble(), note = note.ifBlank { "重点标记" })
        RecordingSessionBus.update { it.copy(highlights = it.highlights + item) }
        persistSession()
    }

    private fun setTemplate(templateKey: String) {
        if (templateKey.isBlank()) return
        currentTemplateKey = templateKey
        RecordingSessionBus.update { it.copy(templateKey = templateKey) }
        persistSession()
    }

    private fun stopRecording() {
        tickerJob?.cancel()
        val snapshot = RecordingSessionBus.state.value
        runCatching { dualRecorder?.stop() }
        dualRecorder = null
        runCatching {
            recorder?.stop()
            recorder?.release()
        }
        recorder = null
        RecordingCrashRecovery.clearActive(this)
        RecordingSessionBus.reset()
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (currentStem.isNotBlank() && currentOutputPath.isNotBlank()) {
            RecordingSessionBus.onRecordingFinished?.invoke(
                currentStem,
                currentTitle,
                currentOutputPath,
                snapshot.elapsedSeconds.coerceAtLeast(1),
                snapshot.highlights,
                currentTemplateKey,
            )
        }
        stopSelf()
    }

    private fun ensureChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.notif_channel_recording),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.notif_channel_recording_desc)
        }
        nm.createNotificationChannel(channel)
    }

    private fun buildNotification(title: String, timer: String, paused: Boolean): Notification {
        val openIntent = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val highlightIntent = PendingIntent.getService(
            this, 1, Intent(this, RecordingForegroundService::class.java).setAction(ACTION_HIGHLIGHT),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getService(
            this, 2, Intent(this, RecordingForegroundService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stateText = if (paused) "已暂停 · $timer" else "正在录音 · $timer"
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle("TapeMeet · $title")
            .setContentText(stateText)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(0, "标重点", highlightIntent)
            .addAction(0, "结束", stopIntent)
            .build()
    }

    override fun onDestroy() {
        tickerJob?.cancel()
        runCatching { dualRecorder?.stop() }
        dualRecorder = null
        runCatching { recorder?.release() }
        recorder = null
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        const val CHANNEL_ID = "tapemeet_recording"
        const val NOTIF_ID = 1001
        const val ACTION_START = "com.tapemeet.action.START"
        const val ACTION_PAUSE_TOGGLE = "com.tapemeet.action.PAUSE_TOGGLE"
        const val ACTION_HIGHLIGHT = "com.tapemeet.action.HIGHLIGHT"
        const val ACTION_SET_TEMPLATE = "com.tapemeet.action.SET_TEMPLATE"
        const val ACTION_STOP = "com.tapemeet.action.STOP"
        const val EXTRA_STEM = "stem"
        const val EXTRA_TITLE = "title"
        const val EXTRA_OUTPUT_PATH = "output_path"
        const val EXTRA_NOTE = "note"
        const val EXTRA_TEMPLATE_KEY = "template_key"
        const val EXTRA_PROJECTION_RESULT_CODE = "projection_result_code"
        const val EXTRA_PROJECTION_DATA = "projection_data"
    }
}
