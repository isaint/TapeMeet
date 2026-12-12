using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.Globalization;
using System.Text;

namespace AIMeetings.App;

public enum MeetingBoardView { Board, Timeline, Mind }

/// <summary>One full-canvas renderer for the window and offline CLI. No runtime, settings, audio or logging dependencies.</summary>
public sealed class MeetingBoardRenderer : IDisposable
{
    // Synchronized with macOS `BrandTheme.Board` / `BrandTheme.Mind` and `packages/contracts/design-tokens-v1.json`
    public static readonly Color Surface = BrandTheme.Canvas;
    public static readonly Color CardSurface = BrandTheme.Surface;
    public static readonly Color Ink = BrandTheme.TextPrimary;
    public static readonly Color SecondaryInk = BrandTheme.TextSecondary;
    public static readonly Color Hairline = BrandTheme.Border;
    public static readonly Color Accent = BrandTheme.BrandBlue;
    public static readonly Color HeaderFill = BrandTheme.BrandBlue;
    public static readonly Color HeaderInk = Color.FromArgb(0xff, 0xff, 0xff);
    public static readonly Color HeaderSubtleInk = Color.FromArgb(0xE9, 0xE3, 0xFE);
    public static readonly Color MindLine = Color.FromArgb(0xB4, 0xA4, 0xE3);
    public static readonly Color MindTopicFill = BrandTheme.BrandBlueSoft;
    public static readonly Color MindTopicStroke = BrandTheme.BorderHover;
    public static readonly Color Spine = Color.FromArgb(0xC7, 0xBD, 0xDF);
    private static readonly (Color Bar, Color Ink, Color Card)[] TopicPalette =
    [
        (Color.FromArgb(0xEE, 0xE9, 0xFC), Color.FromArgb(0x5B, 0x3D, 0xB8), Color.FromArgb(0xF8, 0xF6, 0xFE)),
        (Color.FromArgb(0xD9, 0xF5, 0xEE), Color.FromArgb(0x0B, 0x7A, 0x61), Color.FromArgb(0xEE, 0xF8, 0xF5)),
        (Color.FromArgb(0xFE, 0xEA, 0xD2), Color.FromArgb(0xB3, 0x5A, 0x00), Color.FromArgb(0xFE, 0xF6, 0xEE)),
        (Color.FromArgb(0xE1, 0xEA, 0xFF), Color.FromArgb(0x24, 0x5B, 0xDB), Color.FromArgb(0xF2, 0xF5, 0xFF)),
        (Color.FromArgb(0xFB, 0xE1, 0xEC), Color.FromArgb(0xB3, 0x21, 0x5D), Color.FromArgb(0xFD, 0xF2, 0xF6)),
        (Color.FromArgb(0xFF, 0xF5, 0xC2), Color.FromArgb(0x8F, 0x6A, 0x00), Color.FromArgb(0xFF, 0xFB, 0xE6)),
    ];
    private static Color ToneBar(int tone) => tone switch
    {
        -1 => HeaderFill,
        -2 => Color.FromArgb(0xD9, 0xF5, 0xEE),
        -3 => Color.FromArgb(0xFE, 0xEA, 0xD2),
        -4 => Color.FromArgb(0xEE, 0xE9, 0xFC),
        -5 => Color.FromArgb(0xF1, 0xEE, 0xF8),
        _ => TopicPalette[Math.Abs(tone) % TopicPalette.Length].Bar
    };
    private static Color ToneInk(int tone) => tone switch
    {
        -1 => HeaderInk,
        -2 => Color.FromArgb(0x0B, 0x7A, 0x61),
        -3 => Color.FromArgb(0xB3, 0x5A, 0x00),
        -4 => Color.FromArgb(0x5B, 0x3D, 0xB8),
        -5 => BrandTheme.TextSecondary,
        _ => TopicPalette[Math.Abs(tone) % TopicPalette.Length].Ink
    };
    private static Color ToneCard(int tone) => tone < 0 ? CardSurface : TopicPalette[Math.Abs(tone) % TopicPalette.Length].Card;

