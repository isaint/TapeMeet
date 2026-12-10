import CoreGraphics
import Foundation

/// 2.26：会中「AI 视图」时间线排版（参考飞书会议 AI 视图 / 飞书录音「实时总结」）：
/// 中间一根竖线（时间往下走），每个话题是竖线上的一个小标签，它的要点是旁边一组浅色卡片，
/// 用同色曲线连到标签；宽的时候话题左右交替，窄的时候都在右边；最后是箭头 +「当前正在聊」。
/// 只算位置，不画；文字大小由调用方量（measure(种类, 文字, 最大宽) -> 尺寸）。
public struct TimelineLayout: Sendable, Equatable {
    public enum Kind: Sendable, Equatable { case pill, card, now }
    public struct Item: Sendable, Equatable, Identifiable {
        public let id: Int
        public let kind: Kind
        public let text: String
        /// 第几个话题（决定颜色）；「当前正在聊」是 -1。
        public let section: Int
        public var frame: CGRect
    }
    public struct Link: Sendable, Equatable { public let from: CGPoint; public let to: CGPoint; public let section: Int }

    public var items: [Item] = []
    public var links: [Link] = []
    public var spineX: CGFloat = 0
    public var spineTop: CGFloat = 0
    public var spineBottom: CGFloat = 0
    public var wide = false
    public var size: CGSize = .zero

    /// 话题下面的卡片文字：要点有下一层时写成「要点：下一层；下一层」。
    public static func cards(_ topic: MindNode) -> [String] {
        topic.c.map { k in k.c.isEmpty ? k.t : k.t + "：" + k.c.map(\.t).joined(separator: "；") }
    }

    public static func make(_ map: MindNode, now: String, width: CGFloat, padding: CGFloat = 20,
                            measure: (Kind, String, CGFloat) -> CGSize) -> TimelineLayout {
        var l = TimelineLayout()
        let W = max(width, 300)
        l.wide = W >= 640
        let sectionGap: CGFloat = 26, cardGap: CGFloat = 10
        l.spineX = l.wide ? (W / 2).rounded() : padding + 10
        let pillMax: CGFloat = l.wide ? 132 : W - padding * 2 - 24
        let cardInset: CGFloat = l.wide ? 64 : 30
        let cardW = l.wide ? W / 2 - cardInset - padding : W - (l.spineX + cardInset) - padding

        var y = padding + 6
        l.spineTop = y
        y += 10
        // 宽版左右交替：同一边的上一组卡片下面接着排，另一边的可以错开往上挤，只要标签不叠
        var sideBottom: [CGFloat] = [y - sectionGap, y - sectionGap]
        var lastPillBottom = y - 14
        var end = y
        for (i, topic) in map.c.enumerated() {
            let side: CGFloat = l.wide ? (i % 2 == 0 ? 1 : -1) : 1
            let ps = measure(.pill, topic.t, pillMax)
            let texts = cards(topic)
            let sizes = texts.map { measure(.card, $0, cardW) }
            let cardsH = sizes.map(\.height).reduce(0, +) + CGFloat(max(0, sizes.count - 1)) * cardGap

            if l.wide {
                let h = max(cardsH, ps.height)
                let si = side > 0 ? 0 : 1
                let top = max(sideBottom[si] + sectionGap, lastPillBottom + 30 - (h - ps.height) / 2)
                let pill = CGRect(x: l.spineX - ps.width / 2, y: top + (h - ps.height) / 2, width: ps.width, height: ps.height)
                l.items.append(Item(id: l.items.count, kind: .pill, text: topic.t, section: i, frame: pill))
                var cy = top + (h - cardsH) / 2
                for (t, s) in zip(texts, sizes) {
                    let x = side > 0 ? l.spineX + cardInset : l.spineX - cardInset - s.width
                    let f = CGRect(x: x, y: cy, width: s.width, height: s.height)
                    l.items.append(Item(id: l.items.count, kind: .card, text: t, section: i, frame: f))
                    l.links.append(Link(from: CGPoint(x: side > 0 ? pill.maxX : pill.minX, y: pill.midY),
                                        to: CGPoint(x: side > 0 ? f.minX : f.maxX, y: f.midY), section: i))
                    cy += s.height + cardGap
                }
                sideBottom[si] = top + h
                lastPillBottom = pill.maxY
                end = max(end, top + h)
            } else {
                let pill = CGRect(x: l.spineX + 14, y: y, width: ps.width, height: ps.height)
                l.items.append(Item(id: l.items.count, kind: .pill, text: topic.t, section: i, frame: pill))
                l.links.append(Link(from: CGPoint(x: l.spineX, y: pill.midY), to: CGPoint(x: pill.minX, y: pill.midY), section: i))
                var cy = pill.maxY + 8
                for (t, s) in zip(texts, sizes) {
                    let f = CGRect(x: l.spineX + cardInset, y: cy, width: s.width, height: s.height)
                    l.items.append(Item(id: l.items.count, kind: .card, text: t, section: i, frame: f))
                    l.links.append(Link(from: CGPoint(x: pill.minX + 10, y: pill.maxY), to: CGPoint(x: f.minX, y: f.midY), section: i))
                    cy += s.height + cardGap - 2
                }
                y = max(cy - (cardGap - 2), pill.maxY) + sectionGap
                end = y - sectionGap
            }
        }
        y = end + sectionGap
        l.spineBottom = y
        let nowText = now.trimmingCharacters(in: .whitespacesAndNewlines)
        if !nowText.isEmpty {
            let x = l.spineX + 18
            let s = measure(.now, nowText, W - padding - x)
            l.items.append(Item(id: l.items.count, kind: .now, text: nowText, section: -1,
                                frame: CGRect(x: x, y: y - 2, width: s.width, height: s.height)))
            y += max(s.height, 14) + padding
        } else {
            y += 14 + padding
        }
        l.size = CGSize(width: W, height: y)
        return l
    }
}
