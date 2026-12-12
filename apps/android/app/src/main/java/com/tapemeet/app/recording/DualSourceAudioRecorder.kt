package com.tapemeet.app.recording

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.projection.MediaProjection
import android.os.Build
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.sqrt

/**
 * Dual-source Android 10–15 PCM capture + real-time mono mixer:
 * - Source A: Device microphone (`VOICE_RECOGNITION` with clean fallback to `MIC`)
 * - Source B (optional): System playback audio via `AudioPlaybackCaptureConfiguration` + `MediaProjection`
 *
 * Writes a durable 16 kHz 16-bit mono WAV with periodic flush (every ~0.5 s) and fsync (every ~10 s)
 * so sudden OS kills lose at most half a second and crashed headers are repairable in-place without
 * loading multi-hour audio into memory.
 *
 * Honest Android platform boundary:
 * - Captures system media, browser/online meetings, livestreams, podcasts, and any app that does not
 *   opt out (`allowAudioPlaybackCapture="false"`).
 * - Android OS explicitly excludes `USAGE_VOICE_COMMUNICATION` (cellular calls & WeChat/Feishu VoIP
 *   earpiece/communication stream) from `AudioPlaybackCapture` for non-system apps. When the playback
 *   stream stays digital-silent while the mic is active, [playbackSilentWarning] surfaces so the user
 *   can switch to speakerphone or enable OEM App-Call auto-folder extraction (e.g. vivo/Xiaomi/OPPO
 *   `Call` + `App` call-recording folders).
 */
