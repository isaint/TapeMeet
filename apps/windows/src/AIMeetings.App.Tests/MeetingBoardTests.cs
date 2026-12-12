using System.Drawing;
using System.Runtime.ExceptionServices;
using System.Text.Json;
using System.Text.Json.Nodes;
using AIMeetings.App;

namespace AIMeetings.App.Tests;

internal static class CompanionSamples
{
    // All meeting data in this file is synthetic.
    public static MeetingState State() => new()
    {
        Brief = "定了 Q3 预算，上线日期待确认",
        Chapters = [new("03:10", "第三季度预算", ""), new("09:45", "招聘计划", ""), new("21:05", "上线时间", "")],
        Map = new MindNode("Q3 预算", [
            new("上线时间", [new("建议 12 月 15 日发布"), new("测试需两周")]),
            new("第三季度预算", [new("总额 120 万"), new("市场 40 万"), new("增长 10.4%")]),
            new("招聘计划", [new("下月招 2 名工程师", [new("前端 1 名"), new("后端 1 名")])]),
            new("反馈", [new("希望增加中文支持")])]),
        Decided = ["预算总额 120 万"], Open = ["上线日期"],
        Todos = [new("张大伟", "下周五前定预算明细", "下周五", "08:12"), new("", "联系第三方", "明天", "22:40")]
    };
    public static MindNode Map(int topics) => new("季度会", Enumerable.Range(0, topics).Select(i =>
        new MindNode($"话题{i}", Enumerable.Range(0, 3).Select(j => new MindNode($"要点{i}-{j}")).ToArray())).ToArray());
    public static string LongJson()
    {
        var longText = string.Concat(Enumerable.Repeat("这是一段合成的中文长文本，讨论交付计划与质量检查。Alex Chen 将跟进测试。", 12));
        return JsonSerializer.Serialize(new
        {
            schema = MeetingCompanionDocument.Schema, title = "合成示例 · Q3 预算与新品上线", app = "Teams", started = "2026-12-01T10:00:00+08:00", stem = "20261201_100000",
            state = new
            {
                topic = "上线安排", brief = "合成数据：预算已定，日期待确认。", keywords = new[] { "预算", "交付", "中文支持" },
                map = new { t = "新品上线", c = Enumerable.Range(0, 6).Select(i => new { t = $"话题{i + 1}：交付与质量" + (i == 0 ? longText[..80] : ""), c = new[] { new { t = "要点：" + longText }, new { t = "第二点：合成数据" } } }).ToArray() },
                chapters = new[] { new { at = "03:10", title = "交付与质量", summary = longText } },
                todos = new[] { new { who = "张大伟", what = "联系 davidzhang@contoso.com，核对合成测试计划。", due = "下周五", at = "12:20" } },
                decided = new[] { "已定：采用分阶段交付。" }, open = new[] { "未定：最终上线日期。" }
            }, speakers = new[] { new { name = "说话人1", share = 0.6, lines = 12 }, new { name = "说话人2", share = 0.4, lines = 8 } }, live = false
        });
    }
    public static SizeF BoardMeasure(BoardTextKind kind, string text, float width)
    {
        var per = kind == BoardTextKind.StatValue ? 18 : 13;
        return new SizeF(Math.Min(width, text.Length * per), Math.Max(1, MathF.Ceiling(text.Length * per / Math.Max(width, 1))) * (kind == BoardTextKind.StatValue ? 26 : 18));
    }
    public static void CheckFrames(IReadOnlyList<RectangleF> frames, SizeF size)
    {
        for (var i = 0; i < frames.Count; i++)
        {
            Assert.InRange(frames[i].Left, 0, size.Width);
            Assert.InRange(frames[i].Top, 0, size.Height);
            Assert.True(frames[i].Right <= size.Width + 0.5f);
            Assert.True(frames[i].Bottom <= size.Height + 0.5f);
            for (var j = i + 1; j < frames.Count; j++)
            {
                var inset = frames[i]; inset.Inflate(-0.5f, -0.5f);
                Assert.False(inset.IntersectsWith(frames[j]), $"Overlapping frame indices {i}/{j}");
            }
        }
    }
    public static void Sta(Action action)
    {
        Exception? error = null;
        var thread = new Thread(() => { try { action(); } catch (Exception ex) { error = ex; } });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        Assert.True(thread.Join(TimeSpan.FromMinutes(2)), "STA rendering timed out.");
        if (error is not null) ExceptionDispatchInfo.Capture(error).Throw();
    }
}

