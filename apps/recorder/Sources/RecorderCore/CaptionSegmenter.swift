import Foundation

/// 2.15 实时字幕断句（调研见 Vault「实时字幕翻译最佳实践调研 2026-11-18」）。
///
/// MAI 流式不做服务端断句（turn_detection 必须为空），什么时候 `input_audio_buffer.commit` 由客户端决定。
/// 以前：满 1 秒后，停顿 0.6 秒或满 4 秒就提交 → 长句被 4 秒切碎，翻译拿到的是半句。
/// 现在：
/// - 已定稿的文字以句末标点结尾、并停顿 0.3 秒 → 马上提交（不用等满 0.8 秒）；
/// - 没有句末标点：停顿 0.8 秒提交（Azure Speech 常用 500 ms，Copilot Studio 用 700 ms）；
/// - 说了 6 秒以上：停顿 0.3 秒，或已定稿文字停在逗号上且后面还没有临时文字，就在这里切；
/// - 最长 10 秒强制提交。
public struct CommitPolicy: Sendable, Equatable {
    public var minSeconds = 1.0
    public var punctSilence = 0.3
    public var silence = 0.8
    public var softMaxSeconds = 6.0
    public var softSilence = 0.3
    public var maxSeconds = 10.0

    public init(maxSeconds: Double = 10) { self.maxSeconds = max(minSeconds + 1, maxSeconds) }

    public enum Reason: String, Sendable { case punctuation, silence, soft, max }

    /// - tail：这一段已经定稿（delta 累积）的文字；provisional：后面还有没定的临时文字。
    public func decide(sinceCommit: Double, silentFor: Double, tail: String, provisional: Bool) -> Reason? {
        let eps = 1e-6
        guard sinceCommit + eps >= minSeconds else { return nil }
        if sinceCommit + eps >= maxSeconds { return .max }
        let last = tail.trimmingCharacters(in: .whitespacesAndNewlines).last
        if let l = last, CaptionText.sentenceEnd.contains(l), silentFor + eps >= punctSilence { return .punctuation }
        if silentFor + eps >= silence { return .silence }
        if sinceCommit + eps >= softMaxSeconds {
            if silentFor + eps >= softSilence { return .soft }
            if let l = last, CaptionText.clauseEnd.contains(l), !provisional { return .soft }
        }
        return nil
    }
}

public enum CaptionText {
    public static let sentenceEnd: Set<Character> = ["。", "？", "！", "?", "!", ".", "…"]
    public static let clauseEnd: Set<Character> = ["，", ",", "、", "；", ";", "：", ":"]

    /// 接上一句：前后都是拉丁字母 / 数字 / 句点时加个空格（"Friday. Send"，不是 "Friday.send"），中文不加。
    public static func join(_ a: String, _ b: String) -> String {
        guard let x = a.last, let y = b.first, !x.isWhitespace, !y.isWhitespace else { return a + b }
        let latin: (Character) -> Bool = { $0.isASCII && ($0.isLetter || $0.isNumber || ".,!?;:".contains($0)) }
        return latin(x) && latin(y) ? a + " " + b : a + b
    }

    public static func isCJK(_ u: Unicode.Scalar) -> Bool { (0x4E00 ... 0x9FFF).contains(u.value) }

    /// 太短、又没有句末标点的碎片（不到 6 个中文字，或不到 3 个英文词）：并到下一句再定稿、再翻译。
    public static func isFragment(_ s: String) -> Bool {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let last = t.last else { return false }
        if sentenceEnd.contains(last) { return false }
        let cjk = t.unicodeScalars.filter(isCJK).count
        let words = t.split(whereSeparator: { $0.isWhitespace || isCJKChar($0) })
            .filter { w in w.contains { $0.isLetter || $0.isNumber } }.count
        return cjk + words * 2 < 6
    }

    private static func isCJKChar(_ c: Character) -> Bool { c.unicodeScalars.contains(where: isCJK) }
}

/// 一路字幕的文字状态。发送任务（判断何时提交、碎片超时）和接收任务（delta / intermediate / completed）都读写，所以加锁。
/// - delta 是新定稿的文字（只追加），intermediate 是还没定的尾巴（每次整段替换）；
/// - completed 的整段如果是碎片，先留着（carry），并到下一段；1.5 秒内没有新话就单独定稿。
final class LaneText: @unchecked Sendable {
    private let lock = NSLock()
    private var finalized = ""
    private var provisional = ""
    private var carry = ""
    private var carryAt = Date.distantPast
    let mergeWait: Double

    init(mergeWait: Double = 1.5) { self.mergeWait = mergeWait }

    private func display() -> String { CaptionText.join(carry, finalized + provisional) }

    /// 新定稿的文字；返回要显示的整句（临时）。
    func delta(_ d: String) -> String {
        lock.lock(); defer { lock.unlock() }
        finalized += d; provisional = ""
        return display()
    }

    func intermediate(_ i: String) -> String {
        lock.lock(); defer { lock.unlock() }
        provisional = i
        return display()
    }