    private readonly Bitmap _measurementBitmap = new(1, 1);
    private readonly Graphics _metrics;
    private readonly Dictionary<(BoardTextKind Kind, bool Bold), Font> _fonts = [];
    private readonly Dictionary<(BoardTextKind Kind, bool Bold, string Text, float Width), WrappedText> _wrapped = [];
    private readonly Dictionary<(BoardTextKind Kind, bool Bold, string Text), float> _glyphWidths = [];
    private readonly StringFormat _format = new(StringFormat.GenericTypographic) { FormatFlags = StringFormatFlags.NoWrap | StringFormatFlags.MeasureTrailingSpaces };
    private sealed record WrappedText(string[] Lines, float LineHeight, float Width);
    private enum ShapeKind { Card, StatCard, HeaderBanner, Bar, Dot, Pill, MindRoot, MindTopic, MindLeaf }
    private sealed record Shape(RectangleF Frame, ShapeKind Kind, int Tone);
    private sealed record TextLabel(RectangleF Frame, BoardTextKind Kind, string Text, int Tone, bool OnHeader = false, bool HighlightPrefix = false);
    private sealed record SceneLink(PointF From, PointF To, Color Color, bool Curved, bool Orthogonal, bool ArrowEnd = false);
    private sealed class Scene
    {
        public SizeF Size;
        public List<Shape> Shapes { get; } = [];
        public List<TextLabel> Labels { get; } = [];
        public List<SceneLink> Links { get; } = [];
    }

    public MeetingBoardRenderer()
    {
        _measurementBitmap.SetResolution(96, 96);
        _metrics = Graphics.FromImage(_measurementBitmap);
        _metrics.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
    }

