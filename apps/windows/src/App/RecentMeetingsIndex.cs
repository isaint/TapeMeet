using System.Globalization;
using System.Text.Json;

namespace AIMeetings.App;

public sealed record RecentMeetingEntry(
    string Stem,
    string Title,
    string App,
    string StartedDisplay,
    DateTime SortTimeUtc,
    bool Live,
    string? CompanionPath,
    string? SummaryPath,
    string? OverviewPath);

/// <summary>Scans the user's output directory for recent meetings (boards and/or summaries).</summary>
public static class RecentMeetingsIndex
{
    public static IReadOnlyList<RecentMeetingEntry> ListRecent(string folder, int limit = 30)
    {
        if (string.IsNullOrWhiteSpace(folder) || !Directory.Exists(folder) || limit <= 0)
            return [];

        var byStem = new Dictionary<string, (FileInfo? Companion, FileInfo? Summary, FileInfo? Overview)>(StringComparer.OrdinalIgnoreCase);
        var options = new EnumerationOptions
        {
            RecurseSubdirectories = true,
            IgnoreInaccessible = true,
            AttributesToSkip = FileAttributes.ReparsePoint,
            MaxRecursionDepth = 3
        };

        try
        {
            foreach (var file in new DirectoryInfo(folder).EnumerateFiles("*.*", options))
            {
                var name = file.Name;
                if (name.EndsWith("_companion.json", StringComparison.OrdinalIgnoreCase))
                {
                    var key = file.FullName[..^"_companion.json".Length];
                    byStem.TryGetValue(key, out var cur);
                    byStem[key] = (file, cur.Summary, cur.Overview);
                }
                else if (name.EndsWith("_summary.md", StringComparison.OrdinalIgnoreCase))
                {
                    var key = file.FullName[..^"_summary.md".Length];
                    byStem.TryGetValue(key, out var cur);
                    byStem[key] = (cur.Companion, file, cur.Overview);
                }
                else if (name.EndsWith("_overview.png", StringComparison.OrdinalIgnoreCase))
                {
                    var key = file.FullName[..^"_overview.png".Length];
                    byStem.TryGetValue(key, out var cur);
                    byStem[key] = (cur.Companion, cur.Summary, file);
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException)
        {
            return [];
        }

        var items = new List<RecentMeetingEntry>();
        foreach (var (key, files) in byStem)
        {
            if (files.Companion is null && files.Summary is null) continue;
            var stem = Path.GetFileName(key);
            var primary = files.Companion ?? files.Summary!;
            var title = stem;
            var app = "";
            var started = primary.LastWriteTime.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
            var live = false;

            if (files.Companion is not null)
            {
                TryReadCompanionMeta(files.Companion.FullName, ref title, ref app, ref started, ref live);
            }
            else if (files.Summary is not null)
            {
                TryReadSummaryMeta(files.Summary.FullName, ref title, ref app, ref started);
            }

            items.Add(new RecentMeetingEntry(
                stem,
                string.IsNullOrWhiteSpace(title) ? stem : title,
                app,
                started,
                primary.LastWriteTimeUtc,
                live,
                files.Companion?.FullName,
                files.Summary?.FullName,
                files.Overview?.FullName));
        }

        return items
            .OrderByDescending(i => i.SortTimeUtc)
            .ThenBy(i => i.Stem, StringComparer.OrdinalIgnoreCase)
            .Take(limit)
            .ToArray();
    }

    private static void TryReadCompanionMeta(string path, ref string title, ref string app, ref string started, ref bool live)
    {
        try
        {
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var doc = JsonDocument.Parse(stream);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return;
            if (root.TryGetProperty("title", out var t) && t.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(t.GetString()))
                title = t.GetString()!.Trim();
            if (root.TryGetProperty("app", out var a) && a.ValueKind == JsonValueKind.String)
                app = a.GetString()!.Trim();
            if (root.TryGetProperty("started", out var s) && s.ValueKind == JsonValueKind.String)
            {
                var raw = s.GetString()!.Trim();
                if (DateTimeOffset.TryParse(raw, CultureInfo.InvariantCulture, DateTimeStyles.None, out var dto))
                    started = dto.ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
                else if (raw.Length > 0)
                    started = raw;
            }
            live = root.TryGetProperty("live", out var l) && l.ValueKind == JsonValueKind.True;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { }
    }

    private static void TryReadSummaryMeta(string path, ref string title, ref string app, ref string started)
    {
        try
        {
            using var reader = new StreamReader(path);
            if (reader.ReadLine()?.Trim() != "---") return;
            string day = "", time = "";
            for (var i = 0; i < 20; i++)
            {
                var line = reader.ReadLine();
                if (line is null || line.Trim() == "---") break;
                var sep = line.IndexOf(':');
                if (sep <= 0) continue;
                var k = line[..sep].Trim();
                var v = line[(sep + 1)..].Trim().Trim('"');
                if (k == "title" && v.Length > 0) title = v;
                else if (k == "app" && v.Length > 0) app = v;
                else if (k == "date" && v.Length > 0) day = v;
                else if (k == "start" && v.Length > 0) time = v;
            }
            var combined = $"{day} {time}".Trim();
            if (combined.Length > 0) started = combined;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }
}
