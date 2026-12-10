import Foundation

/// AIME Public Edition — zero hardcoded personal subscriptions, endpoints, or hosts.
/// All Azure resources and gateway endpoints are discovered or configured by the user at runtime.
public enum Personal {
    public static let isPublic = true
    public static let subscription = ""
    public static let speechHost = ""
    public static let aoaiSEA = ""
    public static let aoaiSWC = ""
    public static let solHost = ""
    public static let terraHost = ""
    public static var swcOpenAI: String { "" }
    public static var swcServices: String { "" }
    public static var swcLLM: String { "" }
}
