namespace AIMeetings.App;

public static class TrayIcons
{
    public static Icon Create(Color color)
    {
        using var bitmap = new Bitmap(32, 32);
        using var g = Graphics.FromImage(bitmap);
        g.Clear(Color.Transparent);
        using var brush = new SolidBrush(color);
        using var pen = new Pen(Color.White, 3);
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        g.FillEllipse(brush, 4, 4, 24, 24);
        g.DrawEllipse(pen, 4, 4, 24, 24);
        g.DrawLine(pen, 16, 10, 16, 22);
        return Icon.FromHandle(bitmap.GetHicon());
    }
}
