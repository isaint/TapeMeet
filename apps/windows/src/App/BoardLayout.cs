using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace AIMeetings.App;

public sealed record BoardSection(string Title, string At, IReadOnlyList<string> Bullets);
public sealed record BoardStat(string Value, string Label, int Section);

public sealed class BoardContent
{
    public string Title { get; init; } = "";
    public string Brief { get; init; } = "";
    public string Now { get; init; } = "";
    public string Metadata { get; init; } = "";
    public IReadOnlyList<string> Keywords { get; init; } = [];
    public IReadOnlyList<BoardSection> Sections { get; init; } = [];
    public IReadOnlyList<BoardStat> Stats { get; init; } = [];
    public IReadOnlyList<string> Decided { get; init; } = [];
    public IReadOnlyList<string> Open { get; init; } = [];
    public IReadOnlyList<string> Todos { get; init; } = [];
    public IReadOnlyList<string> Speakers { get; init; } = [];

    public static BoardContent Make(MeetingState state, string title = "", string now = "", string metadata = "", IReadOnlyList<MeetingSpeaker>? speakers = null)
    {
        var map = state.Map is { Children.Count: > 0 } ? state.Map : null;
        var sections = new List<BoardSection>();
        var from = 0;
        if (map is not null)
        {
            foreach (var topic in map.Children)
            {
                var index = ChapterIndex(topic.Text, state.Chapters, from) ?? ChapterIndex(topic.Text, state.Chapters, 0);
                sections.Add(new BoardSection(topic.Text, index is { } i ? state.Chapters[i].At : "", TimelineLayout.Cards(topic)));
                if (index is { } found) from = Math.Max(from, found + 1);
            }
        }
        else sections.AddRange(state.Chapters.Select(c => new BoardSection(c.Title, c.At, c.Summary.Length == 0 ? [] : [c.Summary])));
        return new BoardContent
        {
            Title = title.Length > 0 ? title : map?.Text ?? state.Topic,
            Brief = state.Brief, Now = now, Metadata = metadata, Keywords = state.Keywords,
            Sections = sections, Stats = CollectStats(sections), Decided = state.Decided, Open = state.Open,
            Todos = state.Todos.Select(t => t.Display).ToArray(),
            Speakers = (speakers ?? []).Select(s => $"{s.Name} · {Math.Round(s.Share * 100).ToString("0", CultureInfo.InvariantCulture)}% · {s.Lines} 句").ToArray()
        };
    }

    public static int? ChapterIndex(string topic, IReadOnlyList<MeetingChapter> chapters, int from)
    {
        static string Fold(string text) => string.Concat(text.Normalize(NormalizationForm.FormKC).ToLowerInvariant().EnumerateRunes().Where(Rune.IsLetterOrDigit));
        static HashSet<string> Grams(string text) => text.Length < 2 ? [text] : Enumerable.Range(0, text.Length - 1).Select(i => text.Substring(i, 2)).ToHashSet();
        var key = Fold(topic);
        if (key.Length == 0) return null;
        var grams = Grams(key);
        for (var i = Math.Max(0, from); i < chapters.Count; i++)
        {
            var candidate = Fold(chapters[i].Title);
            if (candidate.Length > 0 && (candidate.Contains(key, StringComparison.Ordinal) || key.Contains(candidate, StringComparison.Ordinal) ||
                (double)grams.Intersect(Grams(candidate)).Count() / grams.Count >= 0.5)) return i;
        }
        return null;
    }

    private static readonly Regex NumberPattern = new(@"(?<![\w.])(?:\d{1,2}\s*月\s*\d{1,2}\s*日|[$¥€£]?\d+(?:[.,]\d+)?\s*(?:%|％|千万|百万|万|亿|bn|BN|[BMK](?![a-zA-Z])|倍|人|名|个月|个|天|周|年|小时|分钟))", RegexOptions.CultureInvariant, TimeSpan.FromSeconds(1));
    public static IReadOnlyList<BoardStat> CollectStats(IReadOnlyList<BoardSection> sections, int limit = 4)
    {
        var candidates = sections.Select((s, i) => new Queue<BoardStat>(s.Bullets.SelectMany(b => b.Split('；', ';')).Select(b => Stat(b, s.Title, i)).OfType<BoardStat>())).ToArray();
        var result = new List<BoardStat>();
        var seen = new HashSet<string>();
        while (result.Count < limit && candidates.Any(q => q.Count > 0))
            foreach (var queue in candidates)
                if (queue.Count > 0 && result.Count < limit)
                {
                    var stat = queue.Dequeue();
                    if (seen.Add(stat.Value.Replace(" ", "", StringComparison.Ordinal))) result.Add(stat);
                }
        return result;
    }

