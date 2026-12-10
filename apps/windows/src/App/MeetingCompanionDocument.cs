using System.Text.Json;

namespace AIMeetings.App;

public sealed record MindNode(string Text, IReadOnlyList<MindNode> Children)
{
    public MindNode(string text) : this(text, Array.Empty<MindNode>()) { }
    public int Count => 1 + Children.Sum(n => n.Count);
}

public sealed record MeetingChapter(string At, string Title, string Summary);
public sealed record MeetingTodo(string Who, string What, string Due, string At)
{
    public string Display => (string.IsNullOrWhiteSpace(Who) ? "" : Who.Trim() + "：") + What +
        (string.IsNullOrWhiteSpace(Due) || What.Contains(Due.Trim(), StringComparison.Ordinal) ? "" : "（" + Due.Trim() + "）");
}
public sealed record MeetingPoint(string At, string Text);
public sealed record MeetingSpeaker(string Name, double Share, int Lines);

public sealed class MeetingState
{
    public string Topic { get; init; } = "";
    public string Brief { get; init; } = "";
    public IReadOnlyList<string> Keywords { get; init; } = [];
    public IReadOnlyList<MeetingChapter> Chapters { get; init; } = [];
    public IReadOnlyList<MeetingTodo> Todos { get; init; } = [];
    public MindNode? Map { get; init; }
    public IReadOnlyList<MeetingPoint> Points { get; init; } = [];
    public IReadOnlyList<string> Decided { get; init; } = [];
    public IReadOnlyList<string> Open { get; init; } = [];
    public string Screen { get; init; } = "";
    public double UpdatedAt { get; init; }
    public int Lines { get; init; }
    public int Pages { get; init; }
}

public sealed class MeetingCompanionDocument
{
    public const string Schema = "aimeetings-companion/1";
    public const int MaximumFileBytes = 8 * 1024 * 1024;
    public string Title { get; init; } = "";
    public string App { get; init; } = "";
    public string Started { get; init; } = "";
    public string Stem { get; init; } = "";
    public MeetingState State { get; init; } = new();
    public IReadOnlyList<MeetingSpeaker> Speakers { get; init; } = [];
    public bool Live { get; init; }

    public static MeetingCompanionDocument Load(string path)
    {
        // Stream with a hard limit, including a file that grows while being read.
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        using var buffer = new MemoryStream();
        var block = new byte[8192];
        int count;
        while ((count = stream.Read(block)) > 0)
        {
            if (buffer.Length + count > MaximumFileBytes)
                throw new FormatException("Companion input exceeds the size limit.");
            buffer.Write(block, 0, count);
        }
        var bytes = buffer.ToArray();
        var offset = bytes.AsSpan().StartsWith(new byte[] { 0xef, 0xbb, 0xbf }) ? 3 : 0;
        return Parse(new System.Text.UTF8Encoding(false, true).GetString(bytes, offset, bytes.Length - offset));
    }

    public static MeetingCompanionDocument Parse(string json)
    {
        try
        {
            using var parsed = JsonDocument.Parse(json, new JsonDocumentOptions { MaxDepth = 128 });
            var root = parsed.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
                throw new FormatException("Companion input must be a JSON object.");
            var schema = Field(root, "schema");
            if (schema.ValueKind != JsonValueKind.Undefined &&
                (schema.ValueKind != JsonValueKind.String || schema.GetString() != Schema))
                throw new FormatException("Unsupported companion schema.");
            var state = Field(root, "state");
            return new MeetingCompanionDocument
            {
                Title = Text(root, "title"), App = Text(root, "app"), Started = Text(root, "started"), Stem = Text(root, "stem"),
                Live = Field(root, "live").ValueKind == JsonValueKind.True,
                State = new MeetingState
                {
                    Topic = Text(state, "topic"), Brief = Text(state, "brief"), Screen = Text(state, "screen"),
                    Keywords = Strings(Field(state, "keywords"), 10),
                    Chapters = Objects(Field(state, "chapters"), 12).Select(c => new MeetingChapter(Text(c, "at"), Text(c, "title"), Text(c, "summary")))
                        .Where(c => c.Title.Length > 0).ToArray(),
                    Todos = Objects(Field(state, "todos"), 10).Select(t => new MeetingTodo(Text(t, "who"), Text(t, "what"), Text(t, "due"), Text(t, "at")))
                        .Where(t => t.What.Length > 0).ToArray(),
                    Map = ParseMap(Field(state, "map"), 0),
                    Points = Objects(Field(state, "points"), 40).Select(p => new MeetingPoint(Text(p, "at"), Text(p, "text"))).Where(p => p.Text.Length > 0).ToArray(),
                    Decided = Strings(Field(state, "decided"), 20), Open = Strings(Field(state, "open"), 20),
                    UpdatedAt = Number(state, "updatedAt"), Lines = Integer(state, "lines"), Pages = Integer(state, "pages")
                },
                Speakers = Objects(Field(root, "speakers"), 32).Select(s => new MeetingSpeaker(Text(s, "name"), Math.Clamp(Number(s, "share"), 0, 1), Integer(s, "lines"))).ToArray()
            };
        }
        catch (JsonException) { throw new FormatException("Companion input is not valid JSON."); }
    }

    private static MindNode? ParseMap(JsonElement node, int depth)
    {
        if (depth >= 4 || node.ValueKind != JsonValueKind.Object) return null;
        var text = Text(node, "t");
        if (text.Length == 0) text = Text(node, "text");
        if (text.Length == 0) return null;
        var children = Field(node, "c");
        if (children.ValueKind == JsonValueKind.Undefined) children = Field(node, "children");
        return new MindNode(text, Elements(children).Take(8).Select(c => ParseMap(c, depth + 1)).OfType<MindNode>().ToArray());
    }

    private static JsonElement Field(JsonElement node, string name) =>
        node.ValueKind == JsonValueKind.Object && node.TryGetProperty(name, out var field) ? field : default;
    private static string Text(JsonElement node, string name) => Field(node, name) is var field && field.ValueKind == JsonValueKind.String ? field.GetString()!.Trim() : "";
    private static double Number(JsonElement node, string name) => Field(node, name) is var field && field.ValueKind == JsonValueKind.Number && field.TryGetDouble(out var number) && double.IsFinite(number) ? Math.Max(0, number) : 0;
    private static int Integer(JsonElement node, string name) => (int)Math.Min(int.MaxValue, Number(node, name));
    private static IEnumerable<JsonElement> Elements(JsonElement node) => node.ValueKind == JsonValueKind.Array ? node.EnumerateArray() : [];
    private static IEnumerable<JsonElement> Objects(JsonElement node, int limit) => Elements(node).Where(n => n.ValueKind == JsonValueKind.Object).Take(limit);
    private static string[] Strings(JsonElement node, int limit) => Elements(node).Where(n => n.ValueKind == JsonValueKind.String).Select(n => n.GetString()!.Trim()).Where(s => s.Length > 0).Take(limit).ToArray();
}
