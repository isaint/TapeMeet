import AppKit
import ApplicationServices
import os.log
import RecorderCore

/// 2.31：会议窗口 + 会中助手一屏两栏（规则见 RecorderCore/SideBySide）。
/// 2.36：「会议模式」——两栏当成一个窗口用：
/// - 开录：会议窗口排左栏（缺省 2/3），助手占右栏，铺满那块屏幕；提问卡片进助手栏顶上，不再浮在会议画面上。
/// - 中间分隔线：拖助手的左边，会议窗口跟着变宽 / 变窄（记住比例，下次照这个排）；会议窗口改宽，助手补满剩下的。
/// - 整体：会议窗口挪走，助手贴着它跟过去；助手被拖离屏幕右边 = 退出会议模式（卡片回到右上角浮窗），菜单「会议和助手一屏两栏」重新排。
/// - 停止录音：会议窗口还是我们排的样子就放回原位。
/// 2.51：缺省改成「我自己摆」（规则见 RecorderCore/DockLayout）：开会自动打开助手，放在会议窗口那块屏幕上，
/// 上次怎么摆就怎么摆（助手 + 会议窗口按屏幕记住），人怎么拖都不抢；会议在别的桌面时只在切过去那一下跟一次。
/// 设置里打开「自动把会议窗口排到左边」才是上面 2.36 的自动两栏。
@MainActor
final class MeetingDock {
    private let log = Logger(subsystem: "aime.recorder", category: "Dock")
    private let companion: CompanionPanel
    private var target: MeetingWindowPicker.Target?
    private var timer: Timer?
    private var meetingFrame: CGRect?          // 会议窗口上次的位置（左上角原点）
    private var placedMeeting: CGRect?         // 我们给会议窗口设的位置
    private var original: (pid: pid_t, frame: CGRect)?
    private var placedPanel: NSRect?           // 我们给助手设的位置（AppKit 坐标）
    private var tries = 0
    private var placedAt: Date?                // 2.36.2：刚排好的几秒内，会议软件没听话（比如 Teams 只改了宽）就再排一次
    private(set) var following = false
    var isActive: Bool { target != nil }
    /// 第一次贴好时回调（刷新「会议进展」）。
    var onDocked: (() -> Void)?
    /// 2.42：跟着会议窗口换桌面的其它浮窗（字幕窗、提问卡片）。
    var companionWindows: () -> [NSWindow] = { [] }
    private var boundToSpace = false
    private var spaceFollow = SpaceFollow()
    /// 2.51「我自己摆」：已经把助手放出来了；上次记下的布局（避免每 0.5 秒写一次）。
    private var shown = false
    private var lastSaved: DockLayout.Saved?
    private var tileOnce = false
    /// 2.56.1：会议软件回到前台时把会中助手也叫到它上面（助手是普通窗口，Teams 铺满屏幕时一点 Teams 就把它盖住，
    /// AIME 是菜单栏程序、⌘Tab 里没有它，人就找不回来了）。切到别的 App 时照旧退到后面。
    private var activateObserver: NSObjectProtocol?
    private var meetingPid: pid_t = 0

    init(companion: CompanionPanel) { self.companion = companion }

    static var enabled: Bool { UserDefaults.standard.object(forKey: "dockAssistant") as? Bool ?? true }
    /// 2.51：自动把会议窗口排到左边、助手贴右边（2.36 的会议模式）。缺省关：我自己摆，AIME 记住。
    static var autoTile: Bool { UserDefaults.standard.object(forKey: "dockAutoTile") as? Bool ?? false }
    static var resizeMeeting: Bool { UserDefaults.standard.object(forKey: "dockResizeMeeting") as? Bool ?? true }
    static var trusted: Bool { AXIsProcessTrusted() }
    /// 2.35：助手占屏幕宽度的比例（缺省 1/3）。
    static var share: Double { UserDefaults.standard.object(forKey: "dockPanelShare") as? Double ?? SideBySide.defaultShare }

    /// 打开系统的辅助功能授权提示（设置页按钮用）。
    static func requestTrust() {
        let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(opts)
    }

