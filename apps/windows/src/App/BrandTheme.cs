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
    public static readonly Color Canvas = Color.FromArgb(0xF6, 0xF7, 0xF9);
    public static readonly Color Surface = Color.FromArgb(0xFF, 0xFF, 0xFF);
    public static readonly Color SurfaceAlt = Color.FromArgb(0xF0, 0xF2, 0xF6);
    public static readonly Color Sidebar = Color.FromArgb(0xF2, 0xF4, 0xF8);
    public static readonly Color Border = Color.FromArgb(0xE2, 0xE6, 0xEE);
    public static readonly Color BorderHover = Color.FromArgb(0xC5, 0xCE, 0xDF);

    public static readonly Color TextPrimary = Color.FromArgb(0x14, 0x18, 0x1F);
    public static readonly Color TextSecondary = Color.FromArgb(0x5C, 0x64, 0x73);
    public static readonly Color TextMuted = Color.FromArgb(0x88, 0x91, 0xA2);

    public static readonly Color BrandBlue = Color.FromArgb(0x25, 0x63, 0xEB);
    public static readonly Color BrandBlueHover = Color.FromArgb(0x1D, 0x4E, 0xD8);
    public static readonly Color BrandBlueSoft = Color.FromArgb(0xEA, 0xF0, 0xFE);
    public static readonly Color BrandIndigo = Color.FromArgb(0x4F, 0x46, 0xE5);

    public static readonly Color Success = Color.FromArgb(0x10, 0xB9, 0x81);
    public static readonly Color SuccessSoft = Color.FromArgb(0xE6, 0xF9, 0xF1);
    public static readonly Color SuccessText = Color.FromArgb(0x04, 0x78, 0x57);

    public static readonly Color Danger = Color.FromArgb(0xDC, 0x26, 0x26);
    public static readonly Color DangerHover = Color.FromArgb(0xB9, 0x1C, 0x1C);
    public static readonly Color DangerSoft = Color.FromArgb(0xFE, 0xE2, 0xE2);

    public static readonly Color Warning = Color.FromArgb(0xD9, 0x77, 0x06);
    public static readonly Color WarningSoft = Color.FromArgb(0xFE, 0xF3, 0xC7);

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

public enum PillButtonVariant { Primary, Danger, Secondary, Ghost }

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
                 ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.StandardClick, true);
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
        g.Clear(Parent?.BackColor ?? BrandTheme.Canvas);

        var scale = DeviceDpi / 96f;
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        var radius = _cornerRadius * scale;

        var (bg, fg, border) = _variant switch
        {
            PillButtonVariant.Primary => (!Enabled ? BrandTheme.Border : _pressed ? BrandTheme.BrandIndigo : _hovered ? BrandTheme.BrandBlueHover : BrandTheme.BrandBlue,
                Color.White, Color.Transparent),
            PillButtonVariant.Danger => (!Enabled ? BrandTheme.Border : _pressed ? BrandTheme.DangerHover : _hovered ? BrandTheme.DangerHover : BrandTheme.Danger,
                Color.White, Color.Transparent),
            PillButtonVariant.Ghost => (_pressed ? BrandTheme.SurfaceAlt : _hovered ? BrandTheme.SurfaceAlt : Color.Transparent,
                !Enabled ? BrandTheme.TextMuted : BrandTheme.TextSecondary, Color.Transparent),
            _ => (_pressed ? BrandTheme.SurfaceAlt : _hovered ? Color.FromArgb(0xFA, 0xFB, 0xFD) : BrandTheme.Surface,
                !Enabled ? BrandTheme.TextMuted : BrandTheme.TextPrimary,
                _hovered ? BrandTheme.BorderHover : BrandTheme.Border)
        };

        using var path = BrandTheme.RoundedRect(rect, radius);
        if (bg != Color.Transparent)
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
            var titleH = (int)(26 * scale);
            var subH = (int)(22 * scale);
            var gap = (int)(2 * scale);
            var topY = Math.Max((int)(8 * scale), (Height - (titleH + subH + gap)) / 2);
            var titleRect = new Rectangle(padX, topY, Width - padX * 2, titleH);
            var subRect = new Rectangle(padX, topY + titleH + gap, Width - padX * 2, subH);
            TextRenderer.DrawText(g, Text, Font, titleRect, fg, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            using var subFont = BrandTheme.UiFont(8.5f);
            var subColor = _variant is PillButtonVariant.Primary or PillButtonVariant.Danger ? Color.FromArgb(225, 255, 255, 255) : BrandTheme.TextMuted;
            TextRenderer.DrawText(g, Subtitle, subFont, subRect, subColor, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }
    }
}

/// <summary>Clean rounded card container with 1px hairline border.</summary>
public sealed class RoundedCardPanel : Panel
{
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public int CornerRadius { get; set; } = 12;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color FillColor { get; set; } = BrandTheme.Surface;
    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public Color BorderColor { get; set; } = BrandTheme.Border;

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
        var rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        using var path = BrandTheme.RoundedRect(rect, CornerRadius * scale);
        using var fill = new SolidBrush(FillColor);
        using var pen = new Pen(BorderColor, Math.Max(1f, scale));
        g.FillPath(fill, path);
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

        var dotSize = 6.5f * scale;
        var dotX = 10f * scale;
        var dotY = (Height - dotSize) / 2f;
        using var dotBrush = new SolidBrush(DotColor);
        g.FillEllipse(dotBrush, dotX, dotY, dotSize, dotSize);

        var textRect = new Rectangle((int)(dotX + dotSize + 5 * scale), 0, Width - (int)(dotX + dotSize + 10 * scale), Height);
        TextRenderer.DrawText(g, Text, Font, textRect, PillForeColor,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }
}
