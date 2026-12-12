import AVFoundation
import Foundation
import os

/// 2.43：会后快速转录。录完把两路录音（对方 = app.flac，我 = mic.flac）切成 2 分钟一段，
/// 送去快速转录，拿到比实时字幕准的全文，再交给总结模型重出最后的会议状态和一图流。
///
/// 2.55：首选 **MAI-Transcribe-2.5**（Azure Speech 快速转录 enhancedMode，直连 Azure，Azure CLI 登录）：
/// 自动识别语言（中英夹杂按 code switching 处理，不再强制 zh-CN）、`clean` 风格去掉口头禅、
/// 每段带时间戳和段内说话人（diarization）。句子时间用模型给的段时间（不再按字数平摊），
/// 段内同一个说话人的句子里，没对上会中声纹的按同一人多数的名字补上。
/// Azure 不可用（没装 az / 没登录 / 没权限 / 区域不支持）→ 退回网关 mai-transcribe-2（2.43 的老路），一场会里可以混用，
/// 每段用的哪个模型记在结果里。
///
/// 网关实测（2026-11-25）：只收 FLAC / WAV（m4a 400）；2 分钟一段约 2–3 秒；`definition` 里不能带 enhancedMode.model；
/// 网关上没有 2.5（2026-12-07：model=mai-transcribe-2.5 → 404）。
public enum PostTranscript {
    public struct Segment: Sendable, Equatable, Codable {
        public var at: Double          // 距录音开始的秒数（有段时间戳就用；没有按字数平摊）
        public var me: Bool
        public var who: String
        public var text: String
        public init(at: Double, me: Bool, who: String, text: String) { self.at = at; self.me = me; self.who = who; self.text = text }
    }

    /// 一段（2 分钟）的转录结果。pieces：模型给的分段（段内偏移秒、时长、段内说话人编号），没有就只用 text。
    public struct Heard: Sendable, Equatable, ExpressibleByStringLiteral {
        public struct Piece: Sendable, Equatable {
            public var offset: Double
            public var duration: Double
            public var speaker: Int?
            public var text: String
            public init(offset: Double, duration: Double, speaker: Int? = nil, text: String) {
                self.offset = offset; self.duration = duration; self.speaker = speaker; self.text = text
            }
        }
        public var text: String
        public var pieces: [Piece]
        public var model: String
        public init(_ text: String, pieces: [Piece] = [], model: String = PostTranscript.model) { self.text = text; self.pieces = pieces; self.model = model }
        public init(stringLiteral v: String) { self.init(v) }
    }

    /// 网关上的老模型（备路）。
    public static let model = "mai-transcribe-2"
    /// 2.55：首选模型（Azure 直连）。
    public static let azureModel = "MAI-Transcribe-2.5"
    public static let chunkSeconds = 120.0
    /// 2.56 公开版：没有声纹，说话人全靠模型的分离；模型的说话人编号只在一次请求里有效，所以尽量整场一次送：
    /// AAC 16 kHz 单声道 12 kbps，80 分钟约 7.2 MB（网关上限 8 MiB）。更长的会平均切成几段，相邻两段重叠 3 分钟，
    /// 重叠那段两边都转，按时间对上两边的说话人编号，整场编号连起来（说话人1、说话人2…）。
    /// 实测（2026-12-09，72 分钟 Teams 会）：切 20 分钟 + 重叠 30 秒 → 18 个说话人（重叠里只听得到一两个人，别人对不上）；
    /// 整场一次（12 kbps，6.7 MB）→ 8 个，27 秒出结果；12 kbps 和 24 kbps 转出的文字相似度 0.95。
    public static let longChunkSeconds = 4800.0
    public static let longOverlap = 180.0
    public static let longBitrate = 12000
    static let bodyLimit = 8_000_000
    public static let speakerPrefix = "说话人"
    public static let roomUnknown = "现场"
    static let logger = Logger(subsystem: "aime.recorder", category: "PostTranscript")

    public typealias Transcribe = @Sendable (_ flac: URL) async throws -> Heard

    /// 2.55.1：网关上的 2.5（快速转录接口；模型由网关按名字选，definition 里不能再写 enhancedMode.model）。
    public static let gatewayModel25 = "mai-transcribe-2.5"