    private static BoardStat? Stat(string text, string fallback, int section)
    {
        var colon = text.IndexOf('：');
        if (colon is >= 0 and <= 14 && NumberPattern.IsMatch(text[..colon])) text = text[..colon];
        var match = NumberPattern.Match(text);
        if (!match.Success) return null;
        const string trim = " ：:，,、；;。（）()-—";
        var before = text[..match.Index].Trim(trim.ToCharArray());
        var after = text[(match.Index + match.Length)..].Trim(trim.ToCharArray());
        var label = before.Length == 0 ? after : after.Length == 0 ? before : fallback;
        if (label.Length < 2) label = fallback;
        // Do not truncate labels: measured cards grow to retain the full text.
        return new BoardStat(match.Value.Trim(), label, section);
    }
}

public enum BoardBoxKind { Header, Stat, Section, Bar, List, Dot }
public enum BoardTextKind { Title, Brief, Now, Metadata, Keywords, StatValue, StatLabel, Number, SectionTitle, Time, Bullet, ListTitle }
public sealed record BoardRect(int Id, BoardBoxKind Kind, int Tone, RectangleF Frame);
public sealed record BoardLabel(int Id, BoardTextKind Kind, string Text, int Tone, RectangleF Frame);

/// <summary>Swift BoardLayout geometry, with no graphics calls. The caller measures wrapped text.</summary>
public sealed class BoardLayout
{
    public IReadOnlyList<BoardRect> Rects { get; private init; } = [];
    public IReadOnlyList<BoardLabel> Labels { get; private init; } = [];
    public int Columns { get; private init; }
    public SizeF Size { get; private init; }

