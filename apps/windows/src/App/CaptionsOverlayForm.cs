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
    private Point _dragOrigin;
    private bool _dragging;

    public CaptionsOverlayForm(int opacityPercent)
    {
        AutoScaleMode = AutoScaleMode.None;
        var s = BrandTheme.ScaleFactor(this);
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = BrandTheme.BrandDeep;
        Opacity = Math.Clamp(opacityPercent, 30, 100) / 100.0;
        Width = Math.Min(BrandTheme.S(s, 860), (Screen.PrimaryScreen?.WorkingArea.Width ?? 1280) - BrandTheme.S(s, 64));
        Height = BrandTheme.S(s, 108);
        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.BrandDeep);
        Paint += (_, e) =>
        {
            using var pen = new Pen(Color.FromArgb(110, 0xA7, 0x8B, 0xFA), Math.Max(1f, s));
            e.Graphics.DrawRectangle(pen, 0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
        };
        _text = new Label
        {
            Dock = DockStyle.Fill,
            BackColor = Color.Transparent,
            ForeColor = Color.White,
            Font = BrandTheme.UiFont(13f, FontStyle.Regular),
            TextAlign = ContentAlignment.MiddleLeft,
            Padding = BrandTheme.Pad(s, 20, 12, 20, 12),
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
        _text.Text = lines.Count == 0 ? "正在聆听实时字幕…" : string.Join(Environment.NewLine, lines);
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