    public Bitmap Render(MeetingCompanionDocument document, MeetingBoardView view = MeetingBoardView.Board, float width = 1100, float scale = 2)
    {
        if (!float.IsFinite(width) || !float.IsFinite(scale) || width < 300 || width > 4000 || scale <= 0)
            throw new ArgumentOutOfRangeException(nameof(width));
        _wrapped.Clear();
        _glyphWidths.Clear();
        var scene = BuildScene(document, view, width);
        var effectiveScale = Math.Min(scale, Math.Min(8000 / scene.Size.Width, 16000 / scene.Size.Height));
        // Also cap total pixels to avoid allocating half a gigabyte for adversarial content.
        effectiveScale = Math.Min(effectiveScale, MathF.Sqrt(32_000_000 / (scene.Size.Width * scene.Size.Height)));
        var bitmap = new Bitmap(Math.Max(1, (int)MathF.Ceiling(scene.Size.Width * effectiveScale)), Math.Max(1, (int)MathF.Ceiling(scene.Size.Height * effectiveScale)), PixelFormat.Format32bppArgb);
        try
        {
            bitmap.SetResolution(96, 96);
            using var graphics = Graphics.FromImage(bitmap);
            graphics.Clear(Surface);
            graphics.ScaleTransform(effectiveScale, effectiveScale);
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            graphics.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            using var linePen = new Pen(Hairline, 1);
            using var mindStrokePen = new Pen(MindTopicStroke, 1);
            using var cardBrush = new SolidBrush(CardSurface);
            using var inkBrush = new SolidBrush(Ink);
            using var secondaryBrush = new SolidBrush(SecondaryInk);
            using var headerInkBrush = new SolidBrush(HeaderInk);
            using var headerSubtleBrush = new SolidBrush(HeaderSubtleInk);
            using var mindTopicBrush = new SolidBrush(MindTopicFill);
            foreach (var link in scene.Links) DrawLink(graphics, link);
            foreach (var shape in scene.Shapes)
            {
                var f = shape.Frame;
                switch (shape.Kind)
                {
                    case ShapeKind.HeaderBanner:
                    case ShapeKind.MindRoot:
                        using (var fill = new SolidBrush(ToneBar(shape.Tone)))
                            graphics.FillRectangle(fill, f);
                        break;
                    case ShapeKind.Bar:
                        using (var fill = new SolidBrush(ToneBar(shape.Tone)))
                            graphics.FillRectangle(fill, f);
                        break;
                    case ShapeKind.Dot:
                        using (var fill = new SolidBrush(ToneInk(shape.Tone)))
                            graphics.FillEllipse(fill, f);
                        break;
                    case ShapeKind.Pill:
                        using (var fill = new SolidBrush(ToneBar(shape.Tone)))
                            FillRounded(graphics, fill, null, f, 5);
                        break;
                    case ShapeKind.MindTopic:
                        FillRounded(graphics, mindTopicBrush, mindStrokePen, f, 5);
                        break;
                    case ShapeKind.MindLeaf:
                        graphics.FillRectangle(cardBrush, f);
                        graphics.DrawRectangle(linePen, f.X, f.Y, f.Width, f.Height);
                        break;
                    case ShapeKind.StatCard:
                        graphics.FillRectangle(cardBrush, f);
                        graphics.DrawRectangle(linePen, f.X, f.Y, f.Width, f.Height);
                        using (var fill = new SolidBrush(ToneInk(shape.Tone)))
                            graphics.FillRectangle(fill, f.X, f.Y, f.Width, 3);
                        break;
                    default:
                        using (var fill = new SolidBrush(ToneCard(shape.Tone)))
                            graphics.FillRectangle(fill, f);
                        graphics.DrawRectangle(linePen, f.X, f.Y, f.Width, f.Height);
                        break;
                }
            }
            foreach (var label in scene.Labels)
            {
                var wrapped = Wrap(label.Kind, label.Text, label.Frame.Width);
                Brush brush;
                SolidBrush? owned = null;
                if (label.OnHeader)
                    brush = label.Kind == BoardTextKind.Title ? headerInkBrush : headerSubtleBrush;
                else if (label.Kind is BoardTextKind.SectionTitle or BoardTextKind.ListTitle or BoardTextKind.StatValue)
                    brush = owned = new SolidBrush(ToneInk(label.Tone));
                else if (label.Kind is BoardTextKind.Metadata or BoardTextKind.Time or BoardTextKind.StatLabel or BoardTextKind.Now)
                    brush = secondaryBrush;
                else
                    brush = inkBrush;
                try
                {
                    var boldPrefixLen = label.HighlightPrefix ? BoldPrefixLength(label.Text) : 0;
                    var regularFont = FontFor(label.Kind, bold: false);
                    var boldFont = boldPrefixLen > 0 ? FontFor(label.Kind, bold: true) : regularFont;
                    var consumed = 0;
                    for (var i = 0; i < wrapped.Lines.Length; i++)
                    {
                        var lineText = wrapped.Lines[i];
                        var pt = new PointF(label.Frame.X + 1, label.Frame.Y + 1 + i * wrapped.LineHeight);
                        if (boldPrefixLen > consumed && lineText.Length > 0)
                        {
                            var split = Math.Min(lineText.Length, boldPrefixLen - consumed);
                            var head = lineText[..split];
                            var tail = lineText[split..];
                            graphics.DrawString(head, boldFont, brush, pt, _format);
                            if (tail.Length > 0)
                            {
                                var headWidth = _metrics.MeasureString(head, boldFont, PointF.Empty, _format).Width;
                                graphics.DrawString(tail, regularFont, brush, new PointF(pt.X + headWidth, pt.Y), _format);
                            }
                        }
                        else
                            graphics.DrawString(lineText, regularFont, brush, pt, _format);
                        consumed += lineText.Length;
                    }
                }
                finally { owned?.Dispose(); }
            }
            return bitmap;
        }
        catch { bitmap.Dispose(); throw; }
    }

    private static int BoldPrefixLength(string text)
    {
        var idx = text.IndexOf('：');
        return idx is > 0 and <= 14 ? idx + 1 : 0;
    }