public sealed class BoardLayoutTests
{
    [Fact]
    public void Map_order_chapter_matching_numbers_and_todos_match_Swift_cases()
    {
        var content = BoardContent.Make(CompanionSamples.State(), now: "上线时间");
        Assert.Equal("Q3 预算", content.Title);
        Assert.Equal(new[] { "上线时间", "第三季度预算", "招聘计划", "反馈" }, content.Sections.Select(s => s.Title));
        Assert.Equal(new[] { "21:05", "03:10", "09:45", "" }, content.Sections.Select(s => s.At));
        Assert.Equal("下月招 2 名工程师：前端 1 名；后端 1 名", Assert.Single(content.Sections[2].Bullets));
        Assert.Equal(new[] { "12 月 15 日", "120 万", "2 名", "40 万" }, content.Stats.Select(s => s.Value));
        Assert.Equal(new[] { "上线时间", "总额", "招聘计划", "市场" }, content.Stats.Select(s => s.Label));
        Assert.Equal(new[] { "张大伟：下周五前定预算明细", "联系第三方（明天）" }, content.Todos);
    }
    [Fact]
    public void Fuzzy_chapter_match_and_chapters_only_fallback()
    {
        MeetingChapter[] chapters = [new("02:53", "主持人开场与议程", ""), new("03:51", "Alex Chen：Top of minds 与成绩", ""), new("17:38", "张大伟：财务纪律与 macro", "")];
        Assert.Equal(0, BoardContent.ChapterIndex("开场与议程", chapters, 0));
        Assert.Equal(1, BoardContent.ChapterIndex("Alex Chen：成绩回顾", chapters, 1));
        Assert.Equal(2, BoardContent.ChapterIndex("张大伟：财务与 macro", chapters, 2));
        Assert.Null(BoardContent.ChapterIndex("抽奖", chapters, 0));
        var content = BoardContent.Make(new MeetingState { Chapters = [new("00:30", "开场", "介绍三项议程"), new("03:10", "预算", "总额 92B，同比 +8%")] });
        Assert.Equal(new[] { "开场", "预算" }, content.Sections.Select(s => s.Title));
        Assert.Equal("92B", Assert.Single(content.Stats).Value);
    }
    [Theory]
    [InlineData(300, 1)] [InlineData(420, 1)] [InlineData(619, 1)] [InlineData(620, 2)]
    [InlineData(900, 2)] [InlineData(1079, 2)] [InlineData(1080, 3)] [InlineData(1300, 3)]
    public void Column_thresholds_containment_and_equal_height_rows(float width, int columns)
    {
        var layout = BoardLayout.Make(BoardContent.Make(CompanionSamples.State(), now: "上线时间"), width, CompanionSamples.BoardMeasure);
        Assert.Equal(columns, layout.Columns);
        var boxes = layout.Rects.Where(r => r.Kind is BoardBoxKind.Header or BoardBoxKind.Stat or BoardBoxKind.Section or BoardBoxKind.List).ToArray();
        CompanionSamples.CheckFrames(boxes.Select(b => b.Frame).ToArray(), layout.Size);
        foreach (var label in layout.Labels)
            Assert.Contains(boxes, b => { var expanded = b.Frame; expanded.Inflate(0.5f, 0.5f); return expanded.Contains(label.Frame); });
        var sections = boxes.Where(b => b.Kind == BoardBoxKind.Section).ToArray();
        if (columns > 1) { Assert.Equal(sections[0].Frame.Top, sections[1].Frame.Top); Assert.Equal(sections[0].Frame.Height, sections[1].Frame.Height); }
        Assert.Equal(3, boxes.Count(b => b.Kind == BoardBoxKind.List));
    }
    [Fact]
    public void Empty_state_has_readable_card()
    {
        var layout = BoardLayout.Make(new BoardContent(), 400, CompanionSamples.BoardMeasure);
        Assert.Contains(layout.Labels, l => l.Text == "暂无内容");
    }
    [Fact]
    public void Long_titles_timestamps_and_bullets_grow_without_clipping()
    {
        var text = new string('中', 400);
        var layout = BoardLayout.Make(new BoardContent { Sections = [new(text, "123:45:56", [text]), new("短", "", ["短"])], Keywords = [text] }, 620, CompanionSamples.BoardMeasure);
        var boxes = layout.Rects.Where(r => r.Kind is BoardBoxKind.Header or BoardBoxKind.Section).ToArray();
        CompanionSamples.CheckFrames(boxes.Select(b => b.Frame).ToArray(), layout.Size);
        foreach (var label in layout.Labels) Assert.Contains(boxes, b => b.Frame.Contains(label.Frame));
        Assert.True(layout.Size.Height > 1000);
    }
}

