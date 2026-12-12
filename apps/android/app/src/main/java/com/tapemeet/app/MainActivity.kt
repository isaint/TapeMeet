package com.tapemeet.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.LibraryBooks
import androidx.compose.material.icons.rounded.Cloud
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.tapemeet.app.ui.TapeMeetViewModel
import com.tapemeet.app.ui.UiEvent
import com.tapemeet.app.ui.screens.ConnectionScreen
import com.tapemeet.app.ui.screens.MeetingDetailScreen
import com.tapemeet.app.ui.screens.MeetingsScreen
import com.tapemeet.app.ui.screens.RecordingScreen
import com.tapemeet.app.ui.theme.TapeMeetTheme

class MainActivity : ComponentActivity() {

    private val viewModel: TapeMeetViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handleIncomingAudioIntent(intent)

        setContent {
            TapeMeetTheme {
                TapeMeetRoot(viewModel = viewModel)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIncomingAudioIntent(intent)
    }

    private fun handleIncomingAudioIntent(intent: Intent?) {
        if (intent?.action == Intent.ACTION_SEND && intent.type?.startsWith("audio/") == true) {
            val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
            } else {
                @Suppress("DEPRECATION")
                intent.getParcelableExtra(Intent.EXTRA_STREAM)
            }
            if (uri != null) viewModel.importAudioUri(uri)
        }
    }
}

@Composable
private fun TapeMeetRoot(viewModel: TapeMeetViewModel) {
    val context = LocalContext.current
    val meetings by viewModel.meetings.collectAsStateWithLifecycle()
    val recording by viewModel.recording.collectAsStateWithLifecycle()
    val searchQuery by viewModel.searchQuery.collectAsStateWithLifecycle()
    val connection by viewModel.connection.collectAsStateWithLifecycle()
    val selectedCompanion by viewModel.selectedCompanion.collectAsStateWithLifecycle()

    var currentTab by remember { mutableIntStateOf(0) }
    var openStem by remember { mutableStateOf<String?>(null) }
    val snackbar = remember { SnackbarHostState() }

    LaunchedEffect(Unit) {
        viewModel.events.collect { ev ->
            when (ev) {
                is UiEvent.Toast -> snackbar.showSnackbar(ev.message)
                is UiEvent.OpenDetail -> {
                    openStem = ev.stem
                    viewModel.loadMeetingDetail(ev.stem)
                }
            }
        }
    }

    val audioPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) viewModel.importAudioUri(uri)
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        if (grants[Manifest.permission.RECORD_AUDIO] == true) {
            viewModel.startRecording()
        }
    }

    fun requestRecordAndStart() {
        val needed = buildList {
            if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                add(Manifest.permission.RECORD_AUDIO)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
            ) {
                add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        if (needed.isEmpty()) viewModel.startRecording()
        else permissionLauncher.launch(needed.toTypedArray())
    }

    // Active recording takes over full screen cleanly
    if (recording.isRecording) {
        RecordingScreen(
            state = recording,
            onTogglePause = { viewModel.togglePauseRecording() },
            onAddHighlight = { viewModel.addHighlight() },
            onStopConfirmed = { viewModel.stopRecording() },
        )
        return
    }

    // Meeting detail overlay
    val detailStem = openStem
    if (detailStem != null) {
        val record = meetings.firstOrNull { it.stem == detailStem }
        fun shareFile(file: java.io.File, mime: String, chooserTitle: String) {
            if (!file.exists()) return
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
            val send = Intent(Intent.ACTION_SEND).apply {
                type = mime
                putExtra(Intent.EXTRA_STREAM, uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            context.startActivity(Intent.createChooser(send, chooserTitle))
        }
        MeetingDetailScreen(
            record = record,
            companion = selectedCompanion,
            onBack = { openStem = null },
            onReprocess = { viewModel.reprocessMeeting(detailStem) },
            onCopyMarkdown = {
                val doc = selectedCompanion ?: return@MeetingDetailScreen
                val cm = context.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                cm.setPrimaryClip(android.content.ClipData.newPlainText("TapeMeet Summary", com.tapemeet.app.data.storage.MarkdownSummaryFormatter.render(doc)))
                android.widget.Toast.makeText(context, "已复制 Markdown 纪要", android.widget.Toast.LENGTH_SHORT).show()
            },
            onShareMarkdown = { shareFile(viewModel.summaryFile(detailStem), "text/markdown", "分享 Markdown 纪要") },
            onShareSrt = { shareFile(viewModel.srtFile(detailStem), "application/x-subrip", "导出 SubRip 字幕") },
            onShareVtt = { shareFile(viewModel.vttFile(detailStem), "text/vtt", "导出 WebVTT 字幕") },
            onDelete = {
                viewModel.deleteMeeting(detailStem)
                openStem = null
            },
            onToggleTodo = { idx -> viewModel.toggleTodo(detailStem, idx) },
        )
        return
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = currentTab == 0,
                    onClick = { currentTab = 0 },
                    icon = { Icon(Icons.AutoMirrored.Rounded.LibraryBooks, contentDescription = "会议") },
                    label = { Text("会议") },
                    colors = androidx.compose.material3.NavigationBarItemDefaults.colors(
                        indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                        selectedIconColor = MaterialTheme.colorScheme.primary,
                        selectedTextColor = MaterialTheme.colorScheme.primary,
                    ),
                )
                NavigationBarItem(
                    selected = currentTab == 1,
                    onClick = { currentTab = 1 },
                    icon = { Icon(Icons.Rounded.Cloud, contentDescription = "连接") },
                    label = { Text("连接") },
                    colors = androidx.compose.material3.NavigationBarItemDefaults.colors(
                        indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                        selectedIconColor = MaterialTheme.colorScheme.primary,
                        selectedTextColor = MaterialTheme.colorScheme.primary,
                    ),
                )
            }
        },
        floatingActionButton = {
            if (currentTab == 0) {
                FloatingActionButton(
                    onClick = { requestRecordAndStart() },
                    shape = CircleShape,
                    containerColor = MaterialTheme.colorScheme.primary,
                    contentColor = MaterialTheme.colorScheme.onPrimary,
                    modifier = Modifier.size(60.dp),
                ) {
                    Icon(Icons.Rounded.Mic, contentDescription = "开始录音", modifier = Modifier.size(28.dp))
                }
            }
        },
    ) { innerPadding ->
        Box(modifier = Modifier.fillMaxSize().padding(innerPadding)) {
            if (currentTab == 0) {
                MeetingsScreen(
                    meetings = meetings,
                    searchQuery = searchQuery,
                    hasConnection = connection.hasSavedKey || connection.config.mode == com.tapemeet.app.data.model.ConnectionMode.LOCAL_AI,
                    onSearchChange = { viewModel.updateSearch(it) },
                    onImportClick = { audioPicker.launch(arrayOf("audio/*")) },
                    onOpenConnection = { currentTab = 1 },
                    onOpenMeeting = { stem ->
                        openStem = stem
                        viewModel.loadMeetingDetail(stem)
                    },
                )
            } else {
                ConnectionScreen(
                    state = connection,
                    onDiscoverGateway = { ep, key, reqKey -> viewModel.discoverGateway(ep, key, reqKey) },
                    onSave = { cfg, key -> viewModel.saveConnection(cfg, key) },
                    onClearKey = { viewModel.clearSavedKey() },
                )
            }
        }
    }
}
