import AppKit
import CoreImage
import CoreMedia
import os.log
import RecorderCore
import ScreenCaptureKit

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "ScreenWatch")

/// 2.19：「看共享屏幕」。每秒取一帧交给 ScreenSession。
/// 2.20：录音时自动找正在录的会议软件的会议窗口（MeetingWindowPicker），找不到就每 5 秒再找；
/// 之后每 10 秒看一眼，会议窗口换了（关了、从大厅进了会议、开了单独的共享窗口）就跟过去。
/// 系统选择窗（SCContentSharingPicker）留着：只听不录、现场录音，或用户想换一个窗口时用。
/// 窗口最小化或切到别的桌面时没有画面，状态里提示；画面回来后接着截。
/// 2.20.2：每 2 秒看一眼会议窗口能不能看到（最小化 / ⌘H 隐藏 / Teams、飞书被完全挡住或整个拖出屏幕），
/// 看不到就发系统通知、这段时间记成「没看到屏幕」，不把冻住的旧画面当成同一页。见 WindowVisibility。
final class ScreenWatch: NSObject, SCContentSharingPickerObserver, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    /// 状态变化（主线程）：文字 + 是否在截。
    var onStatus: (String, Bool) -> Void = { _, _ in }
    /// 用户在选择窗里取消、或者截屏被系统停掉（主线程）。
    var onEnded: () -> Void = {}
    /// 2.20.2：会议窗口看不到了（主线程），给系统通知用。
    var onBlind: (ScreenBlindReason) -> Void = { _ in }
    /// 录屏 TCC 权限被拒绝（主线程），供会中助手展示「打开录屏权限设置」入口。
    var onPermissionDenied: () -> Void = {}

    let session: ScreenSession
    private let started: Date
    private let hint: String
    private let lock = NSLock()
    private var stream: SCStream?
    private var busy = false                      // 上一帧还在 OCR：这帧丢掉
    private var lastFrame = Date.distantPast      // 最近一帧有画面（complete / idle）的时间
    private var lastStatus: SCFrameStatus = .complete
    private var paused = false
    private var permissionDenied = false
    private var source = ""
    private var watchdog: Timer?
    private var stopped = false
    private let queue = DispatchQueue(label: "aimeetings.screen.frames", qos: .utility)
    /// 2.20 自动模式：在找哪个 App 的窗口、现在看的是哪个窗口。用户在选择窗里自己选了就不再自动换。
    private var target: MeetingWindowPicker.Target?
    private var current: MeetingWindowPicker.Candidate?
    private var searchTimer: Timer?
    private var searching = false
    private var ticks = 0
    private var pickerUsed = false
    /// 2.20.2：在看的那个窗口（选择窗选了整个 App / 屏幕时为 nil，不查挡没挡住）。
    private var watched: (id: CGWindowID, pid: pid_t, throttles: Bool)?
    private var blind: ScreenBlindReason?             // lock 保护
    // 以下只在主线程用
    private var pending: (ScreenBlindReason?, Int) = (nil, 0)
    private var noticed: [ScreenBlindReason: Date] = [:]
    private let ci = CIContext(options: [.useSoftwareRenderer: false])

    /// hint：选择窗弹出时提示用户选哪个（正在录的 App）。
    init(session: ScreenSession, started: Date, hint: String) {
        self.session = session
        self.started = started
        self.hint = hint
    }

    var isWatching: Bool { lock.lock(); defer { lock.unlock() }; return stream != nil }
    var isPermissionDenied: Bool { lock.lock(); defer { lock.unlock() }; return permissionDenied }

    // MARK: 选择窗

    /// 弹出系统选择窗。只能选一个窗口 / 一个 App / 一块屏幕；不列 Lite 自己。
    func pick() {
        lock.lock(); target = nil; pickerUsed = true; lock.unlock()
        searchTimer?.invalidate(); searchTimer = nil
        let picker = SCContentSharingPicker.shared
        var cfg = SCContentSharingPickerConfiguration()
        cfg.allowedPickerModes = [.singleWindow, .singleApplication, .singleDisplay]
        if let me = Bundle.main.bundleIdentifier { cfg.excludedBundleIDs = [me] }
        cfg.allowsChangingSelectedContent = true
        picker.defaultConfiguration = cfg
        picker.maximumStreamCount = 1
        picker.add(self)
        picker.isActive = true
        lock.lock(); let s = stream; lock.unlock()
        if let s { picker.present(for: s, using: .window) } else { picker.present(using: .window) }
        status("在弹出的选择窗里点会议窗口" + (hint.isEmpty ? "" : "（\(hint)）"), false)
    }

    func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
        logger.info("picker cancelled")
        if !isWatching { DispatchQueue.main.async { self.stop(); self.onEnded() } }
    }

    func contentSharingPickerStartDidFailWithError(_ error: Error) {
        logger.error("picker failed: \(error.localizedDescription, privacy: .public)")
        status("选择窗打不开：\(error.localizedDescription)", false)
        DispatchQueue.main.async { self.stop(); self.onEnded() }
    }

    func contentSharingPicker(_ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?) {
        lock.lock(); target = nil; current = nil; lock.unlock()
        var w: (CGWindowID, pid_t, Bool)?
        if #available(macOS 15.2, *), let win = filter.includedWindows.first, let app = win.owningApplication {
            w = (win.windowID, app.processID, WindowVisibility.throttlesWhenCovered(bundleID: app.bundleIdentifier))
        }
        DispatchQueue.main.async { self.watched = w.map { (id: $0.0, pid: $0.1, throttles: $0.2) } }
        begin(filter, name: Self.describe(filter))
    }

    // MARK: 2.20 自动找会议窗口

    /// 开始自动看 target 这个 App 的会议窗口。马上找一次，找不到就每 5 秒再找（会议窗口可能还没开）。
    /// found：第一次找的结果（主线程），给手动点「看屏幕」时决定要不要退回选择窗。
    func watchApp(_ t: MeetingWindowPicker.Target, found: @escaping @MainActor (Bool) -> Void = { _ in }) {
        locked { target = t; permissionDenied = false }
        if !CGPreflightScreenCaptureAccess() {
            // 首次触发时向系统登记录屏权限条目，并让后续 SCShareableContent 明确返回权限状态
            _ = CGRequestScreenCaptureAccess()
        }
        status("在找 \(t.appName) 的会议窗口…", false)
        Task { [weak self] in
            let ok = await self?.retarget() ?? false
            await MainActor.run { [weak self] in
                found(ok)
                guard let self, !ok, self.locked({ self.target != nil && !self.stopped && !self.permissionDenied }) else { return }
                self.status("还没看到 \(t.appName) 的会议窗口，开了会会自动接上", false)
                self.searchTimer?.invalidate()
                self.searchTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
                    Task { [weak self] in
                        guard let self, await self.retarget() else { return }
                        await MainActor.run { [weak self] in self?.searchTimer?.invalidate(); self?.searchTimer = nil }
                    }
                }
            }
        }
    }

    private func markPermissionDenied() {
        locked { permissionDenied = true }
        DispatchQueue.main.async {
            self.searchTimer?.invalidate()
            self.searchTimer = nil
            self.onPermissionDenied()
            if Date().timeIntervalSince(self.noticed[.permissionDenied] ?? .distantPast) > 180 {
                self.noticed[.permissionDenied] = Date()
                self.onBlind(.permissionDenied)
            }
        }
        status(ScreenBlindReason.permissionDenied.status, false)
    }

    private func locked<T>(_ f: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return f() }

    /// 找一次：没在看就开始看；在看的窗口没了、或出现明显更像会议的窗口就换过去。返回现在有没有在看。
    @discardableResult
    func retarget() async -> Bool {
        let (t, cur) = locked { () -> (MeetingWindowPicker.Target?, MeetingWindowPicker.Candidate?) in
            guard let t = target, !stopped, !searching else { return (nil, nil) }
            searching = true
            return (t, current)
        }
        guard let t else { return isWatching }
        defer { locked { searching = false } }
        let content: SCShareableContent
        do { content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: false) } catch {
            logger.error("shareable content: \(error.localizedDescription, privacy: .public)")
            if ScreenCaptureErrorClassifier.isPermissionDenied(error) || !CGPreflightScreenCaptureAccess() {
                markPermissionDenied()
            }
            return isWatching
        }
        let me = ProcessInfo.processInfo.processIdentifier
        var byID: [UInt32: SCWindow] = [:]
        var all: [MeetingWindowPicker.Candidate] = []
        for w in content.windows {
            guard let app = w.owningApplication, app.processID != me else { continue }
            byID[w.windowID] = w
            all.append(.init(id: w.windowID, pid: app.processID, bundleID: app.bundleIdentifier, owner: app.applicationName,
                             title: w.title ?? "", width: w.frame.width, height: w.frame.height, onScreen: w.isOnScreen, layer: w.windowLayer))
        }
        let best = MeetingWindowPicker.pick(all, for: t)
        let live = isWatching
        guard MeetingWindowPicker.shouldSwitch(from: live ? cur : nil, to: best, all: all, target: t),
              let best, let win = byID[best.id] else { return live }
        guard locked({ () -> Bool in guard target != nil else { return false }; current = best; return true }) else { return live }
        let title = best.title.trimmingCharacters(in: .whitespaces)
        let name = [best.owner, title.isEmpty ? nil : String(title.prefix(30))].compactMap { $0 }.joined(separator: " · ")
        logger.info("auto window \(best.id) \(name, privacy: .public)")
        let w = (id: CGWindowID(best.id), pid: best.pid, throttles: WindowVisibility.throttlesWhenCovered(bundleID: best.bundleID))
        await MainActor.run { self.watched = w }
        begin(SCContentFilter(desktopIndependentWindow: win), name: name)
        return true
    }

    /// 用这个画面开始截（已经在截就换过去）。
    private func begin(_ filter: SCContentFilter, name: String) {
        lock.lock(); source = name; let existing = self.stream; let done = stopped; lock.unlock()
        guard !done else { return }
        if let existing {
            existing.updateContentFilter(filter) { [weak self] err in
                if let err { logger.error("update filter: \(err.localizedDescription, privacy: .public)") }
                self?.status("在看：\(name)", true)
            }
            Task { try? await existing.updateConfiguration(Self.config(for: filter)) }
            return
        }
        let s = SCStream(filter: filter, configuration: Self.config(for: filter), delegate: self)
        do {
            try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        } catch {
            status("截不了屏幕：\(error.localizedDescription)", false); return
        }
        lock.lock(); self.stream = s; lastFrame = Date(); lock.unlock()
        s.startCapture { [weak self] err in
            guard let self else { return }
            if let err {
                logger.error("start capture: \(err.localizedDescription, privacy: .public)")
                self.lock.lock(); self.stream = nil; self.lock.unlock()
                if ScreenCaptureErrorClassifier.isPermissionDenied(err) || !CGPreflightScreenCaptureAccess() {
                    self.markPermissionDenied()
                } else {
                    self.status("截不了屏幕：\(err.localizedDescription)", false)
                }
                DispatchQueue.main.async { self.onEnded() }
                return
            }
            logger.info("watching \(name, privacy: .public)")
            self.status("在看：\(name)", true)
            DispatchQueue.main.async { self.startWatchdog() }
        }
    }

    /// 约每秒一帧；不要鼠标；按窗口实际像素截，长边不超过 2560。
    static func config(for filter: SCContentFilter) -> SCStreamConfiguration {
        let c = SCStreamConfiguration()
        c.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        c.queueDepth = 3
        c.showsCursor = false
        c.pixelFormat = kCVPixelFormatType_32BGRA
        c.scalesToFit = true
        c.preservesAspectRatio = true
        c.ignoreShadowsSingleWindow = true
        let scale = CGFloat(filter.pointPixelScale)
        var w = filter.contentRect.width * scale, h = filter.contentRect.height * scale
        if w < 16 || h < 16 { w = 1920; h = 1080 }
        let k = min(1, 3200 / max(w, h))          // 2.20.1：留够像素，裁到共享内容后还清楚
        c.width = max(2, Int(w * k) & ~1)
        c.height = max(2, Int(h * k) & ~1)
        return c
    }

    static func describe(_ f: SCContentFilter) -> String {
        if #available(macOS 15.2, *) {
            if let w = f.includedWindows.first {
                let app = w.owningApplication?.applicationName ?? ""
                let t = (w.title ?? "").trimmingCharacters(in: .whitespaces)
                return [app, t.isEmpty ? nil : String(t.prefix(30))].compactMap { $0 }.joined(separator: " · ")
            }
            if let a = f.includedApplications.first { return a.applicationName }
            if !f.includedDisplays.isEmpty { return "整块屏幕" }
        }
        switch f.style {
        case .window: return "一个窗口"
        case .application: return "一个 App"
        case .display: return "整块屏幕"
        default: return "选中的画面"
        }
    }

    // MARK: 帧

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen else { return }
        let at = Date().timeIntervalSince(started)
        let st = Self.frameStatus(sb)
        lock.lock(); lastStatus = st; lock.unlock()
        switch st {
        case .complete:
            guard let pb = sb.imageBuffer else { return }
            lock.lock()
            lastFrame = Date()
            let skip = busy
            if !skip { busy = true }
            let wasPaused = paused; paused = false
            lock.unlock()
            if wasPaused { resumed() }
            guard !skip else { return }
            let ci = CIImage(cvPixelBuffer: pb)
            let img = self.ci.createCGImage(ci, from: ci.extent)
            guard let img else { lock.lock(); busy = false; lock.unlock(); return }
            let s = session
            Task { [weak self] in
                await s.frame(img, at: at)
                self?.done()
            }
        case .idle:
            lock.lock(); lastFrame = Date(); let wasPaused = paused; paused = false; lock.unlock()
            if wasPaused { resumed() }
        case .blank, .suspended, .stopped:
            pause()
        default: break
        }
    }

    /// 系统不一定每秒都送 idle 帧：自己每秒按「画面没变」算一次，静止时间才会累计；超过 10 秒一帧没有 = 窗口看不见了。
    private func startWatchdog() {
        watchdog?.invalidate()
        watchdog = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
        watchdog?.tolerance = 0.3
    }

    private func tick() {
        lock.lock()
        let gap = Date().timeIntervalSince(lastFrame), st = lastStatus, isBusy = busy, live = stream != nil, auto = target != nil
        ticks += 1; let n = ticks
        lock.unlock()
        guard live else { return }
        if n % 2 == 0 { checkVisible() }
        // 2.20：自动模式每 10 秒看一眼会议窗口有没有换（画面停了 10 秒以上时也马上找）。
        if auto, n % 10 == 0 || (gap > 10 && n % 3 == 0) { Task { [weak self] in await self?.retarget() } }
        if gap > 10 { pause(); return }
        guard locked({ blind == nil }) else { return }
        guard !isBusy, gap >= 0.9, st == .complete || st == .idle else { return }
        let at = Date().timeIntervalSince(started), s = session
        lock.lock(); busy = true; lock.unlock()
        Task { [weak self] in
            await s.idle(at: at)
            self?.done()
        }
    }

    private func done() { lock.lock(); busy = false; lock.unlock() }

    private func pause() {
        lock.lock(); let was = paused; paused = true; lock.unlock()
        if !was, locked({ blind == nil }) { status("暂停：会议窗口最小化了，或在别的桌面（切回来就接着看）", true) }
    }

    private func resumed() {
        lock.lock(); let name = source; lock.unlock()
        guard locked({ blind == nil }) else { return }
        status("在看：\(name)", true)
    }

    // MARK: 2.20.2 看不看得到

    /// 主线程。连续两次（约 4 秒）结果一样才算数，免得切窗口时一闪就报。
    private func checkVisible() {
        guard let w = watched else { return }
        let gap = locked { Date().timeIntervalSince(lastFrame) }
        let now = Self.visibility(of: w.id, pid: w.pid, throttles: w.throttles, frameGap: gap)
        if pending.0 == now { pending.1 += 1 } else { pending = (now, 1) }
        guard pending.1 >= 2, now != locked({ blind }) else { return }
        let at = Date().timeIntervalSince(started), s = session
        locked { blind = now }
        if let r = now {
            logger.info("blind: \(r.rawValue, privacy: .public)")
            Task { await s.blind(r, at: at - 4) }
            status(r.status, true)
            // 同一种情况 3 分钟内只通知一次（来回切窗口时不刷屏）。
            if Date().timeIntervalSince(noticed[r] ?? .distantPast) > 180 { noticed[r] = Date(); onBlind(r) }
        } else {
            logger.info("visible again")
            Task { await s.seen(at: at - 4) }
            lock.lock(); let name = source; paused = false; lock.unlock()
            status("在看：\(name)", true)
        }
    }

    /// 看得到返回 nil。帧停了 = 最小化 / 隐藏 / 别的桌面；帧在来时只对会停刷新的 App 查挡没挡住。
    static func visibility(of id: CGWindowID, pid: pid_t, throttles: Bool, frameGap: Double) -> ScreenBlindReason? {
        let hidden = NSRunningApplication(processIdentifier: pid)?.isHidden ?? false
        guard throttles, !hidden, frameGap <= 10,
              let me = (CGWindowListCopyWindowInfo([.optionIncludingWindow], id) as? [[String: Any]])?.first,
              me[kCGWindowIsOnscreen as String] as? Bool == true, let frame = rect(me) else {
            return WindowVisibility.assess(frameGap: frameGap, appHidden: hidden, cgOnScreen: false, inScreen: 1, visible: 1, throttles: throttles)
        }
        // 只有在当前桌面上（IsOnscreen）时几何才可信：在别的桌面 / 全屏 Space 时「上面的窗口」是当前桌面的，会误报挡住。
        // 在它上面的普通窗口（不算菜单栏、Dock、悬浮小窗这些 layer ≠ 0 的，也不算半透明的）。
        let above = (CGWindowListCopyWindowInfo([.optionOnScreenAboveWindow, .excludeDesktopElements], id) as? [[String: Any]] ?? [])
            .filter { ($0[kCGWindowLayer as String] as? Int ?? 0) == 0 && ($0[kCGWindowAlpha as String] as? Double ?? 1) > 0.5 }
            .compactMap(rect)
        var n: UInt32 = 0
        CGGetActiveDisplayList(0, nil, &n)
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(n))
        CGGetActiveDisplayList(n, &ids, &n)
        let screens = ids.prefix(Int(n)).map(CGDisplayBounds)
        let f = WindowVisibility.fractions(frame, above: above, screens: screens)
        return WindowVisibility.assess(frameGap: frameGap, appHidden: false, cgOnScreen: true, inScreen: f.inScreen, visible: f.visible, throttles: true)
    }

    private static func rect(_ w: [String: Any]) -> CGRect? {
        guard let b = w[kCGWindowBounds as String] as? NSDictionary else { return nil }
        return CGRect(dictionaryRepresentation: b as CFDictionary)
    }

    static func frameStatus(_ sb: CMSampleBuffer) -> SCFrameStatus {
        guard let arr = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let raw = arr.first?[.status] as? Int, let s = SCFrameStatus(rawValue: raw) else { return .complete }
        return s
    }

    // MARK: 结束

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        let code = (error as NSError).code
        logger.info("stream stopped: \(code) \(error.localizedDescription, privacy: .public)")
        lock.lock(); self.stream = nil; let t = target; current = nil; let done = stopped; lock.unlock()
        if ScreenCaptureErrorClassifier.isPermissionDenied(error) || !CGPreflightScreenCaptureAccess() {
            markPermissionDenied()
            DispatchQueue.main.async { self.stop(); self.onEnded() }
            return
        }
        // 2.20 自动模式：会议窗口关了（比如从大厅进了会议、会议结束）不算停，接着找。
        if let t, code != -3817, !done {
            DispatchQueue.main.async { self.watchApp(t) }
            return
        }
        // -3817：用户在菜单栏的录屏图标里点了停止。
        status(code == -3817 ? "已停止看屏幕" : "截屏中断：\(error.localizedDescription)", false)
        DispatchQueue.main.async { self.stop(); self.onEnded() }
    }

    /// 停止截屏，放开选择窗（可重复调用）。
    func stop() {
        lock.lock(); let s = stream; stream = nil; let done = stopped; stopped = true; lock.unlock()
        watchdog?.invalidate(); watchdog = nil
        searchTimer?.invalidate(); searchTimer = nil
        s?.stopCapture { _ in }
        lock.lock(); let used = pickerUsed; target = nil; lock.unlock()
        guard !done, used else { return }
        let picker = SCContentSharingPicker.shared
        picker.remove(self)
        picker.isActive = false
    }

    private func status(_ s: String, _ on: Bool) {
        DispatchQueue.main.async { self.onStatus(s, on) }
    }
}
