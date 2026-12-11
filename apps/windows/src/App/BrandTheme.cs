using System.ComponentModel;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.Runtime.InteropServices;

namespace AIMeetings.App;

/// <summary>
/// TapeMeet brand mark and Fluent UI design tokens, DPI helpers, and modern rounded controls.
/// Every pixel coordinate passed into <see cref="UiScale"/> is expressed in 96-DPI logical units
/// and scaled cleanly for 100%/125%/150%/200% displays.
/// </summary>
public static class BrandTheme
{
    // TapeMeet Violet-Slate palette (derived directly from the cassette speech-bubble logo)
    public static readonly Color Canvas = Color.FromArgb(0xF7, 0xF6, 0xFA);
    public static readonly Color Surface = Color.FromArgb(0xFF, 0xFF, 0xFF);
    public static readonly Color SurfaceAlt = Color.FromArgb(0xF1, 0xEE, 0xF8);
    public static readonly Color Sidebar = Color.FromArgb(0xF3, 0xF1, 0xF9);
    public static readonly Color Border = Color.FromArgb(0xE4, 0xE0, 0xEE);
    public static readonly Color BorderHover = Color.FromArgb(0xC7, 0xBD, 0xDF);

    public static readonly Color TextPrimary = Color.FromArgb(0x19, 0x14, 0x2B);
    public static readonly Color TextSecondary = Color.FromArgb(0x5B, 0x55, 0x6E);
    public static readonly Color TextMuted = Color.FromArgb(0x88, 0x82, 0x9B);

    // Primary brand accent (royal violet matching the squircle + indigo depth)
    public static readonly Color BrandBlue = Color.FromArgb(0x5B, 0x3D, 0xB8);
    public static readonly Color BrandBlueHover = Color.FromArgb(0x4C, 0x30, 0xA3);
    public static readonly Color BrandBlueSoft = Color.FromArgb(0xEE, 0xE9, 0xFC);
    public static readonly Color BrandIndigo = Color.FromArgb(0x3B, 0x22, 0x87);
    public static readonly Color BrandDeep = Color.FromArgb(0x21, 0x12, 0x4A);
    public static readonly Color AccentTeal = Color.FromArgb(0x14, 0xB8, 0xA6);
    public static readonly Color AccentTealSoft = Color.FromArgb(0xE6, 0xFA, 0xF7);
    public static readonly Color AccentAmber = Color.FromArgb(0xF5, 0x9E, 0x0B);

    public static readonly Color Success = Color.FromArgb(0x10, 0xB9, 0x81);
    public static readonly Color SuccessSoft = Color.FromArgb(0xE6, 0xF9, 0xF1);
    public static readonly Color SuccessText = Color.FromArgb(0x04, 0x78, 0x57);

    public static readonly Color Danger = Color.FromArgb(0xDC, 0x26, 0x26);
    public static readonly Color DangerHover = Color.FromArgb(0xB9, 0x1C, 0x1C);
    public static readonly Color DangerSoft = Color.FromArgb(0xFE, 0xE2, 0xE2);

    public static readonly Color Warning = Color.FromArgb(0xD9, 0x77, 0x06);
    public static readonly Color WarningSoft = Color.FromArgb(0xFE, 0xF3, 0xC7);

    /// <summary>6-slot speaker palette synchronized with packages/contracts/design-tokens-v1.json.</summary>
    public static readonly Color[] SpeakerPalette =
    [
        Color.FromArgb(0x14, 0xB8, 0xA6), // 0 Teal
        Color.FromArgb(0x3B, 0x82, 0xF6), // 1 Sky
        Color.FromArgb(0xD9, 0x77, 0x06), // 2 Amber
        Color.FromArgb(0x7C, 0x3A, 0xED), // 3 Violet
        Color.FromArgb(0xE1, 0x1D, 0x48), // 4 Rose
        Color.FromArgb(0x05, 0x96, 0x69), // 5 Mint
    ];

    public static Font UiFont(float pt, FontStyle style = FontStyle.Regular)
    {
        var font = new Font("Microsoft YaHei UI", pt, style, GraphicsUnit.Point);
        if (!font.Name.Equals("Microsoft YaHei UI", StringComparison.OrdinalIgnoreCase))
        {
            font.Dispose();
            font = new Font("Segoe UI", pt, style, GraphicsUnit.Point);
        }
        return font;
    }

    /// <summary>
    /// Semantic typography scale (6 deliberate tiers, replacing ad-hoc 8 / 8.5 / 9 / 9.5 / 10 / 13 / 15pt sizes).
    /// Sized for crisp readability on both 100% and 200% Windows HiDPI screens.
    /// </summary>
    public static class Typography
    {
        /// <summary>Page header title (18pt Bold).</summary>
        public static Font PageTitle() => UiFont(18f, FontStyle.Bold);
        /// <summary>Hero card primary state / brand title (14pt Bold).</summary>
        public static Font HeroTitle() => UiFont(14f, FontStyle.Bold);
        /// <summary>Section headings inside pages (11.5pt Bold).</summary>
        public static Font SectionTitle() => UiFont(11.5f, FontStyle.Bold);
        /// <summary>Standard body copy, form inputs, primary controls (10pt).</summary>
        public static Font Body(bool bold = false) => UiFont(10f, bold ? FontStyle.Bold : FontStyle.Regular);
        /// <summary>Buttons, nav items, secondary descriptions (9.5pt).</summary>
        public static Font Control(bool bold = false) => UiFont(9.5f, bold ? FontStyle.Bold : FontStyle.Regular);
        /// <summary>Helper text, status pills, metadata captions (9pt — never sub-12px).</summary>
        public static Font Caption(bool bold = false) => UiFont(9f, bold ? FontStyle.Bold : FontStyle.Regular);
        /// <summary>Floating live captions overlay (14pt).</summary>
        public static Font Overlay() => UiFont(14f, FontStyle.Regular);
    }

