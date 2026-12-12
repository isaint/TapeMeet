package com.tapemeet.app.ui.screens

import android.app.Activity
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.platform.LocalView
import androidx.core.view.WindowCompat
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Star
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material.icons.rounded.WarningAmber
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import com.tapemeet.app.data.quality.MeetingTemplate
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.unit.dp
import com.tapemeet.app.data.storage.MarkdownSummaryFormatter
import com.tapemeet.app.recording.RecordingUiState
import com.tapemeet.app.ui.theme.TapeAmber
import com.tapemeet.app.ui.theme.TapeDanger
import com.tapemeet.app.ui.theme.TapeTealBright
import com.tapemeet.app.ui.theme.TapeVioletDeep

/**
 * Full-screen immersive recording surface: OLED-friendly deep violet gradient,
 * tabular-numeral elapsed timer, live waveform, 20-second silence alert,
 * one-tap haptic highlight marking, and confirmation-guarded stop.
 */
@Composable
fun RecordingScreen(
    state: RecordingUiState,
    onTogglePause: () -> Unit,
    onAddHighlight: (String) -> Unit,
    onSelectTemplate: (String) -> Unit,
    onStopConfirmed: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val haptic = LocalHapticFeedback.current
    var showStopConfirm by remember { mutableStateOf(false) }
    var noteDraft by remember { mutableStateOf("") }

    // Switch status-bar icons to light while the dark-violet recording surface is active.
    val view = LocalView.current
    DisposableEffect(view) {
        val window = (view.context as? Activity)?.window
        val controller = window?.let { WindowCompat.getInsetsController(it, view) }
        val prevLight = controller?.isAppearanceLightStatusBars ?: true
        controller?.isAppearanceLightStatusBars = false
        onDispose {
            controller?.isAppearanceLightStatusBars = prevLight
        }
    }

    Box(
        modifier = modifier
            .fillMaxSize()
            .background(Brush.verticalGradient(listOf(Color(0xFF2D1B69), TapeVioletDeep, Color(0xFF120E21))))
            .safeDrawingPadding()
            .padding(horizontal = 24.dp, vertical = 20.dp),
    ) {
        Column(
            modifier = Modifier.fillMaxSize(),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            // Top live status pill
            Surface(
                shape = RoundedCornerShape(999.dp),
                color = if (state.isPaused) Color(0x33F59E0B) else Color(0x33EF4444),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(9.dp)
                            .clip(CircleShape)
                            .background(if (state.isPaused) TapeAmber else Color(0xFFEF4444)),
                    )
                    Text(
                        text = when {
                            state.isPaused -> "录音已暂停"
                            state.systemAudioEnabled -> "双轨录音（系统音 + 麦克风）· 后台保活"
                            else -> "正在录音（麦克风原声）· 后台保活中"
                        },
                        style = MaterialTheme.typography.labelLarge,
                        color = Color.White,
                    )
                }
            }

            Spacer(Modifier.height(16.dp))
            Text(
                text = state.title.ifBlank { "现场会议" },
                style = MaterialTheme.typography.titleLarge,
                color = Color.White,
            )

            Spacer(Modifier.height(12.dp))
            // Data-driven meeting template selector (Plaud / Granola / S1 MinutesStandard)
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MeetingTemplate.entries.forEach { tpl ->
                    val selected = state.templateKey == tpl.key
                    FilterChip(
                        selected = selected,
                        onClick = { onSelectTemplate(tpl.key) },
                        label = { Text(tpl.label, color = if (selected) Color(0xFF1E1145) else Color(0xFFE6E1FA)) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = Color(0xFFE9E3FE),
                            containerColor = Color(0x24FFFFFF),
                        ),
                        border = null,
                    )
                }
            }

            Spacer(Modifier.height(16.dp))
            Text(
                text = MarkdownSummaryFormatter.formatDuration(state.elapsedSeconds),
                style = MaterialTheme.typography.displaySmall,
                color = Color.White,
            )

            if (state.systemAudioBlockedHint && !state.isPaused) {
                Spacer(Modifier.height(8.dp))
                Surface(shape = RoundedCornerShape(12.dp), color = Color(0x33F59E0B)) {
                    Row(
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(Icons.Rounded.WarningAmber, contentDescription = null, tint = TapeAmber, modifier = Modifier.size(18.dp))
                        Text(
                            "系统音轨暂无声音：Android 系统会屏蔽微信/飞书 VoIP 听筒通道；可开免提收音，或在「同步」页绑定手机「应用通话录音」目录自动提取。",
                            style = MaterialTheme.typography.labelSmall,
                            color = Color(0xFFFDE68A),
                        )
                    }
                }
            }

            if (state.silenceSeconds >= 20 && !state.isPaused) {
                Spacer(Modifier.height(10.dp))
                Surface(shape = RoundedCornerShape(12.dp), color = Color(0x33F59E0B)) {
                    Row(
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(Icons.Rounded.WarningAmber, contentDescription = null, tint = TapeAmber, modifier = Modifier.size(18.dp))
                        Text("已静音 ${state.silenceSeconds} 秒，请确认麦克风未被遮挡", style = MaterialTheme.typography.labelMedium, color = Color(0xFFFDE68A))
                    }
                }
            }

            Spacer(Modifier.height(28.dp))

            // Live cassette-inspired waveform bars
            Canvas(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(92.dp),
            ) {
                val bars = state.waveform
                val count = bars.size.coerceAtLeast(1)
                val gap = 6.dp.toPx()
                val barW = ((size.width - gap * (count - 1)) / count).coerceAtLeast(3f)
                val centerY = size.height / 2f
                bars.forEachIndexed { idx, amp ->
                    val h = (size.height * amp.coerceIn(0.08f, 1f)).coerceAtLeast(8f)
                    val x = idx * (barW + gap)
                    val color = when {
                        idx == count - 1 -> TapeAmber
                        idx % 3 == 0 -> TapeTealBright
                        else -> Color(0xFFC4B5FD)
                    }
                    drawRoundRect(
                        color = color,
                        topLeft = Offset(x, centerY - h / 2f),
                        size = Size(barW, h),
                        cornerRadius = CornerRadius(barW / 2f, barW / 2f),
                    )
                }
            }

            Spacer(Modifier.height(20.dp))

            // Highlights list recorded during this meeting
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
                shape = RoundedCornerShape(18.dp),
                color = Color(0x1FFFFFFF),
            ) {
                if (state.highlights.isEmpty()) {
                    Box(modifier = Modifier.fillMaxSize().padding(20.dp), contentAlignment = Alignment.Center) {
                        Text(
                            "听到关键决策或待办时，点左下角「标重点」打上时间戳，会后总结会优先提炼。",
                            style = MaterialTheme.typography.bodyMedium,
                            color = Color(0xFFD8D0F0),
                        )
                    }
                } else {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize().padding(14.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        items(state.highlights.reversed()) { hl ->
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                Icon(Icons.Rounded.Star, contentDescription = null, tint = TapeAmber, modifier = Modifier.size(16.dp))
                                Text(
                                    MarkdownSummaryFormatter.formatDuration(hl.atSeconds.toLong()),
                                    style = MaterialTheme.typography.labelLarge,
                                    color = TapeAmber,
                                )
                                Text(hl.note, style = MaterialTheme.typography.bodyMedium, color = Color.White)
                            }
                        }
                    }
                }
            }

            Spacer(Modifier.height(10.dp))
            // Granola-style in-meeting quick note input: attaches timestamped human context for AI summary
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = noteDraft,
                    onValueChange = { noteDraft = it },
                    placeholder = { Text("随手记一笔要点（自动打时间戳融入纪要）", color = Color(0xFFB5AEC9)) },
                    singleLine = true,
                    shape = RoundedCornerShape(12.dp),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White,
                        focusedBorderColor = TapeAmber,
                        unfocusedBorderColor = Color(0x44FFFFFF),
                    ),
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = {
                        if (noteDraft.isNotBlank()) {
                            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                            onAddHighlight(noteDraft.trim())
                            noteDraft = ""
                        }
                    },
                    enabled = noteDraft.isNotBlank(),
                ) {
                    Text("记下", color = if (noteDraft.isNotBlank()) TapeAmber else Color(0x66FFFFFF))
                }
            }

            Spacer(Modifier.height(16.dp))

            // Bottom thumb-zone 3-button controls (>= 56dp touch targets)
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceEvenly,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    FilledTonalIconButton(
                        onClick = {
                            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                            onAddHighlight("")
                        },
                        modifier = Modifier.size(58.dp),
                        colors = IconButtonDefaults.filledTonalIconButtonColors(
                            containerColor = Color(0x33F59E0B),
                            contentColor = TapeAmber,
                        ),
                    ) {
                        Icon(Icons.Rounded.Star, contentDescription = "标重点", modifier = Modifier.size(28.dp))
                    }
                    Spacer(Modifier.height(6.dp))
                    Text("标重点", style = MaterialTheme.typography.labelMedium, color = Color(0xFFE2DCF7))
                }

                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    FilledTonalIconButton(
                        onClick = { showStopConfirm = true },
                        modifier = Modifier.size(74.dp),
                        colors = IconButtonDefaults.filledTonalIconButtonColors(
                            containerColor = TapeDanger,
                            contentColor = Color.White,
                        ),
                    ) {
                        Icon(Icons.Rounded.Stop, contentDescription = "结束录音", modifier = Modifier.size(36.dp))
                    }
                    Spacer(Modifier.height(6.dp))
                    Text("结束并转写", style = MaterialTheme.typography.labelMedium, color = Color.White)
                }

                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    FilledTonalIconButton(
                        onClick = onTogglePause,
                        modifier = Modifier.size(58.dp),
                        colors = IconButtonDefaults.filledTonalIconButtonColors(
                            containerColor = Color(0x2BFFFFFF),
                            contentColor = Color.White,
                        ),
                    ) {
                        Icon(
                            if (state.isPaused) Icons.Rounded.PlayArrow else Icons.Rounded.Pause,
                            contentDescription = if (state.isPaused) "继续录音" else "暂停录音",
                            modifier = Modifier.size(28.dp),
                        )
                    }
                    Spacer(Modifier.height(6.dp))
                    Text(if (state.isPaused) "继续" else "暂停", style = MaterialTheme.typography.labelMedium, color = Color(0xFFE2DCF7))
                }
            }
        }
    }

    if (showStopConfirm) {
        AlertDialog(
            onDismissRequest = { showStopConfirm = false },
            title = { Text("结束当前录音？") },
            text = { Text("录音将安全保存在手机本地，并在联网后自动调用已配置的模型进行转写和总结。") },
            confirmButton = {
                TextButton(onClick = {
                    showStopConfirm = false
                    onStopConfirmed()
                }) { Text("结束并保存") }
            },
            dismissButton = {
                TextButton(onClick = { showStopConfirm = false }) { Text("继续录音") }
            },
        )
    }
}
