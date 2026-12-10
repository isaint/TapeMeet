import CoreGraphics
import Foundation

/// 2.25.1：脑图排版（参考飞书思维导图 / 妙记的「思维导图」）。
/// 根在中间，一级话题分到左右两边（按叶子数平衡；少于 4 个只往右长），子树各自垂直居中，
/// 子节点紧跟父节点右（左）边，不按列对齐。只算位置，不画；文字大小由调用方量（measure）。
public struct MindLayout: Sendable, Equatable {
    public struct Item: Sendable, Equatable, Identifiable {
        public let id: Int
        public let text: String
        public let depth: Int
        /// 一级话题的序号（决定颜色）；根是 -1。
        public let branch: Int
        /// 1 = 往右，-1 = 往左，0 = 根。
        public let side: Int
        public var frame: CGRect
        public let parent: Int?
    }

    public var items: [Item]
    public var size: CGSize

    /// bilateral = false：飞书默认的「逻辑图（向右）」，根在最左，全部往右长。
    public static func make(_ root: MindNode, padding: CGFloat = 24, hGap: CGFloat = 40, bilateral: Bool = true,
                            vGap1: CGFloat = 22, vGapN: CGFloat = 8,
                            measure: (String, Int) -> CGSize) -> MindLayout {
        var items: [Item] = []
        // 根
        let rs = measure(root.t, 0)
        items.append(Item(id: 0, text: root.t, depth: 0, branch: -1, side: 0, frame: CGRect(origin: .zero, size: rs), parent: nil))

        // 分边：叶子数平衡，右边先放
        func leaves(_ n: MindNode) -> Int { n.c.isEmpty ? 1 : n.c.map(leaves).reduce(0, +) }
        // 右边按顺序放，叶子数够一半就停，剩下的放左边（从下往上读，像飞书那样顺时针）
        var right: [Int] = [], left: [Int] = []
        if !bilateral || root.c.count < 4 {
            right = Array(root.c.indices)
        } else {
            let total = root.c.map(leaves).reduce(0, +)
            var acc = 0
            for (i, k) in root.c.enumerated() {
                if acc * 2 < total && i < root.c.count - 1 { right.append(i); acc += leaves(k) } else { left.append(i) }
            }
            left.reverse()
        }

        func vGap(_ depth: Int) -> CGFloat { depth <= 1 ? vGap1 : vGapN }

        // 子树高度
        func height(_ n: MindNode, _ depth: Int) -> CGFloat {
            let own = measure(n.t, depth).height
            guard !n.c.isEmpty else { return own }
            let kids = n.c.map { height($0, depth + 1) }.reduce(0, +) + CGFloat(n.c.count - 1) * vGap(depth + 1)
            return max(own, kids)
        }

        // 放一棵子树：top = 子树块的上沿，anchorX = 父节点边缘（右边时是父的 maxX，左边时是父的 minX）
        func place(_ n: MindNode, depth: Int, branch: Int, side: Int, top: CGFloat, anchorX: CGFloat, parent: Int) {
            let s = measure(n.t, depth)
            let h = height(n, depth)
            let x = side > 0 ? anchorX + hGap : anchorX - hGap - s.width
            let f = CGRect(x: x, y: top + (h - s.height) / 2, width: s.width, height: s.height)
            let id = items.count
            items.append(Item(id: id, text: n.t, depth: depth, branch: branch, side: side, frame: f, parent: parent))
            guard !n.c.isEmpty else { return }
            let kidsH = n.c.map { height($0, depth + 1) }.reduce(0, +) + CGFloat(n.c.count - 1) * vGap(depth + 1)
            var y = top + (h - kidsH) / 2
            for k in n.c {
                place(k, depth: depth + 1, branch: branch, side: side, top: y, anchorX: side > 0 ? f.maxX : f.minX, parent: id)
                y += height(k, depth + 1) + vGap(depth + 1)
            }
        }

        func block(_ idx: [Int]) -> CGFloat {
            guard !idx.isEmpty else { return 0 }
            return idx.map { height(root.c[$0], 1) }.reduce(0, +) + CGFloat(idx.count - 1) * vGap(1)
        }
        let rf = items[0].frame
        for (side, idx) in [(1, right), (-1, left)] where !idx.isEmpty {
            var y = rf.midY - block(idx) / 2
            for i in idx {
                place(root.c[i], depth: 1, branch: i, side: side, top: y, anchorX: side > 0 ? rf.maxX : rf.minX, parent: 0)
                y += height(root.c[i], 1) + vGap(1)
            }
        }

        // 平移到 (padding, padding) 起
        let minX = items.map(\.frame.minX).min() ?? 0, minY = items.map(\.frame.minY).min() ?? 0
        let maxX = items.map(\.frame.maxX).max() ?? 0, maxY = items.map(\.frame.maxY).max() ?? 0
        for i in items.indices { items[i].frame = items[i].frame.offsetBy(dx: padding - minX, dy: padding - minY) }
        return MindLayout(items: items, size: CGSize(width: maxX - minX + padding * 2, height: maxY - minY + padding * 2))
    }
}
