package com.tapemeet.app.ui.screens

import androidx.compose.foundation.isSystemInDarkTheme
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
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.PrimaryTabRow
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.tapemeet.app.data.model.MeetingCompanionDocument
import com.tapemeet.app.data.model.MeetingRecord
import com.tapemeet.app.data.storage.MarkdownSummaryFormatter
import com.tapemeet.app.ui.theme.SpeakerColorsDark
import com.tapemeet.app.ui.theme.SpeakerColorsLight
import com.tapemeet.app.ui.theme.TapeAmber
import com.tapemeet.app.ui.theme.TapeSky
import com.tapemeet.app.ui.theme.TapeTeal
import com.tapemeet.app.ui.theme.TapeViolet
import com.tapemeet.app.ui.theme.TapeVioletDeep
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MeetingDetailScreen(
    record: MeetingRecord?,
    companion: MeetingCompanionDocument?,
    onBack: () -> Unit,
    onReprocess: () -> Unit,
    onCopyMarkdown: () -> Unit,
    onShareMarkdown: () -> Unit,
    onShareSrt: () -> Unit,
    onShareVtt: () -> Unit,
    onDelete: () -> Unit,
    onToggleTodo: (Int) -> Unit,
) {
    var tab by remember { mutableIntStateOf(0) }
    var showShareMenu by remember { mutableStateOf(false) }
    var showDeleteConfirm by remember { mutableStateOf(false) }
    val tabs = listOf("一图流", "时间线", "逐字稿")

    if (showDeleteConfirm) {
        AlertDialog(
            onDismissRequest = { showDeleteConfirm = false },
            title = { Text("删除这场会议？") },
            text = { Text("将同时删除本地音频、逐字稿与会议纪要，操作无法撤销。") },
            confirmButton = {
                TextButton(onClick = { showDeleteConfirm = false; onDelete() }) {
                    Text("确认删除", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { showDeleteConfirm = false }) { Text("取消") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(record?.title ?: "会议详情", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Rounded.ArrowBack, contentDescription = "返回")
                    }
                },
                actions = {
                    IconButton(onClick = onReprocess) {
                        Icon(Icons.Rounded.Refresh, contentDescription = "重新转写与总结")
                    }
                    if (companion != null) {
                        IconButton(onClick = onCopyMarkdown) {
                            Icon(Icons.Rounded.ContentCopy, contentDescription = "复制 Markdown 纪要")
                        }
                        Box {
                            IconButton(onClick = { showShareMenu = true }) {
                                Icon(Icons.Rounded.Share, contentDescription = "导出与分享")
                            }
                            DropdownMenu(expanded = showShareMenu, onDismissRequest = { showShareMenu = false }) {
                                DropdownMenuItem(
                                    text = { Text("分享 Markdown 纪要 (.md)") },
                                    onClick = { showShareMenu = false; onShareMarkdown() },
                                )
                                if (companion.segments.isNotEmpty()) {
                                    DropdownMenuItem(
                                        text = { Text("导出 SubRip 字幕 (.srt)") },
                                        onClick = { showShareMenu = false; onShareSrt() },
                                    )
                                    DropdownMenuItem(
                                        text = { Text("导出 WebVTT 字幕 (.vtt)") },
                                        onClick = { showShareMenu = false; onShareVtt() },
                                    )
                                }
                            }
                        }
                    }
                    IconButton(onClick = { showDeleteConfirm = true }) {
                        Icon(Icons.Rounded.DeleteOutline, contentDescription = "删除会议")
                    }
                },
            )
        },
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
        ) {
            PrimaryTabRow(selectedTabIndex = tab) {
                tabs.forEachIndexed { idx, label ->
                    Tab(selected = tab == idx, onClick = { tab = idx }, text = { Text(label) })
                }
            }

            if (companion == null) {
                Box(modifier = Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("暂无转写或 AI 总结内容", style = MaterialTheme.typography.titleMedium)
                        Text(
                            record?.errorMessage ?: "点击右上角刷新按钮即可调用已配置的模型生成会议纪要。",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                return@Column
            }

            when (tab) {
                0 -> OverviewTab(companion, onToggleTodo)
                1 -> TimelineTab(companion)
                else -> TranscriptTab(companion)
            }
        }
    }
}

@Composable
private fun OverviewTab(doc: MeetingCompanionDocument, onToggleTodo: (Int) -> Unit) {
    val st = doc.state
    LazyColumn(
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Purple hero summary banner matching desktop MeetingBoardRenderer
        item {
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = Color.Transparent)) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(Brush.linearGradient(listOf(TapeViolet, TapeVioletDeep)))
                        .padding(18.dp),
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(st.topic.ifBlank { doc.title }, style = MaterialTheme.typography.titleLarge, color = Color.White)
                        if (st.brief.isNotBlank()) {
                            Text(st.brief, style = MaterialTheme.typography.bodyMedium, color = Color(0xFFE6E1FA))
                        }
                        if (st.keywords.isNotEmpty()) {
                            Text(
                                "关键词：${st.keywords.joinToString(" · ")}",
                                style = MaterialTheme.typography.labelMedium,
                                color = Color(0xFF99F6E4),
                            )
                        }
                    }
                }
            }
        }

        if (st.decisions.isNotEmpty()) {
            item {
                SectionCard("已定 · ${st.decisions.size}", TapeTeal) {
                    st.decisions.forEach { d ->
                        Text("• $d", style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }

        if (st.todos.isNotEmpty()) {
            item {
                SectionCard("待办 · ${st.todos.size}", TapeViolet) {
                    st.todos.forEachIndexed { idx, todo ->
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                            Checkbox(checked = todo.done, onCheckedChange = { onToggleTodo(idx) })
                            Column(modifier = Modifier.weight(1f)) {
                                Text(todo.text, style = MaterialTheme.typography.bodyMedium)
                                val meta = listOfNotNull(
                                    todo.owner.takeIf { it.isNotBlank() },
                                    todo.due.takeIf { it.isNotBlank() }?.let { "截止：$it" },
                                ).joinToString(" · ")
                                if (meta.isNotBlank()) {
                                    Text(meta, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                        }
                    }
                }
            }
        }

        if (st.openQuestions.isNotEmpty()) {
            item {
                SectionCard("未定 · ${st.openQuestions.size}", TapeAmber) {
                    st.openQuestions.forEach { q ->
                        Text("• $q", style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }

        if (doc.speakers.isNotEmpty()) {
            item {
                val spPalette = if (isSystemInDarkTheme()) SpeakerColorsDark else SpeakerColorsLight
                SectionCard("谁说了多少", TapeSky) {
                    doc.speakers.forEachIndexed { idx, sp ->
                        val spColor = spPalette[idx % spPalette.size]
                        val pct = (sp.share * 100.0).roundToInt()
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Box(modifier = Modifier.size(8.dp).background(spColor, RoundedCornerShape(999.dp)))
                                    Text(sp.speaker, style = MaterialTheme.typography.labelLarge)
                                }
                                Text("$pct%（${sp.count} 句）", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            LinearProgressIndicator(
                                progress = { sp.share.toFloat().coerceIn(0f, 1f) },
                                color = spColor,
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TimelineTab(doc: MeetingCompanionDocument) {
    LazyColumn(
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (doc.state.chapters.isEmpty() && doc.highlights.isEmpty()) {
            item { Text("暂无章节时间线", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        itemsIndexed(doc.state.chapters) { idx, ch ->
            Card(shape = RoundedCornerShape(14.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Surface(shape = RoundedCornerShape(8.dp), color = MaterialTheme.colorScheme.primaryContainer) {
                            Text(ch.at, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp))
                        }
                        Text("${(idx + 1).toString().padStart(2, '0')} ${ch.title}", style = MaterialTheme.typography.titleSmall)
                    }
                    Text(ch.summary, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

@Composable
private fun TranscriptTab(doc: MeetingCompanionDocument) {
    val palette = if (isSystemInDarkTheme()) SpeakerColorsDark else SpeakerColorsLight
    val speakerOrder = remember(doc.segments) {
        doc.segments.map { it.speaker }.distinct()
    }
    LazyColumn(
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        items(doc.segments) { seg ->
            val spIdx = speakerOrder.indexOf(seg.speaker).coerceAtLeast(0) % palette.size
            val spColor = palette[spIdx]
            Card(shape = RoundedCornerShape(14.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Box(modifier = Modifier.size(8.dp).background(spColor, RoundedCornerShape(999.dp)))
                        Text(seg.speaker, style = MaterialTheme.typography.labelLarge, color = spColor)
                        Text(
                            MarkdownSummaryFormatter.formatDuration(seg.offsetSeconds.toLong()),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Text(seg.text, style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
    }
}

@Composable
private fun SectionCard(
    title: String,
    accent: Color,
    content: @Composable () -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(modifier = Modifier.size(width = 4.dp, height = 16.dp).background(accent, RoundedCornerShape(2.dp)))
                Spacer(Modifier.width(8.dp))
                Text(title, style = MaterialTheme.typography.titleSmall)
            }
            content()
        }
    }
}