    /// 开录：会议窗口可能还没出来，30 秒内每秒找一次。
    func begin(_ t: MeetingWindowPicker.Target) {
        end(restore: false)
        target = t
        tries = 0
        following = true
        shown = false; lastSaved = nil; tileOnce = false
        spaceFollow = SpaceFollow()
        companion.watchTouches()
        meetingPid = t.pid
        watchMeetingActivation()
        timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
    }

    /// 菜单「一屏两栏排好」：重新排一次并恢复跟随。
    func arrangeNow() {
        guard let t = target else { return }
        if timer == nil { begin(t) } else { tries = 0 }
        following = true
        placedPanel = nil
        meetingFrame = nil
        shown = false
        tileOnce = true                 // 2.51：「我自己摆」下也排一次两栏，排好的样子记成这块屏幕的布局
        tick()
    }

    func end(restore: Bool = true) {
        timer?.invalidate(); timer = nil
        if let o = activateObserver { NSWorkspace.shared.notificationCenter.removeObserver(o); activateObserver = nil }
        bindToMeetingSpace(false)
        if restore, let o = original, let placed = placedMeeting, let w = axWindow(pid: o.pid, near: placed),
           let now = frame(of: w), !SideBySide.moved(now, placed, tolerance: 12) {
            set(w, o.frame)
            log.notice("restored meeting window")
        }
        target = nil; meetingFrame = nil; placedMeeting = nil; original = nil; placedPanel = nil; placedAt = nil; following = false
        shown = false; lastSaved = nil; tileOnce = false
        companion.docked = false
    }

    private func stopFollowing(_ why: String) {
        log.notice("\(why, privacy: .public): leave meeting mode")
        following = false
        companion.docked = false
    }

    /// 2.42：会议窗口在哪个桌面（Space），助手、字幕窗、卡片就在哪个桌面。
    /// 以前浮窗是「所有桌面都显示」，会议软件开在桌面 2 时助手还贴在桌面 1 的 Teams 主窗口旁边。
    /// 现在：认出会议窗口后浮窗改成「属于一个桌面」；会议窗口出现在当前桌面（用户切过去了）时把浮窗叫到这个桌面来，
    /// 切到别的桌面浮窗就留在会议那边，不跟着人走。录完恢复成所有桌面都显示。
    private func bindToMeetingSpace(_ on: Bool) {
        guard on || boundToSpace else { return }
        boundToSpace = on
        // 每次都对一遍：助手、卡片是后来才建的窗口
        for w in [companion.assistantWindow].compactMap({ $0 }) + companionWindows() { Self.followSpaces(w, bound: on) }
    }

    static func followSpaces(_ w: NSWindow, bound: Bool) {
        // 2.53.1：会中助手是普通窗口，一直只属于一个桌面（打开时来到眼前的桌面），录完也不改回「所有桌面」
        if w is AssistantPanel { return }
        var b = w.collectionBehavior
        if bound { b.remove(.canJoinAllSpaces); b.insert(.moveToActiveSpace) } else { b.remove(.moveToActiveSpace); b.insert(.canJoinAllSpaces) }
        if b != w.collectionBehavior { w.collectionBehavior = b }
    }

    /// 会议窗口就在眼前的桌面上：不在这个桌面的浮窗叫过来（moveToActiveSpace 时 orderFront 会把窗口挪到当前桌面）。
    /// 2.51：只在「刚切到会议那个桌面」那一下叫一次（SpaceFollow：有冷却、一分钟最多几次），不再每 0.5 秒来回拉；
    /// 人关掉的助手不叫出来；找人框开着时不动（换桌面会把它弄丢）。
    private func followMeetingSpace(_ found: Found?) {
        guard let found else { return }
        bindToMeetingSpace(true)
        guard spaceFollow.shouldFollow(onScreen: found.onScreen) else { return }
        for w in [companion.assistantWindow].compactMap({ $0 }) + companionWindows() where w.isVisible && !w.isOnActiveSpace {
            w.orderOut(nil)
            w.orderFrontRegardless()
            log.notice("moved \(w.title.isEmpty ? "panel" : w.title, privacy: .public) to the meeting's desktop")
        }
    }

