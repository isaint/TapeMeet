package com.tapemeet.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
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
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Lightbulb
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.NoteAlt
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.tapemeet.app.data.model.QuickNote
import com.tapemeet.app.data.model.QuickNoteKind
import com.tapemeet.app.data.model.QuickNoteStatus
import com.tapemeet.app.ui.theme.TapeAmber
import com.tapemeet.app.ui.theme.TapeTeal
import com.tapemeet.app.ui.theme.TapeViolet
import com.tapemeet.app.ui.theme.TapeVioletDeep
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@Composable
fun QuickNotesScreen(
    notes: List<QuickNote>,
    isRecordingQuickNote: Boolean,
    quickNoteSeconds: Long,
    onToggleVoiceQuickNote: () -> Unit,
    onAddTextQuickNote: (String) -> Unit,
    onToggleDone: (String) -> Unit,
    onDeleteNote: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var filter by remember { mutableStateOf<QuickNoteKind?>(null) }
    var draftText by remember { mutableStateOf("") }
    val shown = if (filter == null) notes else notes.filter { it.kind == filter }
    val fmt = remember { SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()) }

    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 104.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("速记", style = MaterialTheme.typography.headlineMedium)
                Text("5 秒抓灵感、口述待办与提醒 · 自动去口水词并归入日程", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        // Voice Quick Note Hero Card
        item {
            Card(shape = RoundedCornerShape(18.dp), colors = CardDefaults.cardColors(containerColor = Color.Transparent)) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(Brush.linearGradient(listOf(TapeViolet, TapeVioletDeep)))
                        .padding(16.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                if (isRecordingQuickNote) "正在语音速记 · ${quickNoteSeconds}s" else "一键语音速记",
                                style = MaterialTheme.typography.titleMedium,
                                color = Color.White,
                            )
                            Text(
                                if (isRecordingQuickNote) "说完点击停止，自动转写整理为笔记/待办/想法" else "适合 5 秒～5 分钟随口记录；长会议请用底部录音",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFFE6E1FA),
                            )
                        }
                        Spacer(Modifier.width(12.dp))
                        Button(
                            onClick = onToggleVoiceQuickNote,
                            shape = CircleShape,
                            colors = ButtonDefaults.buttonColors(
                                containerColor = if (isRecordingQuickNote) MaterialTheme.colorScheme.error else Color.White,
                                contentColor = if (isRecordingQuickNote) Color.White else TapeVioletDeep,
                            ),
                            contentPadding = PaddingValues(0.dp),
                            modifier = Modifier.size(54.dp),
                        ) {
                            Icon(
                                if (isRecordingQuickNote) Icons.Rounded.Stop else Icons.Rounded.Mic,
                                contentDescription = if (isRecordingQuickNote) "停止速记" else "开始语音速记",
                                modifier = Modifier.size(26.dp),
                            )
                        }
                    }
                }
            }
        }

        // Fast text capture bar (for quiet rooms / quick paste)
        item {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = draftText,
                    onValueChange = { draftText = it },
                    placeholder = { Text("或直接输入一句灵感/待办（如：明天15:00前发报价）") },
                    singleLine = true,
                    shape = RoundedCornerShape(14.dp),
                    modifier = Modifier.weight(1f),
                )
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.primaryContainer,
                ) {
                    IconButton(
                        onClick = {
                            if (draftText.isNotBlank()) {
                                onAddTextQuickNote(draftText.trim())
                                draftText = ""
                            }
                        },
                        modifier = Modifier.size(48.dp),
                    ) {
                        Icon(Icons.Rounded.Add, contentDescription = "添加速记", tint = MaterialTheme.colorScheme.primary)
                    }
                }
            }
        }

        // Kind filter chips
        item {
            val chipColors = FilterChipDefaults.filterChipColors(
                selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                selectedLabelColor = MaterialTheme.colorScheme.primary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = filter == null, onClick = { filter = null }, label = { Text("全部 (${notes.size})") }, colors = chipColors)
                FilterChip(selected = filter == QuickNoteKind.TODO, onClick = { filter = QuickNoteKind.TODO }, label = { Text("待办") }, colors = chipColors)
                FilterChip(selected = filter == QuickNoteKind.IDEA, onClick = { filter = QuickNoteKind.IDEA }, label = { Text("想法") }, colors = chipColors)
                FilterChip(selected = filter == QuickNoteKind.NOTE, onClick = { filter = QuickNoteKind.NOTE }, label = { Text("笔记") }, colors = chipColors)
            }
        }

        if (shown.isEmpty()) {
            item {
                Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(28.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(Icons.Rounded.AutoAwesome, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(28.dp))
                        Text("还没有速记", style = MaterialTheme.typography.titleMedium)
                        Text("点击上方紫色麦克风随口说一句，自动提炼标题、待办日期与标签。", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        } else {
            items(shown, key = { it.id }) { note ->
                QuickNoteItemCard(
                    note = note,
                    timestamp = fmt.format(Date(note.createdEpochMs)),
                    onToggleDone = { onToggleDone(note.id) },
                    onDelete = { onDeleteNote(note.id) },
                )
            }
        }
    }
}

@Composable
private fun QuickNoteItemCard(
    note: QuickNote,
    timestamp: String,
    onToggleDone: () -> Unit,
    onDelete: () -> Unit,
) {
    val accent = when (note.kind) {
        QuickNoteKind.TODO -> TapeViolet
        QuickNoteKind.IDEA -> TapeAmber
        QuickNoteKind.NOTE -> TapeTeal
    }
    val icon = when (note.kind) {
        QuickNoteKind.TODO -> Icons.Rounded.CheckCircle
        QuickNoteKind.IDEA -> Icons.Rounded.Lightbulb
        QuickNoteKind.NOTE -> Icons.Rounded.NoteAlt
    }

    Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
        Column(modifier = Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.weight(1f)) {
                    if (note.kind == QuickNoteKind.TODO) {
                        Checkbox(checked = note.done, onCheckedChange = { onToggleDone() }, modifier = Modifier.size(24.dp))
                    } else {
                        Icon(icon, contentDescription = null, tint = accent, modifier = Modifier.size(18.dp))
                    }
                    Text(note.title.ifBlank { "语音速记" }, style = MaterialTheme.typography.titleSmall, maxLines = 1)
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (note.status == QuickNoteStatus.PROCESSING) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                    }
                    Surface(shape = RoundedCornerShape(8.dp), color = accent.copy(alpha = 0.14f)) {
                        Text(note.kindLabel, style = MaterialTheme.typography.labelSmall, color = accent, modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp))
                    }
                    IconButton(onClick = onDelete, modifier = Modifier.size(32.dp)) {
                        Icon(Icons.Rounded.DeleteOutline, contentDescription = "删除速记", tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp))
                    }
                }
            }

            Text(
                note.text.ifBlank { note.rawTranscript.ifBlank { note.errorMessage ?: "正在整理…" } },
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurface,
            )

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(timestamp, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (!note.dueDate.isNullOrBlank()) {
                    Text(
                        "截止：${note.dueDate}${note.dueTime?.let { " $it" }.orEmpty()}",
                        style = MaterialTheme.typography.labelSmall,
                        color = TapeViolet,
                    )
                }
                if (note.tags.isNotEmpty()) {
                    Text(
                        note.tags.joinToString(" ") { "#$it" },
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}
