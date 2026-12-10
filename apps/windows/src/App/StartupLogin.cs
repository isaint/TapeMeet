using Microsoft.Win32;

namespace AIMeetings.App;

public static class StartupLogin
{
    private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string ValueName = "AIMeetings";

    /// <summary>
    /// Re-point an existing Run entry at this executable. Upgrades rename or move the exe
    /// (AIMeetings.App.exe / AIMeet.exe to TapeMeet.exe); a stale entry would silently stop auto-start.
    /// </summary>
    public static void Refresh(string executablePath)
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKey, writable: true);
            if (key?.GetValue(ValueName) is string current && !current.Contains(executablePath, StringComparison.OrdinalIgnoreCase))
            {
                key.SetValue(ValueName, $"\"{executablePath}\" --minimized");
            }
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or System.Security.SecurityException or IOException) { }
    }

    public static void SetEnabled(bool enabled, string executablePath)
    {
        using var key = Registry.CurrentUser.OpenSubKey(RunKey, writable: true) ?? Registry.CurrentUser.CreateSubKey(RunKey, writable: true);
        if (enabled) key.SetValue(ValueName, $"\"{executablePath}\" --minimized");
        else key.DeleteValue(ValueName, throwOnMissingValue: false);
    }
}
