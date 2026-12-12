package com.tapemeet.app.ui

import android.app.Application
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.ConnectionConfig
import com.tapemeet.app.data.model.DiscoveredModel
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingHighlight
import com.tapemeet.app.data.model.MeetingProcessingStatus
import com.tapemeet.app.data.model.MeetingRecord
import com.tapemeet.app.data.network.TapeMeetApiClient
import com.tapemeet.app.data.storage.MeetingRepository
import com.tapemeet.app.data.storage.SecureCredentialStore
import com.tapemeet.app.recording.RecordingForegroundService
import com.tapemeet.app.recording.RecordingSessionBus
import com.tapemeet.app.recording.RecordingUiState
import com.tapemeet.app.worker.MeetingProcessWorker
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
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

sealed interface UiEvent {
    data class Toast(val message: String) : UiEvent
    data class OpenDetail(val stem: String) : UiEvent
}

class TapeMeetViewModel(application: Application) : AndroidViewModel(application) {

    private val repo = MeetingRepository(application)
    private val creds = SecureCredentialStore(application)
    private val api = TapeMeetApiClient()

    val meetings: StateFlow<List<MeetingRecord>> = repo.meetings
    val recording: StateFlow<RecordingUiState> = RecordingSessionBus.state

    private val _searchQuery = MutableStateFlow("")
    val searchQuery: StateFlow<String> = _searchQuery.asStateFlow()

    private val _connection = MutableStateFlow(ConnectionUiState())
    val connection: StateFlow<ConnectionUiState> = _connection.asStateFlow()

    private val _selectedCompanion = MutableStateFlow<MeetingCompanionDocument?>(null)
    val selectedCompanion: StateFlow<MeetingCompanionDocument?> = _selectedCompanion.asStateFlow()

    // One-shot UI events via Channel (never replayed on configuration changes)
    private val _events = Channel<UiEvent>(Channel.BUFFERED)
    val events = _events.receiveAsFlow()

    init {
        viewModelScope.launch { repo.refresh() }
        // Initialize Android Keystore EncryptedSharedPreferences off the main thread
        // so cold launch never drops frames or triggers ANR on slower devices.
        viewModelScope.launch(Dispatchers.IO) {
            val cfg = creds.loadConfig()
            val hasKey = creds.hasApiKey()
            _connection.value = _connection.value.copy(config = cfg, hasSavedKey = hasKey)
        }
        RecordingSessionBus.onRecordingFinished = { stem, title, audioPath, durationSec, highlights ->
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
                if (highlights.isNotEmpty()) {
                    repo.saveCompanion(
                        MeetingCompanionDocument(
                            title = title,
                            stem = stem,
                            highlights = highlights,
                        )
                    )
                }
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

    fun startRecording(customTitle: String = "") {
        val ctx = getApplication<Application>()
        val stem = repo.newStem()
        val label = customTitle.ifBlank {
            "现场会议 " + SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date())
        }
        val outFile = repo.audioFile(stem)
        val intent = Intent(ctx, RecordingForegroundService::class.java).apply {
            action = RecordingForegroundService.ACTION_START
            putExtra(RecordingForegroundService.EXTRA_STEM, stem)
            putExtra(RecordingForegroundService.EXTRA_TITLE, label)
            putExtra(RecordingForegroundService.EXTRA_OUTPUT_PATH, outFile.absolutePath)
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
}