public sealed class MindLayoutTests
{
    private static SizeF Measure(string text, int depth) => new(text.Length * 14 + 20, depth == 0 ? 40 : depth == 1 ? 30 : 24);
    [Theory] [InlineData(3, true)] [InlineData(6, false)]
    public void Few_topics_and_logic_mode_grow_right_only(int topics, bool bilateral)
    {
        var layout = MindLayout.Make(CompanionSamples.Map(topics), Measure, bilateral: bilateral, vGap1: 18, vGapN: 6);
        Assert.All(layout.Items.Skip(1), i => { Assert.Equal(1, i.Side); Assert.True(i.Frame.Left > layout.Items[0].Frame.Right); });
        CompanionSamples.CheckFrames(layout.Items.Select(i => i.Frame).ToArray(), layout.Size);
    }
    [Fact]
    public void Many_topics_split_both_sides_without_overlap_and_children_follow_parent()
    {
        var layout = MindLayout.Make(CompanionSamples.Map(6), Measure);
        Assert.Equal(3, layout.Items.Count(i => i.Depth == 1 && i.Side == 1));
        Assert.Equal(3, layout.Items.Count(i => i.Depth == 1 && i.Side == -1));
        CompanionSamples.CheckFrames(layout.Items.Select(i => i.Frame).ToArray(), layout.Size);
        foreach (var item in layout.Items.Where(i => i.Depth == 2))
        {
            var parent = layout.Items[item.Parent!.Value];
            Assert.Equal(parent.Branch, item.Branch);
            Assert.Equal(40, item.Side == 1 ? item.Frame.Left - parent.Frame.Right : parent.Frame.Left - item.Frame.Right, 2);
        }
    }
    [Fact]
    public void Root_centered_on_subtrees()
    {
        var layout = MindLayout.Make(CompanionSamples.Map(2), Measure);
        var kids = layout.Items.Where(i => i.Depth == 1).ToArray();
        Assert.Equal((kids.Min(i => i.Frame.Top) + kids.Max(i => i.Frame.Bottom)) / 2, layout.Items[0].Frame.Top + layout.Items[0].Frame.Height / 2, 1);
    }
}

