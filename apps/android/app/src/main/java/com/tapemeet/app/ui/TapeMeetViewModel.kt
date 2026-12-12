package com.tapemeet.app.ui

import android.app.Application
import android.content.Intent
import android.media.MediaRecorder
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import androidx.documentfile.provider.DocumentFile
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.tapemeet.app.data.importer.RecorderFilenameParser
import com.tapemeet.app.data.model.AutoImportConfig
import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.ConnectionConfig
import com.tapemeet.app.data.model.ConnectionMode
import com.tapemeet.app.data.model.DiscoveredModel
import com.tapemeet.app.data.model.LocalReminder
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingHighlight
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.model.MeetingRecord
import com.tapemeet.app.data.model.OneDriveSyncRules
import com.tapemeet.app.data.model.QuickNote
import com.tapemeet.app.data.model.QuickNoteKind
import com.tapemeet.app.data.model.QuickNoteStatus
import com.tapemeet.app.data.model.ScheduleEvent
import com.tapemeet.app.data.model.WatchedFolder
import com.tapemeet.app.data.network.TapeMeetApiClient
import com.tapemeet.app.data.quicknote.QuickNoteRepository
import com.tapemeet.app.data.quicknote.QuickNoteTidyParser
import com.tapemeet.app.data.schedule.ScheduleRepository
import com.tapemeet.app.data.storage.MeetingRepository
import com.tapemeet.app.data.storage.SecureCredentialStore
import com.tapemeet.app.data.sync.OneDriveDeviceAuth
import com.tapemeet.app.recording.RecordingCrashRecovery
import com.tapemeet.app.recording.RecordingForegroundService
import com.tapemeet.app.recording.RecordingSessionBus
import com.tapemeet.app.recording.RecordingUiState
import com.tapemeet.app.worker.FolderImportWorker
import com.tapemeet.app.worker.MeetingProcessWorker
import com.tapemeet.app.worker.OneDriveSyncWorker
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class ConnectionUiState(
    val config: ConnectionConfig = ConnectionConfig(),
    val hasSavedKey: Boolean = false,
    val discovering: Boolean = false,
    val statusMessage: String = "",
    val buckets: Map<CapabilityBucket, List<DiscoveredModel>> = emptyMap(),
)

data class OneDriveUiState(
    val linked: Boolean = false,
    val rules: OneDriveSyncRules = OneDriveSyncRules(),
    val authBusy: Boolean = false,
    val deviceCode: String? = null,
    val verificationUri: String? = null,
    val statusMessage: String = "",
)

data class QuickNoteRecorderState(
    val isRecording: Boolean = false,
    val elapsedSeconds: Long = 0L,
)

sealed interface UiEvent {
    data class Toast(val message: String) : UiEvent
    data class OpenDetail(val stem: String) : UiEvent
}

class TapeMeetViewModel(application: Application) : AndroidViewModel(application) {

    private val repo = MeetingRepository(application)
    private val quickNoteRepo = QuickNoteRepository(application)
    private val scheduleRepo = ScheduleRepository(application)
    private val creds = SecureCredentialStore(application)
    private val api = TapeMeetApiClient()

    val meetings: StateFlow<List<MeetingRecord>> = repo.meetings
    val quickNotes: StateFlow<List<QuickNote>> = quickNoteRepo.notes
    val scheduleEvents: StateFlow<List<ScheduleEvent>> = scheduleRepo.events
    val reminders: StateFlow<List<LocalReminder>> = scheduleRepo.reminders
    val recording: StateFlow<RecordingUiState> = RecordingSessionBus.state

    private val _searchQuery = MutableStateFlow("")
    val searchQuery: StateFlow<String> = _searchQuery.asStateFlow()

    private val _connection = MutableStateFlow(ConnectionUiState())
    val connection: StateFlow<ConnectionUiState> = _connection.asStateFlow()

    private val _autoImport = MutableStateFlow(AutoImportConfig())
    val autoImport: StateFlow<AutoImportConfig> = _autoImport.asStateFlow()

    private val _oneDrive = MutableStateFlow(OneDriveUiState())
    val oneDrive: StateFlow<OneDriveUiState> = _oneDrive.asStateFlow()