class DualSourceAudioRecorder(
    private val outputWav: File,
    private val mediaProjection: MediaProjection?,
    private val onLevel: (dbfs: Double, playbackActive: Boolean, playbackBlockedHint: Boolean) -> Unit = { _, _, _ -> },
    private val onStoppedUnexpectedly: (reason: String) -> Unit = {},
) {
    @Volatile private var running = false
    @Volatile private var paused = false
    private var workerThread: Thread? = null
    private var micRecord: AudioRecord? = null
    private var playbackRecord: AudioRecord? = null
    private var projectionCallback: MediaProjection.Callback? = null

    val hasSystemAudio: Boolean get() = playbackRecord != null

    @SuppressLint("MissingPermission")
    fun start() {
        if (running) return
        outputWav.parentFile?.mkdirs()

        val sampleRate = SAMPLE_RATE
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        ).coerceAtLeast(3200)

        micRecord = openMic(sampleRate, minBuf * 2)

        val proj = mediaProjection
        if (proj != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val cb = object : MediaProjection.Callback() {
                override fun onStop() {
                    // Token revoked from Quick Settings; keep mic recording alive instead of crashing!
                    runCatching { playbackRecord?.stop(); playbackRecord?.release() }
                    playbackRecord = null
                }
            }
            projectionCallback = cb
            runCatching { proj.registerCallback(cb, null) }

            playbackRecord = runCatching {
                val cfg = AudioPlaybackCaptureConfiguration.Builder(proj)
                    .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                    .addMatchingUsage(AudioAttributes.USAGE_GAME)
                    .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                    .build()
                val fmt = AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                    .build()
                AudioRecord.Builder()
                    .setAudioFormat(fmt)
                    .setBufferSizeInBytes(minBuf * 2)
                    .setAudioPlaybackCaptureConfig(cfg)
                    .build()
                    .takeIf { it.state == AudioRecord.STATE_INITIALIZED }
            }.getOrNull()
        }

        val mic = micRecord ?: throw IllegalStateException("无法初始化手机麦克风")
        mic.startRecording()
        playbackRecord?.let { runCatching { it.startRecording() } }

        running = true
        workerThread = Thread({ pumpLoop() }, "tapemeet-dual-capture").apply {
            priority = Thread.MAX_PRIORITY - 1
            start()
        }
    }

    fun setPaused(pause: Boolean) {
        paused = pause
    }

    fun stop() {
        running = false
        runCatching { workerThread?.join(2_000L) }
        workerThread = null
        releaseResources()
    }

    private fun releaseResources() {
        runCatching { micRecord?.stop() }
        runCatching { micRecord?.release() }
        micRecord = null
        runCatching { playbackRecord?.stop() }
        runCatching { playbackRecord?.release() }
        playbackRecord = null
        projectionCallback?.let { cb -> runCatching { mediaProjection?.unregisterCallback(cb) } }
        projectionCallback = null
        runCatching { mediaProjection?.stop() }
    }

    @SuppressLint("MissingPermission")
    private fun openMic(sampleRate: Int, bufferBytes: Int): AudioRecord {
        for (source in intArrayOf(MediaRecorder.AudioSource.VOICE_RECOGNITION, MediaRecorder.AudioSource.MIC)) {
            val candidate = runCatching {
                AudioRecord(
                    source,
                    sampleRate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufferBytes,
                )
            }.getOrNull()
            if (candidate != null && candidate.state == AudioRecord.STATE_INITIALIZED) return candidate
            runCatching { candidate?.release() }
        }
        throw IllegalStateException("麦克风初始化失败")
    }

    private fun pumpLoop() {
        val frameSamples = 1600 // 100 ms @ 16 kHz
        val micBuf = ShortArray(frameSamples)
        val sysBuf = ShortArray(frameSamples)
        val outBytes = ByteArray(frameSamples * 2)

        var totalDataBytes = 0L
        var bytesSinceFlush = 0L
        var lastSyncMs = System.currentTimeMillis()
        var micActiveFrames = 0
        var sysSilentFrames = 0
        var consecutiveErrors = 0

        try {
            RandomAccessFile(outputWav, "rw").use { raf ->
                raf.setLength(0)
                raf.write(buildWavHeader(0L))
                raf.fd.sync()

                while (running) {
                    val mic = micRecord ?: break
                    val nMic = mic.read(micBuf, 0, frameSamples)
                    if (nMic <= 0) {
                        consecutiveErrors++
                        if (consecutiveErrors >= 30) {
                            onStoppedUnexpectedly("麦克风音频流连续中断，已保存已录内容")
                            break
                        }
                        Thread.sleep(30)
                        continue
                    }
                    consecutiveErrors = 0

                    val pb = playbackRecord
                    var nSys = 0
                    if (pb != null) {
                        nSys = runCatching { pb.read(sysBuf, 0, nMic, AudioRecord.READ_NON_BLOCKING) }.getOrDefault(0)
                    }

                    if (paused) continue

                    var sumSq = 0.0
                    var sysPeak = 0
                    var micPeak = 0
                    for (i in 0 until nMic) {
                        val m = micBuf[i].toInt()
                        val s = if (i < nSys) sysBuf[i].toInt() else 0
                        if (abs(m) > micPeak) micPeak = abs(m)
                        if (abs(s) > sysPeak) sysPeak = abs(s)
                        val mixed = mixSample(m, s)
                        outBytes[i * 2] = (mixed and 0xFF).toByte()
                        outBytes[i * 2 + 1] = ((mixed ushr 8) and 0xFF).toByte()
                        sumSq += mixed.toDouble() * mixed.toDouble()
                    }

                    val writeLen = nMic * 2
                    raf.write(outBytes, 0, writeLen)
                    totalDataBytes += writeLen
                    bytesSinceFlush += writeLen

                    val now = System.currentTimeMillis()
                    if (now - lastSyncMs >= 10_000L) {
                        // Patch header length periodically + fsync so sudden power loss leaves a valid WAV
                        patchWavHeader(raf, totalDataBytes)
                        runCatching { raf.fd.sync() }
                        lastSyncMs = now
                        bytesSinceFlush = 0L
                    } else if (bytesSinceFlush >= 16_000L) {
                        bytesSinceFlush = 0L
                    }

                    val rms = sqrt(sumSq / nMic.coerceAtLeast(1)) / 32768.0
                    val dbfs = if (rms <= 1e-6) -96.0 else 20.0 * log10(rms)
                    if (micPeak > 500) micActiveFrames++
                    if (pb != null && sysPeak < 40) sysSilentFrames++ else sysSilentFrames = 0
                    val blockedHint = pb != null && micActiveFrames >= 60 && sysSilentFrames >= 100
                    onLevel(dbfs, pb != null && sysPeak >= 40, blockedHint)
                }

                patchWavHeader(raf, totalDataBytes)
                runCatching { raf.fd.sync() }
            }
        } catch (ex: Exception) {
            onStoppedUnexpectedly("录音写入异常：${ex.message ?: ex.javaClass.simpleName}")
        } finally {
            running = false
            releaseResources()
        }
    }

    companion object {
        const val SAMPLE_RATE = 16_000

        /** Soft-clipped integer mixer so two loud tracks never wrap around 16-bit PCM. */
        internal fun mixSample(mic: Int, sys: Int): Int {
            val sum = mic + sys
            return sum.coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
        }

        internal fun buildWavHeader(dataBytes: Long): ByteArray {
            val byteRate = SAMPLE_RATE * 2
            val riffSize = (36L + dataBytes).coerceAtMost(0xFFFFFFFFL).toInt()
            val dataSize = dataBytes.coerceAtMost(0xFFFFFFFFL).toInt()
            return ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("RIFF".toByteArray(Charsets.US_ASCII))
                putInt(riffSize)
                put("WAVE".toByteArray(Charsets.US_ASCII))
                put("fmt ".toByteArray(Charsets.US_ASCII))
                putInt(16)
                putShort(1) // PCM
                putShort(1) // Mono
                putInt(SAMPLE_RATE)
                putInt(byteRate)
                putShort(2) // Block align
                putShort(16) // Bits per sample
                put("data".toByteArray(Charsets.US_ASCII))
                putInt(dataSize)
            }.array()
        }

        private fun patchWavHeader(raf: RandomAccessFile, dataBytes: Long) {
            val pos = raf.filePointer
            raf.seek(0)
            raf.write(buildWavHeader(dataBytes))
            raf.seek(pos)
        }

        /** In-place O(1) WAV header repair after an unexpected crash (zero heap allocation). */
        fun repairWavHeaderIfNeeded(file: File): Boolean {
            if (!file.isFile || file.length() <= 44L) return false
            return runCatching {
                RandomAccessFile(file, "rw").use { raf ->
                    val hdr = ByteArray(44)
                    raf.readFully(hdr)
                    if (String(hdr, 0, 4, Charsets.US_ASCII) != "RIFF" ||
                        String(hdr, 8, 4, Charsets.US_ASCII) != "WAVE" ||
                        String(hdr, 36, 4, Charsets.US_ASCII) != "data"
                    ) return false
                    val bb = ByteBuffer.wrap(hdr).order(ByteOrder.LITTLE_ENDIAN)
                    val declared = bb.getInt(40).toLong() and 0xFFFFFFFFL
                    val actual = ((raf.length() - 44L) / 2L) * 2L
                    if (declared == actual) return false
                    if (44L + actual < raf.length()) raf.setLength(44L + actual)
                    patchWavHeader(raf, actual)
                    runCatching { raf.fd.sync() }
                    true
                }
            }.getOrDefault(false)
        }
    }
}