    /// 这一段提交后的完整文字。返回要定稿的句子；nil = 太短，先留着并到下一段。
    func completed(_ full: String, now: Date = Date()) -> String? {
        lock.lock(); defer { lock.unlock() }
        finalized = ""; provisional = ""
        let f = full.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !f.isEmpty else { return nil }
        let text = CaptionText.join(carry, f)
        if CaptionText.isFragment(text) {
            if carry.isEmpty { carryAt = now }
            carry = text
            return nil
        }
        carry = ""
        return text
    }

    /// 2.16：这一句里已经确定、不会再改的部分（留着的碎片 + delta 累积）。
    var stable: String {
        lock.lock(); defer { lock.unlock() }
        return CaptionText.join(carry, finalized)
    }

    /// 发送任务用：已定稿的文字、后面还有没有临时文字。
    var state: (tail: String, provisional: Bool) {
        lock.lock(); defer { lock.unlock() }
        return (finalized, !provisional.isEmpty)
    }

    /// 留着的碎片等了 1.5 秒、而且没人接着说：单独定稿。
    func flushIfStale(now: Date = Date()) -> String? {
        lock.lock(); defer { lock.unlock() }
        guard !carry.isEmpty, finalized.isEmpty, provisional.isEmpty, now.timeIntervalSince(carryAt) >= mergeWait else { return nil }
        defer { carry = "" }
        return carry
    }

    /// 结束：留着的碎片照样定稿。
    func flushAll() -> String? {
        lock.lock(); defer { lock.unlock() }
        let t = carry.trimmingCharacters(in: .whitespacesAndNewlines)
        carry = ""
        return t.isEmpty ? nil : t
    }
}

/// 2.16「先翻半句」：一句还没说完时，把已经确定的前半句先拿去快译（调研 §3c 第 5 条）。
/// - 前半句至少 8 个单位（汉字算 1，英文词算 2）才翻；之后每多 8 个单位、并且距上次至少 0.8 秒，再翻一次；
/// - 译文末尾先藏起来几个词（英文等藏 2 个词，中日韩藏 3 个字），等整句定稿再补全——减少跳字（Google 的 mask-k）。
public struct PartialTranslationGate: Sendable {
    /// 2.30：7 个字 / 4 个词就先翻，之后每多 6 个字、隔 0.6 秒再翻一次（以前 8 / 8 / 0.8，中译英要等很久才出英文）。
    public var minUnits = 7
    public var stepUnits = 6
    public var interval = 0.6
    private var lastUnits = 0
    private var lastAt = Date.distantPast
    private var lastText = ""
    private var lastFinal = ""

    public init() {}

    static func units(_ s: String) -> Int {
        let cjk = s.unicodeScalars.filter(CaptionText.isCJK).count
        let words = s.split(whereSeparator: { $0.isWhitespace || $0.unicodeScalars.contains(where: CaptionText.isCJK) })
            .filter { w in w.contains { $0.isLetter || $0.isNumber } }.count
        return cjk + words * 2
    }

    /// 这次要不要送去翻：要就返回送的文字并记下。
    public mutating func next(_ stable: String?, now: Date = Date()) -> String? {
        guard let t = stable?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
        // 这句刚定稿（delta 和 completed 几乎同时到，半句请求晚了一步）：整句翻译已经在路上，不再翻
        if !lastFinal.isEmpty, lastFinal.hasPrefix(t) { return nil }
        // 不是接着上次的前半句往下说：新的一句，从头算
        if !lastText.isEmpty, !t.hasPrefix(lastText) { lastUnits = 0; lastAt = .distantPast }
        let u = Self.units(t)
        guard u >= minUnits, u >= lastUnits + stepUnits, now.timeIntervalSince(lastAt) >= interval else { return nil }
        lastUnits = u; lastAt = now; lastText = t
        return t
    }

    /// 这一句定稿了：下一句从头算；晚到的同一句前半句不再翻。
    public mutating func reset(final: String = "") {
        lastUnits = 0; lastAt = .distantPast; lastText = ""
        lastFinal = final.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// 藏起译文末尾：返回 nil = 藏完就没东西了，先不显示。
    public static func mask(_ tr: String, target: String) -> String? {
        var t = tr.trimmingCharacters(in: .whitespacesAndNewlines)
        let trailing: Set<Character> = ["。", "，", "、", "？", "！", ".", ",", "?", "!", ";", "；", ":", "：", "…"]
        func strip() { while let l = t.last, trailing.contains(l) || l.isWhitespace { t.removeLast() } }
        strip()
        if ["zh", "ja", "ko"].contains(where: { target.hasPrefix($0) }) {
            guard t.count > 3 else { return nil }
            t = String(t.dropLast(3))
        } else {
            // 2.30：英文只藏最后 1 个词（以前 2 个，半句译文太短）
            var words = t.split(separator: " ", omittingEmptySubsequences: true)
            guard words.count > 2 else { return nil }
            words.removeLast(1)
            t = words.joined(separator: " ")
        }
        strip()
        return t.isEmpty ? nil : t
    }
}
