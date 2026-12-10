namespace AIMeetings.App;

public sealed record MindItem(int Id, string Text, int Depth, int Branch, int Side, RectangleF Frame, int? Parent);

/// <summary>Swift subtree-height layout: right-only or leaf-balanced bilateral branches.</summary>
public sealed class MindLayout
{
    public IReadOnlyList<MindItem> Items { get; private init; } = [];
    public SizeF Size { get; private init; }

    public static MindLayout Make(MindNode root, Func<string, int, SizeF> measure, float padding = 24, float hGap = 40, bool bilateral = true, float vGap1 = 22, float vGapN = 8)
    {
        var rootSize = measure(root.Text, 0);
        var items = new List<MindItem> { new(0, root.Text, 0, -1, 0, new RectangleF(PointF.Empty, rootSize), null) };
        static int Leaves(MindNode n) => n.Children.Count == 0 ? 1 : n.Children.Sum(Leaves);
        var right = new List<int>();
        var left = new List<int>();
        if (!bilateral || root.Children.Count < 4) right.AddRange(Enumerable.Range(0, root.Children.Count));
        else
        {
            var total = root.Children.Sum(Leaves);
            var acc = 0;
            for (var i = 0; i < root.Children.Count; i++)
                if (acc * 2 < total && i < root.Children.Count - 1) { right.Add(i); acc += Leaves(root.Children[i]); }
                else left.Add(i);
            left.Reverse();
        }
        float Gap(int depth) => depth <= 1 ? vGap1 : vGapN;
        // Cache subtree heights: placement must not repeatedly walk a deep subtree.
        var heights = new Dictionary<(MindNode, int), float>();
        float Height(MindNode node, int depth)
        {
            if (heights.TryGetValue((node, depth), out var cached)) return cached;
            var own = measure(node.Text, depth).Height;
            var height = node.Children.Count == 0 ? own : Math.Max(own, node.Children.Sum(n => Height(n, depth + 1)) + (node.Children.Count - 1) * Gap(depth + 1));
            heights[(node, depth)] = height;
            return height;
        }
        void Place(MindNode node, int depth, int branch, int side, float top, float anchorX, int parent)
        {
            var size = measure(node.Text, depth);
            var height = Height(node, depth);
            var frame = new RectangleF(side > 0 ? anchorX + hGap : anchorX - hGap - size.Width, top + (height - size.Height) / 2, size.Width, size.Height);
            var id = items.Count;
            items.Add(new MindItem(id, node.Text, depth, branch, side, frame, parent));
            if (node.Children.Count == 0) return;
            var kidsHeight = node.Children.Sum(n => Height(n, depth + 1)) + (node.Children.Count - 1) * Gap(depth + 1);
            var y = top + (height - kidsHeight) / 2;
            foreach (var child in node.Children)
            {
                Place(child, depth + 1, branch, side, y, side > 0 ? frame.Right : frame.Left, id);
                y += Height(child, depth + 1) + Gap(depth + 1);
            }
        }
        foreach (var (side, indices) in new[] { (1, right), (-1, left) })
        {
            if (indices.Count == 0) continue;
            var block = indices.Sum(i => Height(root.Children[i], 1)) + (indices.Count - 1) * Gap(1);
            var y = rootSize.Height / 2 - block / 2;
            foreach (var i in indices)
            {
                Place(root.Children[i], 1, i, side, y, side > 0 ? rootSize.Width : 0, 0);
                y += Height(root.Children[i], 1) + Gap(1);
            }
        }
        var minX = items.Min(i => i.Frame.Left);
        var minY = items.Min(i => i.Frame.Top);
        var maxX = items.Max(i => i.Frame.Right);
        var maxY = items.Max(i => i.Frame.Bottom);
        return new MindLayout
        {
            Items = items.Select(i => { var f = i.Frame; f.Offset(padding - minX, padding - minY); return i with { Frame = f }; }).ToArray(),
            Size = new SizeF(maxX - minX + 2 * padding, maxY - minY + 2 * padding)
        };
    }
}
