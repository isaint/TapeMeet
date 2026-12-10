import Foundation

/// 2.9.1：录音时谁能让程序退出（2026-11-16，CI 安装器测试两次在会议中把录音退出了）。
///
/// macOS 的「退出」请求有几种来源，处理方式不同：
/// - 注销、关机、重启（loginwindow 发出，带 `why` 参数）：照常退出，录音收尾留给下次启动补全；
/// - 本程序自己的「退出」菜单：先弹确认框；
/// - 别的程序发来的退出命令（osascript、安装脚本、CI）：录音时拒绝，并记下发送方；不录音时照常退出。
/// SIGTERM（kill、pkill、安装器按路径停进程）不经过这里，不受影响。
public enum QuitPolicy {
    public enum Source: Equatable, Sendable {
        case system                 // 注销 / 关机 / 重启
        case ownMenu                // 本程序的退出菜单
        case otherProcess(pid: Int32, bundleID: String?, name: String?)
    }

    public enum Decision: Equatable, Sendable {
        case allow
        case refuse(reason: String)
    }

    /// loginwindow 发退出事件时带的原因代码（kAEQuitReason 参数）。
    public static let systemReasons: Set<String> = ["logo", "rlgo", "shut", "rrst", "rest"]   // 注销、立即注销、关机、重启

    public static func decide(_ source: Source, recording: Bool) -> Decision {
        switch source {
        case .system, .ownMenu:
            return .allow
        case let .otherProcess(pid, bundleID, name):
            guard recording else { return .allow }
            let who = [name, bundleID].compactMap { $0 }.first ?? "未知程序"
            return .refuse(reason: "\(who)（pid \(pid)）在录音时请求退出，已拒绝")
        }
    }

    /// 发送方是 loginwindow（系统），并且带了注销/关机/重启原因 → 系统；否则看 pid 是不是自己。
    public static func classify(senderPID: Int32, selfPID: Int32, senderBundleID: String?, senderName: String?,
                                quitReason: String?) -> Source {
        if senderPID == selfPID || senderPID == 0 { return .ownMenu }
        if senderBundleID == "com.apple.loginwindow" || senderName == "loginwindow" {
            return .system
        }
        if let r = quitReason, systemReasons.contains(r) { return .system }
        return .otherProcess(pid: senderPID, bundleID: senderBundleID, name: senderName)
    }
}