    public static BoardLayout Make(BoardContent content, float width, Func<BoardTextKind, string, float, SizeF> measure, float padding = 16, float gap = 12)
    {
        var w = Math.Max(width, 300);
        var columns = w >= 1080 ? 3 : w >= 620 ? 2 : 1;
        var inner = w - 2 * padding;
        const float pad = 14;
        var y = padding;
        var rects = new List<BoardRect>();
        var labels = new List<BoardLabel>();
        void Rect(BoardBoxKind kind, int tone, RectangleF frame) => rects.Add(new BoardRect(rects.Count, kind, tone, frame));
        float Label(BoardTextKind kind, string text, int tone, float x, float top, float maxWidth, bool place)
        {
            var size = measure(kind, text, maxWidth);
            if (place) labels.Add(new BoardLabel(labels.Count, kind, text, tone, new RectangleF(x, top, maxWidth, size.Height)));
            return size.Height;
        }
        var hy = y + pad;
        hy += Label(BoardTextKind.Title, content.Title.Length == 0 ? "会议画板" : content.Title, -1, padding + pad, hy, inner - 2 * pad, true);
        foreach (var (kind, text) in new[] { (BoardTextKind.Metadata, content.Metadata), (BoardTextKind.Brief, content.Brief),
                     (BoardTextKind.Keywords, content.Keywords.Count > 0 ? "关键词：" + string.Join(" · ", content.Keywords) : ""), (BoardTextKind.Now, content.Now) })
            if (!string.IsNullOrWhiteSpace(text)) { hy += 6; hy += Label(kind, text, -1, padding + pad, hy, inner - 2 * pad, true); }
        hy += pad;
        Rect(BoardBoxKind.Header, -1, new RectangleF(padding, y, inner, hy - y));
        y = hy + gap;

        void Grid<T>(IReadOnlyList<T> values, int perRow, Func<T, float, float, float, bool, float> card)
        {
            for (var i = 0; i < values.Count; i += perRow)
            {
                var row = values.Skip(i).Take(perRow).ToArray();
                var cw = MathF.Floor((inner - gap * (row.Length - 1)) / row.Length);
                var height = row.Max(value => card(value, 0, 0, cw, false));
                for (var j = 0; j < row.Length; j++)
                {
                    var start = rects.Count;
                    card(row[j], padding + j * (cw + gap), y, cw, true);
                    var index = rects.FindIndex(start, r => r.Kind is BoardBoxKind.Stat or BoardBoxKind.Section or BoardBoxKind.List);
                    var frame = rects[index].Frame;
                    frame.Height = height;
                    rects[index] = rects[index] with { Frame = frame };
                }
                y += height + gap;
            }
        }
        Grid(content.Stats, columns == 1 ? 2 : Math.Max(1, Math.Min(4, content.Stats.Count)), (s, x, top, cw, place) =>
        {
            var h = pad - 2;
            h += Label(BoardTextKind.StatValue, s.Value, s.Section, x + pad, top + h, cw - 2 * pad, place);
            h += 2;
            h += Label(BoardTextKind.StatLabel, s.Label, s.Section, x + pad, top + h, cw - 2 * pad, place);
            h += pad - 2;
            if (place) Rect(BoardBoxKind.Stat, s.Section, new RectangleF(x, top, cw, h));
            return h;
        });

        float Card(BoardBoxKind kind, int tone, string number, string title, string at, IReadOnlyList<string> items, float x, float top, float cw, bool place)
        {
            var titleKind = kind == BoardBoxKind.Section ? BoardTextKind.SectionTitle : BoardTextKind.ListTitle;
            // Separate time from the title instead of reserving a fixed-width slot: long titles and timestamps never collide.
            var heading = (number.Length > 0 ? number + "  " : "") + title;
            var th = Label(titleKind, heading, tone, x + 12, top + 9, cw - 24, place);
            var barHeight = th + 18;
            if (at.Length > 0) barHeight += Label(BoardTextKind.Time, at, tone, x + 12, top + barHeight - 3, cw - 24, place) + 3;
            var h = barHeight + 10;
            var boxIndex = rects.Count;
            if (place) { Rect(kind, tone, new RectangleF(x, top, cw, 0)); Rect(BoardBoxKind.Bar, tone, new RectangleF(x, top, cw, barHeight)); }
            var lineHeight = measure(BoardTextKind.Bullet, "字", 100).Height;
            foreach (var item in items)
            {
                var height = Label(BoardTextKind.Bullet, item, tone, x + 26, top + h, cw - 38, place);
                if (place) Rect(BoardBoxKind.Dot, tone, new RectangleF(x + 13, top + h + Math.Min(lineHeight, height) / 2 - 2.5f, 5, 5));
                h += height + 6;
            }
            h += 4;
            if (place) rects[boxIndex] = rects[boxIndex] with { Frame = new RectangleF(x, top, cw, h) };
            return h;
        }
        var indexed = content.Sections.Select((s, i) => (Section: s, Index: i)).ToArray();
        Grid(indexed, columns, (s, x, top, cw, place) => Card(BoardBoxKind.Section, s.Index, (s.Index + 1).ToString("00", CultureInfo.InvariantCulture), s.Section.Title, s.Section.At, s.Section.Bullets, x, top, cw, place));
        var lists = new[] { (-2, "已定", content.Decided), (-3, "未定", content.Open), (-4, "待办", content.Todos) }.Where(s => s.Item3.Count > 0).ToArray();
        Grid(lists, columns == 1 ? 1 : Math.Max(1, lists.Length), (s, x, top, cw, place) => Card(BoardBoxKind.List, s.Item1, "", $"{s.Item2} · {s.Item3.Count}", "", s.Item3, x, top, cw, place));
        if (content.Speakers.Count > 0)
            Grid(new[] { content.Speakers }, 1, (s, x, top, cw, place) => Card(BoardBoxKind.List, -5, "", "谁说了多少", "", s, x, top, cw, place));
        if (content.Sections.Count == 0 && lists.Length == 0)
            Grid(new[] { "暂无内容" }, 1, (s, x, top, cw, place) => Card(BoardBoxKind.List, -1, "", s, "", [], x, top, cw, place));
        return new BoardLayout { Columns = columns, Rects = rects.Select((r, i) => r with { Id = i }).ToArray(), Labels = labels, Size = new SizeF(w, y - gap + padding) };
    }
}