    public static float ScaleFactor(Control control)
    {
        var dpi = control.DeviceDpi;
        return dpi > 0 ? dpi / 96f : 1f;
    }

    public static int S(float scale, int px) => (int)MathF.Round(px * scale);
    public static Size Sz(float scale, int w, int h) => new(S(scale, w), S(scale, h));
    public static Point Pt(float scale, int x, int y) => new(S(scale, x), S(scale, y));
    public static Padding Pad(float scale, int left, int top, int right, int bottom) =>
        new(S(scale, left), S(scale, top), S(scale, right), S(scale, bottom));
    public static Padding Pad(float scale, int all) => new(S(scale, all));

    /// <summary>Draws crisp geometric GDI+ vector glyphs (replacing legacy Unicode symbols like ◉/◷/▤/♪).</summary>
    public static void DrawVectorIcon(Graphics g, string kind, RectangleF box, Color color, float strokePx)
    {
        using var pen = new Pen(color, strokePx)
        {
            StartCap = LineCap.Round,
            EndCap = LineCap.Round,
            LineJoin = LineJoin.Round
        };
        using var brush = new SolidBrush(color);
        var pad = box.Width * 0.16f;
        var r = new RectangleF(box.X + pad, box.Y + pad, box.Width - pad * 2f, box.Height - pad * 2f);
        var cx = r.X + r.Width / 2f;
        var cy = r.Y + r.Height / 2f;

        switch (kind)
        {
            case "home":
            {
                // 2x2 rounded grid (workspace dashboard)
                var cell = r.Width * 0.42f;
                var gap = r.Width - cell * 2f;
                var rad = Math.Max(1.5f, cell * 0.24f);
                foreach (var (ox, oy) in new[] { (0f, 0f), (cell + gap, 0f), (0f, cell + gap), (cell + gap, cell + gap) })
                {
                    using var p = RoundedRect(new RectangleF(r.X + ox, r.Y + oy, cell, cell), rad);
                    g.DrawPath(pen, p);
                }
                break;
            }
            case "history":
            {
                g.DrawEllipse(pen, r);
                g.DrawLine(pen, cx, cy, cx, r.Y + r.Height * 0.28f);
                g.DrawLine(pen, cx, cy, r.X + r.Width * 0.72f, cy + r.Height * 0.10f);
                break;
            }
            case "cloud":
            {
                // Clean node/link glyph representing Azure / Gateway connection
                var d = r.Width * 0.30f;
                g.DrawEllipse(pen, r.X, cy - d / 2f, d, d);
                g.DrawEllipse(pen, r.Right - d, r.Y, d, d);
                g.DrawEllipse(pen, r.Right - d, r.Bottom - d, d, d);
                g.DrawLine(pen, r.X + d, cy - d * 0.15f, r.Right - d, r.Y + d * 0.55f);
                g.DrawLine(pen, r.X + d, cy + d * 0.15f, r.Right - d, r.Bottom - d * 0.55f);
                break;
            }
            case "settings":
            {
                // 3-line sliders icon (clean Fluent settings glyph)
                var y1 = r.Y + r.Height * 0.20f;
                var y2 = cy;
                var y3 = r.Bottom - r.Height * 0.20f;
                g.DrawLine(pen, r.X, y1, r.Right, y1);
                g.DrawLine(pen, r.X, y2, r.Right, y2);
                g.DrawLine(pen, r.X, y3, r.Right, y3);
                var k = Math.Max(3f, r.Width * 0.22f);
                g.FillEllipse(brush, r.X + r.Width * 0.25f - k / 2f, y1 - k / 2f, k, k);
                g.FillEllipse(brush, r.X + r.Width * 0.70f - k / 2f, y2 - k / 2f, k, k);
                g.FillEllipse(brush, r.X + r.Width * 0.42f - k / 2f, y3 - k / 2f, k, k);
                break;
            }
            case "external":
            {
                // Box with north-east arrow
                var inset = r.Width * 0.18f;
                g.DrawLine(pen, r.X, r.Y + inset, r.X, r.Bottom);
                g.DrawLine(pen, r.X, r.Bottom, r.Right - inset, r.Bottom);
                g.DrawLine(pen, r.X, r.Y + inset, r.X + r.Width * 0.42f, r.Y + inset);
                g.DrawLine(pen, r.Right - inset, r.Bottom, r.Right - inset, r.Y + r.Height * 0.58f);
                g.DrawLine(pen, cx - r.Width * 0.05f, cy + r.Height * 0.05f, r.Right, r.Y);
                g.DrawLine(pen, r.Right - r.Width * 0.34f, r.Y, r.Right, r.Y);
                g.DrawLine(pen, r.Right, r.Y, r.Right, r.Y + r.Height * 0.34f);
                break;
            }
            case "doc":
            {
                using var p = RoundedRect(new RectangleF(r.X + r.Width * 0.08f, r.Y, r.Width * 0.84f, r.Height), Math.Max(2f, r.Width * 0.14f));
                g.DrawPath(pen, p);
                var lx = r.X + r.Width * 0.26f;
                var rx = r.Right - r.Width * 0.26f;
                g.DrawLine(pen, lx, r.Y + r.Height * 0.32f, rx, r.Y + r.Height * 0.32f);
                g.DrawLine(pen, lx, cy, rx, cy);
                g.DrawLine(pen, lx, r.Y + r.Height * 0.68f, cx + r.Width * 0.08f, r.Y + r.Height * 0.68f);
                break;
            }
            case "audio":
            {
                // 4-bar waveform glyph
                float[] heights = [0.38f, 0.85f, 0.58f, 0.72f];
                var step = r.Width / (heights.Length - 1);
                for (var i = 0; i < heights.Length; i++)
                {
                    var x = r.X + i * step;
                    var half = (r.Height * heights[i]) / 2f;
                    g.DrawLine(pen, x, cy - half, x, cy + half);
                }
                break;
            }
            default:
            {
                g.DrawEllipse(pen, r);
                break;
            }
        }
    }

