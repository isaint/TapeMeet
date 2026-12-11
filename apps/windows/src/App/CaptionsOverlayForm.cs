namespace AIMeetings.App;

/// <summary>
/// A borderless always-on-top strip that shows what is being said right now.
///
/// Deliberately not a normal window: it has no taskbar entry and never takes focus, because
/// a caption bar that steals focus during a meeting would pull keystrokes out of the
/// conferencing app mid-sentence.
/// </summary>
public sealed class CaptionsOverlayForm : Form
{
    private readonly Label _text;
    private readonly float _s;
    private Point _dragOrigin;
    private bool _dragging;

    public CaptionsOverlayForm(int opacityPercent)
    {
        AutoScaleMode = AutoScaleMode.None;
        _s = BrandTheme.ScaleFactor(this);
        var s = _s;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = BrandTheme.BrandDeep;
        Opacity = Math.Clamp(opacityPercent, 30, 100) / 100.0;
        Width = Math.Min(BrandTheme.S(s, 880), (Screen.PrimaryScreen?.WorkingArea.Width ?? 1280) - BrandTheme.S(s, 64));
        Height = BrandTheme.S(s, 116);
        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.BrandDeep);
        Paint += (_, e) =>
        {
            using var pen = new Pen(Color.FromArgb(130, 0xA7, 0x8B, 0xFA), Math.Max(1f, s));
            e.Graphics.DrawRectangle(pen, 0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        };
        _text = new Label
        {
            Dock = DockStyle.Fill,
            BackColor = Color.Transparent,
            ForeColor = Color.White,
            Font = BrandTheme.Typography.Overlay(),
            TextAlign = ContentAlignment.MiddleLeft,
            Padding = BrandTheme.Pad(s, 22, 14, 22, 14),
            UseMnemonic = false
        };
        Controls.Add(_text);
        MoveToDefaultPosition();
        // Dragging is wired on the label too: it fills the form, so without this the only
        // draggable pixels are the few the padding leaves exposed.
        foreach (Control control in new Control[] { this, _text })
        {
            control.MouseDown += OnMouseDownDrag;
            control.MouseMove += OnMouseMoveDrag;
            control.MouseUp += (_, _) => _dragging = false;
        }
    }

    /// <summary>Never activate on show — see the class comment on focus.</summary>
    protected override bool ShowWithoutActivation => true;

    public void Show(IReadOnlyList<string> lines)
    {
        var content = lines.Count == 0 ? "正在聆听实时字幕…" : string.Join(Environment.NewLine, lines);
        _text.Text = content;
        // Dynamically size height to fit configured history lines (1-8) cleanly without clipping.
        var maxWidth = Math.Max(BrandTheme.S(_s, 320), Width - BrandTheme.S(_s, 44));
        var measured = TextRenderer.MeasureText(content, _text.Font, new Size(maxWidth, int.MaxValue),
            TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix);
        var desiredHeight = Math.Clamp(measured.Height + BrandTheme.S(_s, 32), BrandTheme.S(_s, 92), BrandTheme.S(_s, 360));
        if (Math.Abs(Height - desiredHeight) > BrandTheme.S(_s, 8))
        {
            var bottom = Bottom;
            Height = desiredHeight;
            Top = Math.Max(Screen.PrimaryScreen?.WorkingArea.Top ?? 0, bottom - Height);
        }
        if (!Visible) Show();
    }

    public void ShowStatus(string message)
    {
        _text.Text = message;
        if (!Visible) Show();
    }

    public void SetOpacityPercent(int percent) => Opacity = Math.Clamp(percent, 30, 100) / 100.0;

    private void MoveToDefaultPosition()
    {
        var s = BrandTheme.ScaleFactor(this);
        var area = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1280, 800);
        Location = new Point(area.Left + ((area.Width - Width) / 2), area.Bottom - Height - BrandTheme.S(s, 48));
    }

    private void OnMouseDownDrag(object? sender, MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left) return;
        _dragging = true;
        _dragOrigin = e.Location;
    }

    private void OnMouseMoveDrag(object? sender, MouseEventArgs e)
    {
        if (!_dragging) return;
        Location = new Point(Location.X + e.X - _dragOrigin.X, Location.Y + e.Y - _dragOrigin.Y);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) _text.Font.Dispose();
        base.Dispose(disposing);
    }
}
