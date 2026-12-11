import AppKit
import Carbon.HIToolbox
import AudioTapLib
import RecorderCore
import ServiceManagement
import os.log

/// AIME（2.25.1 前叫 AIM）：菜单栏里一个图标，只做录音 + 实时字幕。
/// - 自动：每 5 秒看一次会议 App（Teams / 腾讯会议 / 飞书 / Zoom / Webex / 钉钉），开会就录，会议结束 8 秒后停；
///   会中手动停止的那场不会再自动录（会议结束后恢复），菜单里可以「继续录这场会议」。
/// - 手动：菜单里「开始现场录音」/「录某个 App 的声音」/「停止」。
/// - 文件：~/Documents/AIMeetings/recordings/<时间>_<app>_{app,mic,mix}.flac + _meta.json（与原 AIMeetings 同格式）。
/// - 2.8：停止后混音和压缩在后台分块完成（内存与会议长度无关），菜单栏不卡；字幕可以在会中开关。
/// 正式转录 / 声纹 / 纪要由会议引擎和 meeting.aimeetings-import 处理。
@main
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var item: NSStatusItem!
    private let menu = NSMenu()
    private var recorder: Recorder!
    private var watcher: MeetingWatcher!
    private var timer: Timer?
    private var endedSince: Date?
    private var auto = true
    private var autoMeeting: Meeting?
    private let defaults = UserDefaults.standard
    private let flavor = BuildFlavor.current
    /// 2.10：字幕现在开着没有（每次启动都是关的）。录音时 / 不录音时都能开。
    private var captionsOn = false
    /// 设置里的「录音时自动打开字幕」（缺省关）。
    private var autoCaptions: Bool { defaults.object(forKey: "liveCaptions") as? Bool ?? false }
    /// 2.10：不录音时的字幕：只听（系统声音 + 麦克风），不写任何文件。
    private var listen: LiveListenSession?
    /// 用户在没录音时手动打开的字幕：录音结束后接着回到「只听」。
    private var manualCaptions = false
    private var translator: CaptionTranslator?
    private var captioner: AnyObject?
    private var captionRouter: CaptionRouter?
    private let overlay = CaptionOverlay()
    private let settingsWindow = SettingsWindow()
    private var captionLog: CaptionLog?
    private var recTitle = "", recApp = ""
    /// 2.20：正在录的会议软件（自动找它的会议窗口看共享屏幕用）。
    private var recTarget: MeetingWindowPicker.Target?
    private var recAttendees: [String] = []
    private var savingCount = 0
    private var lastSaved: (title: String, seconds: Double, at: Date, micOnly: Bool, media: Bool)?
    private var meetingPhrases: [String] = []
    private var gatewayModels: [String] = []      // 2.41：网关模型表（只用 Key 时开字幕前取）
    /// 2.13：会上「问我的」卡片 + 「到哪了」。字幕开着时才有（它读的是定稿字幕）。
    private var companion: MeetingCompanion?
    private let companionUI = CompanionPanel()
    private lazy var dock = MeetingDock(companion: companionUI)
    private var hotKey: GlobalHotKey?
    /// 2.23：⌃⌥1–4 会上标记（重点 / 待办 / 决定 / 问题）。
    private var markKeys: [GlobalHotKey] = []
    private var marks: MeetingMarks?
    /// 2.24：会中个人笔记 + 问 AI。
    private var notes: MeetingNotes?
    private var noteKeys: [GlobalHotKey] = []
    private var diskWarned = false
    /// 2.29：录音期间每秒记一次「谁在出声」，停止时判断像不像外放的音频
    private var audioActivity: MediaCheck.Activity?
    /// 2.31：只录线上会议里的我（会议 App 静音 = 不录麦克风）
    private var micGate: MicGate?
    private var micGateBusy = false
    /// 2.51：闲聊不录——暂停录入的几段（⌃⌥P / 菜单 / 会中助手按钮）
    private var pause = PauseSpans()
    private var recapTimer: Timer?
    /// 2.19：看共享屏幕。session 跨多次「看 / 停」保留（页码接着编），录音结束时收尾进记录。
    private var screenWatch: ScreenWatch?
    private var screenSession: ScreenSession?
    private var launched = false

    static func main() {
        // 2.43.1：`AIME --refine <录音文件或 stem>`：给已录完的会补跑会后转录、重出一图流，不起菜单栏
        if let i = CommandLine.arguments.firstIndex(of: "--refine"), i + 1 < CommandLine.arguments.count {
            _ = NSApplication.shared
            NSApplication.shared.setActivationPolicy(.prohibited)
            let path = URL(fileURLWithPath: (CommandLine.arguments[i + 1] as NSString).expandingTildeInPath)
            Task { @MainActor in
                let msg = await refineRecording(path)
                print(msg)
                exit(msg.hasPrefix("✓") ? 0 : 1)
            }
            RunLoop.main.run()
            return
        }
        // 2.44：`AIME --find-quote "关键词" [--clip]`：在本机所有录音里找原话（只读）；--clip 把第一条切成音频
        if let i = CommandLine.arguments.firstIndex(of: "--find-quote"), i + 1 < CommandLine.arguments.count {
            let dir = UserDefaults.standard.string(forKey: "recordingsDir").map { URL(fileURLWithPath: $0) } ?? BuildFlavor.current.defaultRecordingsDir
            let hits = MeetingQuotes.search(CommandLine.arguments[i + 1], recordings: dir)
            print(hits.isEmpty ? "没找到" : hits.map(MeetingQuotes.render).joined(separator: "\n\n"))
            if CommandLine.arguments.contains("--clip"), let h = hits.first,
               let url = try? MeetingQuotes.clip(stem: h.stem, recordings: dir, from: h.at, to: h.end) { print("\n音频：" + url.path) }
            exit(hits.isEmpty ? 1 : 0)
        }
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        app.run()
    }

    func applicationDidFinishLaunching(_: Notification) {
        let dir = defaults.string(forKey: "recordingsDir").map { URL(fileURLWithPath: $0) } ?? flavor.defaultRecordingsDir
        recorder = Recorder(directory: dir)
        auto = defaults.object(forKey: "autoRecord") as? Bool ?? flavor.autoRecordDefault
        if flavor.isDev, SMAppService.mainApp.status == .enabled { try? SMAppService.mainApp.unregister() }   // 开发版永远不当登录项
        // 2.23 / 2.25.1 改名（AImeetings.app → AIM.app → AIME.app）：登录项还记着旧路径，开着的话按新路径重新登记一次。
        if !flavor.isDev, SMAppService.mainApp.status == .enabled, defaults.string(forKey: "loginItemPath") != Bundle.main.bundlePath {
            try? SMAppService.mainApp.unregister()
            if (try? SMAppService.mainApp.register()) != nil { defaults.set(Bundle.main.bundlePath, forKey: "loginItemPath") }
        }
        if #available(macOS 26.0, *) {
            Task { _ = await LiveCaptioner.prepare() }          // 备用的本机识别语言包，没装就后台装一次
        }
        overlay.onAppearanceChanged = { [weak self] in self?.refresh() }
        overlay.onTranslationChanged = { [weak self] in self?.translationChanged() }
        settingsWindow.onTranslationChanged = { [weak self] in self?.translationChanged() }
        settingsWindow.onLookChanged = { [weak self] in self?.overlay.appearanceChangedExternally() }
        settingsWindow.openLook = { [weak self] in
            guard let self else { return }
            if !self.recorder.isRecording && !self.previewing { self.togglePreview() }
        }
        settingsWindow.onAutoChanged = { [weak self] in
            guard let self else { return }
            self.auto = self.defaults.object(forKey: "autoRecord") as? Bool ?? self.flavor.autoRecordDefault
            self.refresh()
        }
        settingsWindow.onRecordingsDirChanged = { [weak self] newDir in
            guard let self, !self.recorder.isRecording else { return }
            self.recorder = Recorder(directory: newDir)
        }
        Task { _ = await CalendarContext.requestAccess() }     // 日历参会人 → 会后说话人候选（只读）
        // 首次打开尚未配置连接（既未绑定 Azure 能力桶，也未配置 API 网关 Key）→ 直接打开设置「连接」页引导配置
        if !Connection.current().hasActiveConfig(), !flavor.isDev || defaults.string(forKey: "settingsshot") == nil {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in self?.settingsWindow.show(tab: .connection) }
        }
        companionUI.model.onAnswered = { [weak self] id, v in self?.markAnswered(id, v) }
        companionUI.model.onRefresh = { [weak self] in self?.refreshRecap(force: true) }
        companionUI.model.onBigMap = { [weak self] in self?.companionUI.showBigMap() }
        // 2.46：会中助手开着时左边就是实时字幕：浮动字幕条收起来，助手关了再回来
        companionUI.onVisibleChange = { [weak self] visible in
            guard let self, !self.previewing else { return }
            if visible { if self.overlay.isVisible { self.overlay.hide() } }
            else if self.captionsOn { self.overlay.show() }
        }
        companionUI.model.onOverview = { [weak self] in
            guard let self else { return }
            // 2.28：会中打开时按当前字幕现算「谁在说」
            if let log = self.captionLog { let s = log.speakerShare; self.companionUI.model.share = s.entries.count > 1 ? s : nil }
            self.companionUI.showOverview()
        }
        companionUI.model.onScreen = { [weak self] in self?.toggleScreen() }
        companionUI.model.onOpenScreenPrivacy = {
            NSWorkspace.shared.open(ScreenCaptureErrorClassifier.privacySettingsURL)
        }
        companionUI.model.onAddNote = { [weak self] in self?.addNote($0) }
        companionUI.model.onDeleteNote = { [weak self] in self?.deleteNote($0) }
        companionUI.model.onAsk = { [weak self] in self?.ask($0) }
        companionUI.model.onAskWeb = { [weak self] in self?.ask($0, web: true) }
        companionUI.model.onSearch = { [weak self] q in
            guard let self, let c = self.companion else { return [] }
            return await c.search(q, notes: self.notes?.all ?? [])
        }
        companionUI.model.onDraftAnswer = { [weak self] in self?.draftAnswer(for: $0) }
        companionUI.model.onDismissCard = { [weak self] in self?.companionUI.dismissCard($0) }
        companionUI.model.onTogglePause = { [weak self] in self?.togglePause() }
        companionUI.model.onOpenAsk = { [weak self] in self?.companionUI.show(.ask); self?.companionUI.model.newAnswers = 0 }
        companionUI.model.onAnswerLine = { [weak self] who, text, at in self?.answerLine(who: who, text: text, at: at) }
        // 开发版和正式版同时开着时，热键（⌃⌥W / N / A / R / P / 1–4）留给正式版，开发版不注册。
        let releaseRunning = flavor.isDev && (
            !NSRunningApplication.runningApplications(withBundleIdentifier: BuildFlavor.publicBundleID).isEmpty
            || !NSRunningApplication.runningApplications(withBundleIdentifier: BuildFlavor.releaseBundleID).isEmpty
        )
        if !releaseRunning {
            if let h = GlobalHotKey(keyCode: UInt32(kVK_ANSI_N), action: { [weak self] in self?.openNotes() }) { noteKeys.append(h) }
            if let h = GlobalHotKey(keyCode: UInt32(kVK_ANSI_A), action: { [weak self] in self?.openAsk() }) { noteKeys.append(h) }
            // 2.45：⌃⌥R 一键录音：没在录就开录（有会议窗口录这场会，否则录现场），在录就停。
            if let h = GlobalHotKey(keyCode: UInt32(kVK_ANSI_R), action: { [weak self] in self?.quickRecord() }) { noteKeys.append(h) }
            // 2.51：⌃⌥P 暂停 / 继续录入（闲聊不录）
            if let h = GlobalHotKey(keyCode: UInt32(kVK_ANSI_P), action: { [weak self] in self?.togglePause() }) { noteKeys.append(h) }
            hotKey = GlobalHotKey { [weak self] in self?.showRecap() }
            let keys = [kVK_ANSI_1, kVK_ANSI_2, kVK_ANSI_3, kVK_ANSI_4]
            for (k, kind) in zip(keys, MeetingMark.Kind.allCases) {
                if let h = GlobalHotKey(keyCode: UInt32(k), action: { [weak self] in self?.mark(kind) }) { markKeys.append(h) }
            }
        }
        let apps = defaults.stringArray(forKey: "watchApps") ?? MeetingWatcher.defaultApps
        watcher = MeetingWatcher(apps: apps)
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.menu = menu
        menu.delegate = self
        menu.autoenablesItems = false
        let rec = recorder!, launchedAt = Date()
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let recovered = rec.recoverInterrupted(startedBefore: launchedAt)
            guard !recovered.isEmpty else { return }
            DispatchQueue.main.async { self?.notify("已补全上次中断的录音", recovered.joined(separator: "、")) }
        }
        launched = true
        refresh()
        schedule()
        selfTestIfAsked()
        // 2.25.1 开发用：-renderMindMap <json> <png> 把一份脑图画成图片后退出（看排版，不录音）
        if flavor.isDev, let src = defaults.string(forKey: "renderMindMap"), let out = defaults.string(forKey: "renderMindMapOut") {
            Task { @MainActor in
                if defaults.string(forKey: "renderMindMapStyle") == "overview", let d = try? Data(contentsOf: URL(fileURLWithPath: src)),
                   let st = try? JSONDecoder().decode(MeetingState.self, from: d),
                   let png = OverviewView.png(st, title: "Q3 预算与新品上线", date: "2026年11月20日 周四 10:00", duration: "32:15",
                                              dark: defaults.bool(forKey: "renderMindMapDark"),
                                              share: defaults.string(forKey: "renderMindMapShare").flatMap { try? Data(contentsOf: URL(fileURLWithPath: $0)) }
                                                .flatMap { try? JSONDecoder().decode(SpeakerShare.self, from: $0) }) {
                    try? png.write(to: URL(fileURLWithPath: out))
                } else if defaults.string(forKey: "renderMindMapStyle") == "boardState", let d = try? Data(contentsOf: URL(fileURLWithPath: src)),
                   let png = MindRender.boardPNG(d, title: defaults.string(forKey: "renderMindMapTitle") ?? "", now: defaults.string(forKey: "renderMindMapNow") ?? "",
                                                 dark: defaults.bool(forKey: "renderMindMapDark"),
                                                 width: CGFloat(defaults.double(forKey: "renderMindMapWidth") > 0 ? defaults.double(forKey: "renderMindMapWidth") : 900)) {
                    try? png.write(to: URL(fileURLWithPath: out))
                } else if defaults.string(forKey: "renderMindMapStyle") == "recap", let d = try? Data(contentsOf: URL(fileURLWithPath: src)),
                   let png = MindRender.recapPNG(d, dark: defaults.bool(forKey: "renderMindMapDark")) {
                    try? png.write(to: URL(fileURLWithPath: out))
                } else if let d = try? Data(contentsOf: URL(fileURLWithPath: src)), let j = try? JSONSerialization.jsonObject(with: d),
                   let png = MindRender.png(j, dark: defaults.bool(forKey: "renderMindMapDark"),
                                                   style: MapStyle(rawValue: defaults.string(forKey: "renderMindMapStyle") ?? "") ?? .mind,
                                                   now: defaults.string(forKey: "renderMindMapNow") ?? "",
                                                   width: CGFloat(defaults.double(forKey: "renderMindMapWidth") > 0 ? defaults.double(forKey: "renderMindMapWidth") : 900)) {
                    try? png.write(to: URL(fileURLWithPath: out))
                }
                NSApp.terminate(nil)
            }
        }
        menuShotIfAsked()
        listenTestIfAsked()
        settingsShotIfAsked()
        dockShotIfAsked()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(willSleep),
                                                          name: NSWorkspace.willSleepNotification, object: nil)
        // 2.9.1：自己处理「退出」Apple 事件，录音时拒绝别的程序发来的退出（见 QuitPolicy）。
        NSAppleEventManager.shared().setEventHandler(self, andSelector: #selector(handleQuitEvent(_:reply:)),
                                                     forEventClass: AEEventClass(kCoreEventClass),
                                                     andEventID: AEEventID(kAEQuitApplication))
    }

    @objc private func handleQuitEvent(_ event: NSAppleEventDescriptor, reply: NSAppleEventDescriptor) {
        let pid = event.attributeDescriptor(forKeyword: AEKeyword(keySenderPIDAttr))?.int32Value ?? 0
        let app = pid > 0 ? NSRunningApplication(processIdentifier: pid) : nil
        let reasonCode = event.attributeDescriptor(forKeyword: AEKeyword(kAEQuitReason))?.enumCodeValue
            ?? event.paramDescriptor(forKeyword: AEKeyword(kAEQuitReason))?.enumCodeValue
        let reason = reasonCode.map { code -> String in
            let b = withUnsafeBytes(of: code.bigEndian) { Array($0) }
            return String(bytes: b, encoding: .macOSRoman) ?? ""
        }
        let source = QuitPolicy.classify(senderPID: pid, selfPID: ProcessInfo.processInfo.processIdentifier,
                                         senderBundleID: app?.bundleIdentifier, senderName: app?.localizedName ?? Self.processName(pid),
                                         quitReason: reason)
        switch QuitPolicy.decide(source, recording: recorder.isRecording) {
        case .allow:
            if case let .otherProcess(p, b, n) = source {
                quitLog.notice("quit from pid \(p, privacy: .public) \(b ?? n ?? "?", privacy: .public) accepted (not recording)")
            }
            NSApp.terminate(nil)
        case let .refuse(why):
            quitLog.error("\(why, privacy: .public)")
            reply.setParam(NSAppleEventDescriptor(int32: Int32(userCanceledErr)), forKeyword: AEKeyword(keyErrorNumber))
            reply.setParam(NSAppleEventDescriptor(string: "\(flavor.displayName) 正在录音，拒绝退出"), forKeyword: AEKeyword(keyErrorString))
            refusedQuits.append((Date(), why))
            notify("拒绝了一次退出请求", why + "。录音继续。")
            refresh()
        }
    }

    private var refusedQuits: [(Date, String)] = []
    private let quitLog = Logger(subsystem: "aime.recorder", category: "Quit")
    nonisolated private static let costLog = Logger(subsystem: "aime.recorder", category: "Cost")

    /// 发送方不是 App（osascript、脚本）时，从进程表取名字。
    static func processName(_ pid: Int32) -> String? {
        guard pid > 0 else { return nil }
        var buf = [CChar](repeating: 0, count: 1024)
        return proc_name(pid, &buf, UInt32(buf.count)) > 0 ? String(cString: buf) : nil
    }

    @objc private func findQuoteClicked() {
        FindQuote.run(recordings: recorder.directory)
    }

    func applicationWillTerminate(_: Notification) {
        screenWatch?.stop()
        stopListening()
        if recorder.isRecording { _ = try? recorder.stopCapture() }   // 收尾留给下次启动补全，退出不卡
    }

    // MARK: 轮询：不录时 5 秒一次（tolerance 让系统合并唤醒），录音时 3 秒一次看会议是否结束

    private func schedule() {
        timer?.invalidate()
        let interval: TimeInterval = recorder.isRecording ? 1 : 5        // 录音时每秒更新计时
        let t = Timer(timeInterval: interval, repeats: true) { [weak self] _ in self?.tick() }
        t.tolerance = interval / 2
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    private var tickCount = 0

    private func tick() {
        tickCount += 1
        if recorder.isRecording {
            // 2.29：进程和输出路由每 5 秒在后台查一次（约 15 ms），声音电平每秒记
            if tickCount % 5 == 1, let act = audioActivity {
                DispatchQueue.global(qos: .utility).async {
                    let outs = AudioOutputProbe.playingBundles(), route = AudioOutputProbe.route()
                    DispatchQueue.main.async { act.update(outputs: outs, route: route) }
                }
            }
            pollMicGate()
            audioActivity?.sample(appDBFS: recorder.appLevelDBFS, micDBFS: recorder.micLevelDBFS)
            if tickCount % 3 != 0 { refresh(); return }
            healAppTrackIfDead()               // 会议是否结束：仍是每 3 秒查一次
            if tickCount % 30 == 0, let free = DiskSpace.available(at: recorder.directory) {
                if free < DiskSpace.stopBelow { stop(reason: "磁盘空间不够，已自动停止并保存"); return }
                if free < DiskSpace.warnBelow / 3, !diskWarned {
                    diskWarned = true
                    notify("磁盘快满了", "只剩 \(DiskSpace.gb(free))，约 \(DiskSpace.minutesLeft(free)) 分钟后会自动停止录音")
                }
            }
            if autoMeeting != nil {
                if watcher.stillActive() { endedSince = nil } else {
                    endedSince = endedSince ?? Date()
                    if Date().timeIntervalSince(endedSince!) >= 8 { stop(reason: "会议结束") }
                }
            }
            refresh()
            return
        }
        guard auto, let m = watcher.poll() else { return }
        start(app: m.appName, bundle: m.bundleURL, title: m.title, meeting: m)
    }

    // MARK: 录音

    private func start(app: String?, bundle: URL?, title: String, meeting: Meeting?) {
        guard !recorder.isRecording else { return }
        if previewing { previewing = false; overlay.hide() }
        // 2.23：开录前看磁盘：不够 400 MB 不录（会写坏）；不到 3 GB 提醒还能录多久。
        if let free = DiskSpace.available(at: recorder.directory) {
            if free < DiskSpace.stopBelow { fail("磁盘空间不够，没有开始录音", "只剩 \(DiskSpace.gb(free))，清理一些空间再录"); return }
            if free < DiskSpace.warnBelow { notify("磁盘空间不多", "只剩 \(DiskSpace.gb(free))，大约还能录 \(DiskSpace.minutesLeft(free)) 分钟") }
        }
        diskWarned = false
        // 2.10：不录音时开着的字幕（只听）让给录音：录音开始后字幕改听这场会议的两路声音。
        let wantCaptions = captionsOn || autoCaptions
        if listen != nil { stopListening(keepManual: true) }
        let cal = CalendarContext.current(appTitle: title)
        let attendees = cal.map { CalendarContext.participantNames($0, limit: 40, includeMe: false) } ?? []
        recTitle = (cal?["title"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? title
        recAttendees = attendees
        recApp = app ?? "现场"
        appTrackExpected = bundle != nil
        recTarget = app.map { MeetingWindowPicker.Target(appName: $0, pid: meeting?.pid ?? 0,
                                                         bundleID: bundle.flatMap { Bundle(url: $0)?.bundleIdentifier } ?? "") }
        status.lastSignal = nil
        status.lastAppSignal = nil
        status.lastMicSignal = nil
        status.recordingStarted = Date()
        tapRebuilds = 0; lastTapRebuild = nil
        // 2.8：录音会话固定拿一个 router 的 provider；字幕可以在会中随时开关，录音不用重启。
        let router = CaptionRouter(echoCancel: PostTranscript.echoCancelOn)
        captionRouter = router
        do {
            try recorder.start(appName: app, bundleURL: bundle, title: title,
                               appLiveSinkProvider: router.provider(for: .remote), micLiveSinkProvider: router.provider(for: .me))
            autoMeeting = meeting
            endedSince = nil
            audioActivity = MediaCheck.Activity(meetingBundle: recTarget?.bundleID)
            let gateOn = defaults.object(forKey: "onlineMicOnly") as? Bool ?? true
            micGate = gateOn && appTrackExpected && !(recTarget?.bundleID ?? "").isEmpty ? MicGate() : nil
            CostMeter.shared.reset()
            companionUI.model.cost = ""
            lastErrorText = nil; status.lastError = nil
            captionsOn = wantCaptions
            marks = MeetingMarks()
            notes = MeetingNotes()
            companionUI.model.notes = []
            companionUI.model.qa = []
            companionUI.model.asking = nil
            companionUI.model.recording = true
            pause = PauseSpans(); companionUI.model.paused = false
            // 2.31：会议窗口 + 会中助手一屏两栏
            // 2.51：开会自动打开会中助手，放在会议窗口那块屏幕上、照人上次摆的样子（MeetingDock / DockLayout）；
            // 现场录音没有会议窗口：放在眼前这块屏幕上次摆的位置。
            if MeetingDock.enabled, let t = recTarget {
                dock.onDocked = { [weak self] in self?.refreshRecap(force: true) }
                dock.companionWindows = { [weak self] in [self?.overlay.window, self?.companionUI.cardWindow].compactMap { $0 } }
                dock.begin(t)
            } else if MeetingDock.enabled {
                companionUI.showRemembered()
                refreshRecap(force: true)
            }
            // 2.24.1：录音时一直在后台做流式识别（字幕记录、到哪了、问 AI、笔记整理都靠它）；
            // 「实时字幕」只管字幕窗显示不显示。
            attachCaptions()
            // 2.23：蓝牙耳机当麦克风会切到通话模式（16 kHz 窄带），提醒换 Mac 自带麦克风（Granola 同样的提示）。
            if let inp = AudioInputCheck.defaultInput(), inp.bluetooth, defaults.object(forKey: "warnBluetoothMic") as? Bool ?? true {
                notify("麦克风是蓝牙耳机", "\(inp.name) 开麦后音质会变差（通话模式）。系统设置 → 声音 → 输入 改成 MacBook 麦克风更清楚")
            }
            if recorder.micOnly, app != nil { notify("只录到麦克风", "\(app!) 还没有声音，出声后会自动接上") }
        } catch {
            captionRouter = nil
            if meeting != nil { watcher.ended() }
            fail("录音没有开始", error.localizedDescription)
            if manualCaptions { startListening() }          // 录音没开成，字幕照旧
        }
        refresh()
        schedule()
    }

    /// 接上流式识别（开录时就接；会中识别断了再打开「实时字幕」也会补接）。
    private func attachCaptions() {
        guard recorder.isRecording, let router = captionRouter, captionLog == nil || captioner == nil else { return }
        let log = captionLog ?? CaptionLog()
        captionLog = log
        log.setMe(MyNames.load().first ?? "")
        beginCaptions(router: router, log: log, title: recTitle, attendees: recAttendees)
    }

    /// 2.10：录音和「只听」共用：显示字幕窗、准备翻译、选引擎、开始识别。
    private func beginCaptions(router: CaptionRouter, log: CaptionLog, title: String, attendees: [String]) {
        if captionsOn { showCaptionBar() }
        overlay.setTitle(title)
        translationChanged()
        let sub = RealtimeSettings.load().subscription
        let conn = Connection.current()
        let keyOnly = conn.usesKey
        let localOnly = conn.usesLocal
        Task.detached(priority: .userInitiated) { [weak self] in
            async let tokenJob: Void = { if !keyOnly, !localOnly, !sub.isEmpty { _ = try? await AzureCLIToken.shared.token(subscription: sub) } }()
            async let servedJob = keyOnly ? conn.servedModels() : []
            let (_, served) = await (tokenJob, servedJob)
            await MainActor.run {
                guard let self, self.captionRouter === router, self.recorder.isRecording || self.listen != nil else { return }
                self.meetingPhrases = []
                self.gatewayModels = served
                self.translationContext = TranslationContext(title: title, attendees: attendees, phrases: [])
                if let tr = self.translator { let c = self.translationContext; Task { await tr.setContext(c) } }
                self.startCompanion(title: title, attendees: attendees)
                self.startCaptions(router: router, log: log)
                self.autoWatchScreen()
            }
        }
    }

    /// 2.10：翻译设置变了（或刚开字幕）：按设置建 / 拆翻译器，字幕窗切双语 / 单语。
    /// 2.11：给大模型翻译的会议背景（标题、参会人、专有名词），字幕开始时填好。
    private var translationContext = TranslationContext()

    private func translationChanged() {
        let s = TranslationSettings.load()
        translator = s.isOn ? CaptionTranslator(settings: s) : nil
        overlay.setTranslationPaused(false)
        if let tr = translator {
            let c = translationContext
            let ov = overlay
            Task {
                await tr.setContext(c)
                await tr.setPauseHandler { on in Task { @MainActor in ov.setTranslationPaused(on) } }
            }
        }
        if s.isOn, s.gateway == nil { Task.detached(priority: .utility) { _ = try? await AzureCLIToken.shared.token(subscription: s.subscription) } }  // 第一句不用等令牌
        let label = TranslationSettings.languages.first { $0.code == s.mode }?.name ?? s.mode
        overlay.setBilingual(s.isOn, label: s.mode == "auto" ? "中↔英" : label)
        companionUI.model.bilingual = s.isOn
        if previewing { showPreviewText() }
        refresh()
    }

    /// 2.10：不录音时打开字幕：「对方」= 这台 Mac 正在播放的所有声音（会议软件、视频、浏览器），「我」= 麦克风。
    /// 不写任何文件，也不写 Obsidian；开始录音时自动交给录音。
    private func startListening() {
        guard !recorder.isRecording, listen == nil else { return }
        if previewing { previewing = false; overlay.hide() }
        let router = CaptionRouter(echoCancel: PostTranscript.echoCancelOn)
        let session = LiveListenSession(appSinkProvider: router.provider(for: .remote), micSinkProvider: router.provider(for: .me),
                                        includeMic: CaptionAppearance().showMe)
        do { try session.start() } catch {
            captionsOn = false; manualCaptions = false
            fail("字幕没有打开", "系统声音和麦克风都接不上：" + error.localizedDescription)
            return
        }
        listen = session
        captionRouter = router
        captionLog = CaptionLog()
        captionsOn = true
        manualCaptions = true
        beginCaptions(router: router, log: captionLog!, title: "实时字幕 · 不录音", attendees: [])
        refresh()
    }

    /// 关掉「只听」。keepManual = 录音要接管，录完后还要回来。
    private func stopListening(keepManual: Bool = false) {
        guard let session = listen else { return }
        detachCaptions()
        _ = endCompanion()          // 只听不录：不存任何东西，会中助手也一起扔掉
        _ = endScreen()
        session.stop()
        listen = nil
        captionRouter = nil
        captionLog = nil
        if !keepManual { manualCaptions = false; captionsOn = false }
        refresh()
    }

    /// 会中关掉字幕：断开识别，已出的字幕保留，停止时照样写记录。
    private func detachCaptions() {
        captionRouter?.clear()
        if let az = captioner as? AzureCaptioner { az.stop() }
        if let rt = captioner as? RealtimeCaptioner { rt.stop() }
        if #available(macOS 26.0, *), let c = captioner as? LiveCaptioner { Task.detached { await c.stop() } }
        captioner = nil
        overlay.hide()
    }

    /// 2.8：主线程只停采集（瞬间完成），混音和压缩放后台；保存期间可以马上开始下一场录音。
    private func stop(reason: String, dismiss: Bool = false) {
        guard recorder.isRecording else { return }
        let wasAuto = autoMeeting != nil
        autoMeeting = nil
        endedSince = nil
        let started = recorder.recordingStartedAt ?? Date()
        let stem = recorder.currentStem
        // 2.29：停之前把「像不像会议」写进 meta（导入据此决定出不出纪要）；只提示，不删
        var media: MediaCheck.Verdict?
        if let act = audioActivity {
            let a = act.summary
            let t = captionLog.map { MediaCheck.Turns.make($0.finals) }
            let v = MediaCheck.evaluate(a, turns: t)
            recorder.annotate("media_check", MediaCheck.json(v, audio: a, turns: t))
            media = v
            quitLog.notice("media_check likely=\(v.likelyMedia, privacy: .public) mono=\(v.monologue, privacy: .public) \(v.reasons.joined(separator: "；"), privacy: .public)")
        }
        audioActivity = nil
        // 2.44：会中实时回声消除的效果（字幕用；录音文件不变）
        if let r = captionRouter, let e = r.echo?.stats, e.seconds > 0 {
            recorder.annotate("live_echo_cancel", ["engine": "webrtc-aec3", "seconds": Int(e.seconds), "remote_active": Int(e.remoteActive),
                                                   "reduction_db": (e.reductionDB * 10).rounded() / 10, "clean_seconds": Int(e.healthySeconds),
                                                   "gated_seconds": Int(r.gatedSeconds), "mean_delay_ms": Int(e.meanDelay * 1000),
                                                   "cpu_seconds": (e.cpuSeconds * 10).rounded() / 10])
        }
        // 2.51：暂停录入的几段写进 meta（录音里这几段是静音）
        if pause.paused || !pause.spans.isEmpty {
            pause.close(at: Date().timeIntervalSince(started))
            recorder.annotate("paused_spans", ["spans": pause.json, "seconds": Int(pause.total())])
            recorder.appGated = false; recorder.micGated = false
        }
        pause = PauseSpans(); companionUI.model.paused = false
        if let g = micGate {
            recorder.annotate("mic_gate", ["armed": g.armed, "mutedSeconds": Int(g.mutedSeconds)])
            recorder.micGated = false
            micGate = nil
        }
        dock.end()
        // 2.31：这场的 AI 成本（字幕和陪伴收尾的调用会在字幕记录里再补一版）
        recorder.annotate("ai_cost", CostMeter.shared.report().json())
        let pending: Recorder.PendingFinalize
        do { pending = try recorder.stopCapture() } catch {
            stopCaptions(save: true, stem: stem, started: started)
            fail("录音保存失败", error.localizedDescription)
            if wasAuto { dismiss ? watcher.dismiss() : watcher.ended() }
            refresh(); schedule(); return
        }
        stopCaptions(save: true, stem: stem, started: started)
        if wasAuto { dismiss ? watcher.dismiss() : watcher.ended() }
        // 2.10：录音前手动开着字幕的，录完接着「只听」。
        if manualCaptions { captionsOn = false; startListening() } else { captionsOn = false }
        savingCount += 1
        status.saving = true
        refresh()
        schedule()
        let title = recTitle
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let result = Result { try pending.run() }
            DispatchQueue.main.async {
                guard let self else { return }
                self.savingCount -= 1
                self.status.saving = self.savingCount > 0
                switch result {
                case .success(let r):
                    self.lastSaved = (title, r.seconds, Date(), r.micOnly, media?.likelyMedia == true)
                    if let media, media.likelyMedia {
                        self.notify("录音已保存 · 像是外放的音频", (media.reasons.first ?? "别的 App 一直在出声")
                                    + "。录音照常保存，已在 meta 里标出，导入时会再核对")
                    } else {
                        self.notify("录音已保存（\(reason)）", Self.duration(r.seconds) + (r.micOnly ? " · 只有麦克风" : ""))
                    }
                case .failure(let e):
                    if case Recorder.RecorderError.noAudio = e { self.notify("没有保存", "这次没有录到声音") }
                    else { self.fail("录音保存失败", e.localizedDescription + "（下次启动会自动补全）") }
                }
                self.refresh()
            }
        }
    }

    static func duration(_ s: Double) -> String {
        let t = Int(s.rounded())
        return t >= 3600 ? String(format: "%d 小时 %d 分", t / 3600, t % 3600 / 60) : String(format: "%d 分 %d 秒", t / 60, t % 60)
    }

    /// 字幕引擎：按「连接」设置走 Azure CLI（实时流式或 Azure Speech）或 API 网关；连不上自动退回本机识别。
    private func startCaptions(router: CaptionRouter, log: CaptionLog) {
        let ov = overlay
        let tr = translator
        let comp = companion
        let handler: @Sendable (Caption) -> Void = { cap in
            log.add(cap)
            if let comp, !cap.isFinal, !cap.isMe {
                // 2.35：对方还没说完就像在提问 → 提前起草快稿（定稿对得上就直接用）
                Task.detached(priority: .userInitiated) { await comp.speculate(cap) }
            }
            if let comp, cap.isFinal {
                // 2.13：定稿句子交给会中助手；对方点我名字问我 → 卡片 / 通知。
                Task.detached(priority: .userInitiated) { [weak self] in
                    guard let ev = await comp.add(cap) else { return }
                    await self?.mentionEvent(ev, from: comp)
                }
            }
            Task { @MainActor [weak self] in
                // 2.25：会中助手面板左边的流式字幕（字幕窗关着也有）
                guard let self else { return }
                let model = self.companionUI.model
                let panelOpen = self.companionUI.recapVisible
                let t = (self.recorder.recordingStartedAt ?? comp?.started).map { Date().timeIntervalSince($0) } ?? 0
                let lineID = model.feed(cap, at: t, showPartial: panelOpen)
                // 2.10：定稿的句子送去翻译；译文按这句的序号放回字幕窗，并记进字幕记录。
                let seq = ov.update(cap)
                // 2.24.1：字幕窗和会中助手都没开（只在后台记录）就不翻译，省调用。2.30：会中助手开着也翻（面板里双语）
                let showing = ov.isVisible || panelOpen
                // 2.16：没说完的句子，已经确定的前半句够长了就先翻（翻译器里节流），藏住末尾几个词显示在灰色那行下面
                if let tr, !cap.isFinal, cap.stable != nil, showing {
                    Task.detached(priority: .userInitiated) {
                        await tr.translatePartial(cap.stable, source: cap.source) { src, stable, out in
                            Task { @MainActor in
                                ov.setPartialTranslation(out, stable: stable, source: src)
                                model.setPartialTranslation(out, source: src)
                            }
                        }
                    }
                }
                guard let tr, cap.isFinal, showing else { return }
                // 字幕窗关着时没有字幕窗序号：用面板编号 + 1e6（翻译器按序号排前文，要互不相同）
                let s = seq ?? (1_000_000 + (lineID ?? 0))
                Task.detached(priority: .userInitiated) {
                    // 2.15：先快译再精译，同一序号回调两次；精译原地替换
                    await tr.translate(cap.text, seq: s, source: cap.source) { seq, src, text, out, refined in
                        log.addTranslation(of: text, out)
                        Task { @MainActor in
                            if seq < 1_000_000 { ov.setTranslation(out, seq: seq, source: src, refined: refined) }
                            if let lineID { model.setTranslation(out, line: lineID) }
                        }
                    }
                }
            }
        }
        var settings = CaptionSettings.load()
        settings.phrases = meetingPhrases
        let backend = defaults.string(forKey: "captionRealtimeBackend") ?? "mai"
        // 本机离线模型模式（或在云端模式下显式选中 Apple 本机离线语音兜底）：实时字幕直接走 Apple 本机离线语音
        let conn = Connection.current()
        if conn.usesLocal || RoleSelectionStore.load(.speechStreaming, scope: conn.activeScope)?.wireFormat == .localSpeech {
            fallbackToLocal(router: router, handler: handler, reason: nil)
            return
        }
        // 网关 Key 模式：走网关实时转写
        if settings.engine != "local", var gs = conn.realtime(RealtimeSettings.load(), backend: backend, served: gatewayModels) {
            gs.phrases = []          // 网关的转写会话不收 prompt
            var backup = gs.model.lowercased().hasPrefix("mai") ? conn.realtime(RealtimeSettings.load(), backend: "whisper") : nil
            backup?.phrases = []
            startGatewayRealtime(gs, backup: backup, router: router, handler: handler)
            return
        }
        if settings.engine != "local" && backend == "speech" {
            fallbackToSpeech(router: router, handler: handler, log: log, reason: "")
            return
        }
        if settings.engine != "local" && backend == "whisper" {
            fallbackToWhisper(router: router, handler: handler, log: log, reason: "")
            return
        }
        if settings.engine == "realtime" {
            var rs = RealtimeSettings.load()
            guard !rs.host.isEmpty else {
                fallbackToSpeech(router: router, handler: handler, log: log, reason: "未配置实时流式节点（请在「设置 → 连接」中选择）")
                return
            }
            rs.phrases = meetingPhrases
            ov.setStatus("Azure 实时（\(rs.model)）连接中…")
            let rt = RealtimeCaptioner(settings: rs, handler: handler, onGiveUp: { [weak self] _, err in
                Task { @MainActor in
                    self?.fallbackToSpeech(router: router, handler: handler, log: log, reason: err.localizedDescription)
                }
            })
            captioner = rt
            router.set(.remote, rt.sink(for: .remote))
            router.set(.me, rt.sink(for: .me))
            Task { @MainActor [weak self] in
                do {
                    try await rt.start()
                    guard self?.captionRouter === router else { rt.stop(); return }
                    ov.setStatus("Azure 实时 · \(rs.model)")
                    self?.lastEngine = "realtime:" + rs.model
                } catch {
                    self?.fallbackToSpeech(router: router, handler: handler, log: log, reason: error.localizedDescription)
                }
            }
        } else if settings.engine == "azure" {
            ov.setStatus("Azure 字幕连接中…")
            let az = AzureCaptioner(settings: settings, handler: handler, onGiveUp: { [weak self] _, err in
                Task { @MainActor in self?.fallbackToLocal(router: router, handler: handler, reason: err.localizedDescription) }
            })
            captioner = az
            router.set(.remote, az.sink(for: .remote))     // 先接上：连接建立前的声音在各路缓冲里（约 4 秒）
            router.set(.me, az.sink(for: .me))
            Task { @MainActor [weak self] in
                do {
                    try await az.start(settings: settings)
                    guard self?.captionRouter === router else { az.stop(); return }
                    ov.setStatus("Azure")
                    self?.lastEngine = "azure"
                } catch {
                    self?.fallbackToLocal(router: router, handler: handler, reason: error.localizedDescription)
                }
            }
        } else {
            fallbackToLocal(router: router, handler: handler, reason: nil)
        }
    }

    /// 2.40：网关实时转写（API Key）。
    private func startGatewayRealtime(_ rs: RealtimeSettings, backup: RealtimeSettings? = nil, router: CaptionRouter,
                                      handler: @escaping @Sendable (Caption) -> Void) {
        let ov = overlay
        ov.setStatus("实时字幕（\(rs.model)）连接中…")
        var gaveUp = false
        let giveUp: @MainActor (String) -> Void = { [weak self] why in
            guard let self, !gaveUp, self.captionRouter === router else { return }
            gaveUp = true
            (self.captioner as? RealtimeCaptioner)?.stop()
            if let b = backup { self.startGatewayRealtime(b, router: router, handler: handler) }
            else { self.fallbackToLocal(router: router, handler: handler, reason: why) }
        }
        let rt = RealtimeCaptioner(settings: rs, handler: handler, onGiveUp: { _, err in
            Task { @MainActor in giveUp(err.localizedDescription) }
        })
        captioner = rt
        router.set(.remote, rt.sink(for: .remote))
        router.set(.me, rt.sink(for: .me))
        Task { @MainActor [weak self] in
            do {
                try await rt.start()
                guard self?.captionRouter === router else { rt.stop(); return }
                ov.setStatus("实时 · \(rs.model)")
                self?.lastEngine = "gateway:" + rs.model
            } catch {
                giveUp(error.localizedDescription)
            }
        }
    }

    /// 回退顺序：MAI 流式 → Azure Speech 实时转写（含分离）→ gpt-realtime-whisper → 本机。
    private func fallbackToWhisper(router: CaptionRouter, handler: @escaping @Sendable (Caption) -> Void, log: CaptionLog, reason: String) {
        guard captionRouter === router else { return }
        (captioner as? RealtimeCaptioner)?.stop()
        (captioner as? AzureCaptioner)?.stop()
        router.clear()
        var ws = RealtimeSettings.load()
        ws.phrases = meetingPhrases
        ws.host = defaults.string(forKey: "captionWhisperHost") ?? Personal.swcOpenAI
        if ws.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            fallbackToLocal(router: router, handler: handler, reason: reason)
            return
        }
        ws.path = "/openai/v1/realtime?intent=transcription"
        ws.model = defaults.string(forKey: "captionWhisperDeployment") ?? "gpt-realtime-whisper"
        ws.delay = defaults.string(forKey: "captionDelay") ?? "low"
        ws.rate = 24000
        let rt = RealtimeCaptioner(settings: ws, handler: handler, onGiveUp: { [weak self] _, err in
            Task { @MainActor in self?.fallbackToLocal(router: router, handler: handler, reason: err.localizedDescription) }
        })
        captioner = rt
        router.set(.remote, rt.sink(for: .remote))
        router.set(.me, rt.sink(for: .me))
        overlay.setStatus("Azure 实时 · gpt-realtime-whisper")
        lastEngine = "realtime:gpt-realtime-whisper"
        if !reason.isEmpty { notify("字幕改用 gpt-realtime-whisper", reason) }
        Task { @MainActor [weak self] in
            do { try await rt.start() } catch {
                self?.fallbackToLocal(router: router, handler: handler, reason: error.localizedDescription)
            }
        }
    }

    /// 实时转写不可用时先退到 Azure Speech（旧 USP 接口），再不行退本机。
    private func fallbackToSpeech(router: CaptionRouter, handler: @escaping @Sendable (Caption) -> Void, log: CaptionLog, reason: String) {
        guard captionRouter === router else { return }
        (captioner as? RealtimeCaptioner)?.stop()
        router.clear()
        if !reason.isEmpty { notify("字幕改用 Azure Speech 实时转写", reason) }
        var settings = CaptionSettings.load()
        settings.phrases = meetingPhrases
        let az = AzureCaptioner(settings: settings, handler: handler, onGiveUp: { [weak self] _, err in
            Task { @MainActor in self?.fallbackToWhisper(router: router, handler: handler, log: log, reason: err.localizedDescription) }
        })
        captioner = az
        router.set(.remote, az.sink(for: .remote))
        router.set(.me, az.sink(for: .me))
        overlay.setStatus("Azure Speech 实时转写（含说话人分离）")
        lastEngine = "azure-speech"
        Task { @MainActor [weak self] in
            do { try await az.start(settings: settings) } catch {
                self?.fallbackToWhisper(router: router, handler: handler, log: log, reason: error.localizedDescription)
            }
        }
    }

    private func fallbackToLocal(router: CaptionRouter, handler: @escaping @Sendable (Caption) -> Void, reason: String?) {
        guard captionRouter === router else { return }
        (captioner as? AzureCaptioner)?.stop()
        (captioner as? RealtimeCaptioner)?.stop()
        router.clear()
        if let reason { notify("字幕改用本机识别", reason) }
        guard #available(macOS 26.0, *) else { overlay.setStatus("字幕不可用"); captioner = nil; fail("字幕不可用", reason ?? "本机识别需要 macOS 26"); return }
        let local = LiveCaptioner(handler: handler)
        captioner = local
        overlay.setStatus("本机")
        lastEngine = "local"
        Task { @MainActor [weak self] in
            do {
                try await local.start()
                guard self?.captionRouter === router else { await local.stop(); return }
                router.set(.remote, local.sink(for: .remote))
                router.set(.me, local.sink(for: .me))
            } catch { self?.overlay.setStatus("字幕不可用") }
        }
    }

    /// 先停识别（不阻塞主线程），再把已定稿的字幕写成记录。字幕出任何问题都不影响录音文件。
    private func stopCaptions(save: Bool, stem: String? = nil, started: Date = Date()) {
        detachCaptions()
        captionRouter = nil
        let comp = endCompanion()
        let screen = endScreen()
        guard save, let log = captionLog, let stem else {
            if save, let stem { _ = takeNotes(stem: stem) }      // 没开字幕也把笔记存下（不整理）
            captionLog = nil
            if let screen { Task.detached { _ = await screen.finish() } }      // 没有字幕记录也把 pages.json 写好
            return
        }
        captionLog = nil
        let title = recTitle, app = recApp, dir = recorder.directory
        let room = !appTrackExpected
        let ms = marks?.all ?? []
        marks = nil
        log.setMarks(ms)
        let ns = takeNotes(stem: stem)
        if !ms.isEmpty, let d = try? JSONSerialization.data(withJSONObject: MeetingMarks.json(stem: stem, ms),
                                                            options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) {
            try? d.write(to: dir.appendingPathComponent("\(stem)_marks.json"))
        }
        let post = defaults.double(forKey: "selftestSeconds") <= 0 && Self.postTranscribeOn
        let phrases = meetingPhrases
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 3) {
            Task.detached {
                // 2.19：等最后几页理解完（最多 60 秒），页按时间插进字幕记录，也进会议状态。
                if let screen {
                    let pages = await screen.finish()
                    log.setScreen(pages, dir: pages.contains { !$0.file.isEmpty } ? screen.dir : nil)
                    log.setScreenGaps(await screen.gaps)
                    await comp?.setScreen(pages)
                }
                var enhanced: String?
                if let comp, !ns.isEmpty {
                    enhanced = await comp.enhance(notes: ns)
                    MeetingNotes.write(MeetingNotes.json(stem: stem, ns, enhanced: enhanced, model: enhanced == nil ? nil : comp.recapModel),
                                       to: dir.appendingPathComponent("\(stem)_notes.json"))
                }
                let noteSec = MeetingNotes.section(ns, enhanced: enhanced)
                if comp == nil, !noteSec.isEmpty { log.setAppendix(noteSec) }
                var finalState: MeetingState?
                var ex: [String: Any]?
                var postSegs: [PostTranscript.Segment]?
                if let comp {
                    let final = await comp.refresh(force: true)
                    finalState = final
                    await MainActor.run { [weak self] in
                        guard let self, self.companion == nil, !self.companionUI.model.active else { return }
                        self.companionUI.model.state = final
                    }
                    log.setAppendix((await comp.summarySection()) + noteSec + (await comp.qaSection()) + (await comp.markdownSection()))
                    ex = await comp.export()
                }
                // 会后快速转录两路录音，用更准的全文重出最后的状态和一图流；失败照旧用会中那版
                if let comp, finalState != nil, post, let transcribe = PostTranscript.best(phrases: phrases) {
                    let meta = dir.appendingPathComponent("\(stem)_meta.json")
                    for _ in 0 ..< 150 where !FileManager.default.fileExists(atPath: meta.path) { try? await Task.sleep(nanoseconds: 2_000_000_000) }
                    let t0 = Date()
                    if let r = await PostTranscript.run(app: dir.appendingPathComponent("\(stem)_app.flac"),
                                                        mic: dir.appendingPathComponent("\(stem)_mic.flac"),
                                                        live: log.finals, me: "我", room: room,
                                                        transcribe: transcribe,
                                                        echoCancel: PostTranscript.echoCancelOn) {
                        for (m, s) in r.models { CostMeter.shared.addAudio(engine: PostTranscript.costEngine(m), seconds: s) }
                        PostTranscript.write(r, stem: stem, to: dir)
                        postSegs = r.segments
                        if let refined = await comp.refine(post: r.segments, notes: ns) {
                            finalState = refined
                            let quotes = await comp.pickQuotes(post: r.segments)
                            MeetingQuotes.write(quotes, stem: stem, to: dir, model: comp.recapModel)
                            log.setAppendix((await comp.summarySection(post: true)) + MeetingQuotes.section(quotes) + noteSec + (await comp.qaSection()) + (await comp.markdownSection()))
                            ex = await comp.export()
                            ex?["state_basis"] = "post_transcript"
                            ex?["quotes"] = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(quotes))) ?? []
                            await MainActor.run { [weak self] in
                                guard let self, self.companion == nil, !self.companionUI.model.active else { return }
                                self.companionUI.model.state = refined
                            }
                        }
                        Self.costLog.notice("post transcript \(r.segments.count, privacy: .public) segs \(Int(r.seconds), privacy: .public)s audio failed=\(r.failed, privacy: .public) in \(Int(Date().timeIntervalSince(t0)), privacy: .public)s model=\(r.model, privacy: .public)")
                    }
                }
                let share = log.speakerShare
                let cost = CostMeter.shared.report()
                if var ex {
                    ex["ai_cost"] = cost.json()
                    if !share.isEmpty { ex["speakers"] = share.json(); ex["speakers_basis"] = "caption_chars" }
                    if let d = try? JSONSerialization.data(withJSONObject: ex, options: [.prettyPrinted, .sortedKeys]) {
                        try? d.write(to: dir.appendingPathComponent("\(stem)_companion.json"))
                    }
                }
                if let final = finalState {
                    await MainActor.run { [weak self] in
                        if !final.chapters.isEmpty,
                           let png = OverviewView.png(final, title: title, date: OverviewView.dateText(started), duration: Self.clock(final.updatedAt),
                                                      share: share.entries.count > 1 ? share : nil) {
                            try? png.write(to: dir.appendingPathComponent("\(stem)_overview.png"))
                        }
                        guard let self, self.companion == nil, !self.companionUI.model.active else { return }
                        self.companionUI.model.share = share.entries.count > 1 ? share : nil
                    }
                }
                // 会议总结存成本机 markdown（<stem>_summary.md）
                let url = MeetingSummary.write(title: title, app: app, started: started, stem: stem, dir: dir, body: log.appendixText,
                                               post: postSegs, live: log.finals)
                if url != nil { await MainActor.run { [weak self] in self?.notify("会议总结已存好", MeetingSummary.fileName(stem)) } }
                log.setAppendix(log.appendixText + cost.markdown())
                Self.costLog.notice("ai_cost usd=\(cost.total, privacy: .public) min=\(cost.minutes, privacy: .public)")
                await MainActor.run { [weak self] in self?.companionUI.model.cost = CostMeter.money(cost.total) }
                log.save(title: title, app: app, started: started, stem: stem, recordings: dir)
            }
        }
    }

    /// 2.43.1：补跑一场已录完的会（命令行 --refine / 菜单「补跑会后转录…」）。返回一行结果（✓ 开头 = 成功）。
    static func refineRecording(_ url: URL) async -> String {
        let dir = url.hasDirectoryPath ? url.deletingLastPathComponent() : url.deletingLastPathComponent()
        let stem = PostRefine.stem(of: url)
        guard let transcribe = PostTranscript.best(phrases: []) else { return "✗ 没有可用的会后转录（Azure CLI 没装 / 也没有网关 Key）" }
        let t0 = Date()
        do {
            let o = try await PostRefine.run(dir: dir, stem: stem,
                                             transcribe: transcribe) { rec in
                MeetingCompanion(names: MyNames.load(), title: rec.title, attendees: [], started: rec.started)
            }
            let fm = FileManager.default
            let png = dir.appendingPathComponent("\(stem)_overview.png"), old = dir.appendingPathComponent("\(stem)_overview_live.png")
            if fm.fileExists(atPath: png.path), !fm.fileExists(atPath: old.path) { try? fm.copyItem(at: png, to: old) }
            if let d = OverviewView.png(o.state, title: o.title, date: OverviewView.dateText(o.started), duration: clock(o.state.updatedAt),
                                        share: o.share.entries.count > 1 ? o.share : nil) {
                try? d.write(to: png)
            }
            if Personal.isPublic {
                MeetingSummary.write(title: o.title, app: "", started: o.started, stem: stem, dir: dir,
                                     body: MeetingCompanion.summarySection(o.state, post: true) + MeetingQuotes.section(o.quotes),
                                     post: MeetingSummary.loadPost(stem: stem, dir: dir), live: [])
            }
            return "✓ \(stem)：会后转录 \(o.segments) 句、音频 \(Int(o.audioSeconds / 60)) 分钟（约 \(CostMeter.money(o.usd))），\(o.state.chapters.count) 章，用时 \(Int(Date().timeIntervalSince(t0))) 秒"
        } catch {
            return "✗ \(stem)：\(error)"
        }
    }

    @objc private func refineClicked() {
        let p = NSOpenPanel()
        p.directoryURL = recorder.directory
        p.allowedContentTypes = [.init(filenameExtension: "flac")!, .json]
        p.message = "选一场录音的任意文件（_app.flac / _companion.json），补跑会后转录、重出一图流"
        NSApp.activate(ignoringOtherApps: true)
        guard p.runModal() == .OK, let url = p.url else { return }
        notify("会后转录", "开始补跑 \(PostRefine.stem(of: url))，约 1–3 分钟")
        Task { @MainActor [weak self] in
            let msg = await Self.refineRecording(url)
            self?.notify(msg.hasPrefix("✓") ? "一图流已更新" : "补跑失败", msg)
            if msg.hasPrefix("✓") { NSWorkspace.shared.activateFileViewerSelecting([url.deletingLastPathComponent().appendingPathComponent("\(PostRefine.stem(of: url))_overview.png")]) }
        }
    }

    /// 2.43：录完用快速转录重出一图流（设置里可关；缺省开）。
    nonisolated static var postTranscribeOn: Bool {
        UserDefaults.standard.object(forKey: "postTranscribe") as? Bool ?? true
    }

    // MARK: 2.13 会中助手：问我的 + 到哪了

    /// 字幕开始时建一个（会中关掉再打开字幕时沿用同一个，点名和状态不丢）。
    private func startCompanion(title: String, attendees: [String]) {
        if let c = companion {
            c.prewarm()
            Task { await c.setContext(title: title, attendees: attendees) }
            return
        }
        let s = CompanionSettings.load()
        let names = MyNames.load()
        let c = MeetingCompanion(settings: s, names: names, title: title, attendees: attendees,
                                 started: recorder.recordingStartedAt ?? Date())
        companion = c
        c.prewarm()                         // 2.34：开录就把模型 / 网关的连接建好（省 1–3 秒）
        companionUI.model.mentions = []
        companionUI.model.resetLive()
        companionUI.model.state = MeetingState()
        companionUI.model.share = nil
        companionUI.model.title = title
        companionUI.model.startedAt = recorder.recordingStartedAt ?? Date()
        companionUI.model.active = true
        companionUI.model.workInfo = nil
        recapTimer?.invalidate()
        // 每 20 秒看一眼：面板开着（在看）时有 3 句新的、距上次 45 秒就更新（边开边总结）；
        // 面板关着时照旧攒够 12 句且距上次 4 分钟才更新，按 ⌃⌥W 时基本马上有。
        recapTimer = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.companion?.prewarm()   // 2.34：会中保持连接热着（同一主机 45 秒内只做一次）
                if let s = self.recorder.recordingStartedAt { self.companionUI.model.elapsed = Self.clock(Date().timeIntervalSince(s)) }
                if self.recorder.isRecording { self.companionUI.model.cost = CostMeter.money(CostMeter.shared.report().total) }
                self.refreshRecap(force: false, eager: self.companionUI.recapVisible)
            }
        }
    }

    /// 字幕记录收尾时拿走会中助手，界面回到空。
    private func endCompanion() -> MeetingCompanion? {
        let c = companion
        companion = nil
        recapTimer?.invalidate(); recapTimer = nil
        companionUI.clearCards()
        companionUI.model.active = false
        companionUI.model.partial = [:]       // 2.25.1：字幕、总结、脑图留在面板里，到下一场开录才清空
        return c
    }

    fileprivate func mentionEvent(_ ev: MeetingCompanion.MentionEvent, from c: MeetingCompanion) async {
        guard c === companion else { return }
        companionUI.model.mentions = await c.mentions
        switch ev {
        case .new(let m), .merged(let m):
            companionUI.showCard(m)
            if CompanionSettings.load().notify, case .new = ev {
                notify("\(m.who) \(m.verb)", m.ask)
            }
        case .logged: break
        case .question(let who, let text, let at):
            // 2.31：别人在会上提问 → 后台起草回答（会上内容 + 联网），面板「问 AI」里出现，带出处
            // 2.32：先出快稿（几秒内上卡片），完整版 / 联网版出来后替换同一张卡片
            let ns = notes?.all ?? []
            companionUI.model.drafting = text
            // 2.38：没点我名的提问不弹卡片（太乱），答案进「问 AI」，页签上记个数
            let item = await c.answerQuestion(who: who, text: text, at: at, notes: ns, onDraft: draftReady(c, pop: false))
            guard c === companion else { return }
            if companionUI.model.drafting == text { companionUI.model.drafting = nil }
            guard let item else { return }
            companionUI.model.qa = await c.qa
            companionUI.showAnswerCard(item, pop: false)
        }
        refresh()
    }

    /// 2.32：快稿回来：马上上卡片、进「问 AI」。
    private func draftReady(_ c: MeetingCompanion, pop: Bool = true) -> MeetingCompanion.Draft {
        { [weak self] d in
            await MainActor.run {
                guard let self, c === self.companion else { return }
                if let i = self.companionUI.model.qa.firstIndex(where: { $0.id == d.id }) { self.companionUI.model.qa[i] = d }
                else { self.companionUI.model.qa.append(d) }
                self.companionUI.showAnswerCard(d, pop: pop)
            }
        }
    }

    /// 2.33：点了字幕里的一句：马上答（快稿几秒先上卡片，联网版随后替换）。
    private func answerLine(who: String, text: String, at: Double) {
        guard let c = companion else { return }
        c.prewarm()
        let ns = notes?.all ?? []
        companionUI.model.drafting = text
        Task { @MainActor in
            let item = await c.answerQuestion(who: who, text: text, at: at, notes: ns, force: true, onDraft: draftReady(c))
            guard c === companion else { return }
            if companionUI.model.drafting == text { companionUI.model.drafting = nil }
            companionUI.model.qa = await c.qa
            if let item { companionUI.showAnswerCard(item) }
        }
    }

    /// 2.31：点名问我的卡片上「帮我答」：联网起草
    private func draftAnswer(for mention: Mention) {
        guard let c = companion else { return }
        c.prewarm()
        let ns = notes?.all ?? []
        companionUI.model.drafting = mention.ask
        Task { @MainActor in
            let item = await c.answerQuestion(who: mention.who, text: mention.ask + "（原话：" + mention.quote + "）",
                                              at: mention.at, notes: ns, force: true, onDraft: draftReady(c))
            guard c === companion else { return }
            companionUI.model.drafting = nil
            companionUI.model.qa = await c.qa
            if let item { companionUI.showAnswerCard(item) }
        }
    }

    private func markAnswered(_ id: Int, _ v: Bool) {
        guard let c = companion else {
            if let i = companionUI.model.mentions.firstIndex(where: { $0.id == id }) { companionUI.model.mentions[i].answered = v }
            return
        }
        Task { @MainActor in
            await c.setAnswered(id, v)
            companionUI.model.mentions = await c.mentions
        }
    }

    private func refreshRecap(force: Bool, eager: Bool = false) {
        guard let c = companion else { return }
        if let s = recorder.recordingStartedAt { companionUI.model.elapsed = Self.clock(Date().timeIntervalSince(s)) }
        Task { @MainActor in
            guard await c.stale(force: force, eager: eager) else { return }
            companionUI.model.updating = true
            let st = await c.refresh(force: force, eager: eager)
            guard c === companion else { return }
            companionUI.model.state = st
            companionUI.model.mentions = await c.mentions
            companionUI.model.updating = false
        }
    }

    @objc private func arrangeSideBySide() {
        guard recorder.isRecording, let t = recTarget else { return }
        if !MeetingDock.trusted { MeetingDock.requestTrust() }
        if dock.isActive { dock.arrangeNow() } else { dock.begin(t) }
    }

    @objc private func showRecap() {
        let wasVisible = companionUI.recapVisible
        companionUI.toggleRecap()
        if !wasVisible { refreshRecap(force: true) }
    }

    // MARK: 2.19 看共享屏幕

    /// 开着字幕（录音或只听）时才能看：页要和字幕对上时间，也要进「到哪了」。
    private var canWatchScreen: Bool { recorder.isRecording || listen != nil }

    /// 解析当前应自动捕获的会议窗口目标：
    /// 1) 正在录制的会议/出声软件（排除 Mail/Finder 等典型无声软件）；
    /// 2) 否则实时检测活跃会议窗口（Zoom / Teams / 飞书 / 腾讯会议 / Webex / 钉钉）；
    /// 3) 再按当前日历标题与正在运行的会议软件兜底。
    private func resolveScreenWatchTarget() -> MeetingWindowPicker.Target? {
        if recorder.isRecording, appTrackExpected, let t = recTarget {
            let cand = RunningAppCandidate(pid: t.pid, name: t.appName, bundleID: t.bundleID)
            if !MeetingAppRanking.isLikelySilentApp(cand) {
                return t
            }
        }
        if let m = watcher.detectNow() {
            let bid = m.bundleURL.flatMap { Bundle(url: $0)?.bundleIdentifier } ?? ""
            return MeetingWindowPicker.Target(appName: m.appName, pid: m.pid, bundleID: bid)
        }
        let running = NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && $0.bundleURL != nil && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
            .map { RunningAppCandidate(pid: $0.processIdentifier, name: $0.localizedName ?? "", bundleID: $0.bundleIdentifier ?? "", bundleURL: $0.bundleURL) }
        if let meet = MeetingAppRanking.preferredMeetingApp(from: running, calendarTitle: recTitle) {
            return MeetingWindowPicker.Target(appName: meet.name, pid: meet.pid, bundleID: meet.bundleID)
        }
        return nil
    }

    /// 2.20：录会议软件（或检测到正在开会）时，字幕一开就自动看它的会议窗口（设置里可关）。
    private func autoWatchScreen() {
        guard recorder.isRecording, screenWatch == nil, defaults.object(forKey: "screenAuto") as? Bool ?? true,
              let t = resolveScreenWatchTarget() else { return }
        let w = newScreenWatch()
        w.watchApp(t)
    }

    @objc private func toggleScreen() {
        if let w = screenWatch { w.stop(); screenWatch = nil; screenStopped("已停止看屏幕"); return }
        guard canWatchScreen else { notify("先开始录音或打开实时字幕", "屏幕上的页要和字幕对上时间"); return }
        let w = newScreenWatch()
        // 优先自动捕捉正在录制的会议软件或当前活跃会议窗口；仅在找不到窗口且非权限被拒时才弹系统选择窗。
        if let t = resolveScreenWatchTarget() {
            w.watchApp(t) { [weak self, weak w] ok in
                guard !ok, let self, let w, self.screenWatch === w, !w.isPermissionDenied else { return }
                w.pick()
            }
        } else {
            w.pick()
        }
        refresh()
    }

    /// 换一个窗口：弹系统选择窗（自动找错了、或想看别的窗口时）。
    @objc private func pickScreenWindow() {
        guard canWatchScreen else { return }
        let w = screenWatch ?? newScreenWatch()
        w.pick()
    }

    private func newScreenWatch() -> ScreenWatch {
        screenWatch?.stop(); screenWatch = nil
        let started = companion?.started ?? recorder.recordingStartedAt ?? Date()
        let session = screenSession ?? makeScreenSession()
        screenSession = session
        let w = ScreenWatch(session: session, started: started, hint: recorder.isRecording && appTrackExpected ? recApp : "")
        w.onStatus = { [weak self] text, on in
            guard let self, self.screenWatch === w else { return }
            self.companionUI.model.screenStatus = text
            self.companionUI.model.screenOn = on
            if on { self.companionUI.model.screenPermissionDenied = false }
            self.refresh()
        }
        w.onPermissionDenied = { [weak self] in
            guard let self, self.screenWatch === w else { return }
            self.companionUI.model.screenPermissionDenied = true
            self.companionUI.model.screenOn = false
            self.refresh()
        }
        w.onBlind = { [weak self] r in
            guard let self, self.screenWatch === w else { return }
            let (t, b) = r.notice
            self.notify(t, b)
        }
        w.onEnded = { [weak self] in
            guard let self, self.screenWatch === w else { return }
            self.screenWatch = nil
            self.screenStopped(nil)
        }
        screenWatch = w
        companionUI.model.screenOn = false
        companionUI.model.screenPermissionDenied = false
        return w
    }

    private func makeScreenSession() -> ScreenSession {
        let dir = recorder.isRecording ? recorder.currentStem.map { recorder.directory.appendingPathComponent("\($0)_screen") } : nil
        let model = ScreenReader.model()
        let tr = TranslationSettings.load()
        let look = model.isEmpty ? nil : ScreenReader.look(model: model, translation: tr)
        // 字幕上下文取开看屏幕时的那个会中助手（同一场会里不会换）。
        let comp = companion
        return ScreenSession(dir: dir, title: recTitle, look: look, imageSide: ScreenReader.maxSide(for: model), context: { from, to in
            await comp?.captions(from: from, to: to) ?? ""
        }, changed: { [weak self] pages in
            Task { @MainActor in self?.screenChanged(pages) }
        })
    }

    private func screenChanged(_ pages: [ScreenPage]) {
        companionUI.model.screenPages = pages
        if let c = companion { Task { await c.setScreen(pages) } }
        // 2.30：屏幕和讲话融合：字幕窗标题栏写现在是哪页；翻译带上这页的标题和要点（专有名词、数字照页上的写）
        let cur = pages.last { !$0.brief }
        overlay.setScreenNote(cur.map { $0.isEmpty ? "" : "屏幕 第 \($0.no) 页 · \($0.label)" } ?? "")
        let slide = cur.flatMap { $0.isEmpty || !$0.understood ? nil : ([$0.label, $0.summary] + $0.points).filter { !$0.isEmpty }.joined(separator: "；") } ?? ""
        if translationContext.screen != slide {
            translationContext.screen = slide
            if let tr = translator { let c = translationContext; Task { await tr.setContext(c) } }
        }
    }

    private func screenStopped(_ text: String?) {
        companionUI.model.screenOn = false
        if let text { companionUI.model.screenStatus = text }
        else if companionUI.model.screenStatus.hasPrefix("在") { companionUI.model.screenStatus = "已停止看屏幕" }
        refresh()
    }

    /// 录音 / 只听结束：停截屏，交出 session（录音时由调用方收尾写记录）。
    private func endScreen() -> ScreenSession? {
        screenWatch?.stop(); screenWatch = nil
        let s = screenSession
        screenSession = nil
        companionUI.model.screenOn = false
        companionUI.model.screenPermissionDenied = false
        companionUI.model.screenStatus = ""
        companionUI.model.screenPages = []
        return s
    }

    /// 自检（只在启动参数里给了 -selftestSeconds N 时）：录 N 秒（可加 -selftestApp <路径> 录某个程序的声音），
    /// 结果写 <录音目录>/selftest.json 后退出。正常使用不会触发。
    private func selfTestIfAsked() {
        let secs = defaults.double(forKey: "selftestSeconds")
        guard secs > 0 else { return }
        let appPath = defaults.string(forKey: "selftestApp")
        start(app: appPath.map { URL(fileURLWithPath: $0).lastPathComponent } , bundle: appPath.map { URL(fileURLWithPath: $0) },
              title: "自检", meeting: nil)
        let micOnlyAtStart = recorder.micOnly
        let log = captionLog
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { [self] in
            let stem = recorder.currentStem
            stop(reason: "自检")
            // 2.25：收尾会再更新一次会中总结（要调模型），等字幕记录写出来（最多 90 秒）再出结果
            let capFile = stem.map { recorder.directory.appendingPathComponent("\($0)_captions.md") }
            Task { @MainActor [self] in
                for _ in 0 ..< 90 {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    if let f = capFile, FileManager.default.fileExists(atPath: f.path) { break }
                }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                var out: [String: Any] = ["stem": stem ?? "", "micOnlyAtStart": micOnlyAtStart,
                                          "captions": log?.count ?? 0, "captionEngine": lastEngine,
                                          // 2.25.1：录完面板还留着这场（字幕句数 / 章节数 / 脑图分支数）
                                          "panelKept": ["active": companionUI.model.active, "live": companionUI.model.live.count,
                                                        "chapters": companionUI.model.state.chapters.count,
                                                        "mapBranches": companionUI.model.state.map?.c.count ?? 0]]
                if let stem {
                    let fm = FileManager.default
                    for r in ["app", "mic", "mix"] {
                        let f = recorder.directory.appendingPathComponent("\(stem)_\(r).flac")
                        out[r] = (try? fm.attributesOfItem(atPath: f.path)[.size] as? Int) ?? 0
                    }
                    out["meta"] = fm.fileExists(atPath: recorder.directory.appendingPathComponent("\(stem)_meta.json").path)
                    out["captionsFile"] = fm.fileExists(atPath: recorder.directory.appendingPathComponent("\(stem)_captions.md").path)
                }
                if let d = try? JSONSerialization.data(withJSONObject: out, options: [.prettyPrinted, .sortedKeys]) {
                    try? d.write(to: recorder.directory.appendingPathComponent("selftest.json"))
                }
                NSApp.terminate(nil)
            }
        }
    }

    @objc private func willSleep() {
        stopListening()
        if recorder.isRecording { stop(reason: "电脑睡眠") }
    }

    // MARK: 菜单

    private var status = RecorderStatus()
    private var appTrackExpected = false

    /// 2.9.3：对方一路是数字静音时，重新找 Teams 等会议软件的进程、重建 tap（每场最多 3 次，间隔 2 分钟）。
    private var tapRebuilds = 0
    private var lastTapRebuild: Date?
    private var appTrackWarned = false

    private func healAppTrackIfDead() {
        guard recorder.isRecording, status.appTrackDead() else { appTrackWarned = false; return }
        if !appTrackWarned {
            appTrackWarned = true
            notify("对方的声音没录上", "会议软件那一路一直是静音，正在重新连接。戴耳机时对方的话现在录不到。")
        }
        guard tapRebuilds < 3, Date().timeIntervalSince(lastTapRebuild ?? .distantPast) >= 120 else { return }
        tapRebuilds += 1
        lastTapRebuild = Date()
        let ok = recorder.reattachAppTap()
        quitLog.notice("app track silent: rebuild #\(self.tapRebuilds, privacy: .public) ok=\(ok, privacy: .public)")
        status.lastAppSignal = Date()          // 给新 tap 30 秒时间出声，再判断
    }

    private func currentIcon() -> RecorderIcon {
        status.recording = recorder.isRecording
        status.autoWatch = auto
        status.appTrackExpected = appTrackExpected
        status.appConnected = !recorder.micOnly
        if recorder.isRecording {
            status.observe(appDBFS: recorder.appLevelDBFS, micDBFS: recorder.micLevelDBFS)
        }
        return status.icon()
    }

    /// 菜单栏按钮（2.9.2）：只有图标，标准宽度；状态靠图标和颜色区分。macOS 自己在最左边已经画了橙色麦克风，
    /// 所以这里不再加深色胶囊和计时文字。计时在菜单顶部和鼠标悬停提示里；想在菜单栏看计时可以在菜单里打开「菜单栏显示计时」。
    /// 2.31：每秒在后台看一次会议 App 有没有在用麦克风（约几毫秒）；会里静音 → 麦克风写静音、不出「我」的字幕。
    private func pollMicGate() {
        guard micGate != nil, !micGateBusy, let bundle = recTarget?.bundleID else { return }
        micGateBusy = true
        DispatchQueue.global(qos: .utility).async {
            let open = MicGate.meetingMicOpen(inputs: AudioOutputProbe.micUsers(), meetingBundle: bundle)
            DispatchQueue.main.async { [self] in
                micGateBusy = false
                guard recorder.isRecording, var g = micGate else { return }
                let was = g.muted
                let gated = g.update(meetingMicOpen: open)
                micGate = g
                let want = gated || pause.paused          // 2.51：暂停录入时不管会里开没开麦都不录
                if recorder.micGated != want { recorder.micGated = want }
                if was != g.muted { quitLog.notice("mic_gate muted=\(g.muted, privacy: .public)"); refresh() }
            }
        }
    }

    private func refresh() {
        let rec = recorder.isRecording
        let icon = currentIcon()
        guard let button = item.button else { return }
        button.image = statusImage(icon)
        button.imagePosition = .imageOnly
        button.contentTintColor = nil
        var tip = flavor.displayName + " · " + icon.label
        if rec, let s = recorder.recordingStartedAt { tip += "  " + Self.clock(Date().timeIntervalSince(s)) + "\n" + recordingLine() }
        if let e = lastErrorText, icon == .failed { tip += "\n" + e }
        button.toolTip = tip
        if rec, showClock, let s = recorder.recordingStartedAt {
            button.imagePosition = .imageLeading
            button.attributedTitle = NSAttributedString(string: Self.clock(Date().timeIntervalSince(s)), attributes: [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular), .baselineOffset: 0.5])
        } else {
            button.title = ""
        }
        if menuOpen { updateHeader() }
    }

    private var showClock: Bool { defaults.bool(forKey: "menuBarClock") }

    private static let iconColors: [String: NSColor] = ["red": .systemRed, "blue": .systemBlue, "orange": .systemOrange,
                                                        "yellow": .systemYellow, "green": .systemGreen]

    /// 缓存的 TapeMeet 单色菜单栏模板图标（18×18pt，来自 Resources/MenuBarIcon.png，支持 .app 与开发裸跑）。
    private static let brandMenuBarImage: NSImage? = {
        guard let url = BrandPalette.resourceURL(name: "MenuBarIcon", ext: "png"),
              let img = NSImage(contentsOf: url) else { return nil }
        img.size = NSSize(width: 18, height: 18)
        img.isTemplate = true
        return img
    }()

    /// 菜单栏图标：直接调用 RecorderCore 的 TapeMeetMenuBarIcon（与 iconshot 共享同一渲染器），
    /// 所有状态统一保持 TapeMeet v3 磁带气泡轮廓 + 右下角语义状态点。
    private func statusImage(_ icon: RecorderIcon) -> NSImage? {
        if let brand = Self.brandMenuBarImage {
            return TapeMeetMenuBarIcon.render(brand: brand, icon: icon, isDev: flavor.isDev)
        }
        let color = Self.iconColors[icon.colorName ?? ""]
        var cfg = NSImage.SymbolConfiguration(pointSize: 13, weight: .regular)
        if let color { cfg = cfg.applying(.init(hierarchicalColor: color)) }
        let sf = NSImage(systemSymbolName: icon.symbol, accessibilityDescription: icon.label)?.withSymbolConfiguration(cfg)
        sf?.isTemplate = color == nil
        return sf
    }

    static func clock(_ t: TimeInterval) -> String {
        let s = Int(t)
        return s >= 3600 ? String(format: "%d:%02d:%02d", s / 3600, s % 3600 / 60, s % 60) : String(format: "%d:%02d", s / 60, s % 60)
    }

    private func recordingLine() -> String {
        let src = autoMeeting?.appName ?? (appTrackExpected ? recApp : "现场 · 只录麦克风")
        let title = recTitle.isEmpty || recTitle == src ? "" : " · " + recTitle
        return src + title
    }

    // MARK: 菜单（2.9.2：顶部状态卡是自定义视图；每个操作行都带同样大小的 SF Symbol；宽度约 280pt）

    private var menuOpen = false
    private let headerView = MenuHeaderView()
    private lazy var headerItem: NSMenuItem = { let i = NSMenuItem(); i.view = headerView; return i }()

    func menuNeedsUpdate(_: NSMenu) { rebuildMenu() }
    func menuWillOpen(_: NSMenu) { menuOpen = true }
    func menuDidClose(_: NSMenu) { menuOpen = false }

    private func headerModel() -> MenuHeaderView.Model {
        let rec = recorder.isRecording
        let icon = currentIcon()
        var m = MenuHeaderView.Model(title: "", color: .secondaryLabelColor, isDev: flavor.isDev)
        if rec, let s = recorder.recordingStartedAt {
            m.title = pause.paused ? "已暂停录入（闲聊不录）" : icon == .silent ? "正在录音 · 没有声音" : icon == .micOnly ? "正在录音 · 只有麦克风"
                : micGate?.muted == true ? "正在录音 · 会里静音，不录我" : "正在录音"
            m.color = Self.iconColors[icon.colorName ?? ""] ?? .systemRed
            m.clock = Self.clock(Date().timeIntervalSince(s))
            m.detail = recordingLine()
            m.levels = (recorder.appLevelDBFS, recorder.micLevelDBFS)
            if icon == .micOnly {
                m.note = status.appTrackDead() ? "对方声音没录上（一直是静音）" + (tapRebuilds > 0 ? "，已重新连接 \(tapRebuilds) 次" : "，正在重新连接")
                                               : "会议软件的声音还没接上，出声后会自动接上"
                m.noteIsWarning = true
                m.noteIsError = status.appTrackDead()
            }
            if icon == .silent { m.note = "最近 20 秒两路都没有声音，检查静音或设备"; m.noteIsWarning = true }
            if let r = refusedQuits.last, Date().timeIntervalSince(r.0) < 600 { m.note = "已拒绝退出请求：" + r.1; m.noteIsWarning = true }
        } else if status.saving {
            m.title = "正在保存录音…"; m.color = .systemGreen; m.detail = "可以直接开始下一场"
        } else if icon == .failed, let e = lastErrorText {
            m.title = "出错了"; m.color = .systemRed; m.note = e; m.noteIsWarning = true
        } else {
            m.title = auto ? "监听中" : "未在监听"
            m.color = auto ? .systemBlue : .tertiaryLabelColor
            if listen != nil {
                m.detail = "实时字幕开着 · 只听不录（系统声音 + 麦克风）"
            } else if let skipped = watcher.skippedApp { m.detail = "\(skipped) 这场已手动停止，结束前不再自动录" }
            else if let l = lastSaved, Date().timeIntervalSince(l.at) < 3600 {
                m.detail = "上一场已保存 · " + Self.duration(l.seconds) + (l.title.isEmpty ? "" : " · " + l.title)
                    + (l.media ? " · 像是外放的音频" : "")
            } else { m.detail = auto ? "Teams、腾讯会议、飞书、Zoom 等开会时自动录" : "自动录音已关闭" }
            if !Connection.current().hasActiveConfig() {
                m.note = "尚未配置 AI 连接 · 打开「设置…」配置 Azure CLI 或 API 网关"
                m.noteIsWarning = true
            }
        }
        return m
    }

    private func updateHeader() { headerView.apply(headerModel()) }

    /// 所有操作行：同样的 SF Symbol 尺寸，开关用勾选状态，保证图标和勾一列对齐。
    private func row(_ title: String, _ sel: Selector, key: String = "", symbol: String, state: Bool? = nil) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: sel, keyEquivalent: key)
        i.target = self
        i.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 13, weight: .regular))
        if let state { i.state = state ? .on : .off }
        return i
    }

    private func rebuildMenu() {
        let rec = recorder.isRecording
        menu.removeAllItems()
        menu.minimumWidth = MenuHeaderView.width
        updateHeader()
        menu.addItem(headerItem)
        menu.addItem(.separator())

        // 主操作
        if rec {
            menu.addItem(row((autoMeeting != nil ? "停止录音（这场不再自动录）" : "停止录音") + "  ⌃⌥R", #selector(stopClicked), key: "s", symbol: "stop.circle"))
        } else {
            if watcher.skippedApp != nil { menu.addItem(row("继续录这场会议", #selector(recordSkipped), symbol: "record.circle")) }
            menu.addItem(row("一键录音  ⌃⌥R", #selector(quickRecord), symbol: "record.circle"))
            menu.addItem(row("开始现场录音", #selector(startLive), key: "r", symbol: "mic"))
            let sub = NSMenu()
            let runningApps = NSWorkspace.shared.runningApplications
                .filter { $0.activationPolicy == .regular && $0.bundleURL != nil && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
            var byPID: [pid_t: NSRunningApplication] = [:]
            for app in runningApps { byPID[app.processIdentifier] = app }
            let candidates = runningApps.map {
                RunningAppCandidate(
                    pid: $0.processIdentifier,
                    name: $0.localizedName ?? "?",
                    bundleID: $0.bundleIdentifier ?? "",
                    bundleURL: $0.bundleURL
                )
            }
            let sortedCandidates = MeetingAppRanking.sortForPicker(candidates)
            var addedMeetingHeader = false
            var addedOtherDivider = false
            for cand in sortedCandidates {
                guard let app = byPID[cand.pid] else { continue }
                let isMeet = MeetingAppRanking.isKnownMeetingApp(cand)
                if isMeet && !addedMeetingHeader {
                    let hdr = NSMenuItem(title: "正在运行的会议软件", action: nil, keyEquivalent: "")
                    hdr.isEnabled = false
                    sub.addItem(hdr)
                    addedMeetingHeader = true
                } else if !isMeet && addedMeetingHeader && !addedOtherDivider {
                    sub.addItem(.separator())
                    addedOtherDivider = true
                }
                let mi = NSMenuItem(title: cand.name, action: #selector(startApp(_:)), keyEquivalent: "")
                mi.representedObject = app
                mi.target = self
                if let ic = app.icon?.copy() as? NSImage { ic.size = NSSize(width: 16, height: 16); mi.image = ic }
                sub.addItem(mi)
            }
            let pick = NSMenuItem(title: "录某个 App 的声音", action: nil, keyEquivalent: "")
            pick.image = NSImage(systemSymbolName: "app.badge", accessibilityDescription: nil)?
                .withSymbolConfiguration(.init(pointSize: 13, weight: .regular))
            pick.submenu = sub
            menu.addItem(pick)
        }
        menu.addItem(.separator())

        // 开关
        menu.addItem(row("开会时自动录音", #selector(toggleAuto), symbol: "ear", state: auto))
        let capTitle = recorder.isRecording || captionsOn ? "实时字幕" : "实时字幕（不录音）"
        menu.addItem(row(capTitle, #selector(toggleCaptions), key: "c", symbol: "captions.bubble", state: captionsOn))
        // 2.13：「到哪了」（⌃⌥W）。有人点名问我还没答时，标题里带上条数。
        let open = companionUI.model.unanswered
        let recap = row("到哪了" + (open > 0 ? "（问我的 \(open) 条未答）" : "") + "  ⌃⌥W", #selector(showRecap), symbol: "text.bubble")
        recap.isEnabled = companion != nil || !companionUI.model.mentions.isEmpty
        menu.addItem(recap)
        // 2.51：闲聊不录
        if rec {
            menu.addItem(row(pause.paused ? "继续录入  ⌃⌥P" : "暂停录入（闲聊不录）  ⌃⌥P", #selector(togglePause),
                             symbol: pause.paused ? "play.circle" : "pause.circle"))
        }
        // 2.31：会议窗口 + 会中助手一屏两栏（被拖开后可以重新排）
        if rec, recTarget != nil {
            menu.addItem(row("会议和助手一屏两栏", #selector(arrangeSideBySide), symbol: "rectangle.split.2x1"))
        }
        // 2.24：会中笔记 ⌃⌥N、问 AI ⌃⌥A
        if rec {
            let n = notes?.count ?? 0
            menu.addItem(row("记笔记" + (n > 0 ? "（已记 \(n) 条）" : "") + "  ⌃⌥N", #selector(openNotes), symbol: "square.and.pencil"))
        }
        let askRow = row("问 AI  ⌃⌥A", #selector(openAsk), symbol: "sparkles")
        askRow.isEnabled = companion != nil
        menu.addItem(askRow)
        // 2.23：会上标记 ⌃⌥1–4
        if rec {
            let n = marks?.count ?? 0
            let mk = NSMenuItem(title: "标记这一刻" + (n > 0 ? "（已标 \(n) 处）" : ""), action: nil, keyEquivalent: "")
            mk.image = NSImage(systemSymbolName: "bookmark", accessibilityDescription: nil)?
                .withSymbolConfiguration(.init(pointSize: 13, weight: .regular))
            let sub = NSMenu()
            for (i, k) in MeetingMark.Kind.allCases.enumerated() {
                let it = NSMenuItem(title: "\(k.symbol) \(k.rawValue)  ⌃⌥\(i + 1)", action: #selector(markClicked(_:)), keyEquivalent: "")
                it.target = self; it.tag = i
                sub.addItem(it)
            }
            mk.submenu = sub
            menu.addItem(mk)
        }
        // 2.19：看共享屏幕。2.20：录会议软件时自动看它的会议窗口；「换一个窗口…」弹系统选择窗。
        let watching = screenWatch != nil
        let pagesN = companionUI.model.screenPages.filter { !$0.revisit && !$0.isEmpty && !$0.brief }.count   // 2.56.1：一闪而过的不算
        let scr = row(watching ? "停止看屏幕" + (pagesN > 0 ? "（已记 \(pagesN) 页）" : "") : "看共享屏幕", #selector(toggleScreen),
                      symbol: "rectangle.on.rectangle", state: screenWatch?.isWatching ?? false)
        scr.isEnabled = canWatchScreen
        menu.addItem(scr)
        if watching {
            let other = row("  换一个窗口…", #selector(pickScreenWindow), symbol: "macwindow")
            menu.addItem(other)
        }
        let trMode = TranslationSettings.load().mode
        let trName = trMode == "off" ? "不翻译" : trMode == "auto" ? "中↔英" : (TranslationSettings.languages.first { $0.code == trMode }?.name ?? trMode)
        let trRow = NSMenuItem(title: "字幕翻译：" + trName, action: nil, keyEquivalent: "")
        trRow.image = NSImage(systemSymbolName: "character.bubble", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 13, weight: .regular))
        trRow.submenu = translateMenu()
        menu.addItem(trRow)
        let look = NSMenuItem(title: "字幕外观", action: nil, keyEquivalent: "")
        look.image = NSImage(systemSymbolName: "paintpalette", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 13, weight: .regular))
        let lookMenu = overlay.contextMenu()
        if !rec {
            lookMenu.insertItem(.separator(), at: 0)
            let pv = NSMenuItem(title: previewing ? "隐藏预览" : "显示预览（拖动调位置）", action: #selector(togglePreview), keyEquivalent: "")
            pv.target = self
            lookMenu.insertItem(pv, at: 0)
        }
        look.submenu = lookMenu
        menu.addItem(look)
        menu.addItem(row("菜单栏显示计时", #selector(toggleClock), symbol: "timer", state: showClock))
        menu.addItem(.separator())

        // 其它
        menu.addItem(row("打开录音文件夹", #selector(openFolder), symbol: "folder"))
        menu.addItem(row("找原话…", #selector(findQuoteClicked), symbol: "quote.bubble"))
        if !rec { menu.addItem(row("补跑会后转录…", #selector(refineClicked), symbol: "text.badge.checkmark")) }
        menu.addItem(row("设置…", #selector(openSettings), key: ",", symbol: "gearshape"))
        let login = row("登录时启动", #selector(toggleLogin), symbol: "power", state: SMAppService.mainApp.status == .enabled)
        login.isEnabled = flavor.mayRegisterLoginItem
        menu.addItem(login)
        menu.addItem(.separator())
        menu.addItem(row("关于 \(flavor.displayName)…", #selector(openAbout), symbol: "info.circle"))
        menu.addItem(row("退出", #selector(quit), key: "q", symbol: "xmark.circle"))
        let ver = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? ""
        let v = NSMenuItem()
        v.attributedTitle = NSAttributedString(string: flavor.displayName + " " + ver, attributes: [
            .font: NSFont.systemFont(ofSize: 10), .foregroundColor: NSColor.tertiaryLabelColor])
        v.isEnabled = false
        menu.addItem(v)
    }

    /// 只给开发版用：`-menushot <目录>` 把真实菜单（含状态卡）画成 PNG 后退出——不用点菜单栏就能检查外观。
    /// `-menushotState recording` 用假的录音状态（不真的录音）。
    private func menuShotIfAsked() {
        guard flavor.isDev, let dir = defaults.string(forKey: "menushot") else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [self] in
            let state = defaults.string(forKey: "menushotState") ?? "idle"
            if state == "recording" {
                demoRecording = (Date().addingTimeInterval(-(23 * 60 + 40)), "Microsoft Teams · Q2 Architecture Review")
            }
            rebuildMenu()
            if state == "recording" {
                var m = headerModel()
                m.title = "正在录音"; m.color = .systemRed; m.clock = "23:40"
                m.detail = demoRecording?.1; m.levels = (-14, -27); m.note = nil
                headerView.apply(m)
                if let first = menu.items.dropFirst(2).first, first.action == #selector(startLive) {
                    menu.removeItem(at: 2)
                    menu.insertItem(row("停止录音（这场不再自动录）", #selector(stopClicked), key: "s", symbol: "stop.circle"), at: 2)
                    if menu.items.count > 3, menu.items[3].submenu != nil { menu.removeItem(at: 3) }
                }
            }
            let out = URL(fileURLWithPath: dir).appendingPathComponent("menu-\(state).png")
            MenuSnapshot.render(menu, header: headerView, to: out, dark: defaults.bool(forKey: "menushotDark"))
            NSApp.terminate(nil)
        }
    }

    private var demoRecording: (Date, String)?

    /// 只给开发版用：`-dockshot <目录>`。2.36 会议模式的样子：假数据（字幕、总结、提问卡片），
    /// 按 1710×1014 屏、三种比例各画一张 dock-<比例>.png，再画一张没有卡片的，然后退出。不录音、不联网、不写 Vault。
    private func dockShotIfAsked() {
        guard flavor.isDev, let dir = defaults.string(forKey: "dockshot") else { return }
        let out = URL(fileURLWithPath: dir)
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        let pm = companionUI.model
        pm.resetLive(); pm.active = true; pm.recording = true; pm.elapsed = "18:42"; pm.cost = "$0.21"
        pm.title = "青禾科技 · Fabric 迁移评审"
        let caps: [(Bool, String, String)] = [
            (false, "周明", "我们现在 Synapse 上大概有四百多条管道，每天跑两次。"),
            (true, "我", "明白，这部分可以先做一次盘点，按复杂度分三档。"),
            (false, "周明", "那盘点完之后，迁移大概要多久？"),
            (false, "李娜", "还有成本，Fabric 的容量是怎么算的？会不会比现在贵？"),
            (true, "我", "成本我们按 F64 估一下，会后发一个对比表。"),
            (false, "周明", "好，另外 SLA 能不能做到 99.95？"),
        ]
        for (i, (me, who, t)) in caps.enumerated() {
            pm.feed(Caption(source: me ? .me : .remote, text: t, isFinal: true, seconds: 1, speaker: me ? nil : who), at: Double(i) * 40 + 900, showPartial: true)
        }
        pm.feed(Caption(source: .remote, text: "我们 Q1 之前能不能先", isFinal: false, seconds: 1, speaker: "周明"), at: 1120, showPartial: true)
        var st = MeetingState()
        st.topic = "迁移周期和成本"; st.brief = "评审 Synapse → Fabric 迁移：范围、周期、成本、SLA"
        st.chapters = [.init(at: "00:02", title: "现状盘点", summary: "400+ 管道，每天两次"),
                       .init(at: "09:30", title: "迁移方案", summary: "三档复杂度，分阶段迁"),
                       .init(at: "15:10", title: "成本与 SLA", summary: "按 F64 估算；SLA 目标 99.95%")]
        st.decided = ["先做管道盘点，按复杂度分三档"]
        st.open = ["迁移总周期", "SLA 99.95% 能否承诺"]
        st.todos = [.init(who: "我", what: "会后发 F64 成本对比表", due: "周五", at: "17:20")]
        st.lines = caps.count; st.updatedAt = 1100
        pm.state = st
        var qa = MeetingQA(id: 1, at: 1080, question: "盘点完之后，迁移大概要多久？", answer: "", asker: "周明")
        qa.say = "四百多条管道的话，一般分三批、8 到 12 周；先拿一档简单的做 PoC，两周内给您准确排期。"
        qa.points = ["先 PoC：挑 20 条简单管道验证", "复杂管道（自定义 Spark）单独评估", "Q1 内完成第一批切换"]
        qa.askBack = "这四百条里有多少用了自定义 Spark？"
        qa.pending = true
        pm.qa = [qa]
        pm.cards = [Mention(id: -1, at: 1080, who: "周明", kind: .question, ask: qa.question, quote: "", answered: false),
                    Mention(id: 7, at: 1100, who: "李娜", kind: .question, ask: "Fabric 的容量怎么算，会不会比现在贵？", quote: "Fabric 的容量是怎么算的？会不会比现在贵？", answered: false)]
        companionUI.docked = true
        let screen = CGSize(width: 1710, height: 1014)
        let shots: [(String, Double)] = [("third", 1.0 / 3), ("twofifths", 0.4), ("half", 0.5)]
        for (i, (name, share)) in shots.enumerated() {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0 + Double(i) * 1.5) { [self] in
                companionUI.snapshotMeetingMode(to: out.appendingPathComponent("dock-\(name).png"), screen: screen, share: share)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5.6) { [self] in
            pm.cards = []
            companionUI.snapshotMeetingMode(to: out.appendingPathComponent("dock-nocards.png"), screen: screen, share: 1.0 / 3)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 7.5) { NSApp.terminate(nil) }
    }

    private func settingsShotIfAsked() {
        guard flavor.isDev, let dir = defaults.string(forKey: "settingsshot") else { return }
        settingsWindow.snapshot(to: URL(fileURLWithPath: dir), dark: defaults.bool(forKey: "settingsshotDark")) { NSApp.terminate(nil) }
    }

    /// 只给开发版用：`-listentest <目录> [-listenSeconds 20] [-listenPreview YES]`。
    /// 不录音直接开字幕（和点「实时字幕」一样），N 秒后把字幕、译文、电平写成 listentest.json，字幕窗画成 caption.png，然后退出。
    /// `-listenPreview YES` 只显示预览文字（不连麦克风和网络），用来看双语排版。
    private func listenTestIfAsked() {
        guard flavor.isDev, let dir = defaults.string(forKey: "listentest") else { return }
        let out = URL(fileURLWithPath: dir)
        if defaults.bool(forKey: "listenPreview") {
            togglePreview()
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [self] in
                overlay.snapshot(to: out.appendingPathComponent("caption-preview.png")); NSApp.terminate(nil)
            }
            return
        }
        let secs = max(5, defaults.double(forKey: "listenSeconds").nonZero ?? 20)
        startListening()
        var maxApp = -120.0, maxMic = -120.0
        let probe = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let l = self?.listen else { return }
                maxApp = max(maxApp, l.appLevelDBFS); maxMic = max(maxMic, l.micLevelDBFS)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { [self] in
            probe.invalidate()
            let log = captionLog
            overlay.snapshot(to: out.appendingPathComponent("caption.png"))
            let lines = (log?.snapshot ?? []).map { ["text": $0.0, "translation": $0.1 ?? ""] }
            let res: [String: Any] = ["listening": listen != nil, "recording": recorder.isRecording, "engine": lastEngine,
                                      "translate": TranslationSettings.load().mode, "finals": log?.count ?? 0,
                                      "translations": log?.translationCount ?? 0, "maxAppDBFS": maxApp, "maxMicDBFS": maxMic,
                                      "lines": lines,
                                      "filesInRecordings": (try? FileManager.default.contentsOfDirectory(atPath: recorder.directory.path).count) ?? 0]
            if let d = try? JSONSerialization.data(withJSONObject: res, options: [.prettyPrinted, .sortedKeys]) {
                try? d.write(to: out.appendingPathComponent("listentest.json"))
            }
            stopListening()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { NSApp.terminate(nil) }
        }
    }

    /// 菜单栏「字幕翻译」子菜单（和字幕窗右键「翻译」同一个设置）。
    private func translateMenu() -> NSMenu {
        let m = NSMenu()
        let cur = TranslationSettings.load().mode
        let off = NSMenuItem(title: "不翻译（只显示原文）", action: #selector(pickTranslate(_:)), keyEquivalent: "")
        off.target = self; off.representedObject = "off"; off.state = cur == "off" ? .on : .off
        m.addItem(off)
        m.addItem(.separator())
        for (code, name) in TranslationSettings.languages {
            let i = NSMenuItem(title: "原文 + " + name, action: #selector(pickTranslate(_:)), keyEquivalent: "")
            i.target = self; i.representedObject = code; i.state = cur == code ? .on : .off
            m.addItem(i)
        }
        m.addItem(.separator())
        let eng = TranslationSettings.load().engine
        for e in TranslationSettings.engines {
            let i = NSMenuItem(title: e.name, action: #selector(pickTranslateEngine(_:)), keyEquivalent: "")
            i.target = self; i.representedObject = e.code; i.state = eng == e.code ? .on : .off
            i.toolTip = e.note
            m.addItem(i)
        }
        return m
    }

    @objc private func pickTranslateEngine(_ s: NSMenuItem) {
        defaults.set(s.representedObject as? String ?? "llm", forKey: "captionTranslateEngine")
        translationChanged()
    }

    @objc private func pickTranslate(_ s: NSMenuItem) {
        defaults.set(s.representedObject as? String ?? "off", forKey: "captionTranslate")
        translationChanged()
    }

    @objc private func toggleClock() { defaults.set(!showClock, forKey: "menuBarClock"); refresh() }

    private var lastErrorText: String?

    private func fail(_ title: String, _ detail: String) {
        status.lastError = Date()
        lastErrorText = "\(title)：\(detail)"
        notify(title, detail)
        refresh()
    }

    @objc private func startLive() { start(app: nil, bundle: nil, title: "现场录音", meeting: nil) }

    @objc private func startApp(_ sender: NSMenuItem) {
        guard let app = sender.representedObject as? NSRunningApplication else { return }
        let picked = RunningAppCandidate(
            pid: app.processIdentifier,
            name: app.localizedName ?? "录音",
            bundleID: app.bundleIdentifier ?? "",
            bundleURL: app.bundleURL
        )
        if MeetingAppRanking.isLikelySilentApp(picked) {
            let others = NSWorkspace.shared.runningApplications
                .filter { $0.activationPolicy == .regular && $0.bundleURL != nil && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
                .map { RunningAppCandidate(pid: $0.processIdentifier, name: $0.localizedName ?? "", bundleID: $0.bundleIdentifier ?? "", bundleURL: $0.bundleURL) }
            if let meet = MeetingAppRanking.preferredMeetingApp(from: others) {
                notify("提示：\(picked.name) 通常没有会议声音", "检测到 \(meet.name) 正在运行，若对方无声请改选 \(meet.name)")
            }
        }
        start(app: app.localizedName, bundle: app.bundleURL, title: app.localizedName ?? "录音", meeting: nil)
    }

    /// 2.51：「闲聊不录」。暂停时两路声音都写静音（录音长度、时间轴不变），实时字幕 / 声纹 / 会中助手都收不到声音；
    /// 继续后接着录。停止时这几段记进 meta（paused_spans）。
    @objc private func togglePause() {
        guard recorder.isRecording, let s = recorder.recordingStartedAt else { return }
        let on = pause.toggle(at: Date().timeIntervalSince(s))
        recorder.appGated = on
        recorder.micGated = on || micGate?.muted == true
        companionUI.model.paused = on
        quitLog.notice("pause \(on ? "on" : "off", privacy: .public) total=\(Int(self.pause.total(now: Date().timeIntervalSince(s))), privacy: .public)s")
        let msg = on ? "已暂停录入：这段不录、不出字幕（⌃⌥P 继续）" : "继续录入"
        if overlay.isVisible { overlay.flash(msg) } else { notify(on ? "已暂停录入" : "继续录入", on ? "闲聊不录，⌃⌥P 继续" : "接着录") }
        refresh()
    }

    @objc private func stopClicked() { stop(reason: "手动停止", dismiss: true) }

    /// 2.45：一键录音（⌃⌥R，任何 App 在前台都能按）。在录 → 停；没在录 → 有会议窗口（Teams / 腾讯会议 / 飞书…，
    /// 含被跳过的那场）就录这场会（会议结束自动停），否则录现场（麦克风）。开录后通知一下，免得不确定按没按上。
    @objc private func quickRecord() {
        if recorder.isRecording { stopClicked(); notify("已停止录音", "⌃⌥R 再按一次重新开始"); return }
        if let m = watcher.detectNow() {
            start(app: m.appName, bundle: m.bundleURL, title: m.title, meeting: m)
        } else {
            let running = NSWorkspace.shared.runningApplications
                .filter { $0.activationPolicy == .regular && $0.bundleURL != nil && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
                .map { RunningAppCandidate(pid: $0.processIdentifier, name: $0.localizedName ?? "", bundleID: $0.bundleIdentifier ?? "", bundleURL: $0.bundleURL) }
            let calTitle = CalendarContext.current(appTitle: "")?["title"] as? String
            if let meet = MeetingAppRanking.preferredMeetingApp(from: running, calendarTitle: calTitle) {
                start(app: meet.name, bundle: meet.bundleURL, title: meet.name, meeting: nil)
            } else {
                startLive()
            }
        }
        if recorder.isRecording { notify("开始录音：\(recApp)", "\(recTitle)  ·  再按 ⌃⌥R 停止") }
        refresh()
    }

    @objc private func recordSkipped() {
        if let m = watcher.undoDismiss() { start(app: m.appName, bundle: m.bundleURL, title: m.title, meeting: m) }
        refresh()
    }

    @objc private func toggleAuto() {
        auto.toggle()
        defaults.set(auto, forKey: "autoRecord")
        refresh()
    }

    private var previewing = false
    private var lastEngine = "none"

    @objc private func pickEngine(_ s: NSMenuItem) {
        defaults.set(s.representedObject as? String ?? "azure", forKey: "captionEngine")
        refresh()
    }

    @objc private func togglePreview() {
        guard !recorder.isRecording, listen == nil else { return }
        previewing.toggle()
        if previewing {
            overlay.show()
            overlay.setTitle("字幕预览")
            overlay.setStatus("拖动移动，右键调外观")
            translationChanged()
        } else { overlay.hide() }
        refresh()
    }

    /// 预览文字（开了翻译就连译文一起显示，方便看双语效果）。2.15：滚动窗口——对方 3 句 + 我 1 句 + 一句正在说的。
    private func showPreviewText() {
        let on = TranslationSettings.load().isOn
        let lines: [(Caption.Source, String?, String, String)] = [
            (.remote, "对方 1", "第二阶段计划十二月一号启动。", "Phase two is planned to start on December 1."),
            (.remote, "对方 1", "预算下周和财务一起确认，", "The budget will be confirmed with finance next week,"),
            (.me, nil, "好的，我来跟进安全审批。", "OK, I'll follow up on the security approval."),
            (.remote, "对方 2", "那 Azure 的用量我们周五再对一下？", "Shall we go over the Azure usage again on Friday?"),
        ]
        for (src, sp, text, tr) in lines {
            if let seq = overlay.update(Caption(source: src, text: text, isFinal: true, seconds: 0, speaker: sp)), on {
                overlay.setTranslation(tr, seq: seq, source: src, refined: true)
            }
        }
        overlay.update(Caption(source: .remote, text: "可以，我把上个月的账单", isFinal: false, seconds: 0, speaker: "对方 2"))
        // 2.16：没说完的那句先翻半句（末尾几个词藏着）
        if on { overlay.setPartialTranslation("Sure, I'll pull last", stable: "可以，我把上个月的", source: .remote) }
    }

    /// 2.46：显示浮动字幕条。会中助手开着时不显示（助手左边就是同一份字幕），force = 用户在菜单里明确点了。
    private func showCaptionBar(force: Bool = false) {
        if !force, companionUI.recapVisible { return }
        overlay.show()
    }

    /// 2.10：「实时字幕」随时可开关。录音中 = 字幕听这场会议；没录音 = 只听（系统声音 + 麦克风），不录、不存文件。
    @objc private func toggleCaptions() {
        if recorder.isRecording {
            // 2.24.1：录音中只开关字幕窗，后台识别不停
            captionsOn.toggle()
            manualCaptions = captionsOn && manualCaptions
            if captionsOn {
                showCaptionBar(force: true)        // 菜单里点的：会中助手开着也照样显示
                overlay.setTitle(recTitle)
                translationChanged()
                if captioner == nil { attachCaptions() }
            } else { overlay.hide() }
        } else if listen != nil {
            stopListening()
        } else {
            startListening()
        }
        refresh()
    }

    @objc private func toggleLogin() {
        guard flavor.mayRegisterLoginItem else { notify("开发版不能设为登录时启动", "只有 /Applications 里的正式版可以"); return }
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
            else { try SMAppService.mainApp.register() }
        } catch { notify("登录项设置失败", error.localizedDescription) }
        refresh()
    }

    @objc private func openSettings() { settingsWindow.show() }
    @objc private func openAbout() { settingsWindow.show(tab: .about) }

    @objc private func openFolder() {
        try? FileManager.default.createDirectory(at: recorder.directory, withIntermediateDirectories: true)
        NSWorkspace.shared.open(recorder.directory)
    }

    @objc private func quit() {
        if recorder.isRecording || savingCount > 0 {
            let a = NSAlert()
            a.messageText = recorder.isRecording ? "正在录音，退出吗？" : "录音还在保存，退出吗？"
            a.informativeText = "录音会先停下并保存；没保存完的部分下次打开时会自动补全，不会丢。"
            a.addButton(withTitle: "停止并退出"); a.addButton(withTitle: "取消")
            NSApp.activate(ignoringOtherApps: true)
            guard a.runModal() == .alertFirstButtonReturn else { return }
            if recorder.isRecording { _ = try? recorder.stopCapture(); stopCaptions(save: true, stem: nil) }
        }
        NSApp.terminate(nil)
    }

    // MARK: 2.24 会中笔记 + 问 AI

    /// 录完收走笔记：先写一份原文 `<stem>_notes.json`（整理失败也不丢），面板回到空。
    private func takeNotes(stem: String) -> [MeetingNote] {
        let ns = notes?.all ?? []
        notes = nil
        companionUI.model.recording = false
        if !ns.isEmpty { MeetingNotes.write(MeetingNotes.json(stem: stem, ns), to: recorder.directory.appendingPathComponent("\(stem)_notes.json")) }
        return ns
    }

    private func saveNotesNow() {
        guard let notes, let stem = recorder.currentStem else { return }
        let ns = notes.all
        companionUI.model.notes = ns
        let url = recorder.directory.appendingPathComponent("\(stem)_notes.json")   // 本机录音目录，不是 OneDrive
        DispatchQueue.global(qos: .utility).async { MeetingNotes.write(MeetingNotes.json(stem: stem, ns), to: url) }
    }

    private func addNote(_ text: String) {
        guard recorder.isRecording, let notes, let started = recorder.recordingStartedAt else { return }
        guard notes.add(text, at: Date().timeIntervalSince(started)) != nil else { return }
        saveNotesNow()
        refresh()
    }

    private func deleteNote(_ id: Int) {
        notes?.remove(id)
        saveNotesNow()
        refresh()
    }

    @objc private func openNotes() {
        guard recorder.isRecording else { notify("没在录音", "开始录音后才能记笔记"); return }
        companionUI.show(.notes)
    }

    @objc private func openAsk() {
        companionUI.show(.ask)
        if !recorder.isRecording && companion == nil { notify("没在录音", "开始录音后就能问，不用打开字幕窗") }
    }

    fileprivate func ask(_ q: String, web: Bool = false) {
        guard let c = companion, companionUI.model.asking == nil else { return }
        companionUI.model.asking = q
        let ns = notes?.all ?? []
        Task {
            if web { _ = await c.answer(q, notes: ns, web: true) } else { _ = await c.askQuestion(q, notes: ns) }
            let all = await c.qa
            guard c === companion else { companionUI.model.asking = nil; return }
            companionUI.model.qa = all
            companionUI.model.asking = nil
        }
    }

    // MARK: 2.23 会上标记

    @objc private func markClicked(_ s: NSMenuItem) { mark(MeetingMark.Kind.allCases[s.tag]) }

    private func mark(_ kind: MeetingMark.Kind) {
        guard recorder.isRecording, let marks, let started = recorder.recordingStartedAt else { return }
        let last = captionLog?.lastFinal
        let ctx = last.map { String($0.text.prefix(80)) }
        guard let m = marks.add(MeetingMark(kind: kind, at: Date().timeIntervalSince(started), context: ctx,
                                            afterCaption: last?.seconds)) else { return }
        if overlay.isVisible { overlay.flash("\(kind.symbol) 已标\(kind.rawValue) \(m.stamp)") }
        else { notify("已标\(kind.rawValue)", m.stamp + (ctx.map { " · " + $0 } ?? "")) }
        refresh()
    }

    fileprivate func notify(_ title: String, _ body: String) {
        let t = title.replacingOccurrences(of: "\"", with: "'"), b = body.replacingOccurrences(of: "\"", with: "'")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", "display notification \"\(b)\" with title \"\(flavor.displayName)\" subtitle \"\(t)\""]
        try? p.run()
    }
}

private extension Double {
    var nonZero: Double? { self == 0 ? nil : self }
}