    private static void DrawLink(Graphics graphics, SceneLink link)
    {
        using var pen = new Pen(link.Color, 1.5f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
        if (link.Orthogonal)
        {
            var midX = (link.From.X + link.To.X) / 2f;
            using var path = new GraphicsPath();
            path.AddLine(link.From, new PointF(midX, link.From.Y));
            path.AddLine(new PointF(midX, link.From.Y), new PointF(midX, link.To.Y));
            path.AddLine(new PointF(midX, link.To.Y), link.To);
            graphics.DrawPath(pen, path);
        }
        else if (link.Curved)
        {
            var dx = (link.To.X - link.From.X) * 0.55f;
            graphics.DrawBezier(pen, link.From, new PointF(link.From.X + dx, link.From.Y), new PointF(link.To.X - dx, link.To.Y), link.To);
        }
        else
            graphics.DrawLine(pen, link.From, link.To);
        if (link.ArrowEnd)
        {
            graphics.DrawLine(pen, new PointF(link.To.X - 5, link.To.Y - 5), link.To);
            graphics.DrawLine(pen, new PointF(link.To.X + 5, link.To.Y - 5), link.To);
        }
    }

    private static void FillRounded(Graphics graphics, Brush fill, Pen? stroke, RectangleF rect, float radius)
    {
        var r = Math.Min(radius, Math.Min(rect.Width, rect.Height) / 2f);
        if (r < 1f) { graphics.FillRectangle(fill, rect); if (stroke is not null) graphics.DrawRectangle(stroke, rect.X, rect.Y, rect.Width, rect.Height); return; }
        var d = r * 2f;
        using var path = new GraphicsPath();
        path.AddArc(rect.X, rect.Y, d, d, 180, 90);
        path.AddArc(rect.Right - d, rect.Y, d, d, 270, 90);
        path.AddArc(rect.Right - d, rect.Bottom - d, d, d, 0, 90);
        path.AddArc(rect.X, rect.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        graphics.FillPath(fill, path);
        if (stroke is not null) graphics.DrawPath(stroke, path);
    }

    public void SavePng(MeetingCompanionDocument document, string outputPath, MeetingBoardView view = MeetingBoardView.Board)
    {
        using var bitmap = Render(document, view);
        // The runtime supplies a temporary path and owns atomic rename. Do not create side files or directories.
        using var stream = new FileStream(outputPath, FileMode.Create, FileAccess.Write, FileShare.None);
        bitmap.Save(stream, ImageFormat.Png);
    }

    private Scene BuildScene(MeetingCompanionDocument document, MeetingBoardView view, float width)
    {
        var state = document.State;
        var metadata = document.Started;
        if (DateTimeOffset.TryParse(metadata, CultureInfo.InvariantCulture, DateTimeStyles.None, out var date)) metadata = date.ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
        metadata = string.Join(" · ", new[] { metadata, document.App, document.Live ? "会中" : "" }.Where(s => !string.IsNullOrWhiteSpace(s)));
        var content = BoardContent.Make(state, document.Title, document.Live && state.Topic.Length > 0 ? "正在聊：" + state.Topic : "", metadata, document.Speakers);
        var scene = new Scene();
        void AddBoard(BoardLayout layout, float offset)
        {
            foreach (var rect in layout.Rects)
            {
                var frame = rect.Frame; frame.Offset(0, offset);
                var kind = rect.Kind switch
                {
                    BoardBoxKind.Header => ShapeKind.HeaderBanner,
                    BoardBoxKind.Stat => ShapeKind.StatCard,
                    BoardBoxKind.Bar => ShapeKind.Bar,
                    BoardBoxKind.Dot => ShapeKind.Dot,
                    _ => ShapeKind.Card
                };
                scene.Shapes.Add(new Shape(frame, kind, rect.Kind == BoardBoxKind.Section || rect.Kind == BoardBoxKind.List ? -100 : rect.Tone));
            }
            foreach (var label in layout.Labels)
            {
                var frame = label.Frame; frame.Offset(0, offset);
                var onHeader = label.Tone == -1 && label.Kind is BoardTextKind.Title or BoardTextKind.Metadata or BoardTextKind.Brief or BoardTextKind.Keywords or BoardTextKind.Now;
                scene.Labels.Add(new TextLabel(frame, label.Kind, label.Text, label.Tone, onHeader, HighlightPrefix: label.Kind == BoardTextKind.Bullet));
            }
        }
        if (view == MeetingBoardView.Board)
        {
            var layout = BoardLayout.Make(content, width, Measure);
            AddBoard(layout, 0); scene.Size = layout.Size;
            return scene;
        }
        if (view is not MeetingBoardView.Mind and not MeetingBoardView.Timeline) throw new ArgumentOutOfRangeException(nameof(view));
        var pad = 16f;
        var headerWidth = width - pad * 2 - 28;
        var headerTop = pad + 14f;
        var headerLabels = new List<TextLabel>();
        foreach (var (kind, text) in new[] { (BoardTextKind.Title, content.Title.Length > 0 ? content.Title : "会议画板"),
                     (BoardTextKind.Metadata, metadata), (BoardTextKind.Brief, content.Brief),
                     (BoardTextKind.Keywords, content.Keywords.Count > 0 ? "关键词：" + string.Join(" · ", content.Keywords) : "") })
        {
            if (text.Length == 0) continue;
            var size = Measure(kind, text, headerWidth);
            headerLabels.Add(new TextLabel(new RectangleF(pad + 14, headerTop, headerWidth, size.Height), kind, text, -1, OnHeader: true));
            headerTop += size.Height + 6;
        }
        scene.Shapes.Add(new Shape(new RectangleF(pad, pad, width - pad * 2, headerTop - pad + 8), ShapeKind.HeaderBanner, -1));
        scene.Labels.AddRange(headerLabels);
        var offsetY = headerTop + 20;
        var map = state.Map is { Children.Count: > 0 } ? state.Map : new MindNode(content.Title.Length > 0 ? content.Title : "会议画板",
            content.Sections.Select(s => new MindNode(s.Title, s.Bullets.Select(t => new MindNode(t)).ToArray())).ToArray());
        if (map.Children.Count == 0) map = map with { Children = new[] { new MindNode("暂无内容") } };
        if (view == MeetingBoardView.Timeline)
        {
            var layout = TimelineLayout.Make(map, document.Live && state.Topic.Length > 0 ? "正在聊：" + state.Topic : "", width,
                (kind, text, maxWidth) => NodeMeasure(kind == TimelineKind.Card ? BoardTextKind.Bullet : BoardTextKind.SectionTitle, text, maxWidth));
            scene.Links.Add(new SceneLink(new PointF(layout.SpineX, offsetY + layout.SpineTop), new PointF(layout.SpineX, offsetY + layout.SpineBottom), Spine, Curved: false, Orthogonal: false, ArrowEnd: true));
            foreach (var link in layout.Links)
                scene.Links.Add(new SceneLink(new PointF(link.From.X, link.From.Y + offsetY), new PointF(link.To.X, link.To.Y + offsetY), Color.FromArgb(140, ToneInk(link.Section)), Curved: layout.Wide, Orthogonal: false));
            foreach (var item in layout.Items)
            {
                var frame = item.Frame; frame.Offset(0, offsetY);
                if (item.Kind == TimelineKind.Pill)
                    scene.Shapes.Add(new Shape(frame, ShapeKind.Pill, item.Section));
                else if (item.Kind == TimelineKind.Card)
                    scene.Shapes.Add(new Shape(frame, ShapeKind.Card, item.Section));
                frame.Inflate(-12, -9);
                var kind = item.Kind == TimelineKind.Card ? BoardTextKind.Bullet : item.Kind == TimelineKind.Now ? BoardTextKind.Now : BoardTextKind.SectionTitle;
                scene.Labels.Add(new TextLabel(frame, kind, item.Text, item.Section, HighlightPrefix: item.Kind == TimelineKind.Card));
            }
            scene.Size = new SizeF(width, layout.Size.Height + offsetY);
        }
        else
        {
            var layout = MindLayout.Make(map, (text, depth) => NodeMeasure(depth == 0 ? BoardTextKind.Title : depth == 1 ? BoardTextKind.SectionTitle : BoardTextKind.Bullet, text, depth == 0 ? 220 : depth == 1 ? 200 : 260), bilateral: false, vGap1: 18, vGapN: 6);
            var shiftX = Math.Max(0, (width - layout.Size.Width) / 2);
            foreach (var item in layout.Items)
            {
                var frame = item.Frame; frame.Offset(shiftX, offsetY);
                if (item.Parent is { } parent)
                {
                    var pf = layout.Items[parent].Frame;
                    scene.Links.Add(new SceneLink(new PointF(pf.Right + shiftX, pf.Top + pf.Height / 2 + offsetY), new PointF(frame.Left, frame.Top + frame.Height / 2), MindLine, Curved: false, Orthogonal: true));
                }
                var shapeKind = item.Depth == 0 ? ShapeKind.MindRoot : item.Depth == 1 ? ShapeKind.MindTopic : ShapeKind.MindLeaf;
                var tone = item.Depth == 0 ? -1 : -4;
                scene.Shapes.Add(new Shape(frame, shapeKind, tone));
                frame.Inflate(-12, -9);
                scene.Labels.Add(new TextLabel(frame, item.Depth == 0 ? BoardTextKind.Title : item.Depth == 1 ? BoardTextKind.SectionTitle : BoardTextKind.Bullet, item.Text,
                    tone, OnHeader: item.Depth == 0, HighlightPrefix: item.Depth >= 2));
            }
            scene.Size = new SizeF(Math.Max(width, layout.Size.Width), layout.Size.Height + offsetY);
        }
        if (state.Decided.Count + state.Open.Count + state.Todos.Count + document.Speakers.Count > 0)
        {
            var footer = BoardLayout.Make(new BoardContent { Title = "会议结果", Decided = content.Decided, Open = content.Open, Todos = content.Todos, Speakers = content.Speakers }, scene.Size.Width, Measure);
            AddBoard(footer, scene.Size.Height);
            scene.Size = new SizeF(scene.Size.Width, scene.Size.Height + footer.Size.Height);
        }
        return scene;
    }

    private SizeF NodeMeasure(BoardTextKind kind, string text, float width)
    {
        var size = Measure(kind, text, width - 24);
        return new SizeF(Math.Min(width, Math.Max(48, size.Width + 24)), size.Height + 18);
    }
    private SizeF Measure(BoardTextKind kind, string text, float width)
    {
        var wrapped = Wrap(kind, text, width);
        return new SizeF(Math.Min(width, wrapped.Width + 4), wrapped.Lines.Length * wrapped.LineHeight + 2);
    }
    private Font FontFor(BoardTextKind kind, bool bold = false)
    {
        var isBold = bold || kind is BoardTextKind.Title or BoardTextKind.StatValue or BoardTextKind.SectionTitle or BoardTextKind.ListTitle;
        if (_fonts.TryGetValue((kind, isBold), out var font)) return font;
        var size = kind == BoardTextKind.Title ? 20 : kind == BoardTextKind.StatValue ? 24 : kind is BoardTextKind.SectionTitle or BoardTextKind.ListTitle ? 14 : kind is BoardTextKind.Time or BoardTextKind.Metadata or BoardTextKind.StatLabel ? 12 : 13;
        var style = isBold ? FontStyle.Bold : FontStyle.Regular;
        font = new Font("Microsoft YaHei UI", size, style, GraphicsUnit.Pixel);
        if (!font.Name.Equals("Microsoft YaHei UI", StringComparison.OrdinalIgnoreCase)) { font.Dispose(); font = new Font("Segoe UI", size, style, GraphicsUnit.Pixel); }
        _fonts[(kind, isBold)] = font;
        return font;
    }
    private WrappedText Wrap(BoardTextKind kind, string text, float width)
    {
        if (_wrapped.TryGetValue((kind, false, text, width), out var cached)) return cached;
        var font = FontFor(kind);
        var lineHeight = MathF.Ceiling(font.GetHeight(_metrics)) + 3;
        var limit = Math.Max(1, width - 4);
        var lines = new List<string>();
        var line = new StringBuilder();
        var currentWidth = 0f;
        var maximumWidth = 0f;
        void Flush() { lines.Add(line.ToString()); line.Clear(); maximumWidth = Math.Max(maximumWidth, currentWidth); currentWidth = 0; }
        float GlyphWidth(string glyph)
        {
            if (!_glyphWidths.TryGetValue((kind, false, glyph), out var advance))
            {
                advance = _metrics.MeasureString(glyph, font, PointF.Empty, _format).Width;
                _glyphWidths[(kind, false, glyph)] = advance;
            }
            return advance;
        }
        // Group ASCII word runs so English words and tokens don't break mid-word, while keeping
        // CJK grapheme-by-grapheme wrapping and avoiding line-start punctuation where possible.
        static bool IsWordChar(string g) => g.Length == 1 && (char.IsAsciiLetterOrDigit(g[0]) || g[0] is '_' or '-' or '.' or '@' or '/' or '+' or '%');
        static bool NoLineStart(string g) => g.Length == 1 && "，。、；：！？）》】」』,.;:!?)]}".Contains(g[0]);
        var tokens = new List<string>();
        var elements = StringInfo.GetTextElementEnumerator(text.Replace("\r\n", "\n", StringComparison.Ordinal).Replace('\r', '\n'));
        var run = new StringBuilder();
        while (elements.MoveNext())
        {
            var g = elements.GetTextElement();
            if (g == "\t") g = "    ";
            if (IsWordChar(g)) { run.Append(g); continue; }
            if (run.Length > 0) { tokens.Add(run.ToString()); run.Clear(); }
            tokens.Add(g);
        }
        if (run.Length > 0) tokens.Add(run.ToString());

        foreach (var token in tokens)
        {
            if (token == "\n") { Flush(); continue; }
            if (token.Length > 1 && IsWordChar(token[..1]))
            {
                var wordWidth = 0f;
                for (var i = 0; i < token.Length; i++) wordWidth += GlyphWidth(token[i].ToString());
                if (wordWidth <= limit)
                {
                    if (line.Length > 0 && currentWidth + wordWidth > limit) Flush();
                    line.Append(token); currentWidth += wordWidth;
                    continue;
                }
                for (var i = 0; i < token.Length; i++)
                {
                    var ch = token[i].ToString();
                    var w = GlyphWidth(ch);
                    if (line.Length > 0 && currentWidth + w > limit) Flush();
                    line.Append(ch); currentWidth += w;
                }
                continue;
            }
            var advance = GlyphWidth(token);
            if (line.Length > 0 && currentWidth + advance > limit)
            {
                // Keep closing/trailing punctuation on the previous line if it barely fits,
                // otherwise avoid leaving a bare leading space on the next line.
                if (NoLineStart(token) && currentWidth + advance <= limit + 12)
                {
                    line.Append(token); currentWidth += advance;
                    continue;
                }
                Flush();
                if (token == " ") continue;
            }
            line.Append(token); currentWidth += advance;
        }
        Flush();
        var result = new WrappedText(lines.ToArray(), lineHeight, maximumWidth);
        _wrapped[(kind, false, text, width)] = result;
        return result;
    }
    public void Dispose()
    {
        foreach (var font in _fonts.Values) font.Dispose();
        _format.Dispose(); _metrics.Dispose(); _measurementBitmap.Dispose();
    }
}

public static class OverviewRenderCommand
{
    public static bool IsRequested(IReadOnlyList<string> args) => args.Any(a => a.Equals("--render-overview", StringComparison.OrdinalIgnoreCase));

    public static int Handle(IReadOnlyList<string> args, TextWriter? status = null)
    {
        status ??= TextWriter.Null;
        if (args.Count is not 3 and not 5 || !args[0].Equals("--render-overview", StringComparison.OrdinalIgnoreCase) ||
            string.IsNullOrWhiteSpace(args[1]) || string.IsNullOrWhiteSpace(args[2]))
        { status.WriteLine("Invalid overview arguments."); return 2; }
        var view = MeetingBoardView.Board;
        if (args.Count == 5)
        {
            if (args[3] != "--view" || !TryView(args[4], out view)) { status.WriteLine("Invalid overview view."); return 2; }
        }
        MeetingCompanionDocument document;
        try { document = MeetingCompanionDocument.Load(args[1]); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or FormatException or ArgumentException or NotSupportedException)
        { status.WriteLine("Invalid companion input."); return 2; }
        try
        {
            using var renderer = new MeetingBoardRenderer();
            renderer.SavePng(document, args[2], view);
            status.WriteLine("Overview written."); return 0;
        }
        catch (Exception) { status.WriteLine("Overview rendering failed."); return 1; }
    }
    private static bool TryView(string value, out MeetingBoardView view)
    {
        view = value switch { "board" => MeetingBoardView.Board, "timeline" => MeetingBoardView.Timeline, "mind" => MeetingBoardView.Mind, _ => (MeetingBoardView)(-1) };
        return (int)view >= 0;
    }
}
