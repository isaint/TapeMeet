import Foundation

/// 2.9.2：开发版和正式版分开（2026-11-16：dist 里的开发版和 /Applications 的正式版用同一个 bundle id，
/// 登录项解析到开发版、开发版接管了正式录音）。
///
/// | | 正式版 | 开发版 | 公开版（2.56） |
/// |---|---|---|---|
/// | bundle id | com.meetingtranscriber.app | com.meetingtranscriber.app.dev | com.meetingtranscriber.app.public |
/// | 名字 | AIME | AIME Dev | AIME |
/// | 偏好设置 | 自己的（按 bundle id 分开） | 自己的 | 自己的 |
/// | 录音目录 | ~/Documents/AIMeetings/recordings | ~/Documents/AIMeetings/recordings-dev | ~/Documents/AIME |
/// | 开会自动录 | 默认开 | 默认关 | 默认开 |
/// | 登录时启动 | 可以设 | 永远不注册 | 可以设 |
/// | 标识 | — | 菜单栏图标和菜单里有橙色 DEV | — |
public enum BuildFlavor: String, Sendable {
    case release, dev, `public`

    public static let releaseBundleID = "com.meetingtranscriber.app"
    public static let devBundleID = "com.meetingtranscriber.app.dev"
    public static let publicBundleID = "com.meetingtranscriber.app.public"

    public static func from(bundleID: String?) -> BuildFlavor {
        switch bundleID {
        case releaseBundleID: return .release
        case publicBundleID: return .public
        default: return .dev                                    // 不认识的（测试、探针、改名副本）一律当开发版
        }
    }

    public static var current: BuildFlavor { from(bundleID: Bundle.main.bundleIdentifier) }

    public var isDev: Bool { self == .dev }

    public var defaultRecordingsDir: URL {
        let home = FileManager.default.homeDirectoryForCurrentUser
        switch self {
        case .release: return home.appendingPathComponent("Documents/AIMeetings/recordings")
        case .dev: return home.appendingPathComponent("Documents/AIMeetings/recordings-dev")
        case .public: return home.appendingPathComponent("Documents/AIME")
        }
    }

    public var autoRecordDefault: Bool { !isDev }
    public var mayRegisterLoginItem: Bool { !isDev }
    public var displayName: String { isDev ? "AIME Dev" : "AIME" }
}