public sealed class TimelineLayoutTests
{
    private static MindNode Sample() => new("周会", Enumerable.Range(0, 6).Select(i => new MindNode($"话题{i}", Enumerable.Range(0, i % 3 + 1)
        .Select(j => new MindNode($"要点{i}-{j}", j == 0 ? [new("细节")] : [])).ToArray())).ToArray());
    private static SizeF Measure(TimelineKind kind, string text, float width) => new(Math.Min(width, text.Length * 13 + 24), kind == TimelineKind.Pill ? 24 : 36);
    [Theory] [InlineData(400, false)] [InlineData(639, false)] [InlineData(640, true)] [InlineData(900, true)]
    public void Threshold_alternates_or_stays_right_and_never_overlaps(float width, bool wide)
    {
        var layout = TimelineLayout.Make(Sample(), "预算", width, Measure);
        Assert.Equal(wide, layout.Wide);
        CompanionSamples.CheckFrames(layout.Items.Select(i => i.Frame).ToArray(), layout.Size);
        foreach (var item in layout.Items.Where(i => i.Kind == TimelineKind.Card))
            Assert.Equal(!wide || item.Section % 2 == 0, item.Frame.Left + item.Frame.Width / 2 > layout.SpineX);
        var pills = layout.Items.Where(i => i.Kind == TimelineKind.Pill).ToArray();
        Assert.Equal(6, pills.Length);
        Assert.Equal(pills.Select(i => i.Frame.Top).Order(), pills.Select(i => i.Frame.Top));
        Assert.Equal(TimelineKind.Now, layout.Items[^1].Kind);
    }
    [Fact]
    public void Cards_fold_third_level_and_empty_now_is_absent()
    {
        Assert.Equal(new[] { "招聘：前端；后端", "另算" }, TimelineLayout.Cards(new MindNode("x", [new("招聘", [new("前端"), new("后端")]), new("另算")])));
        Assert.DoesNotContain(TimelineLayout.Make(Sample(), "", 400, Measure).Items, i => i.Kind == TimelineKind.Now);
    }
    [Fact]
    public void Full_width_pills_with_long_cards_do_not_overlap()
    {
        var map = new MindNode("root", Enumerable.Range(0, 6).Select(i => new MindNode(new string('中', 40), [new(new string('长', 400))])).ToArray());
        var layout = TimelineLayout.Make(map, "", 640, (kind, text, width) => new SizeF(width, MathF.Ceiling(text.Length * 14 / width) * 20 + 18));
        CompanionSamples.CheckFrames(layout.Items.Select(i => i.Frame).ToArray(), layout.Size);
    }
}

public sealed class CompanionParsingTests
{
    [Fact]
    public void Missing_fields_default_and_wrong_types_are_tolerated()
    {
        var missing = MeetingCompanionDocument.Parse("{}");
        Assert.Empty(missing.State.Chapters); Assert.Null(missing.State.Map); Assert.False(missing.Live);
        var typed = MeetingCompanionDocument.Parse("""{"title":12,"live":"true","state":{"keywords":[null,3," 中文 "],"chapters":[{},null,{"title":"开场"}],"todos":[{"what":"行动"}],"lines":"bad","map":{"t":"root"}}} """);
        Assert.Equal("", typed.Title); Assert.Equal("中文", Assert.Single(typed.State.Keywords));
        Assert.Equal("开场", Assert.Single(typed.State.Chapters).Title); Assert.Equal("", Assert.Single(typed.State.Todos).Who);
        Assert.Empty(typed.State.Map!.Children); Assert.Equal(0, typed.State.Lines);
    }
    [Theory] [InlineData("[]")] [InlineData("null")] [InlineData("{\"schema\":\"wrong\"}")] [InlineData("{\"schema\":null}")] [InlineData("{bad}")]
    public void Invalid_input_has_safe_clear_error(string json) => Assert.Throws<FormatException>(() => MeetingCompanionDocument.Parse(json));
    [Fact]
    public void Deep_map_truncates_at_four_levels_and_eight_children()
    {
        JsonObject node = new() { ["t"] = "leaf" };
        for (var i = 0; i < 10; i++) node = new JsonObject { ["t"] = "node", ["c"] = new JsonArray(node) };
        var children = new JsonArray(Enumerable.Range(0, 12).Select(_ => (JsonNode?)node.DeepClone()).ToArray());
        var root = new JsonObject { ["state"] = new JsonObject { ["map"] = new JsonObject { ["t"] = "root", ["c"] = children } } };
        var map = MeetingCompanionDocument.Parse(root.ToJsonString()).State.Map!;
        Assert.Equal(8, map.Children.Count);
        foreach (var branch in map.Children) Assert.Empty(branch.Children[0].Children[0].Children);
        Assert.Equal(25, map.Count);
    }
    [Fact]
    public void List_lengths_are_bounded_like_Swift_parser()
    {
        var json = JsonSerializer.Serialize(new { state = new { keywords = Enumerable.Repeat("关键词", 30), chapters = Enumerable.Repeat(new { title = "章" }, 30), todos = Enumerable.Repeat(new { what = "行动" }, 30), decided = Enumerable.Repeat("决定", 50), open = Enumerable.Repeat("问题", 50), points = Enumerable.Repeat(new { text = "点" }, 50) } });
        var state = MeetingCompanionDocument.Parse(json).State;
        Assert.Equal(10, state.Keywords.Count); Assert.Equal(12, state.Chapters.Count); Assert.Equal(10, state.Todos.Count);
        Assert.Equal(20, state.Decided.Count); Assert.Equal(20, state.Open.Count); Assert.Equal(40, state.Points.Count);
    }

