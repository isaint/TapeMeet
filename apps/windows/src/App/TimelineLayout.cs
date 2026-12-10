namespace AIMeetings.App;

public enum TimelineKind { Pill, Card, Now }
public sealed record TimelineItem(int Id, TimelineKind Kind, string Text, int Section, RectangleF Frame);
public sealed record TimelineLink(PointF From, PointF To, int Section);

/// <summary>Port of the Swift alternating timeline, independent of GDI.</summary>
public sealed class TimelineLayout
{
    public IReadOnlyList<TimelineItem> Items { get; private init; } = [];
    public IReadOnlyList<TimelineLink> Links { get; private init; } = [];
    public float SpineX { get; private init; }
    public float SpineTop { get; private init; }
    public float SpineBottom { get; private init; }
    public bool Wide { get; private init; }
    public SizeF Size { get; private init; }

    public static IReadOnlyList<string> Cards(MindNode topic) => topic.Children.Select(n => n.Children.Count == 0 ? n.Text : n.Text + "：" + string.Join("；", n.Children.Select(c => c.Text))).ToArray();

    public static TimelineLayout Make(MindNode map, string now, float width, Func<TimelineKind, string, float, SizeF> measure, float padding = 20)
    {
        var w = Math.Max(width, 300);
        var wide = w >= 640;
        const float sectionGap = 26, cardGap = 10;
        var spineX = wide ? MathF.Round(w / 2) : padding + 10;
        var pillMax = wide ? 132 : w - padding * 2 - 24;
        // A long centered pill must not overlap cards on either side.
        var inset = wide ? pillMax / 2 + 16 : 30;
        var cardWidth = wide ? w / 2 - inset - padding : w - (spineX + inset) - padding;
        var y = padding + 6;
        var spineTop = y;
        y += 10;
        var sideBottom = new[] { y - sectionGap, y - sectionGap };
        var lastPillBottom = y - 14;
        var end = y;
        var items = new List<TimelineItem>();
        var links = new List<TimelineLink>();
        for (var i = 0; i < map.Children.Count; i++)
        {
            var topic = map.Children[i];
            var side = wide && i % 2 != 0 ? -1 : 1;
            var ps = measure(TimelineKind.Pill, topic.Text, pillMax);
            var texts = Cards(topic);
            var sizes = texts.Select(t => measure(TimelineKind.Card, t, cardWidth)).ToArray();
            var cardsHeight = sizes.Sum(s => s.Height) + Math.Max(0, sizes.Length - 1) * cardGap;
            if (wide)
            {
                var h = Math.Max(cardsHeight, ps.Height);
                var si = side > 0 ? 0 : 1;
                var top = Math.Max(sideBottom[si] + sectionGap, lastPillBottom + 30 - (h - ps.Height) / 2);
                var pill = new RectangleF(spineX - ps.Width / 2, top + (h - ps.Height) / 2, ps.Width, ps.Height);
                items.Add(new TimelineItem(items.Count, TimelineKind.Pill, topic.Text, i, pill));
                var cy = top + (h - cardsHeight) / 2;
                for (var j = 0; j < texts.Count; j++)
                {
                    var s = sizes[j];
                    var frame = new RectangleF(side > 0 ? spineX + inset : spineX - inset - s.Width, cy, s.Width, s.Height);
                    items.Add(new TimelineItem(items.Count, TimelineKind.Card, texts[j], i, frame));
                    links.Add(new TimelineLink(new PointF(side > 0 ? pill.Right : pill.Left, pill.Top + pill.Height / 2), new PointF(side > 0 ? frame.Left : frame.Right, frame.Top + frame.Height / 2), i));
                    cy += s.Height + cardGap;
                }
                sideBottom[si] = top + h;
                lastPillBottom = pill.Bottom;
                end = Math.Max(end, top + h);
            }
            else
            {
                var pill = new RectangleF(spineX + 14, y, ps.Width, ps.Height);
                items.Add(new TimelineItem(items.Count, TimelineKind.Pill, topic.Text, i, pill));
                links.Add(new TimelineLink(new PointF(spineX, pill.Top + pill.Height / 2), new PointF(pill.Left, pill.Top + pill.Height / 2), i));
                var cy = pill.Bottom + 8;
                for (var j = 0; j < texts.Count; j++)
                {
                    var s = sizes[j];
                    var frame = new RectangleF(spineX + inset, cy, s.Width, s.Height);
                    items.Add(new TimelineItem(items.Count, TimelineKind.Card, texts[j], i, frame));
                    links.Add(new TimelineLink(new PointF(pill.Left + 10, pill.Bottom), new PointF(frame.Left, frame.Top + frame.Height / 2), i));
                    cy += s.Height + cardGap - 2;
                }
                y = Math.Max(cy - (cardGap - 2), pill.Bottom) + sectionGap;
                end = y - sectionGap;
            }
        }
        y = end + sectionGap;
        var spineBottom = y;
        if (!string.IsNullOrWhiteSpace(now))
        {
            var x = spineX + 18;
            var size = measure(TimelineKind.Now, now.Trim(), w - padding - x);
            items.Add(new TimelineItem(items.Count, TimelineKind.Now, now.Trim(), -1, new RectangleF(x, y - 2, size.Width, size.Height)));
            y += Math.Max(size.Height, 14) + padding;
        }
        else y += 14 + padding;
        return new TimelineLayout { Items = items, Links = links, Wide = wide, SpineX = spineX, SpineTop = spineTop, SpineBottom = spineBottom, Size = new SizeF(w, y) };
    }
}
