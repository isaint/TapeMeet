using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace AIMeetings.Detection;

/// <summary>A visible top-level window, as seen by the detector.</summary>
public sealed record WindowInfo(
    nint Handle,
    string Title,
    int ProcessId,
    string ProcessName,
    int Width,
    int Height);

/// <summary>Enumerates on-screen windows. Abstracted so the detector is testable.</summary>
public interface IWindowEnumerator
{
    IReadOnlyList<WindowInfo> GetVisibleWindows();
}

/// <summary>
/// Win32 implementation, replacing the macOS <c>CGWindowListCopyWindowInfo</c>
/// call. Unlike macOS this needs no Screen Recording permission — window titles
/// and owning process IDs are freely readable — which removes the single most
/// common first-run failure of the macOS app.
/// </summary>
public sealed partial class Win32WindowEnumerator : IWindowEnumerator
{
    private delegate bool EnumWindowsProc(nint hWnd, nint lParam);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool EnumWindows(EnumWindowsProc lpEnumFunc, nint lParam);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool IsWindowVisible(nint hWnd);

    [LibraryImport("user32.dll", EntryPoint = "GetWindowTextW", StringMarshalling = StringMarshalling.Utf16)]
    private static partial int GetWindowText(nint hWnd, [Out] char[] lpString, int nMaxCount);

    [LibraryImport("user32.dll", EntryPoint = "GetWindowTextLengthW")]
    private static partial int GetWindowTextLength(nint hWnd);

    [LibraryImport("user32.dll")]
    private static partial uint GetWindowThreadProcessId(nint hWnd, out uint lpdwProcessId);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool GetWindowRect(nint hWnd, out Rect lpRect);

    [LibraryImport("dwmapi.dll")]
    private static partial int DwmGetWindowAttribute(nint hWnd, int attr, out int value, int size);

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect
    {
        public int Left, Top, Right, Bottom;
    }

    private const int DwmwaCloaked = 14;

    public IReadOnlyList<WindowInfo> GetVisibleWindows()
    {
        var results = new List<WindowInfo>();
        var processNames = new Dictionary<uint, string>();

        EnumWindows((hWnd, _) =>
        {
            if (!IsWindowVisible(hWnd) || IsCloaked(hWnd))
            {
                return true;
            }

            var length = GetWindowTextLength(hWnd);
            if (length <= 0)
            {
                return true;
            }

            var buffer = new char[length + 1];
            var copied = GetWindowText(hWnd, buffer, buffer.Length);
            if (copied <= 0)
            {
                return true;
            }

            var title = new string(buffer, 0, copied);

            GetWindowThreadProcessId(hWnd, out var pid);
            if (pid == 0)
            {
                return true;
            }

            if (!processNames.TryGetValue(pid, out var processName))
            {
                processName = ResolveProcessName(pid);
                processNames[pid] = processName;
            }

            if (processName.Length == 0)
            {
                return true;
            }

            var width = 0;
            var height = 0;
            if (GetWindowRect(hWnd, out var rect))
            {
                width = rect.Right - rect.Left;
                height = rect.Bottom - rect.Top;
            }

            results.Add(new WindowInfo(hWnd, title, (int)pid, processName, width, height));
            return true;
        }, nint.Zero);

        return results;
    }

    /// <summary>
    /// UWP and some Electron apps keep invisible-but-"visible" shadow windows
    /// around; DWM cloaking is the only reliable way to filter them out. Teams in
    /// particular leaves cloaked windows carrying stale meeting titles behind.
    /// </summary>
    private static bool IsCloaked(nint hWnd)
    {
        try
        {
            return DwmGetWindowAttribute(hWnd, DwmwaCloaked, out var cloaked, sizeof(int)) == 0 && cloaked != 0;
        }
        catch (DllNotFoundException)
        {
            return false;
        }
    }

    private static string ResolveProcessName(uint pid)
    {
        try
        {
            using var process = Process.GetProcessById((int)pid);
            return process.ProcessName;
        }
        catch (ArgumentException)
        {
            return string.Empty;
        }
        catch (InvalidOperationException)
        {
            return string.Empty;
        }
    }
}
