namespace AIMeetings.App;

public static class TrayIcons
{
    public static Icon Create(Color color)
    {
        var state = color == Color.Firebrick
            ? BrandLogo.BadgeState.Recording
            : color == Color.OrangeRed
                ? BrandLogo.BadgeState.Warning
                : BrandLogo.BadgeState.Normal;
        return BrandLogo.CreateIcon(32, state);
    }
}
