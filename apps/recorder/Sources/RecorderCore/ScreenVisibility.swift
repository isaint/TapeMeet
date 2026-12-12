import CoreGraphics
import Foundation

/// 2.20.2：会议窗口现在「看得到」吗。实测（macOS 27，ScreenCaptureKit 截单个窗口）：
/// - 最小化、⌘H 隐藏、在别的桌面：系统一帧都不给（-3811）。
/// - 被别的窗口盖住、拖到屏幕外：原生窗口照样能截。
/// - Chromium 内核（Teams 的 WebView2、飞书、Chrome / Edge 里开的会）**完全**被盖住时自己停止刷新，截到的一直是盖住前那一帧；
///   露出 30 像素一条就照常刷新。所以只对这类 App 把「完全盖住 / 整个拖出屏幕」当成看不到。
public enum ScreenBlindReason: String, Codable, Sendable, Equatable {
    case minimized          // 最小化，或在别的桌面（系统分不出来）
    case hidden             // ⌘H 隐藏了整个 App
    case covered            // 完全被别的窗口挡住（只对会停刷新的 App）
    case offscreen          // 整个拖出了屏幕（只对会停刷新的 App）
    case permissionDenied   // 未授予 macOS 屏幕录制（TCC）权限

    /// 字幕板上的状态。
    public var status: String {
        switch self {
        case .minimized: return "看不到：会议窗口最小化了，或在别的桌面（缩小放一边就行，别最小化）"
        case .hidden: return "看不到：会议软件被隐藏了（⌘H）"
        case .covered: return "看不到：会议窗口被完全挡住，画面不更新（露出一角就行）"
        case .offscreen: return "看不到：会议窗口拖出了屏幕，画面不更新（留一角在屏幕里）"
        case .permissionDenied: return "未授予屏幕录制权限：请在系统设置 → 隐私与安全性 → 录屏与系统录音中开启 \(BuildFlavor.current.displayName)"
        }
    }

    /// 系统通知（标题，正文）。
    public var notice: (String, String) {
        switch self {
        case .minimized: return ("会议窗口最小化了，看不到共享屏幕", "缩小窗口放到一边或副屏就行，别最小化。恢复后会自动接着看。")
        case .hidden: return ("会议软件被隐藏了，看不到共享屏幕", "⌘H 隐藏后系统不给画面。缩小窗口放一边就行。")
        case .covered: return ("会议窗口被完全挡住了", "Teams / 飞书被完全挡住时画面不更新，翻页会漏。让它露出一角就行。")
        case .offscreen: return ("会议窗口拖出了屏幕", "整个拖出屏幕后画面不更新，翻页会漏。留一角在屏幕里就行。")
        case .permissionDenied: return ("未授予屏幕录制权限", "请在系统设置 → 隐私与安全性 → 录屏与系统录音中允许 \(BuildFlavor.current.displayName)，然后点「重试」看共享屏幕。")
        }
    }

    /// 字幕记录里那一段的说明。
    public var note: String {
        switch self {
        case .minimized: return "会议窗口最小化了或在别的桌面"
        case .hidden: return "会议软件被隐藏了"
        case .covered: return "会议窗口被完全挡住"
        case .offscreen: return "会议窗口拖出了屏幕"
        case .permissionDenied: return "未授予屏幕录制权限"
        }
    }
}

/// 区分 macOS ScreenCaptureKit 录屏 TCC 权限拒绝与普通窗口不可见错误。
public enum ScreenCaptureErrorClassifier {
    /// macOS 系统设置「隐私与安全性 → 录屏与系统录音」深链。
    public static let privacySettingsURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!

    /// 判断错误是否为 macOS 屏幕录制 TCC 权限拒绝（`SCStreamError.userDeclined == -3801` 等）。
    public static func isPermissionDenied(_ error: Error) -> Bool {
        let ns = error as NSError
        if ns.code == -3801 && ns.domain.localizedCaseInsensitiveContains("ScreenCaptureKit") {
            return true
        }
        if ns.code == -3801 && ns.domain == "com.apple.ScreenCaptureKit.SCStreamErrorDomain" {
            return true
        }
        let msg = ns.localizedDescription.lowercased()
        let hints = ["declined", "tcc", "screen recording", "not permitted", "permission", "拒绝", "权限"]
        return hints.contains { msg.contains($0) }
    }
}

/// 一段没看到共享屏幕的时间（距会议开始的秒数）。
public struct ScreenGap: Codable, Sendable, Equatable {
    public var at: Double
    public var end: Double?
    public var reason: ScreenBlindReason

    public init(at: Double, end: Double? = nil, reason: ScreenBlindReason) {
        self.at = at; self.end = end; self.reason = reason
    }

    public var duration: Double? { end.map { max(0, $0 - at) } }
}

public enum WindowVisibility {
    /// 窗口挡住后会停止刷新的 App（Chromium / WebView2 内核）。
    public static func throttlesWhenCovered(bundleID: String) -> Bool {
        let b = bundleID.lowercased()
        return ["com.microsoft.teams", "com.electron.lark", "com.bytedance.", "com.larksuite.", "com.google.chrome",
                "com.microsoft.edgemac", "com.tinyspeck.slackmacgap", "com.brave.browser", "company.thebrowser.browser"]
            .contains { b.hasPrefix($0) }
    }

    /// target 有多少比例在屏幕里（inScreen）、又有多少比例真正露在外面（visible：在屏幕里且没被 above 里的窗口盖住）。
    /// 坐标都用 CG 的全局坐标（左上角原点），按 grid × grid 个点取样。
    public static func fractions(_ target: CGRect, above: [CGRect], screens: [CGRect], grid: Int = 64) -> (inScreen: Double, visible: Double) {
        guard target.width > 0, target.height > 0, grid > 0 else { return (0, 0) }
        let covers = above.filter { $0.intersects(target) }
        var inside = 0, open = 0
        for i in 0..<grid {
            let x = target.minX + (Double(i) + 0.5) * target.width / Double(grid)
            for j in 0..<grid {
                let p = CGPoint(x: x, y: target.minY + (Double(j) + 0.5) * target.height / Double(grid))
                guard screens.contains(where: { $0.contains(p) }) else { continue }
                inside += 1
                if !covers.contains(where: { $0.contains(p) }) { open += 1 }
            }
        }
        let n = Double(grid * grid)
        return (Double(inside) / n, Double(open) / n)
    }

    /// 露出不到这个比例算「完全挡住」（实测露 3% 的一条 Chromium 就照常刷新）。
    public static let minVisible = 0.005

    /// 看得到返回 nil。
    /// frameGap：距最近一帧（complete / idle）多少秒——系统给不给画面才是准的（CGWindowList 的 IsOnscreen 在全屏 Space、
    /// 最小化后常常缺失，不能当依据）。超过 10 秒没帧（画面静止时系统也不一定每秒送 idle 帧）= 最小化 / 隐藏 / 在别的桌面。
    /// cgOnScreen：CGWindowList 说它在当前桌面上，只有这时窗口几何（挡没挡住）才可信。
    public static func assess(frameGap: Double, appHidden: Bool, cgOnScreen: Bool, inScreen: Double, visible: Double, throttles: Bool) -> ScreenBlindReason? {
        if appHidden { return .hidden }
        if frameGap > 10 { return .minimized }
        guard throttles, cgOnScreen, visible < minVisible else { return nil }
        return inScreen < minVisible ? .offscreen : .covered
    }
}