    [Fact]
    public void Companion_renders_markdown_and_srt_vtt_subtitles()
    {
        var doc = MeetingCompanionDocument.Parse(CompanionSamples.LongJson());
        var md = doc.ToMarkdown();
        Assert.Contains("# 上线安排", md);
        Assert.Contains("## 已定", md);
        Assert.Contains("## 待办", md);
        Assert.Contains("- [ ] ", md);
        Assert.Contains("## 未定", md);
        Assert.Contains("## 发言占比", md);

        using var dir = TestDir.Create();
        var postPath = Path.Combine(dir.Path, "demo_post_transcript.json");
        File.WriteAllText(postPath, """
            {"segments":[
              {"at":1.25,"me":true,"who":"我","text":"今天评审发布节奏"},
              {"at":5.50,"me":false,"who":"说话人2","text":"收到，周四前完成回归"}
            ]}
            """);
        var srt = MeetingCompanionDocument.RenderSubtitlesFromPostTranscript(postPath, webVtt: false);
        Assert.NotNull(srt);
        Assert.Contains("00:00:01,250 --> 00:00:05,500", srt);
        Assert.Contains("我: 今天评审发布节奏", srt);
        Assert.Contains("2\n00:00:05,500 --> 00:00:09,500", srt!.Replace("\r\n", "\n"));

        var vtt = MeetingCompanionDocument.RenderSubtitlesFromPostTranscript(postPath, webVtt: true);
        Assert.NotNull(vtt);
        Assert.StartsWith("WEBVTT", vtt);
        Assert.Contains("00:00:01.250 --> 00:00:05.500", vtt);
        Assert.Contains("说话人2: 收到，周四前完成回归", vtt);
    }
}