    /// 网关快速转录（mai-transcribe-2）。
    /// 2.50：phrases = 这场会的热词短表（和会中字幕同一张：统一热词表 core 在前，最多 50 个，只有正确写法）。
    public static func gateway(endpoint: String, key: String, phrases: [String] = [], timeout: Double = 120) -> Transcribe {
        let session = session(timeout)
        return { file in
            guard let url = URL(string: Connection.normalize(endpoint) + "/v1/audio/fast-transcriptions") else {
                throw CaptionError.connect("fast transcription: bad url")
            }
            var req = try multipart(url: url, fields: [("model", model), ("definition", definition(phrases: phrases))], audio: file)
            req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("fast transcription HTTP \(code)") }
            return heard(data, model: model)
        }
    }

    /// 网关上的 MAI-Transcribe-2.5（和 Azure 直连同样的选项：clean、分段时间、说话人分离、自动识别语言）。
    /// 网关不认这个模型 / 不收这些参数（400/401/403/404）→ Unavailable，这场会改用网关 mai-transcribe-2。
    public static func gateway25(endpoint: String, key: String, model selectedModel: String = gatewayModel25,
                                 phrases: [String] = [], options o: AzureOptions = AzureOptions(),
                                 timeout: Double = 120) -> Transcribe {
        let session = session(timeout)
        let def = azureDefinition(phrases: phrases, o, model: nil)
        return { file in
            let base = Connection.normalize(endpoint)
            guard !base.isEmpty, let url = URL(string: base + "/v1/audio/fast-transcriptions") else {
                throw Unavailable(errorDescription: "fast transcription: bad url")
            }
            var req = try multipart(url: url, fields: [("model", selectedModel), ("definition", def)], audio: file)
            req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            switch code {
            case 200: return heard(data, model: selectedModel)
            case 400, 401, 403, 404: throw Unavailable(errorDescription: "gateway \(selectedModel) HTTP \(code)")
            default: throw CaptionError.connect("gateway \(selectedModel) HTTP \(code)")
            }
        }
    }

    /// 构造 Azure OpenAI Audio Transcriptions 部署级地址（Azure 要求 `/openai/deployments/<dep>/audio/transcriptions?api-version=2024-06-01`，`/openai/v1/audio/transcriptions` 会返回 404 DeploymentNotFound）。
    public static func azureOpenAIAudioURL(endpoint: String, deployment: String) -> URL? {
        let base = AzureEndpointHelper.resourceBase(endpoint)
        let dep = deployment.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !base.isEmpty, !dep.isEmpty,
              let escaped = dep.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else { return nil }
        return URL(string: "\(base)/openai/deployments/\(escaped)/audio/transcriptions?api-version=2024-06-01")
    }

    /// 根据 OpenAI Audio 模型类型选择兼容的 `response_format`：
    /// - `*-diarize` 使用 `diarized_json`；
    /// - `gpt-4o-transcribe` / `gpt-4o-mini-transcribe` / `gpt-transcribe` 仅支持 `json` / `text`（不支持 `verbose_json`）；
    /// - `whisper` 等传统模型使用 `verbose_json`（含分段时间戳）。
    public static func openAIAudioResponseFormat(for model: String) -> String {
        let low = model.lowercased()
        if low.contains("diarize") { return "diarized_json" }
        if low.contains("gpt") && low.contains("transcribe") { return "json" }
        return "verbose_json"
    }

    /// 构造 OpenAI `/audio/transcriptions` multipart 表单字段：
    /// - `*-diarize` 拒绝 `prompt` 参数（HTTP 400 invalid_value），且超过 30 秒音频要求 `chunking_strategy=auto`；
    /// - 其余模型（`whisper` / `gpt-4o-transcribe` / `gpt-transcribe`）正常携带热词 `prompt`。
    public static func openAIAudioFormFields(model selectedModel: String, phrases: [String] = []) -> [(String, String)] {
        let isDiarize = selectedModel.lowercased().contains("diarize")
        var fields: [(String, String)] = [
            ("model", selectedModel),
            ("response_format", openAIAudioResponseFormat(for: selectedModel)),
        ]
        if isDiarize {
            fields.append(("chunking_strategy", "auto"))
        } else {
            let ps = Array(phrases.prefix(MeetingGlossary.limit))
            if !ps.isEmpty { fields.append(("prompt", ps.joined(separator: ", "))) }
        }
        return fields
    }

    /// OpenAI 兼容 `/audio/transcriptions` 接口（适用于 whisper / gpt-4o-transcribe / gpt-4o-transcribe-diarize）。
    public static func openAIAudio(url: URL, model selectedModel: String, phrases: [String] = [],
                                   timeout: Double = 180, bearer: @escaping @Sendable () async throws -> String) -> Transcribe {
        let session = session(timeout)
        return { file in
            let token: String
            do { token = try await bearer() } catch { throw Unavailable(errorDescription: "audio auth: \(error.localizedDescription)") }
            let fields = openAIAudioFormFields(model: selectedModel, phrases: phrases)
            var req = try multipart(url: url, fields: fields, audio: file, fileField: "file")
            if !token.isEmpty {
                req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            }
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            switch code {
            case 200: return parseOpenAIAudio(data, model: selectedModel)
            case 400, 401, 403, 404: throw Unavailable(errorDescription: "audio \(selectedModel) HTTP \(code)")
            default: throw CaptionError.connect("audio \(selectedModel) HTTP \(code)")
            }
        }
    }

    static func parseOpenAIAudio(_ data: Data, model selectedModel: String) -> Heard {
        guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return Heard(String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines), model: selectedModel)
        }
        let text = (j["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var speakerMap: [String: Int] = [:]
        let pieces: [Heard.Piece] = (j["segments"] as? [[String: Any]] ?? []).compactMap { seg in
            let t = (seg["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !t.isEmpty else { return nil }
            let start = (seg["start"] as? Double) ?? Double(seg["start"] as? Int ?? 0)
            let end = (seg["end"] as? Double) ?? Double(seg["end"] as? Int ?? 0)
            var spk: Int? = seg["speaker"] as? Int
            if spk == nil, let raw = seg["speaker"] as? String, !raw.isEmpty {
                if let n = Int(raw) { spk = n }
                else if let existing = speakerMap[raw] { spk = existing }
                else { let next = speakerMap.count + 1; speakerMap[raw] = next; spk = next }
            }
            return Heard.Piece(offset: start, duration: max(0, end - start), speaker: spk, text: t)
        }
        return Heard(text, pieces: pieces, model: selectedModel)
    }

    static func definition(phrases: [String]) -> String {
        var d: [String: Any] = ["locales": ["zh-CN"]]
        let ps = Array(phrases.prefix(MeetingGlossary.limit))
        if !ps.isEmpty { d["phraseList"] = ["phrases": ps] }
        let data = (try? JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])) ?? Data()
        return String(data: data, encoding: .utf8) ?? #"{"locales":["zh-CN"]}"#
    }

    // MARK: 2.55 MAI-Transcribe-2.5（Azure 直连）

    /// Azure 那一路的设置（UserDefaults；缺省就能用，不用改设置）。
    public struct AzureOptions: Sendable, Equatable {
        /// Speech / Foundry 资源域名（要在 2.5 支持的区域：southeastasia、eastus、swedencentral…）
        public var host = Personal.aoaiSEA
        public var subscription = Personal.subscription
        /// clean = 去掉嗯啊和重复（会议纪要用）；verbatim = 一字不差
        public var style = "clean"
        public var diarize = true
        /// nil = 自动识别（中英夹杂时最好）；"zh" 之类 = 强制单一语言
        public var locale: String? = nil
        public init() {}

        /// 设置里关了（postTranscribeEngine = gateway）→ nil。
        public static func load(_ d: UserDefaults = .standard) -> AzureOptions? {
            guard (d.string(forKey: "postTranscribeEngine") ?? "mai25") != "gateway" else { return nil }
            var o = AzureOptions()
            if let role = RoleSelectionStore.load(.fastTranscription, scope: .azure, d), !role.speechHost.isEmpty {
                o.host = role.speechHost
            } else if let h = d.string(forKey: "postAzureHost"), !h.isEmpty {
                o.host = h
            }
            let sub = RoleSelectionStore.subscription(d)
            if !sub.isEmpty { o.subscription = sub }
            if let s = d.string(forKey: "postTranscribeStyle"), ["clean", "verbatim"].contains(s) { o.style = s }
            if let b = d.object(forKey: "postDiarize") as? Bool { o.diarize = b }
            if let l = d.string(forKey: "postLocale"), !l.isEmpty { o.locale = l }
            return o
        }
    }

    /// model = nil：走网关时不写（网关按请求里的 model 字段选模型）。
    static func azureDefinition(phrases: [String], _ o: AzureOptions, model: String? = azureModel) -> String {
        var em: [String: Any] = ["enabled": true, "modelOptions": ["timestamps": "segment", "transcribeStyle": o.style]]
        if let model { em["model"] = model }
        var d: [String: Any] = ["enhancedMode": em]
        if o.diarize { d["diarization"] = ["enabled": true] }
        if let l = o.locale { d["locales"] = [l] }
        // 2.5 收得下 10,000 词，但热词表照旧用和 Cloud PC 同一条规则的短表（整张表送进去会稀释，同音词反而认不准）
        let ps = Array(phrases.prefix(MeetingGlossary.limit))
        if !ps.isEmpty { d["phraseList"] = ["phrases": ps] }
        let data = (try? JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])) ?? Data()
        return String(decoding: data, as: UTF8.self)
    }

    /// Azure 那一路「这场会都别再试了」的错（没装 az、没登录、没权限、资源 / 区域不支持 2.5）。
    public struct Unavailable: LocalizedError { public var errorDescription: String? }

    public static func azure(_ o: AzureOptions, phrases: [String] = [], timeout: Double = 120,
                             token: (@Sendable () async throws -> String)? = nil) -> Transcribe {
        let session = session(timeout)
        let sub = o.subscription
        let token = token ?? { try await AzureCLIToken.shared.token(subscription: sub) }
        let def = azureDefinition(phrases: phrases, o)
        return { file in
            guard let url = URL(string: "https://\(o.host)/speechtotext/transcriptions:transcribe?api-version=2025-10-15") else {
                throw Unavailable(errorDescription: "MAI-Transcribe-2.5: bad host")
            }
            let t: String
            do { t = try await token() } catch { throw Unavailable(errorDescription: "Azure 令牌：\(error.localizedDescription)") }
            var req = try multipart(url: url, fields: [("definition", def)], audio: file)
            req.setValue("Bearer " + t, forHTTPHeaderField: "Authorization")
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            switch code {
            case 200: return heard(data, model: azureModel)
            case 400, 401, 403, 404: throw Unavailable(errorDescription: "MAI-Transcribe-2.5 HTTP \(code)")
            default: throw CaptionError.connect("MAI-Transcribe-2.5 HTTP \(code)")
            }
        }
    }

    /// Azure Speech 快速转录标准模式（`api-version=2024-11-15`，不含 enhancedMode.model，兼容未开通 2025-10-15 / MAI-Transcribe-2.5 的区域）。
    public static func azureStandard(_ o: AzureOptions, phrases: [String] = [], timeout: Double = 120,
                                     token: (@Sendable () async throws -> String)? = nil) -> Transcribe {
        let session = session(timeout)
        let sub = o.subscription
        let token = token ?? { try await AzureCLIToken.shared.token(subscription: sub) }
        var d: [String: Any] = ["locales": [o.locale ?? "zh-CN"]]
        if o.diarize { d["diarization"] = ["enabled": true] }
        let ps = Array(phrases.prefix(MeetingGlossary.limit))
        if !ps.isEmpty { d["phraseList"] = ["phrases": ps] }
        let defData = (try? JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])) ?? Data()
        let def = String(decoding: defData, as: UTF8.self)
        return { file in
            guard let url = URL(string: "https://\(o.host)/speechtotext/transcriptions:transcribe?api-version=2024-11-15") else {
                throw Unavailable(errorDescription: "Azure Fast Transcription Standard: bad host")
            }
            let t: String
            do { t = try await token() } catch { throw Unavailable(errorDescription: "Azure 令牌：\(error.localizedDescription)") }
            var req = try multipart(url: url, fields: [("definition", def)], audio: file)
            req.setValue("Bearer " + t, forHTTPHeaderField: "Authorization")
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            switch code {
            case 200: return heard(data, model: "azure-speech-fast")
            case 400, 401, 403, 404: throw Unavailable(errorDescription: "Azure Fast Transcription Standard HTTP \(code)")
            default: throw CaptionError.connect("Azure Fast Transcription Standard HTTP \(code)")
            }
        }
    }

    /// 先用 primary；失败这一段改用 fallback。primary 报 Unavailable 后这场会不再试它。
    public static func preferring(_ primary: @escaping Transcribe, fallback: Transcribe?) -> Transcribe {
        let off = Flag()
        return { f in
            if !off.value {
                do { return try await primary(f) } catch {
                    if error is Unavailable { off.set() }
                    logger.error("primary transcriber failed (\(error is Unavailable ? "off" : "this chunk", privacy: .public)): \(error.localizedDescription, privacy: .public)")
                    guard fallback != nil else { throw error }
                }
            }
            guard let fallback else { throw Unavailable(errorDescription: "没有可用的转录") }
            return try await fallback(f)
        }
    }

    final class Flag: @unchecked Sendable {
        private let lock = NSLock(); private var v = false
        var value: Bool { lock.lock(); defer { lock.unlock() }; return v }
        func set() { lock.lock(); v = true; lock.unlock() }
    }

    /// App 用：根据当前连接模式（Azure CLI / API 网关 / 本机离线模型）和「快速转录 / 说话人分离」所选模型自动路由。
    public static func best(phrases: [String], connection: Connection = .current(), defaults: UserDefaults = .standard) -> Transcribe? {
        if connection.usesLocal {
            let picked = RoleSelectionStore.load(.fastTranscription, scope: .local, defaults)
            let asrBase = Connection.normalize(picked?.endpoint.isEmpty == false ? picked!.endpoint : connection.localASREndpoint)
            let customModel = defaults.string(forKey: Connection.localCustomASRModelKey)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let chosenModel = (picked?.model.isEmpty == false ? picked!.model : (customModel.isEmpty ? "whisper-1" : customModel))
            guard !asrBase.isEmpty, let url = URL(string: asrBase + "/v1/audio/transcriptions") else { return nil }
            return openAIAudio(url: url, model: chosenModel, phrases: phrases, timeout: 600) { "" }
        }
        let o = AzureOptions.load(defaults)
        let gw: Transcribe? = connection.key.flatMap { k -> Transcribe? in
            let base = connection.base
            guard !base.isEmpty else { return nil }
            let picked = RoleSelectionStore.load(.fastTranscription, scope: .gateway, defaults)
            if let picked, picked.wireFormat == .openaiAudio,
               let url = URL(string: base + "/v1/audio/transcriptions") {
                return openAIAudio(url: url, model: picked.model, phrases: phrases, timeout: 300) { k }
            }
            let old = gateway(endpoint: base, key: k, phrases: phrases)
            let chosenModel = picked?.model ?? gatewayModel25
            if chosenModel.lowercased() == model { return old }
            let g25 = gateway25(endpoint: base, key: k, model: chosenModel, phrases: phrases, options: o ?? AzureOptions(), timeout: 300)
            return preferring(g25, fallback: old)
        }
        guard connection.mode != .key, !connection.usesKey, connection.azAvailable else { return gw }
        if let role = RoleSelectionStore.load(.fastTranscription, scope: .azure, defaults), role.isConfigured {
            let sub = RoleSelectionStore.subscription(defaults)
            if role.wireFormat == .openaiAudio {
                if let url = azureOpenAIAudioURL(endpoint: role.endpoint, deployment: role.model) {
                    let azAudio = openAIAudio(url: url, model: role.model, phrases: phrases, timeout: 300) {
                        try await AzureCLIToken.shared.token(subscription: sub)
                    }
                    return preferring(azAudio, fallback: gw)
                }
            }
            if role.wireFormat == .fastTranscriptionStandard, let o, !o.host.isEmpty {
                return preferring(azureStandard(o, phrases: phrases), fallback: gw)
            }
        }
        guard let o, !o.host.isEmpty else { return gw }
        return preferring(azure(o, phrases: phrases), fallback: gw)
    }

    /// 计费表里的引擎名：2.5 记 post，网关老模型记 post2。
    public static func costEngine(_ model: String) -> String { model.lowercased() == azureModel.lowercased() ? "post" : "post2" }

    static func session(_ timeout: Double) -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        cfg.timeoutIntervalForResource = timeout
        return URLSession(configuration: cfg)
    }

    static func multipart(url: URL, fields: [(String, String)], audio file: URL, fileField: String = "audio") throws -> URLRequest {
        let b = UUID().uuidString
        var body = Data()
        for (k, v) in fields { body.append("--\(b)\r\nContent-Disposition: form-data; name=\"\(k)\"\r\n\r\n\(v)\r\n".data(using: .utf8)!) }
        let mime: String = {
            switch file.pathExtension.lowercased() {
            case "m4a", "mp4": return "audio/mp4"
            case "wav": return "audio/wav"
            case "mp3": return "audio/mpeg"
            default: return "audio/flac"
            }
        }()
        body.append("--\(b)\r\nContent-Disposition: form-data; name=\"\(fileField)\"; filename=\"\(file.lastPathComponent)\"\r\nContent-Type: \(mime)\r\n\r\n".data(using: .utf8)!)
        body.append(try Data(contentsOf: file))
        body.append("\r\n--\(b)--\r\n".data(using: .utf8)!)
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("multipart/form-data; boundary=" + b, forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        return req
    }

    static func parse(_ data: Data) -> String { heard(data, model: model).text }

    /// 快速转录的回包 → 全文（combinedPhrases，没有就把 phrases 拼起来）+ 分段（偏移 / 时长 / 说话人）。
    static func heard(_ data: Data, model: String) -> Heard {
        guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return Heard("", model: model) }
        let ps = j["phrases"] as? [[String: Any]] ?? []
        var text = (j["combinedPhrases"] as? [[String: Any]] ?? []).compactMap { $0["text"] as? String }.joined()
        if text.isEmpty { text = ps.compactMap { $0["text"] as? String }.joined() }
        let pieces: [Heard.Piece] = ps.compactMap { p in
            guard let t = p["text"] as? String, !t.isEmpty, let off = (p["offsetMilliseconds"] as? NSNumber)?.doubleValue else { return nil }
            return Heard.Piece(offset: off / 1000, duration: ((p["durationMilliseconds"] as? NSNumber)?.doubleValue ?? 0) / 1000,
                               speaker: (p["speaker"] as? NSNumber)?.intValue, text: t)
        }
        return Heard(text, pieces: pieces, model: model)
    }

    // MARK: 切段

    struct Chunk: Sendable { var file: URL; var start: Double; var duration: Double }

    /// 一路录音切成 2 分钟一段的 FLAC（放临时目录）。几乎没声音的段跳过（省钱，也免得出幻听）。
    static func chunks(_ src: URL, into dir: URL, tag: String, seconds: Double = chunkSeconds) throws -> [Chunk] {
        let f = try AVAudioFile(forReading: src)
        let fmt = f.processingFormat
        let per = AVAudioFrameCount(fmt.sampleRate * seconds)
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: fmt.sampleRate,
                                       AVNumberOfChannelsKey: fmt.channelCount, AVLinearPCMBitDepthKey: 16]
        var out: [Chunk] = []
        var i = 0
        while f.framePosition < f.length {
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: per) else { break }
            let start = Double(f.framePosition) / fmt.sampleRate
            try f.read(into: buf, frameCount: per)
            guard buf.frameLength > 0 else { break }
            let dur = Double(buf.frameLength) / fmt.sampleRate
            if dur >= 1, peak(buf) >= 0.01 {
                let url = dir.appendingPathComponent("\(tag)_\(i).flac")
                let w = try AVAudioFile(forWriting: url, settings: settings, commonFormat: fmt.commonFormat, interleaved: fmt.isInterleaved)
                try w.write(from: buf)
                out.append(Chunk(file: url, start: start, duration: dur))
            }
            i += 1
        }
        return out
    }

    /// 2.56：长段 → AAC m4a（16 kHz 单声道，系统自带 afconvert 转）。不超过 seconds 就整条一段；
    /// 更长的平均切成 n 段（每段 ≤ seconds，相邻重叠 overlap 秒）。几乎没声音的段照样跳过。转出来超过网关上限就降码率重转。
    static func longChunks(_ src: URL, into dir: URL, tag: String, seconds: Double = longChunkSeconds, overlap: Double = longOverlap,
                           bitrate: Int = longBitrate) throws -> [Chunk] {
        let f = try AVAudioFile(forReading: src)
        let fmt = f.processingFormat
        let rate = fmt.sampleRate
        let total = Double(f.length) / rate
        let n = total <= seconds ? 1 : Int(((total - overlap) / (seconds - overlap)).rounded(.up))
        let stepSec = n == 1 ? total : (total - overlap) / Double(n)
        let step = AVAudioFramePosition((rate * stepSec).rounded(.up))
        let per = AVAudioFrameCount(n == 1 ? f.length : AVAudioFramePosition(rate * (stepSec + overlap)) + 1)
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: rate,
                                       AVNumberOfChannelsKey: fmt.channelCount, AVLinearPCMBitDepthKey: 16]
        var out: [Chunk] = []
        var i = 0
        var pos: AVAudioFramePosition = 0
        while pos < f.length {
            f.framePosition = pos
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: per) else { break }
            try f.read(into: buf, frameCount: per)
            guard buf.frameLength > 0 else { break }
            let start = Double(pos) / rate, dur = Double(buf.frameLength) / rate
            if dur >= 1, peak(buf) >= 0.01 {
                let flac = dir.appendingPathComponent("\(tag)_\(i).flac"), m4a = dir.appendingPathComponent("\(tag)_\(i).m4a")
                do {
                    let w = try AVAudioFile(forWriting: flac, settings: settings, commonFormat: fmt.commonFormat, interleaved: fmt.isInterleaved)
                    try w.write(from: buf)
                }
                try aac(flac, to: m4a, bitrate: bitrate)
                if let sz = (try? FileManager.default.attributesOfItem(atPath: m4a.path)[.size]) as? Int, sz > bodyLimit {
                    try? FileManager.default.removeItem(at: m4a)
                    try aac(flac, to: m4a, bitrate: max(8000, bitrate * bodyLimit / sz * 9 / 10))
                }
                try? FileManager.default.removeItem(at: flac)
                out.append(Chunk(file: m4a, start: start, duration: dur))
            }
            if AVAudioFramePosition(buf.frameLength) < AVAudioFramePosition(per) { break }
            pos += step
            i += 1
        }
        return out
    }

    struct ConvertFailed: LocalizedError { var errorDescription: String? { "afconvert failed" } }

    static func aac(_ src: URL, to dst: URL, bitrate: Int = longBitrate) throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/afconvert")
        p.arguments = ["-f", "m4af", "-d", "aac@16000", "-c", "1", "--mix", "-b", String(bitrate), src.path, dst.path]
        p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        try p.run()
        p.waitUntilExit()
        guard p.terminationStatus == 0, FileManager.default.fileExists(atPath: dst.path) else { throw ConvertFailed() }
    }

    /// 2.56：相邻长段在重叠那几分钟里对说话人：段内编号 → 整场编号。返回每段的映射（和 parts 同序）。
    /// 重叠里同一时刻两边各是谁，按重合秒数投票；一个整场编号在一段里只给一个段内编号；对不上的开新号。
    static func link(_ parts: [(Chunk, Heard)], overlap: Double = longOverlap) -> [[Int: Int]] {
        var maps: [[Int: Int]] = []
        var next = 0
        for (i, (c, h)) in parts.enumerated() {
            var m: [Int: Int] = [:]
            if i > 0, contiguous(parts[i - 1].0, c, overlap: overlap) {
                let (pc, ph) = parts[i - 1]
                var votes: [Int: [Int: Double]] = [:]   // 段内编号 → 整场编号 → 重合秒数
                for p in h.pieces where p.offset < overlap {
                    guard let k = p.speaker else { continue }
                    let a0 = c.start + p.offset, a1 = min(a0 + max(p.duration, 0.1), c.start + overlap)
                    for q in ph.pieces {
                        guard let qk = q.speaker, let g = maps[i - 1][qk] else { continue }
                        let b0 = pc.start + q.offset, b1 = b0 + max(q.duration, 0.1)
                        let ov = min(a1, b1) - max(a0, b0)
                        if ov > 0 { votes[k, default: [:]][g, default: 0] += ov }
                    }
                }
                var taken = Set<Int>()
                let pairs = votes.flatMap { k, gs in gs.map { (k: k, g: $0.key, w: $0.value) } }.sorted { $0.w > $1.w }
                for x in pairs where m[x.k] == nil && !taken.contains(x.g) && x.w >= 1 { m[x.k] = x.g; taken.insert(x.g) }
            }
            for p in h.pieces { if let k = p.speaker, m[k] == nil { m[k] = next + 1000; next += 1 } }
            // 编号只要整场唯一；显示的「说话人N」由 assembleNumbered 按第一次开口排
            maps.append(m)
        }
        return maps
    }

    /// 后一段紧接着前一段（中间没有因静音被跳过的段），重叠那段两边都有。
    static func contiguous(_ a: Chunk, _ b: Chunk, overlap: Double) -> Bool {
        overlap > 0 && abs(a.start + a.duration - (b.start + overlap)) < 2 && b.start > a.start
    }

    static func peak(_ b: AVAudioPCMBuffer) -> Float {
        guard let ch = b.floatChannelData else { return 1 }
        var m: Float = 0
        let n = Int(b.frameLength)
        for c in 0 ..< Int(b.format.channelCount) {
            let p = ch[c]
            var i = 0
            while i < n { m = max(m, abs(p[i])); i += 16 }
        }
        return m
    }

    // MARK: 分句 + 对说话人

    /// 一段文字按句号 / 问号 / 叹号切句，时间按字数在这一段里平摊。
    static func sentences(_ text: String, start: Double, duration: Double) -> [(at: Double, text: String)] {
        var parts: [String] = []
        var cur = ""
        for ch in text {
            cur.append(ch)
            if "。？！?!".contains(ch), cur.count >= 6 { parts.append(cur); cur = "" }
        }
        if !cur.trimmingCharacters(in: .whitespaces).isEmpty { parts.append(cur) }
        let total = max(1, parts.reduce(0) { $0 + $1.count })
        var pos = 0
        return parts.compactMap { p in
            let at = start + duration * Double(pos) / Double(total)
            pos += p.count
            let t = p.trimmingCharacters(in: .whitespacesAndNewlines)
            return t.isEmpty ? nil : (at, t)
        }
    }

    /// 对方那一路每句话的说话人：同一路、时间最近（±30 秒内）的实时字幕的说话人（会中声纹标的名字）；对不上就「对方」。
    static func who(at t: Double, in live: [Caption]) -> String {
        var best: (d: Double, who: String)?
        for c in live where c.source == .remote {
            let d = abs(c.seconds - t)
            if d <= 30, best == nil || d < best!.d { best = (d, c.speaker ?? "对方") }
        }
        return best?.who ?? "对方"
    }

    /// 2.51 现场会议：麦克风那一路每句话是谁——同一路、时间最近（±30 秒）的实时字幕：声纹认成我 → 我；
    /// 认成别人 / 「对方N」/「现场」→ 那个名字。对不上就「现场」（不默认当我）。
    static func roomWho(at t: Double, in live: [Caption], me: String) -> (me: Bool, who: String) {
        var best: (d: Double, c: Caption)?
        for c in live where c.source == .me {
            let d = abs(c.seconds - t)
            if d <= 30, best == nil || d < best!.d { best = (d, c) }
        }
        guard let c = best?.c else { return (false, PostTranscript.roomUnknown) }
        return c.isMe ? (true, me) : (false, c.speaker ?? PostTranscript.roomUnknown)
    }

    /// 一段的句子：有模型分段就按分段的时间切（段内说话人编号带着），没有就整段按字数平摊。
    static func lines(_ h: Heard, _ c: Chunk) -> [(at: Double, text: String, spk: Int?)] {
        guard !h.pieces.isEmpty else { return sentences(h.text, start: c.start, duration: c.duration).map { ($0.at, $0.text, nil) } }
        return h.pieces.flatMap { p in
            sentences(p.text, start: c.start + p.offset, duration: max(p.duration, 0.1)).map { ($0.at, $0.text, p.speaker) }
        }
    }

    /// 2.55：同一段里同一个说话人（模型分的）的句子，没对上会中声纹的（unknown），用这个人已对上的名字里过半的那个补上。
    static func fill(_ out: inout [Segment], groups: [String: [Int]], unknown: String) {
        for idx in groups.values {
            let named = idx.map { out[$0] }.filter { $0.who != unknown }
            guard !named.isEmpty,
                  let top = Dictionary(grouping: named, by: \.who).max(by: { $0.value.count < $1.value.count }),
                  top.value.count * 2 > named.count else { continue }
            for i in idx where out[i].who == unknown { out[i].who = top.key; out[i].me = top.value[0].me }
        }
    }

    /// 两路转好的段 → 按时间排好的句子。room：现场会议（麦克风那一路按会中声纹分人，不全当我）。
    static func assemble(remote: [(Chunk, Heard)], mic: [(Chunk, Heard)], live: [Caption], me: String, room: Bool = false,
                         numbered: Bool = false, overlap: Double = 0) -> [Segment] {
        if numbered { return assembleNumbered(remote: remote, mic: mic, me: me, room: room, overlap: overlap) }
        var out: [Segment] = []
        var groups: [String: [Int]] = [:]
        for (c, h) in remote {
            for s in lines(h, c) {
                if let k = s.spk { groups["\(c.start)#\(k)", default: []].append(out.count) }
                out.append(Segment(at: s.at, me: false, who: who(at: s.at, in: live), text: s.text))
            }
        }
        fill(&out, groups: groups, unknown: "对方")
        // 2.43.1：外放时麦克风会把对方的声音也录进来（会中有回声门，会后全文没有）：
        // 我这一路的句子，一半以上的字在 ±40 秒内对方那一路出现过 → 当回声扔掉。
        let remoteSegs = out
        groups = [:]
        for (c, h) in mic {
            for s in lines(h, c) where !echo(s.text, at: s.at, remote: remoteSegs) {
                let w = room ? roomWho(at: s.at, in: live, me: me) : (me: true, who: me)
                if room, let k = s.spk { groups["\(c.start)#\(k)", default: []].append(out.count) }
                out.append(Segment(at: s.at, me: w.me, who: w.who, text: s.text))
            }
        }
        if room { fill(&out, groups: groups, unknown: PostTranscript.roomUnknown) }
        return out.sorted { $0.at < $1.at }
    }

    /// 2.56 公开版（没有声纹）：说话人按模型分离、跨段连起来，标成「说话人1、说话人2…」（整场按第一次开口排）。
    /// 线上会议麦克风那一路还是我；现场会议麦克风那一路也按分离标号（和对方那一路分开编）。
    /// 重叠那段只用来对编号：后一段开头的 overlap 秒里的句子扔掉（前一段已经有了）。
    static func assembleNumbered(remote: [(Chunk, Heard)], mic: [(Chunk, Heard)], me: String, room: Bool, overlap: Double) -> [Segment] {
        var out: [(seg: Segment, key: String?)] = []
        var remoteSegs: [Segment] = []
        func take(_ parts: [(Chunk, Heard)], track: String, unknown: String, mine: Bool, label: Bool) -> [Segment] {
            let maps = link(parts, overlap: overlap)
            var added: [Segment] = []
            for (i, (c, h)) in parts.enumerated() {
                let cut = i > 0 && contiguous(parts[i - 1].0, c, overlap: overlap) ? c.start + overlap : -Double.infinity
                for s in lines(h, c) where s.at >= cut {
                    if !label { added.append(Segment(at: s.at, me: mine, who: me, text: s.text)); continue }
                    let key = s.spk.flatMap { maps[i][$0] }.map { track + "\($0)" }
                    let seg = Segment(at: s.at, me: false, who: unknown, text: s.text)
                    if mine, !room, !remoteSegs.isEmpty, echo(s.text, at: s.at, remote: remoteSegs) { continue }
                    out.append((seg, key)); added.append(seg)
                }
            }
            return added
        }
        remoteSegs = take(remote, track: "R", unknown: "对方", mine: false, label: true)
        if room {
            _ = take(mic, track: "M", unknown: PostTranscript.roomUnknown, mine: true, label: true)
        } else {
            for s in take(mic, track: "M", unknown: me, mine: true, label: false) where !echo(s.text, at: s.at, remote: remoteSegs) {
                out.append((s, nil))
            }
        }
        out.sort { $0.seg.at < $1.seg.at }
        var names: [String: String] = [:]
        for i in out.indices {
            guard let k = out[i].key else { continue }
            if names[k] == nil { names[k] = speakerPrefix + "\(names.count + 1)" }
            out[i].seg.who = names[k]!
        }
        return out.map(\.seg)
    }

    static func grams(_ t: String) -> Set<String> {
        let cs = Array(t.lowercased().filter { $0.isLetter || $0.isNumber })
        guard cs.count > 1 else { return [] }
        return Set((0 ..< cs.count - 1).map { String(cs[$0 ... $0 + 1]) })
    }

    static func echo(_ text: String, at: Double, remote: [Segment], window: Double = 40) -> Bool {
        let g = grams(text)
        guard g.count >= 3 else { return false }
        var near = Set<String>()
        for r in remote where abs(r.at - at) <= window { near.formUnion(grams(r.text)) }
        return Double(g.intersection(near).count) / Double(g.count) > 0.5
    }

    // MARK: 整场

    public struct Result: Sendable {
        public var segments: [Segment]
        public var seconds: Double        // 送去转录的音频秒数（计费）
        public var failed: Int            // 失败的段
        public var total: Int
        /// 2.44：开了外放回声消除时，麦克风那一路声学上压掉了多少回声（没开 / 没做成 = nil）
        public var echo: EchoCanceller.Stats? = nil
        /// 2.55：每个模型转了多少秒音频（2.5 失败的段退回网关时会混用）
        public var models: [String: Double] = [:]
        /// 说话人怎么来的：live_voice_by_time（会中声纹按时间对）/ diarization（2.56 公开版：模型分离、整场编号）
        public var basis = "live_voice_by_time"
        /// 主要用的模型（音频秒数最多的）
        public var model: String { models.max { $0.value < $1.value }?.key ?? PostTranscript.model }
    }

    /// 2.44：设置里的「外放回声消除」，默认开（会中字幕和会后转写都用）。
    public static var echoCancelOn: Bool { UserDefaults.standard.object(forKey: "echoCancel") as? Bool ?? true }

    /// 两路录音 → 会后全文。拿不到 / 一半以上的段失败 → nil（照旧用实时字幕）。
    public static func run(app: URL?, mic: URL?, live: [Caption], me: String = "我", room: Bool = false, transcribe: @escaping Transcribe,
                           parallel: Int = 4, echoCancel: Bool = false, numbered: Bool = Personal.isPublic) async -> Result? {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("aime-post-\(UUID().uuidString)", isDirectory: true)
        try? FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        // 2.44：先用对方那一路当参考，把麦克风里的外放回声声学上消掉，再切段转写；下面按文字的回声过滤照旧兜底
        var mic = mic, echo: EchoCanceller.Stats?
        if echoCancel, let app, let m = mic, FileManager.default.fileExists(atPath: app.path), FileManager.default.fileExists(atPath: m.path) {
            let out = tmp.appendingPathComponent("mic_aec.flac")
            do {
                let t0 = Date()
                echo = try EchoCanceller.process(mic: m, reference: app, to: out)
                mic = out
                logger.notice("echo cancel \(String(format: "%.1f", echo!.echoReductionDB), privacy: .public) dB over \(Int(echo!.remoteActive * 100), privacy: .public)% remote-active in \(Int(Date().timeIntervalSince(t0)), privacy: .public)s")
            } catch {
                logger.error("echo cancel failed, using raw mic: \(error.localizedDescription, privacy: .public)")
            }
        }
        var jobs: [(remote: Bool, chunk: Chunk)] = []
        do {
            func cut(_ u: URL, _ tag: String) throws -> [Chunk] { numbered ? try longChunks(u, into: tmp, tag: tag) : try chunks(u, into: tmp, tag: tag) }
            if let app, FileManager.default.fileExists(atPath: app.path) { jobs += try cut(app, "app").map { (true, $0) } }
            if let mic, FileManager.default.fileExists(atPath: mic.path) { jobs += try cut(mic, "mic").map { (false, $0) } }
        } catch {
            logger.error("chunk failed: \(error.localizedDescription, privacy: .public)")
            return nil
        }
        guard !jobs.isEmpty else { return nil }
        var texts = [Heard?](repeating: nil, count: jobs.count)
        await withTaskGroup(of: (Int, Heard?).self) { g in
            var next = 0
            func add() {
                guard next < jobs.count else { return }
                let i = next, f = jobs[i].chunk.file
                next += 1
                g.addTask {
                    for attempt in 0 ..< 2 {
                        do { return (i, try await transcribe(f)) } catch {
                            logger.error("chunk \(i) attempt \(attempt): \(error.localizedDescription, privacy: .public)")
                            try? await Task.sleep(nanoseconds: 1_500_000_000)
                        }
                    }
                    return (i, nil)
                }
            }
            for _ in 0 ..< parallel { add() }
            for await (i, t) in g { texts[i] = t; add() }
        }
        let failed = texts.filter { $0 == nil }.count
        guard failed * 2 < jobs.count else { return nil }
        var remote: [(Chunk, Heard)] = [], mine: [(Chunk, Heard)] = []
        var models: [String: Double] = [:]
        for (i, j) in jobs.enumerated() {
            guard let h = texts[i] else { continue }
            models[h.model, default: 0] += j.chunk.duration
            guard !h.text.isEmpty || !h.pieces.isEmpty else { continue }
            if j.remote { remote.append((j.chunk, h)) } else { mine.append((j.chunk, h)) }
        }
        let secs = models.values.reduce(0, +)
        let segs = assemble(remote: remote, mic: mine, live: live, me: me, room: room, numbered: numbered, overlap: numbered ? longOverlap : 0)
        guard !segs.isEmpty else { return nil }
        var r = Result(segments: segs, seconds: secs, failed: failed, total: jobs.count, echo: echo, models: models)
        if numbered { r.basis = "diarization" }
        return r
    }

    /// 2.50.1：会后在会中助手里改了说话人：已存的 `<stem>_post_transcript.json` 里对方那一路按重标后的实时字幕重新对名字。
    /// 返回改了几句（没有文件 / 没变：0）。
    @discardableResult
    public static func relabel(stem: String, dir: URL, live: [Caption]) -> Int {
        let url = dir.appendingPathComponent("\(stem)_post_transcript.json")
        guard let d = try? Data(contentsOf: url), var obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
              var rows = obj["segments"] as? [[String: Any]], obj["speakers_basis"] as? String != "diarization" else { return 0 }
        var n = 0
        for i in rows.indices where (rows[i]["me"] as? Bool) != true {
            let w = who(at: (rows[i]["at"] as? NSNumber)?.doubleValue ?? 0, in: live)
            if rows[i]["who"] as? String != w { rows[i]["who"] = w; n += 1 }
        }
        guard n > 0 else { return 0 }
        obj["segments"] = rows
        if let out = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) {
            try? out.write(to: url, options: .atomic)
        }
        return n
    }

    /// 存一份在录音旁边（`<stem>_post_transcript.json`，不进 Vault）。
    public static func write(_ r: Result, stem: String, to dir: URL) {
        let rows = r.segments.map { ["at": ($0.at * 10).rounded() / 10, "who": $0.who, "me": $0.me, "text": $0.text] as [String: Any] }
        var obj: [String: Any] = ["schema": "aimeetings-post-transcript/1", "model": r.model, "audio_seconds": Int(r.seconds),
                                  "models": r.models.mapValues { Int($0) },
                                  "chunks": r.total, "failed": r.failed, "speakers_basis": r.basis, "segments": rows]
        if let e = r.echo {
            obj["echo_cancel"] = ["engine": "webrtc-aec3", "reduction_db": (e.echoReductionDB * 10).rounded() / 10,
                                  "remote_active": (e.remoteActive * 100).rounded() / 100, "lead_ms": Int(EchoCanceller.referenceLead * 1000)]
        }
        if let d = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) {
            try? d.write(to: dir.appendingPathComponent("\(stem)_post_transcript.json"))
        }
    }
}
