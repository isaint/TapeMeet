using System.Runtime.InteropServices;

namespace AIMeetings.Detection.Tests;

/// <summary>
/// A <see cref="FactAttribute"/> that skips when the host is not Windows.
///
/// Almost everything in this suite is pure logic and runs anywhere, and that is
/// worth protecting: with <c>EnableWindowsTargeting</c> set in
/// <c>Directory.Build.props</c>, the whole Windows solution builds and tests on
/// macOS and Linux. For anyone without a Windows machine — and for this
/// repository while its CI is unavailable — that is the only verification there
/// is, so it needs to be trustworthy.
///
/// A handful of tests are genuinely different. They call the live operating
/// system: <c>EnumWindows</c> through <c>user32.dll</c>, or the Capability Access
/// Manager hive under <c>HKCU</c>. Those cannot pass elsewhere and are not meant
/// to. Marking them keeps a green run meaning "nothing is broken" instead of
/// "the usual two failures", which is the state in which a real regression goes
/// unnoticed.
/// </summary>
public sealed class WindowsOnlyFactAttribute : FactAttribute
{
    public WindowsOnlyFactAttribute()
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
        {
            Skip = "Exercises a live Windows API; runs on Windows only.";
        }
    }
}
