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
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = Color.FromArgb(16, 16, 16);
        Opacity = Math.Clamp(opacityPercent, 30, 100) / 100.0;
        Width = Math.Min(1100, Screen.PrimaryScreen?.WorkingArea.Width - 80 ?? 900);
        Height = 132;
        _text = new Label
        {
            Dock = DockStyle.Fill,
            ForeColor = Color.White,
            Font = new Font(SystemFonts.MessageBoxFont?.FontFamily ?? FontFamily.GenericSansSerif, 14f, FontStyle.Regular),
            TextAlign = ContentAlignment.MiddleLeft,
            Padding = new Padding(18, 12, 18, 12),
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
        _text.Text = lines.Count == 0 ? "Listening…" : string.Join(Environment.NewLine, lines);
        if (!Visible) Show();
    }

    public void SetOpacityPercent(int percent) => Opacity = Math.Clamp(percent, 30, 100) / 100.0;

    private void MoveToDefaultPosition()
    {
        var area = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1280, 800);
        Location = new Point(area.Left + ((area.Width - Width) / 2), area.Bottom - Height - 48);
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
