import Foundation
import Security

/// 2.33.1：WebIQ 联网搜索（AI 网关 `POST /v1/search`，约 1 秒出结果）。
///
/// 以前联网答是让模型自己调 Azure Responses 的 web_search 工具（模型边想边搜，常要十几到几十秒）；
/// 现在先用 WebIQ 拿 5 条网页摘要（约 1 秒），再交给答题模型一次写完，总共几秒。
/// 网关 Key 放在钥匙串（服务名 aime.recorder.gateway），设置里填；没填就退回原来的 Azure web_search。
public enum WebIQ {
    public struct Hit: Sendable, Equatable {
        public var title: String
        public var url: String
        public var content: String
        public init(title: String, url: String, content: String) { self.title = title; self.url = url; self.content = content }
    }

    public typealias Search = @Sendable (_ query: String) async throws -> [Hit]

    public static let defaultEndpoint = ""
    public static let placeholderEndpoint = "https://your-gateway.example.com"
    static let keychainService = "tapemeet.recorder.gateway"

    public static func search(endpoint: String = defaultEndpoint, key: String, maxResults: Int = 5, timeout: Double = 8) -> Search {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        let session = URLSession(configuration: cfg)
        return { query in
            guard let url = URL(string: endpoint.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/v1/search") else {
                throw CaptionError.connect("webiq: bad url")
            }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: ["query": String(query.prefix(300)), "max_results": maxResults])
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("webiq HTTP \(code)") }
            CostMeter.shared.addSearch()
            return parse(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        }
    }

    static func parse(_ j: [String: Any]?) -> [Hit] {
        var seen = Set<String>()
        return (j?["webResults"] as? [[String: Any]] ?? []).compactMap { r in
            guard let u = r["url"] as? String, seen.insert(u).inserted else { return nil }
            return Hit(title: r["title"] as? String ?? "", url: u, content: (r["content"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines))
        }
    }

    /// 给模型的「网上搜到的」：编号 + 标题 + 摘要（每条截断）。
    public static func context(_ hits: [Hit], perHit: Int = 700) -> String {
        hits.enumerated().map { i, h in
            "[\(i + 1)] \(h.title)\n" + String(h.content.replacingOccurrences(of: "\n", with: " ").prefix(perHit))
        }.joined(separator: "\n")
    }

    // MARK: 网关 Key（钥匙串）

    /// 2.44.2：先经 `/usr/bin/security` 读。自签证书没有 Team ID，钥匙串按每次构建的 cdhash 分区，
    /// 每次重装 / 每个开发版直接读都会弹「输入登录钥匙串密码」；`security` 是苹果工具、已在这条的信任列表里，不弹。
    public static func loadKey() -> String? {
        if let s = securityTool(["find-generic-password", "-s", keychainService, "-w"]), !s.isEmpty { return s }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: keychainService,
                                kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data,
              let s = String(data: d, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty else { return nil }
        return s
    }

    @discardableResult
    public static func saveKey(_ key: String) -> Bool {
        let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: keychainService]
        SecItemDelete(base as CFDictionary)
        let k = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !k.isEmpty else { return true }
        // 经 security 建：信任 security 自己和本 App，之后任何构建都经 security 读、不弹密码（Key 走 stdin，不进命令行参数）
        if !k.contains("\""), !k.contains("\\"), !k.contains("\n") {
            let cmd = "add-generic-password -U -s \(keychainService) -a gateway -T /usr/bin/security -T \"\(Bundle.main.bundlePath)\" -w \"\(k)\"\n"
            if securityTool(["-i"], stdin: cmd) != nil, loadKey() == k { return true }
        }
        var add = base
        add[kSecAttrAccount as String] = "gateway"
        add[kSecValueData as String] = Data(k.utf8)
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    /// 跑 `/usr/bin/security`，成功返回去掉首尾空白的输出，失败 / 超时返回 nil。
    static func securityTool(_ args: [String], stdin: String? = nil, timeout: Double = 5) -> String? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/security")
        p.arguments = args
        let out = Pipe(), inp = Pipe()
        p.standardOutput = out; p.standardError = FileHandle.nullDevice; p.standardInput = inp
        do { try p.run() } catch { return nil }
        if let stdin { inp.fileHandleForWriting.write(Data(stdin.utf8)) }
        try? inp.fileHandleForWriting.close()
        var data = Data()
        let done = DispatchSemaphore(value: 0)
        DispatchQueue.global().async { data = out.fileHandleForReading.readDataToEndOfFile(); done.signal() }
        if done.wait(timeout: .now() + timeout) == .timedOut { p.terminate(); return nil }
        p.waitUntilExit()
        guard p.terminationStatus == 0 else { return nil }
        return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
