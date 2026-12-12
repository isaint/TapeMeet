package com.tapemeet.app.data.importer

import android.content.Context
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.model.MeetingRecord
import com.tapemeet.app.data.model.WatchedFolder
import com.tapemeet.app.data.storage.MeetingRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * Parses common OEM voice/call recorder filenames (vivo, Xiaomi, Huawei, OPPO, Samsung, AOSP)
 * to extract the true recording start time and optional call label/phone tag.
 */
object RecorderFilenameParser {

    data class VendorPreset(
        val brand: String,
        val recorderPath: String,
        val callPath: String,
        val note: String = "",
    )

    val VENDOR_PRESETS: List<VendorPreset> = listOf(
        VendorPreset("vivo / iQOO（含微信/飞书应用通话）", "Recordings 或 vivo/Recorder", "Recordings/Record/Call 与 .../App", "OriginOS 支持「应用通话录音」，可直录微信/飞书双端语音！绑定该目录即可自动提取转写"),
        VendorPreset("小米 / Redmi", "MIUI/sound_recorder", "MIUI/sound_recorder/call_rec 与 app_rec", "HyperOS 私有目录请用系统分享导入"),
        VendorPreset("OPPO / 一加", "Recordings", "Recordings/Call 或 Record/Call", "ColorOS 通话与第三方语音录音目录"),
        VendorPreset("三星 Samsung", "Recordings", "Recordings/Call"),
        VendorPreset("华为 / 荣耀", "Sounds", "Sounds/CallRecord", "HarmonyOS 5+ 请通过录音机分享导入"),
        VendorPreset("原生 Android / Pixel", "Recordings", "—"),
    )

    private val AUDIO_EXTS = setOf("m4a", "mp3", "wav", "aac", "amr", "ogg", "flac", "3gp")

    data class ParsedName(
        val startedAtMs: Long?,
        val contactOrPhone: String?,
        val cleanTitle: String?,
    )

    private const val PHONE = "\\+?\\d{5,15}"

    private val PATTERNS = listOf(
        // 13800138000_20261212103000.m4a
        Regex("(?<phone>$PHONE)[_-](?<y>\\d{4})(?<mo>\\d{2})(?<d>\\d{2})[_-]?(?<h>\\d{2})(?<mi>\\d{2})(?<s>\\d{2})"),
        // 通话录音 13800138000 2026-12-12 10-30-00.m4a
        Regex("(?<phone>$PHONE)\\D{1,4}(?<y>\\d{4})[-_./](?<mo>\\d{2})[-_./](?<d>\\d{2})\\D{1,4}(?<h>\\d{2})[-_.:](?<mi>\\d{2})[-_.:](?<s>\\d{2})"),
        // 2026-12-12 10-30-00.m4a
        Regex("(?<y>\\d{4})[-_./](?<mo>\\d{2})[-_./](?<d>\\d{2})\\D{1,3}(?<h>\\d{2})[-_.:](?<mi>\\d{2})[-_.:](?<s>\\d{2})"),
        // 录音_20261212_103000.m4a / 20261212103000.m4a
        Regex("(?<y>\\d{4})(?<mo>\\d{2})(?<d>\\d{2})[_-]?(?<h>\\d{2})(?<mi>\\d{2})(?<s>\\d{2})"),
    )

    fun isAudioFile(name: String): Boolean =
        name.substringAfterLast('.', "").lowercase(Locale.US) in AUDIO_EXTS

    fun extensionOf(name: String): String =
        name.substringAfterLast('.', "").lowercase(Locale.US).takeIf { it in AUDIO_EXTS } ?: "m4a"

    fun parse(displayName: String, timeZone: TimeZone = TimeZone.getDefault()): ParsedName {
        val stem = displayName.substringBeforeLast('.', displayName).trim()
        for (p in PATTERNS) {
            val m = p.find(stem) ?: continue
            val ms = runCatching {
                Calendar.getInstance(timeZone, Locale.US).apply {
                    isLenient = false
                    clear()
                    set(Calendar.YEAR, m.groups["y"]!!.value.toInt())
                    set(Calendar.MONTH, m.groups["mo"]!!.value.toInt() - 1)
                    set(Calendar.DAY_OF_MONTH, m.groups["d"]!!.value.toInt())
                    set(Calendar.HOUR_OF_DAY, m.groups["h"]!!.value.toInt())
                    set(Calendar.MINUTE, m.groups["mi"]!!.value.toInt())
                    set(Calendar.SECOND, m.groups["s"]!!.value.toInt())
                    set(Calendar.MILLISECOND, 0)
                }.timeInMillis
            }.getOrNull()
            val phone = runCatching { m.groups["phone"]?.value }.getOrNull()
            val leftover = stem.replace(m.value, "").trim(' ', '_', '-', '.', '·')
            val label = leftover.takeIf { it.isNotBlank() && it !in setOf("录音", "通话录音", "Record", "Call", "REC") }
            return ParsedName(ms, phone, label)
        }
        return ParsedName(null, null, stem.takeIf { it.isNotBlank() })
    }
}

/**
 * Persistent deduplication ledger so periodic folder scans never re-copy large recordings.
 * Checks cheap URI+size+mtime identity first, then stores durable SHA-256 content fingerprints.
 */