    private func watchMeetingActivation() {
        guard activateObserver == nil else { return }
        activateObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] n in
            let app = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            let pid = app?.processIdentifier ?? 0
            let bundle = app?.bundleIdentifier ?? ""
            Task { @MainActor in self?.meetingActivated(pid: pid, bundle: bundle) }
        }
    }

    private func meetingActivated(pid: pid_t, bundle: String) {
        guard let t = target, pid != 0 else { return }
        guard pid == meetingPid || pid == t.pid || (!t.bundleID.isEmpty && bundle == t.bundleID) else { return }
        // 会议软件把自己的窗口排到最前面是异步的：等它排完再把助手放到上面
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, let w = self.companion.assistantWindow, w.isVisible, w.isOnActiveSpace else { return }
            w.orderFrontRegardless()
        }
    }

    private func tick() {
        guard let t = target else { return }
        let found = Self.meetingWindow(for: t)
        if let f = found { meetingPid = f.pid }
        followMeetingSpace(found)
        guard following else { return }
        if !Self.autoTile { arrange(found, appName: t.appName); return }
        // 用户动了助手：拖的是左边（分隔线）→ 会议窗口跟着改宽；整个拖走了 → 退出会议模式
        if let p = placedPanel, let w = companion.assistantWindow, w.isVisible,
           abs(w.frame.minX - p.minX) > 6 || abs(w.frame.minY - p.minY) > 6 || abs(w.frame.width - p.width) > 6 {
            if w.inLiveResize { return }                                     // 拖完再算
            // 2.36.2：不是用户拖的（自动保存的旧位置盖回来、动画中途）→ 放回原位，不当成拖分隔线
            guard companion.userIsTouching else {
                companion.showDocked(frame: p)
                placedPanel = w.frame
                return
            }
            let ph = Self.primaryHeight
            let now = SideBySide.flip(w.frame, primaryHeight: ph)            // 左上角原点
            if let placed = placedMeeting, let o = original, let sc = Self.screen(containing: now),
               let m = SideBySide.divider(panel: now, screen: sc.visible), let ax = axWindow(pid: o.pid, near: meetingFrame ?? placed) {
                set(ax, m)
                placedAt = Date()
                let real = frame(of: ax) ?? m
                placedMeeting = real
                meetingFrame = real
                UserDefaults.standard.set(SideBySide.share(panelWidth: sc.visible.maxX - real.maxX, screen: sc.visible), forKey: "dockPanelShare")
                // 会议软件有最小宽度时按它真实的宽度把助手补齐
                let panel = SideBySide.fill(meeting: real, screen: sc.visible) ?? now
                companion.showDocked(frame: SideBySide.flip(panel, primaryHeight: ph))
                placedPanel = w.frame
                log.notice("divider moved: meeting \(Int(real.width), privacy: .public) | assistant \(Int(panel.width), privacy: .public)")
                return
            }
            stopFollowing("assistant moved by user")
            return
        }
        // 会议窗口在别的桌面上：不贴（以前这时会贴到这个桌面上会议软件的其它窗口，比如 Teams 主窗口）
        guard let win = found, win.onScreen else {
            if found == nil { tries += 1 }     // 在别的桌面上：等用户切过去，不算没找到
            if meetingFrame == nil, tries > 30 { log.notice("no meeting window found"); following = false }
            return
        }
        guard let screen = Self.screen(containing: win.frame) else { return }
        let first = meetingFrame == nil
        // 2.36.2：刚排完 4 秒内会议窗口和我们设的不一样（Teams 会只认一部分）→ 再设一次
        if !first, let placed = placedMeeting, let at = placedAt, Date().timeIntervalSince(at) < 4,
           SideBySide.moved(win.frame, placed, tolerance: 6), let o = original, let ax = axWindow(pid: o.pid, near: win.frame) {
            set(ax, placed)
            meetingFrame = frame(of: ax) ?? placed
            log.notice("meeting window re-tiled \(Int(self.meetingFrame?.width ?? 0), privacy: .public)x\(Int(self.meetingFrame?.height ?? 0), privacy: .public)")
            return
        }
        if !first, let last = meetingFrame, !SideBySide.moved(last, win.frame) { return }
        // 2.36：我们排过的会议窗口被改宽 / 改窄（左边还贴着屏幕）：助手补满右边，仍是一个整体
        if !first, placedMeeting != nil, let panel = SideBySide.fill(meeting: win.frame, screen: screen.visible) {
            meetingFrame = win.frame
            companion.showDocked(frame: SideBySide.flip(panel, primaryHeight: Self.primaryHeight))
            placedPanel = companion.assistantWindow?.frame
            return
        }

        var plan = SideBySide.plan(meeting: win.frame, screen: screen.visible,
                                   canMoveMeeting: first && Self.resizeMeeting && Self.trusted, fullScreen: false, share: Self.share)
        if first, let ax = plan.meeting.flatMap({ _ in axWindow(pid: win.pid, near: win.frame) }) {
            if isFullScreen(ax) {
                plan = SideBySide.plan(meeting: win.frame, screen: screen.visible, canMoveMeeting: false, fullScreen: true, share: Self.share)
            } else if let target = plan.meeting {
                original = (win.pid, win.frame)
                set(ax, target)
                placedMeeting = target
                placedAt = Date()
                meetingFrame = frame(of: ax) ?? target
                log.notice("meeting window tiled left \(Int(target.width), privacy: .public)x\(Int(target.height), privacy: .public)")
            }
        } else {
            if plan.meeting != nil { plan.meeting = nil }
            meetingFrame = win.frame
        }
        // 会议窗口真实落在哪（有的 App 有最小宽度）就贴在哪
        let panelRect = plan.meeting == nil || meetingFrame == nil ? plan.panel
            : SideBySide.follow(meeting: meetingFrame!, screen: screen.visible, width: plan.panel.width)
        let ns = SideBySide.flip(panelRect, primaryHeight: Self.primaryHeight)
        companion.showDocked(frame: ns)
        companion.docked = true
        placedPanel = companion.assistantWindow?.frame ?? ns
        if first { log.notice("assistant docked beside \(t.appName, privacy: .public)"); onDocked?() }
    }

    // MARK: 2.51 我自己摆

    /// 会议窗口第一次出现在眼前：打开助手，照这块屏幕上次的样子摆（会议窗口也挪回上次的位置）；
    /// 之后只记人怎么摆，不抢。菜单「一屏两栏排好」（tileOnce）：排一次两栏，排好的样子也记住。
    private func arrange(_ found: Found?, appName: String) {
        if shown { remember(found); return }
        guard let win = found, win.onScreen else {
            if found == nil { tries += 1 }
            if tries > 60 { log.notice("no meeting window found"); following = false }
            return
        }
        guard let sc = Self.screen(containing: win.frame) else { return }
        let key = DockLayout.key(screen: sc.screen.frame)
        let saved = tileOnce ? nil : DockLayout.load()[key]
        let ax = Self.trusted ? axWindow(pid: win.pid, near: win.frame) : nil
        let full = ax.map { isFullScreen($0) } ?? false
        var meeting = win.frame
        var panel: CGRect
        if tileOnce, !full, ax != nil {
            let plan = SideBySide.plan(meeting: win.frame, screen: sc.visible, canMoveMeeting: true, share: Self.share)
            if let m = plan.meeting, let ax { set(ax, m); meeting = frame(of: ax) ?? m; placedMeeting = meeting }
            panel = plan.meeting == nil ? plan.panel : (SideBySide.fill(meeting: meeting, screen: sc.visible) ?? plan.panel)
        } else {
            // 2.54.1：不再自动把会议窗口挪回上次的位置——会议软件的窗口（大小、全屏、最小化）完全归人管，
            // AIME 只摆自己的助手。要排两栏用菜单「一屏两栏排好」（只在点的那一下动一次会议窗口）。
            panel = DockLayout.panel(saved: saved?.panel, meeting: full ? sc.visible : meeting, screen: sc.visible, share: Self.share)
        }
        tileOnce = false
        companion.showDocked(frame: SideBySide.flip(panel, primaryHeight: Self.primaryHeight))
        companion.docked = true                 // 提问卡片进助手顶上，不浮在会议画面上
        placedPanel = companion.assistantWindow?.frame
        meetingFrame = meeting
        shown = true
        lastSaved = DockLayout.Saved(panel: panel, meeting: full ? nil : meeting)
        if placedMeeting != nil { DockLayout.save(lastSaved!, for: key) }
        log.notice("assistant opened beside \(appName, privacy: .public) (\(saved == nil ? "default" : "your layout", privacy: .public))")
        onDocked?()
    }

    /// 人摆好了（助手 / 会议窗口挪了、改了大小）：按助手所在的屏幕记下来，下次开会照着摆。拖到一半不记。
    private func remember(_ found: Found?) {
        guard let w = companion.assistantWindow, w.isVisible, w.isOnActiveSpace, !w.inLiveResize,
              NSEvent.pressedMouseButtons & 1 == 0 else { return }
        let ph = Self.primaryHeight
        let panel = SideBySide.flip(w.frame, primaryHeight: ph)
        guard let sc = Self.screen(containing: panel) else { return }
        var meeting = lastSaved?.meeting
        if let f = found, f.onScreen {
            meeting = Self.screen(containing: f.frame)?.screen == sc.screen ? f.frame : nil
            meetingFrame = f.frame
        }
        let now = DockLayout.Saved(panel: panel, meeting: meeting)
        guard let last = lastSaved else { lastSaved = now; return }
        // 会议窗口自己变了（Teams 共享屏幕时会缩放、开关侧栏）不当成人摆的：要么人动了助手，要么会议软件在前台（人在摆它）
        let meetingFront = NSWorkspace.shared.frontmostApplication?.processIdentifier == found?.pid
        guard companion.lastTouch.map({ Date().timeIntervalSince($0) < 5 }) == true || meetingFront else { return }
        let changed = SideBySide.moved(last.panel, now.panel, tolerance: 6)
            || (now.meeting != nil && (last.meeting.map { SideBySide.moved($0, now.meeting!, tolerance: 6) } ?? true))
        guard changed else { return }
        lastSaved = now
        DockLayout.save(now, for: DockLayout.key(screen: sc.screen.frame))
        log.notice("remembered your layout: assistant \(Int(panel.width), privacy: .public)x\(Int(panel.height), privacy: .public)")
    }

    // MARK: 找窗口

    private struct Found { let pid: pid_t; let frame: CGRect; let onScreen: Bool }

    /// 用和「看屏幕」同一套挑法：会议标题 > 普通 > 空闲页签，在屏幕上的、大的优先。
    private static func meetingWindow(for t: MeetingWindowPicker.Target) -> Found? {
        // 2.42：所有桌面上的窗口都看（会议窗口可能在别的桌面），会议标题优先于「在不在当前屏幕上」
        guard let list = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return nil }
        let me = ProcessInfo.processInfo.processIdentifier
        var bundles: [pid_t: String] = [:]
        var frames: [UInt32: CGRect] = [:]
        var all: [MeetingWindowPicker.Candidate] = []
        for w in list {
            guard let pid = w[kCGWindowOwnerPID as String] as? pid_t, pid != me,
                  let id = w[kCGWindowNumber as String] as? UInt32,
                  let b = w[kCGWindowBounds as String] as? [String: Any],
                  let r = CGRect(dictionaryRepresentation: b as CFDictionary) else { continue }
            let onScreen = w[kCGWindowIsOnscreen as String] as? Bool ?? false
            // 关掉 / 最小化的窗口不在屏幕上、alpha 为 0 的是隐藏窗口：只有会议标题的才算
            if (w[kCGWindowAlpha as String] as? Double ?? 1) <= 0 { continue }
            let bundle = bundles[pid] ?? (NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? "")
            bundles[pid] = bundle
            frames[id] = r
            all.append(.init(id: id, pid: pid, bundleID: bundle, owner: w[kCGWindowOwnerName as String] as? String ?? "",
                             title: w[kCGWindowName as String] as? String ?? "", width: r.width, height: r.height,
                             onScreen: onScreen, layer: w[kCGWindowLayer as String] as? Int ?? 0))
        }
        // 不在屏幕上的窗口只认会议标题的（别的桌面上的会议窗口）；其余照旧只看屏幕上的
        let usable = all.filter { $0.onScreen || MeetingWindowPicker.isMeetingWindow($0, for: t) }
        guard let best = MeetingWindowPicker.pick(usable, for: t), let r = frames[best.id] else { return nil }
        return Found(pid: best.pid, frame: r, onScreen: best.onScreen)
    }

    static var primaryHeight: CGFloat { NSScreen.screens.first?.frame.height ?? 900 }

    /// 会议窗口中心所在的屏幕，可用区域换成左上角原点。
    private static func screen(containing r: CGRect) -> (screen: NSScreen, visible: CGRect)? {
        let center = NSPoint(x: r.midX, y: primaryHeight - r.midY)
        guard let s = NSScreen.screens.first(where: { $0.frame.contains(center) }) ?? NSScreen.main else { return nil }
        return (s, SideBySide.flip(s.visibleFrame, primaryHeight: primaryHeight))
    }

    // MARK: 辅助功能

    /// 这个进程里和 CG 窗口位置对得上的 AX 窗口（对不上就用主窗口）。
    private func axWindow(pid: pid_t, near r: CGRect) -> AXUIElement? {
        guard Self.trusted else { return nil }
        let app = AXUIElementCreateApplication(pid)
        var v: CFTypeRef?
        if AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &v) == .success, let ws = v as? [AXUIElement] {
            if let hit = ws.first(where: { frame(of: $0).map { !SideBySide.moved($0, r, tolerance: 8) } ?? false }) { return hit }
        }
        if AXUIElementCopyAttributeValue(app, kAXMainWindowAttribute as CFString, &v) == .success, let w = v {
            return (w as! AXUIElement)
        }
        return nil
    }

    private func frame(of w: AXUIElement) -> CGRect? {
        var p: CFTypeRef?, s: CFTypeRef?
        guard AXUIElementCopyAttributeValue(w, kAXPositionAttribute as CFString, &p) == .success,
              AXUIElementCopyAttributeValue(w, kAXSizeAttribute as CFString, &s) == .success else { return nil }
        var pt = CGPoint.zero, sz = CGSize.zero
        AXValueGetValue(p as! AXValue, .cgPoint, &pt)
        AXValueGetValue(s as! AXValue, .cgSize, &sz)
        return CGRect(origin: pt, size: sz)
    }

    private func isMinimized(_ w: AXUIElement) -> Bool {
        var v: CFTypeRef?
        return AXUIElementCopyAttributeValue(w, kAXMinimizedAttribute as CFString, &v) == .success && (v as? Bool) == true
    }

    private func isFullScreen(_ w: AXUIElement) -> Bool {
        var v: CFTypeRef?
        return AXUIElementCopyAttributeValue(w, "AXFullScreen" as CFString, &v) == .success && (v as? Bool) == true
    }

    /// 改会议软件窗口的唯一入口。2.54.1：全屏 / 最小化的窗口一律不碰；每次改都记日志（Console：Dock），
    /// 「是不是 AIME 动了我的 Teams」一查便知。
    private func set(_ w: AXUIElement, _ r: CGRect) {
        if isFullScreen(w) || isMinimized(w) { log.notice("skip moving meeting window: full screen / minimized"); return }
        log.notice("move meeting window -> \(Int(r.width), privacy: .public)x\(Int(r.height), privacy: .public)")
        var pt = r.origin, sz = r.size
        if let p = AXValueCreate(.cgPoint, &pt) { AXUIElementSetAttributeValue(w, kAXPositionAttribute as CFString, p) }
        if let s = AXValueCreate(.cgSize, &sz) { AXUIElementSetAttributeValue(w, kAXSizeAttribute as CFString, s) }
        if let p = AXValueCreate(.cgPoint, &pt) { AXUIElementSetAttributeValue(w, kAXPositionAttribute as CFString, p) }  // 先缩再挪，跨屏时再对一次
    }
}