public sealed class OverviewRenderingTests
{
    [Theory] [InlineData(MeetingBoardView.Board)] [InlineData(MeetingBoardView.Timeline)] [InlineData(MeetingBoardView.Mind)]
    public void Sta_renders_full_canvas_synthetic_CJK_png_and_retains_sample(MeetingBoardView view) => CompanionSamples.Sta(() =>
    {
        // Explicitly requested output outside the source tree. Resolve and reject synced destinations before writing.
        var temp = Path.GetFullPath(Path.GetTempPath());
        Assert.DoesNotContain("OneDrive", temp, StringComparison.OrdinalIgnoreCase);
        var path = Path.Combine(temp, $"AIME-synthetic-{view.ToString().ToLowerInvariant()}.png");
        using var renderer = new MeetingBoardRenderer();
        renderer.SavePng(MeetingCompanionDocument.Parse(CompanionSamples.LongJson()), path, view);
        Assert.Equal(new byte[] { 137, 80, 78, 71, 13, 10, 26, 10 }, File.ReadAllBytes(path).Take(8));
        using var image = new Bitmap(path);
        Assert.InRange(image.Width, 600, 8000); Assert.InRange(image.Height, 300, 16000);
        var nonBlank = 0;
        for (var y = 0; y < image.Height; y += 17)
            for (var x = 0; x < image.Width; x += 17)
                if (image.GetPixel(x, y).ToArgb() != MeetingBoardRenderer.Surface.ToArgb()) nonBlank++;
        Assert.True(nonBlank > 100);
    });
    [Theory] [InlineData(MeetingBoardView.Board)] [InlineData(MeetingBoardView.Timeline)] [InlineData(MeetingBoardView.Mind)]
    public void Empty_document_renders_all_views(MeetingBoardView view) => CompanionSamples.Sta(() =>
    {
        using var renderer = new MeetingBoardRenderer();
        using var image = renderer.Render(new MeetingCompanionDocument(), view);
        Assert.InRange(image.Width, 600, 8000); Assert.InRange(image.Height, 100, 16000);
    });
    [Fact]
    public void Bitmap_bounds_scale_down_the_whole_canvas() => CompanionSamples.Sta(() =>
    {
        using var renderer = new MeetingBoardRenderer();
        using var image = renderer.Render(new MeetingCompanionDocument { State = new MeetingState { Chapters = [new("00:00", "合成长文本", new string('中', 40000))] } }, width: 300);
        Assert.InRange(image.Width, 1, 8000); Assert.InRange(image.Height, 1, 16000);
        Assert.True((long)image.Width * image.Height <= 32_100_000);
    });
    [Fact]
    public void Cli_codes_and_safe_status_without_process_or_runtime() => CompanionSamples.Sta(() =>
    {
        using var dir = TestDir.Create();
        var input = Path.Combine(dir.Path, "meeting_companion.json");
        var output = Path.Combine(dir.Path, "overview.png");
        File.WriteAllText(input, CompanionSamples.LongJson());
        using var status = new StringWriter();
        Assert.Equal(0, OverviewRenderCommand.Handle(["--render-overview", input, output], status));
        Assert.True(File.Exists(output));
        Assert.Equal(0, OverviewRenderCommand.Handle(["--render-overview", input, output, "--view", "mind"]));
        Assert.Equal(0, OverviewRenderCommand.Handle(["--render-overview", input, output, "--view", "timeline"]));
        Assert.Equal(2, OverviewRenderCommand.Handle([]));
        Assert.Equal(2, OverviewRenderCommand.Handle(["--render-overview", input]));
        Assert.Equal(2, OverviewRenderCommand.Handle(["--render-overview", input, output, "--view", "other"]));
        Assert.Equal(2, OverviewRenderCommand.Handle(["--render-overview", input, output, "--bad", "mind"]));
        Assert.Equal(2, OverviewRenderCommand.Handle(["--render-overview", input + ".missing", output]));
        Assert.Equal(1, OverviewRenderCommand.Handle(["--render-overview", input, dir.Path], status));
        File.WriteAllText(input, "{\"schema\":\"wrong\"}");
        Assert.Equal(2, OverviewRenderCommand.Handle(["--render-overview", input, output], status));
        Assert.DoesNotContain("张大伟", status.ToString()); Assert.DoesNotContain("合成示例", status.ToString()); Assert.DoesNotContain(input, status.ToString());
        Assert.True(OverviewRenderCommand.IsRequested(["--render-overview"]));
        Assert.False(OverviewRenderCommand.IsRequested([]));
    });
    [Fact]
    public void Utf8_BOM_input_is_accepted() => CompanionSamples.Sta(() =>
    {
        using var dir = TestDir.Create();
        var input = Path.Combine(dir.Path, "meeting_companion.json");
        File.WriteAllText(input, "{}", new System.Text.UTF8Encoding(true));
        Assert.Equal(0, OverviewRenderCommand.Handle(["--render-overview", input, Path.Combine(dir.Path, "output.png")]));
    });
    [Fact]
    public void Board_window_has_three_keyboard_tabs_and_reload() => CompanionSamples.Sta(() =>
    {
        using var dir = TestDir.Create();
        var input = Path.Combine(dir.Path, "meeting_companion.json"); File.WriteAllText(input, "{}");
        using var form = new MeetingBoardForm(input);
        var buttons = form.Controls.OfType<Panel>().SelectMany(p => p.Controls.OfType<FlowLayoutPanel>()).SelectMany(p => p.Controls.OfType<PillButton>()).ToArray();
        var names = buttons.Select(b => b.AccessibleName).ToArray();
        Assert.Contains("画板视图", names);
        Assert.Contains("时间线视图", names);
        Assert.Contains("脑图视图", names);
        Assert.Contains("导出 PNG", names);
        Assert.Contains("刷新画板", names);
        Assert.All(buttons, b => Assert.True(b.TabStop));
        Assert.Equal(MeetingBoardView.Board, form.CurrentView);
        Assert.NotNull(form.CurrentImage);
        form.SelectView(MeetingBoardView.Timeline);
        Assert.Equal(MeetingBoardView.Timeline, form.CurrentView);
        Assert.NotNull(form.CurrentImage);
        form.SelectView(MeetingBoardView.Mind);
        Assert.Equal(MeetingBoardView.Mind, form.CurrentView);
        File.WriteAllText(input, CompanionSamples.LongJson()); form.Reload();
        Assert.NotNull(form.CurrentImage);
        var scrollers = form.Controls.OfType<Panel>().SelectMany(p => p.Controls.OfType<Panel>()).Where(p => p.AutoScroll).ToArray();
        Assert.Equal(3, scrollers.Length);
    });
    [Fact]
    public void Stat_cards_and_colored_banners_render_cleanly() => CompanionSamples.Sta(() =>
    {
        using var renderer = new MeetingBoardRenderer();
        var doc = new MeetingCompanionDocument
        {
            Title = "Q3 预算复盘", App = "Teams", Started = "2026-12-01T10:00:00+08:00", Stem = "20261201_100000",
            State = CompanionSamples.State(),
            Speakers = [new("我", 0.55, 14), new("说话人1", 0.45, 11)]
        };
        using var board = renderer.Render(doc, MeetingBoardView.Board);
        using var timeline = renderer.Render(doc, MeetingBoardView.Timeline);
        using var mind = renderer.Render(doc, MeetingBoardView.Mind);
        // Header banner uses the Feishu-style blue accent, distinct from the paper surface.
        Assert.Equal(MeetingBoardRenderer.HeaderFill.ToArgb(), board.GetPixel(40, 40).ToArgb());
        Assert.InRange(timeline.Height, 400, 16000);
        Assert.InRange(mind.Height, 400, 16000);
    });
    [Fact]
    public void Main_window_hides_to_tray_on_user_close_and_closes_on_force_close() => CompanionSamples.Sta(() =>
    {
        using var fixture = Fixture.Create();
        using var queue = new QueueControlClient(fixture.Paths, fixture.Settings);
        using var form = new MainWindowForm(
            fixture.Paths, fixture.Settings, fixture.Coordinator, queue,
            () => Task.CompletedTask, _ => { }, _ => { }, () => { }, () => { }, () => { });
        form.Show();
        Assert.True(form.Visible);
        form.Close();
        Assert.False(form.Visible);
        Assert.False(form.IsDisposed);
        form.ForceClose();
        Assert.True(form.IsDisposed);
    });
    [Fact]
    public void Recent_meetings_index_pairs_companion_and_summary_and_sorts_newest_first()
    {
        using var dir = TestDir.Create();
        var oldSummary = Path.Combine(dir.Path, "20261101_090000_summary.md");
        File.WriteAllText(oldSummary, "---\ntitle: \"旧例会\"\ndate: 2026-11-01\nstart: \"09:00\"\napp: \"Zoom\"\n---\n");
        var newerComp = Path.Combine(dir.Path, "20261210_100000_companion.json");
        var newerSum = Path.Combine(dir.Path, "20261210_100000_summary.md");
        File.WriteAllText(newerComp, "{\"title\":\"新发版评审\",\"app\":\"Teams\",\"started\":\"2026-12-10T10:00:00+08:00\",\"live\":false}");
        File.WriteAllText(newerSum, "# 新发版评审");
        File.SetLastWriteTimeUtc(oldSummary, new DateTime(2026, 11, 1, 1, 0, 0, DateTimeKind.Utc));
        File.SetLastWriteTimeUtc(newerComp, new DateTime(2026, 12, 10, 2, 0, 0, DateTimeKind.Utc));
        var list = RecentMeetingsIndex.ListRecent(dir.Path);
        Assert.Equal(2, list.Count);
        Assert.Equal("新发版评审", list[0].Title);
        Assert.Equal(newerComp, list[0].CompanionPath);
        Assert.Equal(newerSum, list[0].SummaryPath);
        Assert.Equal("旧例会", list[1].Title);
        Assert.Null(list[1].CompanionPath);
    }
    [Fact]
    public void Brand_logo_renders_all_states_without_throwing()
    {
        foreach (var state in Enum.GetValues<BrandLogo.BadgeState>())
        {
            using var bmp = BrandLogo.Render(64, state);
            Assert.Equal(64, bmp.Width);
            Assert.Equal(64, bmp.Height);
            using var icon = BrandLogo.CreateIcon(32, state);
            Assert.Equal(32, icon.Width);
        }
    }

