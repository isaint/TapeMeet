using Microsoft.Win32;

namespace AIMeetings.Detection;

/// <summary>Which processes currently hold the microphone open.</summary>
public interface IMicrophoneUsageDetector
{
    /// <summary>Process image names (without .exe) currently capturing audio.</summary>
    IReadOnlySet<string> GetActiveCaptureProcesses();
}

/// <summary>
/// The Windows counterpart to the macOS <c>PowerAssertionDetector</c>.
///
/// On macOS, apps with weak window titles (WeChat above all) are detected by the
/// power assertions they hold during a call. Windows has no power-assertion
/// equivalent, but it does record microphone usage in the Capability Access
/// Manager: while an app holds the mic, its key has <c>LastUsedTimeStop == 0</c>.
/// That gives the same signal — "this app is currently in a call" — with the same
/// property of working regardless of window titles.
///
/// Reads are best-effort: the registry layout is not contractual, so every failure
/// degrades to "no signal" rather than throwing, and title detection carries on.
/// </summary>
public sealed class MicrophoneUsageDetector : IMicrophoneUsageDetector
{
    private const string PackagedRoot =
        @"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone";

    private const string NonPackagedSuffix = @"\NonPackaged";

    public IReadOnlySet<string> GetActiveCaptureProcesses()
    {
        var active = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        try
        {
            using var root = Registry.CurrentUser.OpenSubKey(PackagedRoot);
            if (root is null)
            {
                return active;
            }

            CollectActive(root, active);

            using var nonPackaged = Registry.CurrentUser.OpenSubKey(PackagedRoot + NonPackagedSuffix);
            if (nonPackaged is not null)
            {
                CollectActive(nonPackaged, active);
            }
        }
        catch (Exception ex) when (ex is System.Security.SecurityException or UnauthorizedAccessException or IOException)
        {
            // No signal available; the caller falls back to window titles alone.
        }

        return active;
    }

    private static void CollectActive(RegistryKey parent, HashSet<string> active)
    {
        foreach (var name in parent.GetSubKeyNames())
        {
            if (string.Equals(name, "NonPackaged", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }

            try
            {
                using var child = parent.OpenSubKey(name);
                if (child?.GetValue("LastUsedTimeStop") is not long stop)
                {
                    continue;
                }

                // A zero stop timestamp means the capture session is still open.
                if (stop != 0)
                {
                    continue;
                }

                var process = ExtractProcessName(name);
                if (process.Length > 0)
                {
                    active.Add(process);
                }
            }
            catch (Exception ex) when (ex is System.Security.SecurityException or UnauthorizedAccessException or IOException)
            {
                // Skip this entry only.
            }
        }
    }

    /// <summary>
    /// Non-packaged entries are the full executable path with '\' escaped as '#',
    /// e.g. <c>C:#Program Files#Tencent#WeChat#WeChat.exe</c>. Packaged entries are
    /// an app identity such as <c>MSTeams_8wekyb3d8bbwe</c>.
    /// </summary>
    internal static string ExtractProcessName(string keyName)
    {
        if (keyName.Contains('#', StringComparison.Ordinal))
        {
            var path = keyName.Replace('#', '\\');
            var leaf = path[(path.LastIndexOf('\\') + 1)..];
            return leaf.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? leaf[..^4] : leaf;
        }

        var underscore = keyName.IndexOf('_', StringComparison.Ordinal);
        return underscore > 0 ? keyName[..underscore] : keyName;
    }
}