    private val _quickNoteRecorder = MutableStateFlow(QuickNoteRecorderState())
    val quickNoteRecorder: StateFlow<QuickNoteRecorderState> = _quickNoteRecorder.asStateFlow()

    private val _hasCalendarPermission = MutableStateFlow(scheduleRepo.hasCalendarPermission())
    val hasCalendarPermission: StateFlow<Boolean> = _hasCalendarPermission.asStateFlow()

    private var qnRecorder: MediaRecorder? = null
    private var qnTimerJob: Job? = null
    private var qnCurrentId: String? = null
    private var qnStartedAtMs: Long = 0L

    private val _selectedCompanion = MutableStateFlow<MeetingCompanionDocument?>(null)
    val selectedCompanion: StateFlow<MeetingCompanionDocument?> = _selectedCompanion.asStateFlow()

    // One-shot UI events via Channel (never replayed on configuration changes)
    private val _events = Channel<UiEvent>(Channel.BUFFERED)
    val events = _events.receiveAsFlow()

    init {
        viewModelScope.launch {
            if (!RecordingSessionBus.state.value.isRecording) {
                val rescued = RecordingCrashRecovery.recoverIfNeeded(getApplication(), repo)
                if (rescued != null) {
                    _events.send(UiEvent.Toast("已自动恢复异常中断的录音「${rescued.title}」"))
                }
            }
            repo.refresh()
            quickNoteRepo.refresh()
            scheduleRepo.refresh()
        }
        // Initialize Android Keystore EncryptedSharedPreferences off the main thread
        // so cold launch never drops frames or triggers ANR on slower devices.
        viewModelScope.launch(Dispatchers.IO) {
            val cfg = creds.loadConfig()
            val hasKey = creds.hasApiKey()
            val impCfg = creds.loadAutoImportConfig()
            val odRules = creds.loadOneDriveRules()
            val odLinked = creds.hasOneDriveToken()
            _connection.value = _connection.value.copy(config = cfg, hasSavedKey = hasKey)
            _autoImport.value = impCfg
            _oneDrive.value = _oneDrive.value.copy(linked = odLinked, rules = odRules)
        }
        RecordingSessionBus.onRecordingFinished = { stem, title, audioPath, durationSec, highlights, templateKey ->
            viewModelScope.launch {
                val file = File(audioPath)
                val record = MeetingRecord(
                    stem = stem,
                    title = title,
                    startedEpochMs = System.currentTimeMillis() - durationSec * 1000L,
                    durationSeconds = durationSec,
                    source = "现场录音",
                    audioFileName = file.name,
                    status = MeetingProcessingStatus.RECORDED,
                    highlightCount = highlights.size,
                )
                repo.saveRecord(record)
                repo.saveCompanion(
                    MeetingCompanionDocument(
                        title = title,
                        stem = stem,
                        highlights = highlights,
                        state = com.tapemeet.app.data.model.MeetingBoardState(templateKey = templateKey),
                    )
                )
                val ready = creds.hasApiKey() || creds.loadConfig().mode == com.tapemeet.app.data.model.ConnectionMode.LOCAL_AI
                if (ready) {
                    MeetingProcessWorker.enqueue(getApplication(), stem)
                    _events.send(UiEvent.Toast("录音已保存，后台正在转写与总结…"))
                } else {
                    _events.send(UiEvent.Toast("录音已保存在本地；配置「连接」后即可一键转写"))
                }
            }
        }
    }

    fun updateSearch(query: String) {
        _searchQuery.value = query
    }