    public static GraphicsPath RoundedRect(RectangleF r, float radius)
    {
        var path = new GraphicsPath();
        var rad = Math.Min(radius, Math.Min(r.Width, r.Height) / 2f);
        if (rad <= 0.5f)
        {
            path.AddRectangle(r);
            return path;
        }
        var d = rad * 2f;
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    /// <summary>Apply Windows 11 DWM caption tint and rounded corners when available (no-op on older Windows).</summary>
    public static void ApplyWindowChrome(Form form, Color? captionColor = null)
    {
        if (!form.IsHandleCreated) return;
        try
        {
            var corner = 2; // DWMWCP_ROUND
            _ = DwmSetWindowAttribute(form.Handle, 33, ref corner, sizeof(int));
            var c = captionColor ?? Surface;
            var colorRef = c.R | (c.G << 8) | (c.B << 16);
            _ = DwmSetWindowAttribute(form.Handle, 35, ref colorRef, sizeof(int));
            var textRef = TextPrimary.R | (TextPrimary.G << 8) | (TextPrimary.B << 16);
            _ = DwmSetWindowAttribute(form.Handle, 36, ref textRef, sizeof(int));
        }
        catch (EntryPointNotFoundException) { }
        catch (DllNotFoundException) { }
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(nint hwnd, int attr, ref int attrValue, int attrSize);
}

/// <summary>Product naming. Internal identifiers (data folder, mutex, credential slots, Run value)
/// keep their original AIMeetings names so upgrades keep settings, recordings and keys.</summary>
public static class Brand
{
    public const string ProductName = "TapeMeet";
    public const string Tagline = "智能会议助手";

    /// <summary>Documents\TapeMeet for new installs; existing Documents\AIMeet or Documents\AIME (pre-rename) keep being used.</summary>
    public static string DefaultOutputFolder()
    {
        var documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        foreach (var legacyName in new[] { "AIMeet", "AIME" })
        {
            var legacy = Path.Combine(documents, legacyName);
            if (Directory.Exists(legacy)) return legacy;
        }
        return Path.Combine(documents, ProductName);
    }
}

public static partial class BrandLogo
{
    public enum BadgeState { Normal, Recording, Warning }

    // TapeMeet brand palette: deep royal-to-midnight violet squircle, white cassette speech
    // bubble, dark tape bay with warm-ivory spoked reels, and a colour-coded speaker timeline.
    internal static readonly Color GradientStart = Color.FromArgb(0x55, 0x33, 0x99);
    internal static readonly Color GradientEnd = Color.FromArgb(0x1E, 0x11, 0x45);
    private static readonly Color TapeBay = Color.FromArgb(0x21, 0x12, 0x4A);
    private static readonly Color ReelIvory = Color.FromArgb(0xF6, 0xF4, 0xE6);
    private static readonly Color TimelineTrack = Color.FromArgb(0xE1, 0xDD, 0xF3);
    private static readonly Color SegmentTeal = Color.FromArgb(0x2D, 0xD4, 0xBF);
    private static readonly Color SegmentLavender = Color.FromArgb(0xC9, 0xC1, 0xE4);
    private static readonly Color SegmentBlue = Color.FromArgb(0x6E, 0xAC, 0xFC);
    private static readonly Color PlayheadAmber = Color.FromArgb(0xF5, 0x9E, 0x0B);

    /// <summary>
    /// Renders the TapeMeet logo at arbitrary pixel resolution:
    /// deep violet squircle, white speech-bubble cassette body with a lower-left tail, dark
    /// capsule reel window with two spoked ivory reels, and a segmented speaker timeline with
    /// an amber playhead. Below 40 px switches to the simplified small glyph (clean ring reels
    /// without spokes, single track bar) so 16–32 px tray icons stay crisp.
    /// Recording / Warning tint the squircle red / amber so tray state reads at a glance.
    /// </summary>
    public static Bitmap Render(int size, BadgeState state = BadgeState.Normal)
    {
        var bmp = new Bitmap(size, size, PixelFormat.Format32bppArgb);
        using var g = Graphics.FromImage(bmp);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.Clear(Color.Transparent);

        var pad = size >= 40 ? size * 0.02f : 0f;
        var rect = new RectangleF(pad, pad, size - pad * 2, size - pad * 2);
        var radius = rect.Width * 0.225f;

        var (cStart, cEnd) = state switch
        {
            BadgeState.Recording => (Color.FromArgb(0xEF, 0x44, 0x44), Color.FromArgb(0x99, 0x1B, 0x1B)),
            BadgeState.Warning => (Color.FromArgb(0xF5, 0x9E, 0x0B), Color.FromArgb(0xB4, 0x53, 0x09)),
            _ => (GradientStart, GradientEnd)
        };

        using (var path = BrandTheme.RoundedRect(rect, radius))
        using (var bg = new LinearGradientBrush(rect, cStart, cEnd, 45f))
        {
            g.FillPath(bg, path);
        }

        // Geometry is in 1024-unit design space mapped into rect.
        var u = rect.Width / 1024f;
        PointF P(float x, float y) => new(rect.X + x * u, rect.Y + y * u);
        RectangleF R(float x, float y, float w, float h) => new(rect.X + x * u, rect.Y + y * u, w * u, h * u);

        var compact = size < 40;

        // 1. Speech-bubble cassette shell (white → cool-lavender tint) + lower-left tail
        using (var bubble = BubblePath(R(112, 165, 800, 545), 118 * u, P(255, 705), P(208, 862), P(416, 705)))
        using (var bubbleBrush = new LinearGradientBrush(R(112, 165, 800, 700), Color.White, Color.FromArgb(0xF1, 0xEE, 0xFA), 90f))
        {
            g.FillPath(bubbleBrush, bubble);
        }

        // 2. Dark tape bay pill
        var bayRect = R(200, 244, 624, 210);
        var bayColor = state switch
        {
            BadgeState.Recording => Color.FromArgb(0x5B, 0x14, 0x18),
            BadgeState.Warning => Color.FromArgb(0x5C, 0x2A, 0x08),
            _ => TapeBay
        };
        using (var bayPath = BrandTheme.RoundedRect(bayRect, bayRect.Height / 2f))
        using (var bayBrush = new SolidBrush(bayColor))
        {
            g.FillPath(bayBrush, bayPath);
        }

        // 3. Two cassette reels (spoked at >= 40 px; crisp rings when compact)
        float[] reelXs = [350f, 674f];
        const float reelY = 349f;
        var outerR = (compact ? 74f : 72f) * u;
        var innerR = (compact ? 36f : 39f) * u;
        using var ivoryBrush = new SolidBrush(ReelIvory);
        using var hubBrush = new SolidBrush(bayColor);
        using var spokePen = new Pen(ReelIvory, Math.Max(1.2f, 11f * u)) { StartCap = LineCap.Round, EndCap = LineCap.Round };
        foreach (var cx in reelXs)
        {
            var c = P(cx, reelY);
            g.FillEllipse(ivoryBrush, c.X - outerR, c.Y - outerR, outerR * 2, outerR * 2);
            g.FillEllipse(hubBrush, c.X - innerR, c.Y - innerR, innerR * 2, innerR * 2);
            if (!compact)
            {
                // 6 evenly spaced teeth pointing inward from the ivory ring into the dark hub
                for (var k = 0; k < 6; k++)
                {
                    var angle = (k * 60.0 - 90.0) * Math.PI / 180.0;
                    var cos = (float)Math.Cos(angle);
                    var sin = (float)Math.Sin(angle);
                    var r0 = innerR * 0.56f;
                    var r1 = innerR * 1.05f;
                    g.DrawLine(spokePen, c.X + cos * r0, c.Y + sin * r0, c.X + cos * r1, c.Y + sin * r1);
                }
            }
        }

        // 4. Bottom speaker timeline track + colour segments + amber playhead
        if (compact)
        {
            // Simplified bar so 16–32 px tray icons stay clean
            var barR = R(226, 540, 572, 108);
            using (var trackPath = BrandTheme.RoundedRect(barR, 34 * u))
            using (var trackBrush = new SolidBrush(TimelineTrack))
            {
                g.FillPath(trackBrush, trackPath);
            }
            using (var tealBrush = new SolidBrush(SegmentTeal))
            using (var tp = BrandTheme.RoundedRect(R(256, 566, 200, 56), 22 * u))
                g.FillPath(tealBrush, tp);
            using (var blueBrush = new SolidBrush(SegmentBlue))
            using (var bp = BrandTheme.RoundedRect(R(486, 566, 280, 56), 22 * u))
                g.FillPath(blueBrush, bp);
            var phX = rect.X + 472 * u;
            using var phPen = new Pen(PlayheadAmber, Math.Max(1.5f, 34 * u)) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            g.DrawLine(phPen, phX, rect.Y + 536 * u, phX, rect.Y + 650 * u);
        }
        else
        {
            var trackRect = R(222, 535, 580, 118);
            using (var trackPath = BrandTheme.RoundedRect(trackRect, 34 * u))
            using (var trackBrush = new SolidBrush(TimelineTrack))
            {
                g.FillPath(trackBrush, trackPath);
            }
            (float x, float w, Color c)[] segs =
            [
                (245, 95, SegmentTeal),
                (352, 43, SegmentLavender),
                (406, 110, SegmentBlue),
                (534, 71, SegmentTeal),
                (616, 62, SegmentLavender),
                (690, 86, SegmentBlue),
            ];
            foreach (var seg in segs)
            {
                using var sb = new SolidBrush(seg.c);
                using var sp = BrandTheme.RoundedRect(R(seg.x, 575, seg.w, 40), 11 * u);
                g.FillPath(sb, sp);
            }
            // Amber playhead: circle knob at top + vertical needle slicing the timeline
            var px = rect.X + 516 * u;
            var knobR = 16.5f * u;
            var knobY = rect.Y + 551 * u;
            using (var phBrush = new SolidBrush(PlayheadAmber))
            {
                g.FillEllipse(phBrush, px - knobR, knobY - knobR, knobR * 2, knobR * 2);
            }
            using (var needle = new Pen(PlayheadAmber, Math.Max(1.5f, 11f * u)) { StartCap = LineCap.Round, EndCap = LineCap.Round })
            {
                g.DrawLine(needle, px, rect.Y + 575 * u, px, rect.Y + 635 * u);
            }
        }

        return bmp;
    }

    private static GraphicsPath BubblePath(RectangleF r, float radius, PointF tailLeft, PointF tailTip, PointF tailRight)
    {
        var path = new GraphicsPath();
        var d = radius * 2;
        path.StartFigure();
        path.AddArc(r.Left, r.Top, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Top, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddLine(r.Right - radius, r.Bottom, tailRight.X, r.Bottom);
        path.AddLine(tailRight.X, r.Bottom, tailTip.X, tailTip.Y);
        path.AddLine(tailTip.X, tailTip.Y, tailLeft.X, r.Bottom);
        path.AddLine(tailLeft.X, r.Bottom, r.Left + radius, r.Bottom);
        path.AddArc(r.Left, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    public static Icon CreateIcon(int size = 32, BadgeState state = BadgeState.Normal)
    {
        using var bmp = Render(size, state);
        var handle = bmp.GetHicon();
        try
        {
            using var transient = Icon.FromHandle(handle);
            return (Icon)transient.Clone();
        }
        finally
        {
            _ = DestroyIcon(handle);
        }
    }

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool DestroyIcon(nint hIcon);
}

public enum PillButtonVariant { Primary, Danger, Secondary, Ghost, HeroSolid, HeroGlass }

/// <summary>Modern owner-drawn rounded button with hover/press states and HiDPI text rendering.</summary>
public sealed class PillButton : Control
{
    private bool _hovered;
    private bool _pressed;
    private PillButtonVariant _variant = PillButtonVariant.Secondary;
    private int _cornerRadius = 8;

    public PillButton()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.StandardClick |
                 ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
        Cursor = Cursors.Hand;
        TabStop = true;
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public PillButtonVariant Variant
    {
        get => _variant;
        set { _variant = value; Invalidate(); }
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public int CornerRadius
    {
        get => _cornerRadius;
        set { _cornerRadius = value; Invalidate(); }
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public string Subtitle { get; set; } = "";

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color? AccentBadgeColor { get; set; }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public string BadgeGlyph { get; set; } = "";

    protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hovered = false; _pressed = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { _pressed = true; Invalidate(); } base.OnMouseDown(e); }
    protected override void OnMouseUp(MouseEventArgs e) { _pressed = false; Invalidate(); base.OnMouseUp(e); }
    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (e.KeyCode is Keys.Space or Keys.Enter) { OnClick(EventArgs.Empty); e.Handled = true; }
        base.OnKeyDown(e);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

        var scale = DeviceDpi / 96f;
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        var radius = _cornerRadius * scale;

        var (bg, fg, border) = _variant switch
        {
            PillButtonVariant.Primary => (!Enabled ? BrandTheme.Border : _pressed ? BrandTheme.BrandIndigo : _hovered ? BrandTheme.BrandBlueHover : BrandTheme.BrandBlue,
                Color.White, Color.Transparent),
            PillButtonVariant.Danger => (!Enabled ? BrandTheme.Border : _pressed ? BrandTheme.DangerHover : _hovered ? BrandTheme.DangerHover : BrandTheme.Danger,
                Color.White, Color.Transparent),
            PillButtonVariant.HeroSolid => (!Enabled ? Color.FromArgb(160, 255, 255, 255) : _pressed ? Color.FromArgb(0xEC, 0xE7, 0xFA) : _hovered ? Color.FromArgb(0xF8, 0xF6, 0xFE) : Color.White,
                BrandTheme.BrandDeep, Color.Transparent),
            PillButtonVariant.HeroGlass => (_pressed ? Color.FromArgb(72, 255, 255, 255) : _hovered ? Color.FromArgb(54, 255, 255, 255) : Color.FromArgb(32, 255, 255, 255),
                Color.White, Color.FromArgb(_hovered ? 140 : 92, 255, 255, 255)),
            PillButtonVariant.Ghost => (_pressed ? BrandTheme.SurfaceAlt : _hovered ? BrandTheme.SurfaceAlt : Color.Transparent,
                !Enabled ? BrandTheme.TextMuted : BrandTheme.TextSecondary, Color.Transparent),
            _ => (_pressed ? BrandTheme.SurfaceAlt : _hovered ? Color.FromArgb(0xFA, 0xF9, 0xFD) : BrandTheme.Surface,
                !Enabled ? BrandTheme.TextMuted : BrandTheme.TextPrimary,
                _hovered ? BrandTheme.BorderHover : BrandTheme.Border)
        };

        using var path = BrandTheme.RoundedRect(rect, radius);
        if (_variant == PillButtonVariant.Primary && Enabled)
        {
            var top = _pressed ? BrandTheme.BrandIndigo : _hovered ? BrandTheme.BrandBlueHover : Color.FromArgb(0x6D, 0x4C, 0xD4);
            var bot = _pressed ? BrandTheme.BrandDeep : _hovered ? BrandTheme.BrandIndigo : BrandTheme.BrandBlue;
            using var grad = new LinearGradientBrush(rect, top, bot, 90f);
            g.FillPath(grad, path);
        }
        else if (bg != Color.Transparent)
        {
            using var fill = new SolidBrush(bg);
            g.FillPath(fill, path);
        }
        if (border != Color.Transparent)
        {
            using var pen = new Pen(border, Math.Max(1f, scale));
            g.DrawPath(pen, path);
        }
        if (Focused)
        {
            var focusRect = RectangleF.Inflate(rect, -2f * scale, -2f * scale);
            using var fp = BrandTheme.RoundedRect(focusRect, Math.Max(2f, radius - 2f));
            using var fpen = new Pen(Color.FromArgb(140, BrandTheme.BrandBlue), Math.Max(1.2f, scale));
            g.DrawPath(fpen, fp);
        }

        if (string.IsNullOrEmpty(Subtitle))
        {
            TextRenderer.DrawText(g, Text, Font, ClientRectangle, fg,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }
        else
        {
            var padX = (int)(16 * scale);
            var textLeft = padX;
            if (AccentBadgeColor is { } badgeColor && !string.IsNullOrEmpty(BadgeGlyph))
            {
                var badgeSize = (int)(36 * scale);
                var badgeRect = new RectangleF(padX, (Height - badgeSize) / 2f, badgeSize, badgeSize);
                using var bp = BrandTheme.RoundedRect(badgeRect, 10f * scale);
                using var bf = new SolidBrush(Color.FromArgb(26, badgeColor));
                g.FillPath(bf, bp);
                var iconInset = 6f * scale;
                var iconBox = RectangleF.Inflate(badgeRect, -iconInset, -iconInset);
                BrandTheme.DrawVectorIcon(g, BadgeGlyph, iconBox, badgeColor, Math.Max(1.6f, 1.7f * scale));
                textLeft = padX + badgeSize + (int)(12 * scale);
            }
            var titleH = (int)(26 * scale);
            var subH = (int)(22 * scale);
            var gap = (int)(2 * scale);
            var topY = Math.Max((int)(8 * scale), (Height - (titleH + subH + gap)) / 2);
            var titleRect = new Rectangle(textLeft, topY, Width - textLeft - padX, titleH);
            var subRect = new Rectangle(textLeft, topY + titleH + gap, Width - textLeft - padX, subH);
            TextRenderer.DrawText(g, Text, Font, titleRect, fg, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            using var subFont = BrandTheme.Typography.Caption();
            var subColor = _variant is PillButtonVariant.Primary or PillButtonVariant.Danger ? Color.FromArgb(225, 255, 255, 255) : BrandTheme.TextMuted;
            TextRenderer.DrawText(g, Subtitle, subFont, subRect, subColor, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }
    }
}

/// <summary>Clean rounded card container with subtle elevation shadow and 1px hairline border.</summary>
public sealed class RoundedCardPanel : Panel
{
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public int CornerRadius { get; set; } = 14;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color FillColor { get; set; } = BrandTheme.Surface;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color BorderColor { get; set; } = BrandTheme.Border;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color? TopGradientEnd { get; set; }

    public RoundedCardPanel()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = BrandTheme.Surface;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Parent?.BackColor ?? BrandTheme.Canvas);
        var scale = DeviceDpi / 96f;
        // Subtle 2px ambient shadow below the card
        var shadowRect = new RectangleF(1f, 2f * scale, Width - 2.5f, Height - 2.5f * scale);
        using (var sp = BrandTheme.RoundedRect(shadowRect, CornerRadius * scale))
        using (var sb = new SolidBrush(Color.FromArgb(14, 33, 18, 74)))
        {
            g.FillPath(sb, sp);
        }
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 2.5f * scale);
        using var path = BrandTheme.RoundedRect(rect, CornerRadius * scale);
        if (TopGradientEnd is { } endColor)
        {
            using var grad = new LinearGradientBrush(rect, FillColor, endColor, 135f);
            g.FillPath(grad, path);
        }
        else
        {
            using var fill = new SolidBrush(FillColor);
            g.FillPath(fill, path);
        }
        using var pen = new Pen(BorderColor, Math.Max(1f, scale));
        g.DrawPath(pen, path);
    }
}

/// <summary>Modern owner-drawn dropdown with rounded border, clear padding, and violet focus ring (replaces dated WinForms 3D ComboBox).</summary>
public sealed class ModernComboBox : ComboBox
{
    private const int WmPaint = 0x000F;
    private bool _hovered;

    public ModernComboBox()
    {
        DropDownStyle = ComboBoxStyle.DropDownList;
        DrawMode = DrawMode.OwnerDrawFixed;
        FlatStyle = FlatStyle.Flat;
        BackColor = BrandTheme.Surface;
        ForeColor = BrandTheme.TextPrimary;
    }

    protected override void OnCreateControl()
    {
        base.OnCreateControl();
        var s = DeviceDpi > 0 ? DeviceDpi / 96f : 1f;
        ItemHeight = (int)MathF.Round(28 * s);
    }

    protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hovered = false; Invalidate(); base.OnMouseLeave(e); }

    protected override void OnDrawItem(DrawItemEventArgs e)
    {
        if (e.Index < 0) return;
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
        var selected = (e.State & DrawItemState.Selected) != 0;
        var comboEdit = (e.State & DrawItemState.ComboBoxEdit) != 0;
        var bg = !Enabled ? BrandTheme.SurfaceAlt : (selected && !comboEdit) ? BrandTheme.BrandBlueSoft : BrandTheme.Surface;
        var fg = !Enabled ? BrandTheme.TextMuted : (selected && !comboEdit) ? BrandTheme.BrandBlue : BrandTheme.TextPrimary;
        using (var b = new SolidBrush(bg)) g.FillRectangle(b, e.Bounds);
        var text = GetItemText(Items[e.Index]) ?? "";
        var pad = (int)MathF.Round(8 * (DeviceDpi > 0 ? DeviceDpi / 96f : 1f));
        var tr = new Rectangle(e.Bounds.X + pad, e.Bounds.Y, Math.Max(10, e.Bounds.Width - pad * 2), e.Bounds.Height);
        TextRenderer.DrawText(g, text, Font, tr, fg, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }

    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (m.Msg != WmPaint) return;
        using var g = Graphics.FromHwnd(Handle);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var s = DeviceDpi > 0 ? DeviceDpi / 96f : 1f;
        var border = Focused ? BrandTheme.BrandBlue : _hovered ? BrandTheme.BorderHover : BrandTheme.Border;
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        // Paint over Win32 sunken frame cleanly
        using var mask = new Pen(Parent?.BackColor ?? BrandTheme.Surface, 2f * s);
        g.DrawRectangle(mask, 0, 0, Width - 1, Height - 1);
        using var path = BrandTheme.RoundedRect(rect, 7f * s);
        using var pen = new Pen(border, Math.Max(1f, (Focused ? 1.5f : 1f) * s));
        g.DrawPath(pen, path);
        // Clean chevron over the native Win32 button
        var btnW = (int)MathF.Round(24 * s);
        var btnRect = new Rectangle(Width - btnW - (int)(2 * s), (int)(2 * s), btnW, Height - (int)(4 * s));
        using var bg = new SolidBrush(Enabled ? BrandTheme.Surface : BrandTheme.SurfaceAlt);
        g.FillRectangle(bg, btnRect);
        var cx = btnRect.X + btnRect.Width / 2f;
        var cy = btnRect.Y + btnRect.Height / 2f;
        var r = 3.5f * s;
        using var chev = new Pen(Enabled ? BrandTheme.TextSecondary : BrandTheme.TextMuted, Math.Max(1.3f, 1.4f * s))
        { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
        g.DrawLines(chev, [new PointF(cx - r, cy - r * 0.45f), new PointF(cx, cy + r * 0.55f), new PointF(cx + r, cy - r * 0.45f)]);
    }
}

/// <summary>Modern rounded text input container wrapping a borderless TextBox.</summary>
public sealed class ModernTextBox : Control
{
    private readonly TextBox _inner = new()
    {
        BorderStyle = BorderStyle.None,
        BackColor = BrandTheme.Surface,
        ForeColor = BrandTheme.TextPrimary
    };
    private bool _hovered;

    public ModernTextBox()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = BrandTheme.Surface;
        Controls.Add(_inner);
        _inner.GotFocus += (_, _) => Invalidate();
        _inner.LostFocus += (_, _) => Invalidate();
        _inner.MouseEnter += (_, _) => { _hovered = true; Invalidate(); };
        _inner.MouseLeave += (_, _) => { _hovered = false; Invalidate(); };
        _inner.TextChanged += (_, e) => OnTextChanged(e);
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    [System.Diagnostics.CodeAnalysis.AllowNull]
    public override string Text
    {
        get => _inner.Text;
        set => _inner.Text = value ?? "";
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public string PlaceholderText
    {
        get => _inner.PlaceholderText;
        set => _inner.PlaceholderText = value ?? "";
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public bool UseSystemPasswordChar
    {
        get => _inner.UseSystemPasswordChar;
        set => _inner.UseSystemPasswordChar = value;
    }

    protected override void OnFontChanged(EventArgs e) { base.OnFontChanged(e); _inner.Font = Font; PositionInner(); }
    protected override void OnResize(EventArgs e) { base.OnResize(e); PositionInner(); }
    protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hovered = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnClick(EventArgs e) { _inner.Focus(); base.OnClick(e); }

    private void PositionInner()
    {
        var s = DeviceDpi > 0 ? DeviceDpi / 96f : 1f;
        var padX = (int)MathF.Round(10 * s);
        var h = _inner.PreferredHeight;
        _inner.SetBounds(padX, Math.Max(2, (Height - h) / 2), Math.Max(20, Width - padX * 2), h);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Parent?.BackColor ?? BrandTheme.Surface);
        var s = DeviceDpi > 0 ? DeviceDpi / 96f : 1f;
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        using var path = BrandTheme.RoundedRect(rect, 7f * s);
        using var fill = new SolidBrush(Enabled ? BrandTheme.Surface : BrandTheme.SurfaceAlt);
        g.FillPath(fill, path);
        var border = _inner.Focused ? BrandTheme.BrandBlue : _hovered ? BrandTheme.BorderHover : BrandTheme.Border;
        using var pen = new Pen(border, Math.Max(1f, (_inner.Focused ? 1.5f : 1f) * s));
        g.DrawPath(pen, path);
    }
}

/// <summary>Small pill status badge (e.g. "运行中", "录音中", "待配置").</summary>
public sealed class StatusPill : Control
{
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color PillBackColor { get; set; } = BrandTheme.SuccessSoft;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color PillForeColor { get; set; } = BrandTheme.SuccessText;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color DotColor { get; set; } = BrandTheme.Success;

    public StatusPill()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Parent?.BackColor ?? BrandTheme.Surface);
        var scale = DeviceDpi / 96f;
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        using var path = BrandTheme.RoundedRect(rect, Height / 2f);
        using var fill = new SolidBrush(PillBackColor);
        g.FillPath(fill, path);

        var dotSize = 7f * scale;
        var dotX = 11f * scale;
        var dotY = (Height - dotSize) / 2f;
        using var dotBrush = new SolidBrush(DotColor);
        g.FillEllipse(dotBrush, dotX, dotY, dotSize, dotSize);

        var textRect = new Rectangle((int)(dotX + dotSize + 6 * scale), 0, Width - (int)(dotX + dotSize + 12 * scale), Height);
        TextRenderer.DrawText(g, Text, Font, textRect, PillForeColor,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }
}

/// <summary>Modern Fluent toggle switch control (replaces dated Win32 CheckBox in Settings).</summary>
public sealed class ModernToggle : Control
{
    private bool _checked;
    private bool _hovered;

    public event EventHandler? CheckedChanged;

    public ModernToggle()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.StandardClick, true);
        Cursor = Cursors.Hand;
        TabStop = true;
        BackColor = BrandTheme.Surface;
    }

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public bool Checked
    {
        get => _checked;
        set
        {
            if (_checked == value) return;
            _checked = value;
            Invalidate();
            CheckedChanged?.Invoke(this, EventArgs.Empty);
        }
    }

    protected override void OnClick(EventArgs e)
    {
        if (Enabled) Checked = !Checked;
        base.OnClick(e);
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (Enabled && e.KeyCode is Keys.Space or Keys.Enter) { Checked = !Checked; e.Handled = true; }
        base.OnKeyDown(e);
    }

    protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hovered = false; Invalidate(); base.OnMouseLeave(e); }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
        g.Clear(Parent?.BackColor ?? BrandTheme.Surface);

        var s = DeviceDpi > 0 ? DeviceDpi / 96f : 1f;
        var trackW = 40f * s;
        var trackH = 22f * s;
        var trackY = (Height - trackH) / 2f;
        var trackRect = new RectangleF(1f, trackY, trackW, trackH);

        var trackColor = !Enabled
            ? BrandTheme.Border
            : _checked
                ? (_hovered ? BrandTheme.BrandBlueHover : BrandTheme.BrandBlue)
                : (_hovered ? BrandTheme.BorderHover : Color.FromArgb(0xD2, 0xCC, 0xE2));

        using (var tp = BrandTheme.RoundedRect(trackRect, trackH / 2f))
        using (var tb = new SolidBrush(trackColor))
            g.FillPath(tb, tp);

        var knobD = 16f * s;
        var knobMargin = 3f * s;
        var knobX = _checked ? (trackRect.Right - knobD - knobMargin) : (trackRect.Left + knobMargin);
        var knobY = trackY + knobMargin;
        using (var kb = new SolidBrush(Color.White))
            g.FillEllipse(kb, knobX, knobY, knobD, knobD);

        var textLeft = (int)(trackW + 12f * s);
        var textRect = new Rectangle(textLeft, 0, Math.Max(10, Width - textLeft), Height);
        var fg = Enabled ? BrandTheme.TextPrimary : BrandTheme.TextMuted;
        TextRenderer.DrawText(g, Text, Font, textRect, fg,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }
}
