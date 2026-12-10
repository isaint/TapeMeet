import Foundation

/// 构建风味与数据目录隔离：
///
/// | | 公开正式版（AIMeet） | 本地开发版（AIMeet Dev） |
/// |---|---|---|
/// | bundle id | com.aimeet.app | com.aimeet.app.dev |
/// | 名字 | AIMeet | AIMeet Dev |
/// | 偏好设置 | 独立（按 bundle id 分开） | 独立 |
/// | 录音目录 | ~/Documents/AIMeet | ~/Documents/AIMeet-dev |
/// | 开会自动录 | 默认开 | 默认关 |
/// | 登录时启动 | 可以设 | 永远不注册 |
public enum BuildFlavor: String, Sendable {
    case release, dev, `public`

    public static let releaseBundleID = "com.aimeet.app.release"
    public static let devBundleID = "com.aimeet.app.dev"
    public static let publicBundleID = "com.aimeet.app"

    public static func from(bundleID: String?) -> BuildFlavor {
        switch bundleID {
        case releaseBundleID: return .release
        case publicBundleID: return .public
        default: return .dev
        }
    }

    public static var current: BuildFlavor { from(bundleID: Bundle.main.bundleIdentifier) }

    public var isDev: Bool { self == .dev }

    public var defaultRecordingsDir: URL {
        let home = FileManager.default.homeDirectoryForCurrentUser
        switch self {
        case .release: return home.appendingPathComponent("Documents/AIMeet")
        case .dev: return home.appendingPathComponent("Documents/AIMeet-dev")
        case .public: return home.appendingPathComponent("Documents/AIMeet")
        }
    }

    public var autoRecordDefault: Bool { !isDev }
    public var mayRegisterLoginItem: Bool { !isDev }
    public var displayName: String { isDev ? "AIMeet Dev" : "AIMeet" }
}