    fun startRecording(
        customTitle: String = "",
        projectionResultCode: Int = android.app.Activity.RESULT_CANCELED,
        projectionData: Intent? = null,
    ) {
        val ctx = getApplication<Application>()
        val stem = repo.newStem()
        val label = customTitle.ifBlank {
            if (projectionData != null) "系统音+麦克风 " + SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date())
            else "现场会议 " + SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date())
        }
        val outFile = repo.audioFile(stem, if (projectionData != null) "$stem.wav" else "$stem.m4a")
        val intent = Intent(ctx, RecordingForegroundService::class.java).apply {
            action = RecordingForegroundService.ACTION_START
            putExtra(RecordingForegroundService.EXTRA_STEM, stem)
            putExtra(RecordingForegroundService.EXTRA_TITLE, label)
            putExtra(RecordingForegroundService.EXTRA_OUTPUT_PATH, outFile.absolutePath)
            if (projectionData != null) {
                putExtra(RecordingForegroundService.EXTRA_PROJECTION_RESULT_CODE, projectionResultCode)
                putExtra(RecordingForegroundService.EXTRA_PROJECTION_DATA, projectionData)
            }
        }
        ctx.startForegroundService(intent)
    }

    fun togglePauseRecording() {
        val ctx = getApplication<Application>()
        ctx.startService(
            Intent(ctx, RecordingForegroundService::class.java).setAction(RecordingForegroundService.ACTION_PAUSE_TOGGLE)
        )
    }

    fun addHighlight(note: String = "重点标记") {
        val ctx = getApplication<Application>()
        ctx.startService(
            Intent(ctx, RecordingForegroundService::class.java)
                .setAction(RecordingForegroundService.ACTION_HIGHLIGHT)
                .putExtra(RecordingForegroundService.EXTRA_NOTE, note)
        )
    }

    fun setRecordingTemplate(templateKey: String) {
        val ctx = getApplication<Application>()
        ctx.startService(
            Intent(ctx, RecordingForegroundService::class.java)
                .setAction(RecordingForegroundService.ACTION_SET_TEMPLATE)
                .putExtra(RecordingForegroundService.EXTRA_TEMPLATE_KEY, templateKey)
        )
    }

    fun dismissTodo(stem: String, index: Int) {
        viewModelScope.launch {
            val doc = repo.loadCompanion(stem) ?: return@launch
            val list = doc.state.todos.toMutableList()
            if (index !in list.indices) return@launch
            list.removeAt(index)
            val updated = doc.copy(state = doc.state.copy(todos = list))
            repo.saveCompanion(updated)
            _selectedCompanion.value = updated
            _events.send(UiEvent.Toast("已移出误报待办"))
        }
    }

    fun changeTemplateAndReprocess(stem: String, templateKey: String) {
        viewModelScope.launch {
            val doc = repo.loadCompanion(stem)
            if (doc != null) {
                val updated = doc.copy(state = doc.state.copy(templateKey = templateKey))
                repo.saveCompanion(updated)
                _selectedCompanion.value = updated
            }
            reprocessMeeting(stem)
        }
    }

    fun audioFileFor(stem: String, fileName: String): File =
        repo.audioFile(stem, fileName.ifBlank { "$stem.m4a" })

    fun stopRecording() {
        val ctx = getApplication<Application>()
        ctx.startService(
            Intent(ctx, RecordingForegroundService::class.java).setAction(RecordingForegroundService.ACTION_STOP)
        )
    }

    fun importAudioUri(uri: Uri) {
        viewModelScope.launch {
            val ctx = getApplication<Application>()
            val stem = repo.newStem()
            val displayName = withContext(Dispatchers.IO) {
                var name = "导入录音"
                ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                    if (c.moveToFirst()) name = c.getString(0) ?: name
                }
                name
            }
            val ext = displayName.substringAfterLast('.', "m4a").lowercase().takeIf { it.length in 2..5 } ?: "m4a"
            val dest = repo.audioFile(stem, "$stem.$ext")
            val copied = withContext(Dispatchers.IO) {
                runCatching {
                    ctx.contentResolver.openInputStream(uri)?.use { input ->
                        dest.outputStream().use { output -> input.copyTo(output) }
                    }
                    dest.exists() && dest.length() > 0
                }.getOrDefault(false)
            }
            if (!copied) {
                _events.send(UiEvent.Toast("无法读取音频文件"))
                return@launch
            }
            val title = displayName.substringBeforeLast('.').ifBlank { "导入录音" }
            repo.saveRecord(
                MeetingRecord(
                    stem = stem,
                    title = title,
                    startedEpochMs = System.currentTimeMillis(),
                    source = "外部导入",
                    audioFileName = dest.name,
                    status = MeetingProcessingStatus.RECORDED,
                )
            )
            if (creds.hasApiKey()) {
                MeetingProcessWorker.enqueue(ctx, stem)
                _events.send(UiEvent.Toast("已导入「$title」，正在后台转写…"))
            } else {
                _events.send(UiEvent.Toast("已导入「$title」，请先到「连接」页配置服务"))
            }
        }
    }

    fun reprocessMeeting(stem: String) {
        viewModelScope.launch {
            val isLocal = creds.loadConfig().mode == com.tapemeet.app.data.model.ConnectionMode.LOCAL_AI
            if (!isLocal && !creds.hasApiKey()) {
                _events.send(UiEvent.Toast("请先在「连接」页配置 API Key"))
                return@launch
            }
            MeetingProcessWorker.enqueue(getApplication(), stem)
            _events.send(UiEvent.Toast("已提交后台转写与 AI 总结任务"))
        }
    }

    fun loadMeetingDetail(stem: String) {
        viewModelScope.launch {
            _selectedCompanion.value = repo.loadCompanion(stem)
        }
    }

    fun toggleTodo(stem: String, index: Int) {
        viewModelScope.launch {
            val doc = repo.loadCompanion(stem) ?: return@launch
            val list = doc.state.todos.toMutableList()
            if (index !in list.indices) return@launch
            list[index] = list[index].copy(done = !list[index].done)
            val updated = doc.copy(state = doc.state.copy(todos = list))
            repo.saveCompanion(updated)
            _selectedCompanion.value = updated
        }
    }

    fun deleteMeeting(stem: String) {
        viewModelScope.launch {
            repo.deleteMeeting(stem)
            _events.send(UiEvent.Toast("已删除会议记录"))
        }
    }

    fun summaryFile(stem: String): File = repo.summaryFile(stem)
    fun srtFile(stem: String): File = repo.srtFile(stem)
    fun vttFile(stem: String): File = repo.vttFile(stem)

    fun saveConnection(config: ConnectionConfig, newApiKey: String) {
        creds.saveConfig(config)
        if (newApiKey.isNotBlank()) creds.saveApiKey(newApiKey)
        _connection.value = _connection.value.copy(
            config = config,
            hasSavedKey = creds.hasApiKey(),
            statusMessage = "配置已保存（凭据已加密存入 Android Keystore）",
        )
        viewModelScope.launch { _events.send(UiEvent.Toast("连接配置已保存")) }
    }

    fun clearSavedKey() {
        creds.clearApiKey()
        _connection.value = _connection.value.copy(hasSavedKey = false, statusMessage = "已清除本地保存的 Key")
    }

    fun discoverGateway(endpoint: String, typedKey: String, requireKey: Boolean = true) {
        viewModelScope.launch {
            val keyToUse = typedKey.ifBlank { creds.loadApiKey() }
            _connection.value = _connection.value.copy(discovering = true, statusMessage = "正在读取 /v1/models 并分类…")
            val res = api.discoverGateway(endpoint, keyToUse, requireKey = requireKey)
            val recTrans = res.buckets[CapabilityBucket.FAST_TRANSCRIPTION]?.firstOrNull()?.id
            val recAi = res.buckets[CapabilityBucket.AI_TEXT]?.firstOrNull()?.id
            val nextCfg = if (res.ok) {
                _connection.value.config.copy(
                    gatewayEndpoint = endpoint.trim(),
                    transcriptionModel = recTrans ?: _connection.value.config.transcriptionModel,
                    aiModel = recAi ?: _connection.value.config.aiModel,
                )
            } else _connection.value.config
            _connection.value = _connection.value.copy(
                config = nextCfg,
                discovering = false,
                statusMessage = res.message,
                buckets = res.buckets,
            )
        }
    }

    // --- Quick Notes (速记) ------------------------------------------------------------

    fun toggleVoiceQuickNote() {
        if (_quickNoteRecorder.value.isRecording) stopVoiceQuickNote() else startVoiceQuickNote()
    }

    private fun startVoiceQuickNote() {
        if (recording.value.isRecording) {
            viewModelScope.launch { _events.send(UiEvent.Toast("长录音正在进行，请先结束会议录音")) }
            return
        }
        val ctx = getApplication<Application>()
        val id = quickNoteRepo.newId()
        val outFile = quickNoteRepo.audioFile(id)
        try {
            val rec = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                MediaRecorder(ctx)
            } else {
                @Suppress("DEPRECATION")
                MediaRecorder()
            }
            rec.setAudioSource(MediaRecorder.AudioSource.MIC)
            rec.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            rec.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            rec.setAudioSamplingRate(16_000)
            rec.setAudioEncodingBitRate(32_000)
            rec.setAudioChannels(1)
            rec.setOutputFile(outFile.absolutePath)
            rec.prepare()
            rec.start()
            qnRecorder = rec
            qnCurrentId = id
            qnStartedAtMs = System.currentTimeMillis()
            _quickNoteRecorder.value = QuickNoteRecorderState(isRecording = true, elapsedSeconds = 0)
            qnTimerJob?.cancel()
            qnTimerJob = viewModelScope.launch {
                while (_quickNoteRecorder.value.isRecording) {
                    delay(500)
                    val sec = ((System.currentTimeMillis() - qnStartedAtMs) / 1000L).coerceAtLeast(0)
                    _quickNoteRecorder.value = QuickNoteRecorderState(isRecording = true, elapsedSeconds = sec)
                    if (sec >= 300L) {
                        stopVoiceQuickNote()
                        break
                    }
                }
            }
        } catch (ex: Exception) {
            runCatching { qnRecorder?.release() }
            qnRecorder = null
            _quickNoteRecorder.value = QuickNoteRecorderState()
            viewModelScope.launch { _events.send(UiEvent.Toast("无法启动速记录音：${ex.message}")) }
        }
    }

    private fun stopVoiceQuickNote() {
        qnTimerJob?.cancel()
        qnTimerJob = null
        val id = qnCurrentId ?: return
        val startedMs = qnStartedAtMs
        val durSec = ((System.currentTimeMillis() - startedMs) / 1000L).coerceAtLeast(1)
        runCatching { qnRecorder?.stop() }
        runCatching { qnRecorder?.release() }
        qnRecorder = null
        qnCurrentId = null
        _quickNoteRecorder.value = QuickNoteRecorderState()

        val audioFile = quickNoteRepo.audioFile(id)
        viewModelScope.launch {
            val initial = QuickNote(
                id = id,
                createdEpochMs = startedMs,
                durationSeconds = durSec,
                audioFileName = audioFile.name,
                status = QuickNoteStatus.PROCESSING,
                title = "语音速记",
                text = "正在转写与整理…",
            )
            quickNoteRepo.upsert(initial)
            val cfg = withContext(Dispatchers.IO) { creds.loadConfig() }
            val key = withContext(Dispatchers.IO) { creds.loadApiKey() }
            val canCall = key.isNotBlank() || cfg.mode == ConnectionMode.LOCAL_AI
            if (!canCall) {
                quickNoteRepo.upsert(initial.copy(status = QuickNoteStatus.RECORDED, text = "音频已本地保存，配置「连接」后即可自动整理。"))
                _events.send(UiEvent.Toast("速记音频已保存（未配置模型）"))
                return@launch
            }
            runCatching {
                val segs = api.transcribe(cfg, key, audioFile)
                val rawText = segs.joinToString(" ") { it.text }.trim()
                val todayIso = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
                val tidied = api.tidyQuickNote(cfg, key, rawText, todayIso, quickNoteRepo.knownTags())
                val doneNote = initial.copy(
                    status = QuickNoteStatus.READY,
                    rawTranscript = rawText,
                    title = tidied.title,
                    text = tidied.text,
                    kind = tidied.kind,
                    dueDate = tidied.dueDate,
                    dueTime = tidied.dueTime,
                    summary = tidied.summary,
                    tags = tidied.tags,
                )
                quickNoteRepo.upsert(doneNote)
                maybeSyncOneDrive()
                _events.send(UiEvent.Toast("速记已整理：${doneNote.title}"))
            }.onFailure { ex ->
                quickNoteRepo.upsert(initial.copy(status = QuickNoteStatus.FAILED, text = "", errorMessage = ex.message ?: "整理失败"))
                _events.send(UiEvent.Toast("速记转写失败：${ex.message}"))
            }
        }
    }

    fun addTextQuickNote(rawText: String) {
        viewModelScope.launch {
            val id = quickNoteRepo.newId()
            val now = System.currentTimeMillis()
            val offline = QuickNoteTidyParser.parse("", rawText)
            val draft = QuickNote(
                id = id,
                createdEpochMs = now,
                status = QuickNoteStatus.PROCESSING,
                rawTranscript = rawText,
                title = offline.title,
                text = offline.text,
                kind = offline.kind,
            )
            quickNoteRepo.upsert(draft)
            val cfg = withContext(Dispatchers.IO) { creds.loadConfig() }
            val key = withContext(Dispatchers.IO) { creds.loadApiKey() }
            val readyNote = if ((key.isNotBlank() || cfg.mode == ConnectionMode.LOCAL_AI) && cfg.aiModel.isNotBlank()) {
                val todayIso = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
                val tidied = runCatching { api.tidyQuickNote(cfg, key, rawText, todayIso, quickNoteRepo.knownTags()) }.getOrDefault(offline)
                draft.copy(
                    status = QuickNoteStatus.READY,
                    title = tidied.title,
                    text = tidied.text,
                    kind = tidied.kind,
                    dueDate = tidied.dueDate,
                    dueTime = tidied.dueTime,
                    summary = tidied.summary,
                    tags = tidied.tags,
                )
            } else {
                draft.copy(status = QuickNoteStatus.READY)
            }
            quickNoteRepo.upsert(readyNote)
            maybeSyncOneDrive()
        }
    }

    fun toggleQuickNoteDone(id: String) {
        viewModelScope.launch { quickNoteRepo.toggleDone(id) }
    }

    fun deleteQuickNote(id: String) {
        viewModelScope.launch {
            quickNoteRepo.delete(id)
            _events.send(UiEvent.Toast("已删除速记"))
        }
    }

    // --- System Recording SAF Folder Auto-Import --------------------------------------

    fun addWatchedFolder(treeUri: Uri) {
        viewModelScope.launch {
            val ctx = getApplication<Application>()
            runCatching {
                ctx.contentResolver.takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION,
                )
            }
            val display = DocumentFile.fromTreeUri(ctx, treeUri)?.name
                ?: treeUri.lastPathSegment?.substringAfterLast(':')
                ?: "录音目录"
            val current = _autoImport.value
            if (current.folders.any { it.treeUri == treeUri.toString() }) {
                _events.send(UiEvent.Toast("该目录已在监听列表中"))
                return@launch
            }
            val next = current.copy(
                enabled = true,
                folders = current.folders + WatchedFolder(
                    treeUri = treeUri.toString(),
                    displayName = display,
                    autoTranscribe = true,
                    addedEpochMs = System.currentTimeMillis(),
                ),
            )
            saveAutoImportConfig(next)
            FolderImportWorker.runNow(ctx)
            _events.send(UiEvent.Toast("已添加监听目录「$display」，正在首次扫描…"))
        }
    }

    fun removeWatchedFolder(treeUri: String) {
        val current = _autoImport.value
        val nextFolders = current.folders.filterNot { it.treeUri == treeUri }
        saveAutoImportConfig(current.copy(enabled = nextFolders.isNotEmpty() && current.enabled, folders = nextFolders))
    }

    fun updateAutoImportSettings(enabled: Boolean, wifiOnly: Boolean, intervalMinutes: Int) {
        saveAutoImportConfig(_autoImport.value.copy(enabled = enabled, wifiOnlyTranscribe = wifiOnly, intervalMinutes = intervalMinutes))
    }

    fun scanWatchedFoldersNow() {
        val ctx = getApplication<Application>()
        if (_autoImport.value.folders.isEmpty()) {
            viewModelScope.launch { _events.send(UiEvent.Toast("请先选择一个手机录音文件夹")) }
            return
        }
        FolderImportWorker.runNow(ctx)
        viewModelScope.launch { _events.send(UiEvent.Toast("正在后台扫描系统录音目录…")) }
    }

    private fun saveAutoImportConfig(cfg: AutoImportConfig) {
        _autoImport.value = cfg
        viewModelScope.launch(Dispatchers.IO) { creds.saveAutoImportConfig(cfg) }
        FolderImportWorker.schedule(getApplication(), cfg.enabled && cfg.folders.isNotEmpty(), cfg.intervalMinutes)
    }

    // --- OneDrive Binding & Sync Rules ------------------------------------------------

    fun startOneDriveBinding(customClientId: String = "") {
        viewModelScope.launch {
            val rules = _oneDrive.value.rules.let {
                if (customClientId.isNotBlank()) it.copy(clientId = customClientId.trim()) else it
            }
            val auth = OneDriveDeviceAuth(clientId = rules.clientId)
            _oneDrive.value = _oneDrive.value.copy(authBusy = true, statusMessage = "正在申请 Microsoft 设备验证码…")
            try {
                val prompt = auth.requestDeviceCode()
                _oneDrive.value = _oneDrive.value.copy(
                    deviceCode = prompt.userCode,
                    verificationUri = prompt.verificationUri,
                    statusMessage = "请在浏览器打开 ${prompt.verificationUri} 并输入验证码 ${prompt.userCode}",
                )
                val tokens = auth.pollForTokens(prompt)
                withContext(Dispatchers.IO) {
                    creds.saveOneDriveRefreshToken(tokens.refreshToken)
                    creds.saveOneDriveRules(rules.copy(enabled = true))
                }
                val updatedRules = rules.copy(enabled = true)
                _oneDrive.value = OneDriveUiState(
                    linked = true,
                    rules = updatedRules,
                    authBusy = false,
                    statusMessage = "已绑定 OneDrive（AppFolder 最小权限）",
                )
                OneDriveSyncWorker.schedule(getApplication(), true, updatedRules.wifiOnly, updatedRules.intervalMinutes)
                _events.send(UiEvent.Toast("OneDrive 绑定成功"))
            } catch (ex: Exception) {
                _oneDrive.value = _oneDrive.value.copy(
                    authBusy = false,
                    deviceCode = null,
                    statusMessage = "绑定未完成：${ex.message ?: ex.javaClass.simpleName}",
                )
            }
        }
    }

    fun disconnectOneDrive() {
        viewModelScope.launch(Dispatchers.IO) {
            creds.clearOneDriveRefreshToken()
            val disabled = _oneDrive.value.rules.copy(enabled = false)
            creds.saveOneDriveRules(disabled)
            _oneDrive.value = OneDriveUiState(linked = false, rules = disabled, statusMessage = "已解除 OneDrive 绑定")
        }
        OneDriveSyncWorker.schedule(getApplication(), false, true, 60)
    }

    fun updateOneDriveRules(rules: OneDriveSyncRules) {
        _oneDrive.value = _oneDrive.value.copy(rules = rules)
        viewModelScope.launch(Dispatchers.IO) { creds.saveOneDriveRules(rules) }
        OneDriveSyncWorker.schedule(getApplication(), rules.enabled && _oneDrive.value.linked, rules.wifiOnly, rules.intervalMinutes)
    }

    fun syncOneDriveNow() {
        if (!_oneDrive.value.linked) {
            viewModelScope.launch { _events.send(UiEvent.Toast("请先绑定 OneDrive 账号")) }
            return
        }
        OneDriveSyncWorker.runNow(getApplication(), wifiOnly = false)
        viewModelScope.launch { _events.send(UiEvent.Toast("已触发 OneDrive 增量同步…")) }
    }

    private fun maybeSyncOneDrive() {
        val od = _oneDrive.value
        if (od.linked && od.rules.enabled && od.rules.autoSyncAfterProcess) {
            OneDriveSyncWorker.runNow(getApplication(), wifiOnly = od.rules.wifiOnly)
        }
    }

    // --- Schedule & Reminders (日程管理) ----------------------------------------------

    fun refreshSchedule() {
        _hasCalendarPermission.value = scheduleRepo.hasCalendarPermission()
        viewModelScope.launch { scheduleRepo.refresh() }
    }

    fun addReminder(title: String, dueMs: Long) {
        viewModelScope.launch {
            scheduleRepo.addReminder(title, dueMs)
            _events.send(UiEvent.Toast("已添加提醒：$title"))
        }
    }

    fun toggleReminder(id: String) {
        viewModelScope.launch { scheduleRepo.toggleReminder(id) }
    }

    fun deleteReminder(id: String) {
        viewModelScope.launch { scheduleRepo.deleteReminder(id) }
    }

    override fun onCleared() {
        qnTimerJob?.cancel()
        runCatching { qnRecorder?.release() }
        super.onCleared()
    }
}