    [Theory]
    [InlineData(256)]
    [InlineData(32)]
    public void Brand_logo_renders_tapemeet_cassette_bubble(int size)
    {
        using var bmp = BrandLogo.Render(size);
        // Deep violet squircle backdrop at the left margin, dark tape bay in upper centre, white bubble below, transparent corner.
        var edge = bmp.GetPixel((int)(size * 0.06), size / 2);
        Assert.True(edge.A == 255 && edge.B > edge.G && edge.B > 50, $"edge pixel {edge}");
        var bay = bmp.GetPixel(size / 2, (int)(size * 0.34));
        Assert.True(bay.A == 255 && bay.R < 80 && bay.G < 60 && bay.B < 120, $"bay pixel {bay}");
        var bubble = bmp.GetPixel(size / 2, (int)(size * 0.49));
        Assert.True(bubble.R > 220 && bubble.G > 220 && bubble.B > 220, $"bubble pixel {bubble}");
        Assert.True(bmp.GetPixel(0, 0).A < 40);
    }
}

public sealed class LatestCompanionLookupTests
{
    [Fact]
    public void Newest_by_write_time_including_nested_summary_folders()
    {
        using var dir = TestDir.Create();
        var old = Path.Combine(dir.Path, "999_companion.json");
        var nested = Path.Combine(dir.Path, "summaries"); Directory.CreateDirectory(nested);
        var newest = Path.Combine(nested, "001_companion.json");
        File.WriteAllText(old, "{}"); File.WriteAllText(newest, "{}"); File.WriteAllText(Path.Combine(dir.Path, "irrelevant.json"), "{}");
        File.SetLastWriteTimeUtc(old, new DateTime(2026, 1, 1, 0, 0, 0, DateTimeKind.Utc));
        File.SetLastWriteTimeUtc(newest, new DateTime(2026, 12, 1, 0, 0, 0, DateTimeKind.Utc));
        Assert.Equal(newest, LatestCompanionLookup.FindNewest(dir.Path));
    }
    [Fact]
    public void Missing_or_empty_folder_returns_none()
    {
        using var dir = TestDir.Create(); Assert.Null(LatestCompanionLookup.FindNewest(dir.Path)); Assert.Null(LatestCompanionLookup.FindNewest(Path.Combine(dir.Path, "missing")));
    }
    [Fact]
    public void Output_lookup_follows_settings_then_runtime_config_then_default()
    {
        using var dir = TestDir.Create(); var config = Path.Combine(dir.Path, "queue.json");
        File.WriteAllText(config, "{\"vault_root\":\"synthetic-output\"}");
        Assert.Equal("setting-output", LatestCompanionLookup.ResolveOutputFolder("setting-output", config, () => "default-output"));
        Assert.Equal("synthetic-output", LatestCompanionLookup.ResolveOutputFolder("", config, () => "default-output"));
        File.WriteAllText(config, "broken");
        Assert.Equal("default-output", LatestCompanionLookup.ResolveOutputFolder("", config, () => "default-output"));
        Assert.Equal("default-output", LatestCompanionLookup.ResolveOutputFolder(null, config + ".missing", () => "default-output"));
    }
}