class ImportDedupeLedger(private val file: File) {
    @Serializable
    private data class Store(val keys: Set<String> = emptySet())

    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    @Synchronized
    fun contains(key: String): Boolean = load().contains(key)

    @Synchronized
    fun record(vararg keys: String) {
        val merged = (load() + keys).toList().takeLast(MAX_ENTRIES).toSet()
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, ".${file.name}.tmp")
        tmp.writeText(json.encodeToString(Store(merged)), Charsets.UTF_8)
        if (!tmp.renameTo(file)) {
            file.writeText(tmp.readText(Charsets.UTF_8), Charsets.UTF_8)
            tmp.delete()
        }
    }

    private fun load(): Set<String> = runCatching {
        if (!file.isFile) emptySet() else json.decodeFromString<Store>(file.readText(Charsets.UTF_8)).keys
    }.getOrDefault(emptySet())

    companion object {
        private const val MAX_ENTRIES = 2500
        fun safKey(uri: String, size: Long, lastModified: Long): String = "saf:$uri:$size:$lastModified"
        fun shaKey(sha256: String): String = "sha256:$sha256"
    }
}

/**
 * Scans user-authorized SAF directory trees (`ACTION_OPEN_DOCUMENT_TREE`) for new recordings,
 * skips files currently being written, deduplicates via [ImportDedupeLedger], and imports into [MeetingRepository].
 */
class SafRecordingScanner(
    private val context: Context,
    private val meetingRepo: MeetingRepository,
) {
    private val ledger = ImportDedupeLedger(File(context.filesDir, "import-ledger.json"))

    data class ScanResult(
        val importedStems: List<String>,
        val skippedCount: Int,
        val scannedFiles: Int,
    )

    suspend fun scanFolder(
        folder: WatchedFolder,
        titleMatcher: (startedMs: Long, durationMs: Long) -> String? = { _, _ -> null },
        nowMs: Long = System.currentTimeMillis(),
    ): ScanResult = withContext(Dispatchers.IO) {
        val root = DocumentFile.fromTreeUri(context, Uri.parse(folder.treeUri))
            ?: return@withContext ScanResult(emptyList(), 0, 0)

        val audioDocs = mutableListOf<DocumentFile>()
        collectAudio(root, audioDocs, depth = 0)

        val imported = mutableListOf<String>()
        var skipped = 0
        for (doc in audioDocs.sortedBy { it.lastModified() }) {
            val name = doc.name ?: continue
            val size = doc.length()
            val mod = doc.lastModified()
            // Skip empty or still-being-written files (modified < 10s ago)
            if (size < 1024L || (mod > 0 && nowMs - mod < 10_000L)) {
                skipped++
                continue
            }
            val fastKey = ImportDedupeLedger.safKey(doc.uri.toString(), size, mod)
            if (ledger.contains(fastKey)) {
                skipped++
                continue
            }

            val parsed = RecorderFilenameParser.parse(name)
            val startedMs = parsed.startedAtMs ?: mod.takeIf { it > 0 } ?: nowMs
            val stem = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date(startedMs)) +
                "_" + (Math.abs(name.hashCode()) % 1000).toString().padStart(3, '0')
            val ext = RecorderFilenameParser.extensionOf(name)
            val dest = meetingRepo.audioFile(stem, "$stem.$ext")

            val sha = runCatching {
                val digest = MessageDigest.getInstance("SHA-256")
                context.contentResolver.openInputStream(doc.uri)?.use { input ->
                    dest.outputStream().use { output ->
                        val buf = ByteArray(16 * 1024)
                        while (true) {
                            val n = input.read(buf)
                            if (n <= 0) break
                            output.write(buf, 0, n)
                            digest.update(buf, 0, n)
                        }
                    }
                }
                digest.digest().joinToString("") { "%02x".format(it) }
            }.getOrNull()

            if (sha == null || !dest.exists() || dest.length() == 0L) {
                dest.delete()
                skipped++
                continue
            }

            val shaKey = ImportDedupeLedger.shaKey(sha)
            if (ledger.contains(shaKey)) {
                dest.parentFile?.deleteRecursively()
                ledger.record(fastKey)
                skipped++
                continue
            }

            val calendarTitle = titleMatcher(startedMs, 30 * 60_000L)
            val title = calendarTitle
                ?: parsed.cleanTitle
                ?: parsed.contactOrPhone?.let { "通话录音 $it" }
                ?: name.substringBeforeLast('.')

            meetingRepo.saveRecord(
                MeetingRecord(
                    stem = stem,
                    title = title,
                    startedEpochMs = startedMs,
                    source = "系统录音自动提取 · ${folder.displayName}",
                    audioFileName = dest.name,
                    status = MeetingProcessingStatus.RECORDED,
                )
            )
            ledger.record(fastKey, shaKey)
            imported += stem
        }
        ScanResult(imported, skipped, audioDocs.size)
    }

    private fun collectAudio(dir: DocumentFile, out: MutableList<DocumentFile>, depth: Int) {
        if (depth > 3 || out.size >= 200) return
        for (child in dir.listFiles()) {
            if (child.isDirectory) {
                collectAudio(child, out, depth + 1)
            } else if (child.isFile && child.name?.let(RecorderFilenameParser::isAudioFile) == true) {
                out += child
            }
        }
    }
}
