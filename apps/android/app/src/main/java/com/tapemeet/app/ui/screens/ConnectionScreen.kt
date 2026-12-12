package com.tapemeet.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.CloudSync
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.FolderOpen
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.tapemeet.app.data.importer.RecorderFilenameParser
import com.tapemeet.app.data.model.AutoImportConfig
import com.tapemeet.app.data.model.CapabilityBucket
import com.tapemeet.app.data.model.ConnectionConfig
import com.tapemeet.app.data.model.ConnectionMode
import com.tapemeet.app.data.model.OneDriveSyncRules
import com.tapemeet.app.ui.ConnectionUiState
import com.tapemeet.app.ui.OneDriveUiState
import com.tapemeet.app.ui.theme.TapeTeal
import com.tapemeet.app.ui.theme.TapeViolet

@Composable
fun ConnectionScreen(
    state: ConnectionUiState,
    autoImport: AutoImportConfig,
    oneDrive: OneDriveUiState,
    onDiscoverGateway: (endpoint: String, key: String, requireKey: Boolean) -> Unit,
    onSave: (ConnectionConfig, String) -> Unit,
    onClearKey: () -> Unit,
    onPickWatchFolder: () -> Unit,
    onRemoveWatchFolder: (String) -> Unit,
    onUpdateAutoImport: (enabled: Boolean, wifiOnly: Boolean, intervalMinutes: Int) -> Unit,
    onScanFoldersNow: () -> Unit,
    onStartOneDriveBind: (customClientId: String) -> Unit,
    onOpenVerificationUrl: (String) -> Unit,
    onDisconnectOneDrive: () -> Unit,
    onUpdateOneDriveRules: (OneDriveSyncRules) -> Unit,
    onSyncOneDriveNow: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var mode by remember(state.config.mode) { mutableStateOf(state.config.mode) }
    var gatewayEndpoint by remember(state.config.gatewayEndpoint) { mutableStateOf(state.config.gatewayEndpoint) }
    var speechEndpoint by remember(state.config.speechEndpoint) { mutableStateOf(state.config.speechEndpoint) }
    var aiEndpoint by remember(state.config.aiEndpoint) { mutableStateOf(state.config.aiEndpoint) }
    var transModel by remember(state.config.transcriptionModel) { mutableStateOf(state.config.transcriptionModel) }
    var aiModel by remember(state.config.aiModel) { mutableStateOf(state.config.aiModel) }
    var apiKey by remember { mutableStateOf("") }

    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 104.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("连接与模型", style = MaterialTheme.typography.headlineMedium)
                Text("与 Mac / Windows 共用同一套能力模型，凭据仅加密存本机 Keystore", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        // Mode switcher (aligned with macOS 3-mode architecture: Gateway / Azure / Local AI)
        item {
            val chipColors = FilterChipDefaults.filterChipColors(
                selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                selectedLabelColor = MaterialTheme.colorScheme.primary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = mode == ConnectionMode.GATEWAY_KEY,
                    onClick = { mode = ConnectionMode.GATEWAY_KEY },
                    label = { Text("API 网关") },
                    colors = chipColors,
                )
                FilterChip(
                    selected = mode == ConnectionMode.AZURE_SPEECH_DIRECT,
                    onClick = { mode = ConnectionMode.AZURE_SPEECH_DIRECT },
                    label = { Text("Azure 直连") },
                    colors = chipColors,
                )
                FilterChip(
                    selected = mode == ConnectionMode.LOCAL_AI,
                    onClick = { mode = ConnectionMode.LOCAL_AI },
                    label = { Text("局域网离线模型") },
                    colors = chipColors,
                )
            }
        }

        // Connection form card
        item {
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    when (mode) {
                        ConnectionMode.GATEWAY_KEY -> {
                            OutlinedTextField(
                                value = gatewayEndpoint,
                                onValueChange = { gatewayEndpoint = it },
                                label = { Text("网关地址") },
                                placeholder = { Text("https://your-gateway.example.com") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        ConnectionMode.AZURE_SPEECH_DIRECT -> {
                            OutlinedTextField(
                                value = speechEndpoint,
                                onValueChange = { speechEndpoint = it },
                                label = { Text("Azure Speech / Foundry Endpoint") },
                                placeholder = { Text("https://your-resource.cognitiveservices.azure.com") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            OutlinedTextField(
                                value = aiEndpoint,
                                onValueChange = { aiEndpoint = it },
                                label = { Text("AI 文本 Endpoint（可选）") },
                                placeholder = { Text("https://your-resource.cognitiveservices.azure.com/openai/v1/chat/completions") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        ConnectionMode.LOCAL_AI -> {
                            OutlinedTextField(
                                value = gatewayEndpoint,
                                onValueChange = { gatewayEndpoint = it },
                                label = { Text("局域网 ASR 服务地址（Whisper / Qwen-ASR）") },
                                placeholder = { Text("http://192.168.1.10:8000") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            OutlinedTextField(
                                value = aiEndpoint,
                                onValueChange = { aiEndpoint = it },
                                label = { Text("局域网 LLM 地址（Ollama / LM Studio，留空复用上方）") },
                                placeholder = { Text("http://192.168.1.10:11434/v1/chat/completions") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }

                    if (mode != ConnectionMode.LOCAL_AI) {
                        OutlinedTextField(
                            value = apiKey,
                            onValueChange = { apiKey = it },
                            label = { Text(if (state.hasSavedKey) "API Key / 令牌（已加密保存，留空则沿用）" else "API Key / Bearer 令牌") },
                            visualTransformation = PasswordVisualTransformation(),
                            singleLine = true,
                            leadingIcon = { Icon(Icons.Rounded.Lock, contentDescription = null) },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    if (mode == ConnectionMode.GATEWAY_KEY || mode == ConnectionMode.LOCAL_AI) {
                        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                            OutlinedButton(
                                onClick = { onDiscoverGateway(gatewayEndpoint, apiKey, mode != ConnectionMode.LOCAL_AI) },
                                enabled = !state.discovering,
                            ) {
                                if (state.discovering) {
                                    CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                                    Spacer(Modifier.width(8.dp))
                                }
                                Text(if (mode == ConnectionMode.LOCAL_AI) "探测局域网模型（免 Key）" else "测试连接并加载模型")
                            }
                            if (mode != ConnectionMode.LOCAL_AI && state.hasSavedKey) {
                                TextButton(onClick = onClearKey) { Text("清除 Key") }
                            }
                        }
                    }

                    if (state.statusMessage.isNotBlank()) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = TapeTeal, modifier = Modifier.size(16.dp))
                            Text(state.statusMessage, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }

        // Model selection card
        item {
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text("模型配置", style = MaterialTheme.typography.titleMedium)

                    OutlinedTextField(
                        value = transModel,
                        onValueChange = { transModel = it },
                        label = { Text("会后转写模型（首选 MAI-Transcribe-2.5）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )

                    val fastOptions = state.buckets[CapabilityBucket.FAST_TRANSCRIPTION].orEmpty().take(4)
                    val modelChipColors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                        selectedLabelColor = MaterialTheme.colorScheme.primary,
                    )
                    if (fastOptions.isNotEmpty()) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            fastOptions.forEach { opt ->
                                FilterChip(
                                    selected = transModel == opt.id,
                                    onClick = { transModel = opt.id },
                                    label = { Text(opt.id) },
                                    colors = modelChipColors,
                                )
                            }
                        }
                    }

                    OutlinedTextField(
                        value = aiModel,
                        onValueChange = { aiModel = it },
                        label = { Text("AI 文本总结模型") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )

                    val textOptions = state.buckets[CapabilityBucket.AI_TEXT].orEmpty().take(4)
                    if (textOptions.isNotEmpty()) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            textOptions.forEach { opt ->
                                FilterChip(
                                    selected = aiModel == opt.id,
                                    onClick = { aiModel = opt.id },
                                    label = { Text(opt.id) },
                                    colors = modelChipColors,
                                )
                            }
                        }
                    }

                    Spacer(Modifier.height(4.dp))
                    Button(
                        onClick = {
                            onSave(
                                ConnectionConfig(
                                    mode = mode,
                                    gatewayEndpoint = gatewayEndpoint.trim(),
                                    speechEndpoint = speechEndpoint.trim(),
                                    aiEndpoint = aiEndpoint.trim(),
                                    transcriptionModel = transModel.trim(),
                                    aiModel = aiModel.trim(),
                                ),
                                apiKey,
                            )
                            apiKey = ""
                        },
                        modifier = Modifier.fillMaxWidth().height(48.dp),
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Text("保存配置")
                    }
                }
            }
        }

        // System Recording Folder Auto-Import (SAF)
        item {
            val ruleChipColors = FilterChipDefaults.filterChipColors(
                selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                selectedLabelColor = MaterialTheme.colorScheme.primary,
            )
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.weight(1f)) {
                            Icon(Icons.Rounded.FolderOpen, contentDescription = null, tint = TapeViolet)
                            Column(modifier = Modifier.weight(1f)) {
                                Text("手机自带录音自动提取", style = MaterialTheme.typography.titleMedium)
                                Text("通过系统目录授权监听通话/系统录音，去重后自动转写", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        Switch(
                            checked = autoImport.enabled,
                            onCheckedChange = { onUpdateAutoImport(it, autoImport.wifiOnlyTranscribe, autoImport.intervalMinutes) },
                        )
                    }

                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = onPickWatchFolder) { Text("添加录音文件夹") }
                        if (autoImport.folders.isNotEmpty()) {
                            OutlinedButton(onClick = onScanFoldersNow) { Text("立即扫描") }
                        }
                    }

                    autoImport.folders.forEach { folder ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(folder.displayName, style = MaterialTheme.typography.bodyMedium)
                                Text("已提取 ${folder.importedCount} 条", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            IconButton(onClick = { onRemoveWatchFolder(folder.treeUri) }) {
                                Icon(Icons.Rounded.DeleteOutline, contentDescription = "移除目录", tint = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }

                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("扫描周期：", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        listOf(15, 30, 60).forEach { mins ->
                            FilterChip(
                                selected = autoImport.intervalMinutes == mins,
                                onClick = { onUpdateAutoImport(autoImport.enabled, autoImport.wifiOnlyTranscribe, mins) },
                                label = { Text("${mins}分钟") },
                                colors = ruleChipColors,
                            )
                        }
                    }

                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text("常见机型录音路径参考（选择时可定位到此目录）：", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        RecorderFilenameParser.VENDOR_PRESETS.take(4).forEach { preset ->
                            Text(
                                "• ${preset.brand}：${preset.recorderPath} / ${preset.callPath}",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }

        // OneDrive Binding & Sync Rules
        item {
            var remoteRoot by remember(oneDrive.rules.remoteRoot) { mutableStateOf(oneDrive.rules.remoteRoot) }
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.weight(1f)) {
                            Icon(Icons.Rounded.CloudSync, contentDescription = null, tint = TapeTeal)
                            Column(modifier = Modifier.weight(1f)) {
                                Text("OneDrive 云同步与规则", style = MaterialTheme.typography.titleMedium)
                                Text(
                                    if (oneDrive.linked) "已绑定 AppFolder 最小权限（仅访问应用目录）" else "绑定个人 Microsoft 账号，自动同步纪要、字幕与速记",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                        if (oneDrive.linked) {
                            Switch(
                                checked = oneDrive.rules.enabled,
                                onCheckedChange = { onUpdateOneDriveRules(oneDrive.rules.copy(enabled = it)) },
                            )
                        }
                    }

                    if (!oneDrive.linked) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Button(
                                onClick = { onStartOneDriveBind("") },
                                enabled = !oneDrive.authBusy,
                            ) {
                                if (oneDrive.authBusy) {
                                    CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                                    Spacer(Modifier.width(8.dp))
                                }
                                Text("绑定 OneDrive 账号")
                            }
                            if (!oneDrive.verificationUri.isNullOrBlank() && !oneDrive.deviceCode.isNullOrBlank()) {
                                OutlinedButton(onClick = { onOpenVerificationUrl(oneDrive.verificationUri) }) {
                                    Text("打开登录页 (${oneDrive.deviceCode})")
                                }
                            }
                        }
                    } else {
                        OutlinedTextField(
                            value = remoteRoot,
                            onValueChange = {
                                remoteRoot = it
                                onUpdateOneDriveRules(oneDrive.rules.copy(remoteRoot = it.trim().ifBlank { "TapeMeet" }))
                            },
                            label = { Text("OneDrive 应用目录子路径") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        SyncRuleSwitchRow("同步会议纪要与画板 (.md / .json)", oneDrive.rules.syncSummaries) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(syncSummaries = it))
                        }
                        SyncRuleSwitchRow("同步时间轴字幕 (.srt / .vtt)", oneDrive.rules.syncSubtitles) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(syncSubtitles = it))
                        }
                        SyncRuleSwitchRow("同步速记笔记 (.md)", oneDrive.rules.syncQuickNotes) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(syncQuickNotes = it))
                        }
                        SyncRuleSwitchRow("同步原始音频 (.m4a，大文件分片续传)", oneDrive.rules.syncAudio) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(syncAudio = it))
                        }
                        SyncRuleSwitchRow("仅 Wi-Fi 环境下同步", oneDrive.rules.wifiOnly) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(wifiOnly = it))
                        }
                        SyncRuleSwitchRow("转写 / 速记完成后自动触发同步", oneDrive.rules.autoSyncAfterProcess) {
                            onUpdateOneDriveRules(oneDrive.rules.copy(autoSyncAfterProcess = it))
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = onSyncOneDriveNow) { Text("立即同步") }
                            TextButton(onClick = onDisconnectOneDrive) { Text("解除绑定") }
                        }
                    }

                    val msg = oneDrive.statusMessage.ifBlank { oneDrive.rules.lastSyncSummary }
                    if (msg.isNotBlank()) {
                        Text(msg, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}

@Composable
private fun SyncRuleSwitchRow(label: String, checked: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(label, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}
