using System.ComponentModel;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.Runtime.InteropServices;

namespace AIMeetings.App;

/// <summary>
/// AIMeet brand mark and Fluent UI design tokens, DPI helpers, and modern rounded controls.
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
    public const string ProductName = "AIMeet";
    public const string Tagline = "智能会议助手";

    /// <summary>Documents\AIMeet for new installs; an existing Documents\AIME (pre-rename) keeps being used.</summary>
    public static string DefaultOutputFolder()
    {
        var documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        var legacy = Path.Combine(documents, "AIME");
        return Directory.Exists(legacy) ? legacy : Path.Combine(documents, ProductName);
    }
}

public static partial class BrandLogo
{
    public enum BadgeState { Normal, Recording, Warning }

    // Brand colours shared with the macOS AppIcon (apps/recorder): sky-blue → violet squircle,
    // white transcript page with an indigo / violet waveform and summary lines.
    internal static readonly Color GradientStart = Color.FromArgb(0x5B, 0x8D, 0xEF);
    internal static readonly Color GradientEnd = Color.FromArgb(0x8B, 0x5C, 0xF6);
    private static readonly Color Indigo = Color.FromArgb(0x4F, 0x46, 0xE5);
    private static readonly Color IndigoLight = Color.FromArgb(0x63, 0x66, 0xF1);
    private static readonly Color Violet = Color.FromArgb(0x7C, 0x3A, 0xED);

    /// <summary>
    /// Renders the AIMeet logo at arbitrary pixel resolution, matching the macOS AppIcon:
    /// diagonal sky-blue → violet squircle, a white page with a folded corner, a waveform
    /// (the recording) above a divider and summary lines below (the AI notes).
    /// Below 40 px a compact page with 4 heavier bars and 2 lines keeps it legible in the tray.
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

        var pad = size >= 40 ? size * 0.03f : 0f;
        var rect = new RectangleF(pad, pad, size - pad * 2, size - pad * 2);
        var radius = rect.Width * 0.225f;

        var (cStart, cEnd) = state switch
        {
            BadgeState.Recording => (Color.FromArgb(0xF8, 0x71, 0x71), Color.FromArgb(0xDC, 0x26, 0x26)),
            BadgeState.Warning => (Color.FromArgb(0xFB, 0xBF, 0x24), Color.FromArgb(0xEA, 0x58, 0x0C)),
            _ => (GradientStart, GradientEnd)
        };

        using (var path = BrandTheme.RoundedRect(rect, radius))
        using (var bg = new LinearGradientBrush(rect, cStart, cEnd, 45f))
        {
            g.FillPath(bg, path);
        }

        // Geometry is in 1024-unit design space (same as the macOS AppIcon), mapped into rect.
        var u = rect.Width / 1024f;
        PointF P(float x, float y) => new(rect.X + x * u, rect.Y + y * u);
        RectangleF R(float x, float y, float w, float h) => new(rect.X + x * u, rect.Y + y * u, w * u, h * u);

        var compact = size < 40;
        // Page: compact pages are larger so the tray glyph stays readable at 16–32 px.
        var (px, py, pw, ph, fold) = compact ? (232f, 150f, 560f, 724f, 150f) : (310f, 160f, 404f, 724f, 104f);
        var corner = compact ? 40f : 24f;

        // Soft drop shadow under the page
        if (!compact)
        {
            using var shadowPath = PagePath(R(px, py + 14, pw, ph), fold * u, corner * u);
            using var shadow = new SolidBrush(Color.FromArgb(46, 30, 27, 75));
            g.FillPath(shadow, shadowPath);
        }

        using (var page = PagePath(R(px, py, pw, ph), fold * u, corner * u))
        using (var pageBrush = new LinearGradientBrush(R(px, py, pw, ph), Color.White, Color.FromArgb(0xF3, 0xF2, 0xF8), 90f))
        {
            g.FillPath(pageBrush, page);
        }
        // Folded corner
        using (var foldBrush = new SolidBrush(Color.FromArgb(0xD6, 0xD6, 0xE0)))
        {
            var fx = px + pw - fold;
            g.FillPolygon(foldBrush, [P(fx, py), P(px + pw, py + fold), P(fx + fold * 0.18f, py + fold), P(fx, py + fold * 0.82f)]);
        }

        if (compact)
        {
            // 4 heavy bars + 2 lines
            (float x, float top, float bottom, Color c)[] bars =
            [
                (300, 330, 470, Indigo), (400, 260, 540, IndigoLight), (500, 300, 500, Violet), (600, 250, 550, Indigo)
            ];
            const float bw = 64f;
            foreach (var b in bars)
            {
                using var brush = new SolidBrush(b.c);
                using var bp = BrandTheme.RoundedRect(R(b.x, b.top, bw, b.bottom - b.top), bw * u / 2f);
                g.FillPath(brush, bp);
            }
            (float w, int a)[] lines = [(440, 255), (330, 150)];
            for (var i = 0; i < lines.Length; i++)
            {
                using var brush = new SolidBrush(Color.FromArgb(lines[i].a, IndigoLight));
                using var lp = BrandTheme.RoundedRect(R(300, 640 + i * 110, lines[i].w, 56), 28 * u);
                g.FillPath(brush, lp);
            }
        }
        else
        {
            (float top, float bottom, Color c)[] bars =
            [
                (320, 420, Indigo), (280, 460, IndigoLight), (250, 490, Indigo), (290, 450, Violet),
                (235, 505, Indigo), (270, 470, IndigoLight), (300, 440, Violet), (260, 480, Indigo)
            ];
            const float bw = 28f;
            for (var i = 0; i < bars.Length; i++)
            {
                using var brush = new SolidBrush(bars[i].c);
                using var bp = BrandTheme.RoundedRect(R(358 + i * 42, bars[i].top, bw, bars[i].bottom - bars[i].top), bw * u / 2f);
                g.FillPath(brush, bp);
            }
            using (var divider = new Pen(Color.FromArgb(0xC9, 0xC8, 0xD4), Math.Max(1f, 3 * u)))
            {
                g.DrawLine(divider, P(358, 535), P(680, 535));
            }
            (float w, int a)[] lines = [(310, 255), (260, 190), (290, 235), (220, 170), (270, 175), (190, 130)];
            for (var i = 0; i < lines.Length; i++)
            {
                using var brush = new SolidBrush(Color.FromArgb(lines[i].a, IndigoLight));
                using var lp = BrandTheme.RoundedRect(R(358, 580 + i * 46, lines[i].w, 22), 11 * u);
                g.FillPath(brush, lp);
            }
        }

        return bmp;
    }

    private static GraphicsPath PagePath(RectangleF r, float fold, float corner)
    {
        var path = new GraphicsPath();
        var d = corner * 2;
        path.StartFigure();
        path.AddLine(r.Left + corner, r.Top, r.Right - fold, r.Top);
        path.AddLine(r.Right - fold, r.Top, r.Right, r.Top + fold);
        path.AddLine(r.Right, r.Top + fold, r.Right, r.Bottom - corner);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.Left, r.Bottom - d, d, d, 90, 90);
        path.AddArc(r.Left, r.Top, d, d, 180, 90);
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
