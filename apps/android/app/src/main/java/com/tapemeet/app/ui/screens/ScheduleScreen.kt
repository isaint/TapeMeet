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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AddAlarm
import androidx.compose.material.icons.rounded.CalendarMonth
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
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
import androidx.compose.ui.unit.dp
import com.tapemeet.app.data.model.LocalReminder
import com.tapemeet.app.data.model.QuickNote
import com.tapemeet.app.data.model.QuickNoteKind
import com.tapemeet.app.data.model.ScheduleEvent
import com.tapemeet.app.data.schedule.ScheduleAnalytics
import com.tapemeet.app.ui.theme.TapeAmber
import com.tapemeet.app.ui.theme.TapeTeal
import com.tapemeet.app.ui.theme.TapeViolet
import com.tapemeet.app.ui.theme.TapeVioletDeep
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

@Composable
fun ScheduleScreen(
    events: List<ScheduleEvent>,
    reminders: List<LocalReminder>,
    quickNoteTodos: List<QuickNote>,
    hasCalendarPermission: Boolean,
    onRequestCalendarPermission: () -> Unit,
    onRefreshCalendar: () -> Unit,
    onRecordForEvent: (String) -> Unit,
    onAddReminder: (title: String, dueMs: Long) -> Unit,
    onToggleReminder: (String) -> Unit,
    onDeleteReminder: (String) -> Unit,
    onToggleQuickNoteTodo: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var rangeTab by remember { mutableIntStateOf(0) } // 0=今天, 1=明天, 2=7天
    var reminderTitle by remember { mutableStateOf("") }
    var reminderOffsetMin by remember { mutableIntStateOf(60) }

    val now = System.currentTimeMillis()
    val startOfToday = remember {
        Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0); set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
        }.timeInMillis
    }
    val dayMs = 86_400_000L
    val (winStart, winEnd) = when (rangeTab) {
        0 -> startOfToday to (startOfToday + dayMs)
        1 -> (startOfToday + dayMs) to (startOfToday + 2 * dayMs)
        else -> startOfToday to (startOfToday + 7 * dayMs)
    }

    val visibleEvents = events.filter { it.endMs > winStart && it.startMs < winEnd }
    val nextMeeting = events.filter { ScheduleAnalytics.isMeeting(it) && it.endMs > now }.minByOrNull { it.startMs }
    val freeSlots = remember(events, startOfToday) {
        ScheduleAnalytics.findFreeSlots(
            events = events,
            windowStartMs = maxOf(now, startOfToday + 9 * 3_600_000L),
            windowEndMs = startOfToday + 19 * 3_600_000L,
            minSlotMinutes = 30,
        )
    }
    val timeFmt = remember { SimpleDateFormat("HH:mm", Locale.getDefault()) }
    val dateTimeFmt = remember { SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()) }

    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 104.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Column {
                    Text("日程与待办", style = MaterialTheme.typography.headlineMedium)
                    Text("联动系统日历 · 会议一键带标题开录 · 聚合速记待办", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                if (hasCalendarPermission) {
                    OutlinedButton(onClick = onRefreshCalendar, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)) {
                        Text("刷新")
                    }
                }
            }
        }

        // Next meeting countdown + 1-tap titled recording card
        if (nextMeeting != null) {
            item {
                val minsUntil = ((nextMeeting.startMs - now) / 60_000L).toInt()
                val badge = when {
                    minsUntil <= 0 -> "进行中"
                    minsUntil < 60 -> "$minsUntil 分钟后开始"
                    else -> "${minsUntil / 60} 小时 ${minsUntil % 60} 分钟后"
                }
                Card(shape = RoundedCornerShape(18.dp), colors = CardDefaults.cardColors(containerColor = Color.Transparent)) {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(Brush.linearGradient(listOf(TapeViolet, TapeVioletDeep)))
                            .padding(16.dp),
                    ) {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Surface(shape = RoundedCornerShape(8.dp), color = Color.White.copy(alpha = 0.16f)) {
                                Text("下一场 · $badge", style = MaterialTheme.typography.labelMedium, color = Color(0xFF99F6E4), modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp))
                            }
                            Text(nextMeeting.title, style = MaterialTheme.typography.titleMedium, color = Color.White)
                            Text(
                                "${timeFmt.format(Date(nextMeeting.startMs))} - ${timeFmt.format(Date(nextMeeting.endMs))}" +
                                    if (nextMeeting.location.isNotBlank()) " · ${nextMeeting.location}" else "",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFFE6E1FA),
                            )
                            Button(
                                onClick = { onRecordForEvent(nextMeeting.title) },
                                colors = ButtonDefaults.buttonColors(containerColor = Color.White, contentColor = TapeVioletDeep),
                            ) {
                                Icon(Icons.Rounded.Mic, contentDescription = null, modifier = Modifier.size(18.dp))
                                Spacer(Modifier.width(6.dp))
                                Text("带标题开始会议录音")
                            }
                        }
                    }
                }
            }
        } else if (!hasCalendarPermission) {
            item {
                Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Column(modifier = Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Icon(Icons.Rounded.CalendarMonth, contentDescription = null, tint = TapeViolet)
                            Text("连接手机系统日历（只读）", style = MaterialTheme.typography.titleSmall)
                        }
                        Text(
                            "授权只读日历后，自动显示 Outlook / Google / 飞书 / 本地日程，并在导入系统录音时按时间自动匹配会议标题。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Button(onClick = onRequestCalendarPermission) { Text("授权读取系统日历") }
                    }
                }
            }
        }

        // Range selector + free slots summary
        item {
            val chipColors = FilterChipDefaults.filterChipColors(
                selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                selectedLabelColor = MaterialTheme.colorScheme.primary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = rangeTab == 0, onClick = { rangeTab = 0 }, label = { Text("今天") }, colors = chipColors)
                FilterChip(selected = rangeTab == 1, onClick = { rangeTab = 1 }, label = { Text("明天") }, colors = chipColors)
                FilterChip(selected = rangeTab == 2, onClick = { rangeTab = 2 }, label = { Text("未来 7 天") }, colors = chipColors)
            }
        }

        if (rangeTab == 0 && freeSlots.isNotEmpty() && hasCalendarPermission) {
            item {
                val slotText = freeSlots.take(3).joinToString(" · ") {
                    "${timeFmt.format(Date(it.startMs))}-${timeFmt.format(Date(it.endMs))} (${it.durationMinutes}m)"
                }
                Surface(shape = RoundedCornerShape(12.dp), color = MaterialTheme.colorScheme.surfaceVariant) {
                    Text(
                        "今日空闲时段：$slotText",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                    )
                }
            }
        }

        if (visibleEvents.isNotEmpty()) {
            items(visibleEvents, key = { it.id }) { ev ->
                Card(shape = RoundedCornerShape(14.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(14.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Box(modifier = Modifier.size(width = 4.dp, height = 38.dp).background(TapeViolet, RoundedCornerShape(2.dp)))
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(ev.title, style = MaterialTheme.typography.titleSmall, maxLines = 1)
                            Text(
                                if (ev.allDay) "全天" else "${if (rangeTab == 2) dateTimeFmt.format(Date(ev.startMs)) else timeFmt.format(Date(ev.startMs))} - ${timeFmt.format(Date(ev.endMs))}" +
                                    if (ev.calendarName.isNotBlank()) " · ${ev.calendarName}" else "",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        IconButton(onClick = { onRecordForEvent(ev.title) }) {
                            Icon(Icons.Rounded.Mic, contentDescription = "录制此会议", tint = TapeViolet)
                        }
                    }
                }
            }
        } else if (hasCalendarPermission) {
            item {
                Text("当前时段暂无日程安排", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        // Quick local reminder creator
        item {
            Card(shape = RoundedCornerShape(16.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(modifier = Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("新建待办 / 提醒", style = MaterialTheme.typography.titleSmall)
                    OutlinedTextField(
                        value = reminderTitle,
                        onValueChange = { reminderTitle = it },
                        placeholder = { Text("例如：给客户回复方案确认") },
                        singleLine = true,
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    val reminderChipColors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                        selectedLabelColor = MaterialTheme.colorScheme.primary,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        listOf(30 to "30分钟后", 60 to "1小时后", 180 to "3小时后", 1440 to "明天").forEach { (mins, lbl) ->
                            FilterChip(
                                selected = reminderOffsetMin == mins,
                                onClick = { reminderOffsetMin = mins },
                                label = { Text(lbl) },
                                colors = reminderChipColors,
                            )
                        }
                    }
                    Button(
                        onClick = {
                            if (reminderTitle.isNotBlank()) {
                                onAddReminder(reminderTitle.trim(), System.currentTimeMillis() + reminderOffsetMin * 60_000L)
                                reminderTitle = ""
                            }
                        },
                        enabled = reminderTitle.isNotBlank(),
                    ) {
                        Icon(Icons.Rounded.AddAlarm, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("添加到待办提醒")
                    }
                }
            }
        }

        // Unified To-do list (Reminders + QuickNote TODOs)
        val openNoteTodos = quickNoteTodos.filter { it.kind == QuickNoteKind.TODO }
        if (reminders.isNotEmpty() || openNoteTodos.isNotEmpty()) {
            item {
                Text("聚合待办（提醒 ${reminders.size} · 速记 ${openNoteTodos.size}）", style = MaterialTheme.typography.titleSmall)
            }
            items(reminders, key = { "rem_${it.id}" }) { rem ->
                val overdue = !rem.done && rem.dueEpochMs < now
                Card(shape = RoundedCornerShape(14.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Row(modifier = Modifier.fillMaxWidth().padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = rem.done, onCheckedChange = { onToggleReminder(rem.id) })
                        Column(modifier = Modifier.weight(1f)) {
                            Text(rem.title, style = MaterialTheme.typography.bodyMedium)
                            Text(
                                "${if (overdue) "已逾期 · " else ""}${dateTimeFmt.format(Date(rem.dueEpochMs))} · ${rem.source}",
                                style = MaterialTheme.typography.labelSmall,
                                color = if (overdue) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        IconButton(onClick = { onDeleteReminder(rem.id) }) {
                            Icon(Icons.Rounded.DeleteOutline, contentDescription = "删除提醒", tint = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
            items(openNoteTodos, key = { "qnt_${it.id}" }) { todo ->
                Card(shape = RoundedCornerShape(14.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Row(modifier = Modifier.fillMaxWidth().padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = todo.done, onCheckedChange = { onToggleQuickNoteTodo(todo.id) })
                        Column(modifier = Modifier.weight(1f)) {
                            Text(todo.title.ifBlank { todo.text }, style = MaterialTheme.typography.bodyMedium)
                            Text(
                                "来自速记" + (todo.dueDate?.let { " · 截止 $it ${todo.dueTime.orEmpty()}".trimEnd() }.orEmpty()),
                                style = MaterialTheme.typography.labelSmall,
                                color = TapeTeal,
                            )
                        }
                    }
                }
            }
        }
    }
}
