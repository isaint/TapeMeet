import EventKit
import Foundation

/// 录音开始时从 macOS 日历找「正在进行」的会议：标题、参会人（名字 + 邮箱）。
/// 只读，不改日历；没授权就什么都不做。
public enum CalendarContext {
    private static let store = EKEventStore()

    public static func requestAccess() async -> Bool {
        if EKEventStore.authorizationStatus(for: .event) == .fullAccess { return true }
        return (try? await store.requestFullAccessToEvents()) ?? false
    }

    /// 返回 meta 用的字典；找不到返回 nil。窗口：开始前 15 分钟到结束后 10 分钟，取和现在重叠最多、非全天、有参会人的那个。
    public static func current(now: Date = Date(), appTitle: String? = nil) -> [String: Any]? {
        eventKitCurrent(now: now, appTitle: appTitle)
    }

    static func eventKitCurrent(now: Date, appTitle: String?) -> [String: Any]? {
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else { return nil }
        let pred = store.predicateForEvents(withStart: now.addingTimeInterval(-6 * 3600), end: now.addingTimeInterval(3600), calendars: nil)
        let events = store.events(matching: pred).filter { e in
            !e.isAllDay && !isCanceled(e) &&
                e.startDate.addingTimeInterval(-15 * 60) <= now && e.endDate.addingTimeInterval(10 * 60) >= now
        }
        return pick(events, near: now, appTitle: appTitle)
    }

    public static func forRecording(start: Date, end: Date, appTitle: String? = nil) -> [String: Any]? {
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess, end > start else { return nil }
        let pred = store.predicateForEvents(withStart: start.addingTimeInterval(-6 * 3600), end: end.addingTimeInterval(3600), calendars: nil)
        let need = min((end.timeIntervalSince(start)) / 2, 10 * 60)
        let events = store.events(matching: pred).filter { e in
            guard !e.isAllDay, !isCanceled(e) else { return false }
            return overlap(e.startDate, e.endDate, start, end) >= need
        }
        return pick(events, near: start, appTitle: appTitle)
    }

    /// 参会人名字列表（去重，最多 limit 人）。
    public static func participantNames(_ cal: [String: Any], limit: Int = 40, includeMe: Bool = true) -> [String] {
        guard let list = cal["participants"] as? [[String: Any]] else { return [] }
        var seen = Set<String>()
        var out: [String] = []
        for p in list {
            if !includeMe, (p["me"] as? Bool) == true { continue }
            let raw = (p["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let name = raw.isEmpty ? (p["email"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines) : raw
            guard !name.isEmpty, seen.insert(name.lowercased()).inserted else { continue }
            out.append(name)
            if out.count >= limit { break }
        }
        return out
    }

    static func overlap(_ a0: Date, _ a1: Date, _ b0: Date, _ b1: Date) -> TimeInterval {
        max(0, min(a1, b1).timeIntervalSince(max(a0, b0)))
    }

    static func isCanceled(_ e: EKEvent) -> Bool {
        e.status == .canceled || isCanceledTitle(e.title ?? "")
    }

    static func isCanceledTitle(_ t: String) -> Bool {
        let s = t.trimmingCharacters(in: .whitespaces).lowercased()
        return ["canceled:", "cancelled:", "已取消:", "已取消：", "取消:", "取消："].contains { s.hasPrefix($0) }
    }

    private static func pick(_ events: [EKEvent], near now: Date, appTitle: String?) -> [String: Any]? {
        func score(_ e: EKEvent) -> Double {
            var s = 0.0
            if let a = e.attendees, !a.isEmpty { s += 2 }
            if let t = appTitle, !t.isEmpty, e.title.map({ t.localizedCaseInsensitiveContains($0) || $0.localizedCaseInsensitiveContains(t) }) == true { s += 3 }
            s -= abs(e.startDate.timeIntervalSince(now)) / 3600
            return s
        }
        guard let e = events.max(by: { score($0) < score($1) }) else { return nil }
        let people: [[String: Any]] = (e.attendees ?? []).map { p in
            let email = p.url.absoluteString.replacingOccurrences(of: "mailto:", with: "")
            return ["name": p.name ?? "", "email": email, "organizer": p.isCurrentUser ? false : (e.organizer?.url == p.url),
                    "me": p.isCurrentUser]
        }
        let iso = ISO8601DateFormatter()
        return ["title": e.title ?? "", "startAt": iso.string(from: e.startDate), "endAt": iso.string(from: e.endDate),
                "eventIdentifier": e.eventIdentifier ?? "", "participants": people, "source": "eventkit"]
    }
}
