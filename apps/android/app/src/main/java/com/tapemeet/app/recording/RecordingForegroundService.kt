package com.tapemeet.app.recording

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.MediaRecorder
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

    var onRecordingFinished: ((stem: String, title: String, audioPath: String, durationSec: Long, highlights: List<MeetingHighlight>) -> Unit)? = null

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
    private var tickerJob: Job? = null
    private var currentOutputPath: String = ""
    private var currentStem: String = ""
    private var currentTitle: String = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val stem = intent.getStringExtra(EXTRA_STEM).orEmpty()
                val title = intent.getStringExtra(EXTRA_TITLE).orEmpty()
                val outputPath = intent.getStringExtra(EXTRA_OUTPUT_PATH).orEmpty()
                if (stem.isNotBlank() && outputPath.isNotBlank()) {
                    startRecording(stem, title, outputPath)
                }
            }
            ACTION_PAUSE_TOGGLE -> togglePause()
            ACTION_HIGHLIGHT -> addHighlight(intent.getStringExtra(EXTRA_NOTE).orEmpty())
            ACTION_STOP -> stopRecording()
        }
        return START_NOT_STICKY
    }

    private fun startRecording(stem: String, title: String, outputPath: String) {
        if (recorder != null) return
        ensureChannel()
        currentStem = stem
        currentTitle = title.ifBlank { "现场会议" }
        currentOutputPath = outputPath

        val notification = buildNotification(currentTitle, "00:00", paused = false)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIF_ID, notification)
        }

        try {
            File(outputPath).parentFile?.mkdirs()
            val mr = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                MediaRecorder(this)
            } else {
                @Suppress("DEPRECATION")
                MediaRecorder()
            }
            mr.setAudioSource(MediaRecorder.AudioSource.MIC)
            mr.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            mr.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            mr.setAudioSamplingRate(16000)
            mr.setAudioChannels(1)
            mr.setAudioEncodingBitRate(32000)
            mr.setOutputFile(outputPath)
            mr.prepare()
            mr.start()
            recorder = mr

            RecordingSessionBus.update {
                RecordingUiState(
                    isRecording = true,
                    isPaused = false,
                    stem = currentStem,
                    title = currentTitle,
                )
            }
            startTicker()
        } catch (ex: Exception) {
            RecordingSessionBus.update {
                it.copy(isRecording = false, error = "录音启动失败：${ex.message ?: ex.javaClass.simpleName}")
            }
            stopSelf()
        }
    }

    private fun startTicker() {
        tickerJob?.cancel()
        var subTicks = 0
        tickerJob = scope.launch {
            while (isActive) {
                delay(200)
                val st = RecordingSessionBus.state.value
                if (!st.isRecording || st.isPaused) continue
                val ampRaw = runCatching { recorder?.maxAmplitude ?: 0 }.getOrDefault(0)
                val normalized = if (ampRaw <= 0) 0.05f else {
                    val db = 20.0 * log10(ampRaw / 32767.0)
                    ((db + 55.0) / 55.0).toFloat().coerceIn(0.06f, 1.0f)
                }
                subTicks++
                val addSecond = (subTicks % 5 == 0)
                val newElapsed = if (addSecond) st.elapsedSeconds + 1 else st.elapsedSeconds
                val newSilence = when {
                    ampRaw > 300 -> 0
                    addSecond -> st.silenceSeconds + 1
                    else -> st.silenceSeconds
                }
                val nextWave = (st.waveform.drop(1) + normalized)
                RecordingSessionBus.update {
                    it.copy(
                        elapsedSeconds = newElapsed,
                        amplitudeLevel = normalized,
                        silenceSeconds = newSilence,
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
        val mr = recorder ?: return
        val st = RecordingSessionBus.state.value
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
        val item = MeetingHighlight(atSeconds = st.elapsedSeconds.toDouble(), note = note.ifBlank { "重点标记" })
        RecordingSessionBus.update { it.copy(highlights = it.highlights + item) }
    }

    private fun stopRecording() {
        tickerJob?.cancel()
        val snapshot = RecordingSessionBus.state.value
        runCatching {
            recorder?.stop()
            recorder?.release()
        }
        recorder = null
        RecordingSessionBus.reset()
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (currentStem.isNotBlank() && currentOutputPath.isNotBlank()) {
            RecordingSessionBus.onRecordingFinished?.invoke(
                currentStem,
                currentTitle,
                currentOutputPath,
                snapshot.elapsedSeconds.coerceAtLeast(1),
                snapshot.highlights,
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
        const val ACTION_STOP = "com.tapemeet.action.STOP"
        const val EXTRA_STEM = "stem"
        const val EXTRA_TITLE = "title"
        const val EXTRA_OUTPUT_PATH = "output_path"
        const val EXTRA_NOTE = "note"
    }
}
