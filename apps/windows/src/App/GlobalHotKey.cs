using System.Runtime.InteropServices;

namespace AIMeetings.App;

public sealed partial class GlobalHotKey : NativeWindow, IDisposable
{
    private const int WmHotkey = 0x0312;
    private const uint ModAlt = 0x0001;
    private const uint ModControl = 0x0002;
    private const uint VkR = 0x52;
    private readonly int _id = Environment.ProcessId & 0x7fff;
    private bool _registered;

    public GlobalHotKey()
    {
        CreateHandle(new CreateParams());
    }

    public event EventHandler? Pressed;

    public bool Register()
    {
        _registered = RegisterHotKey(Handle, _id, ModControl | ModAlt, VkR);
        return _registered;
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WmHotkey) Pressed?.Invoke(this, EventArgs.Empty);
        base.WndProc(ref m);
    }

    public void Dispose()
    {
        if (_registered) UnregisterHotKey(Handle, _id);
        DestroyHandle();
    }

    [LibraryImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool RegisterHotKey(nint hWnd, int id, uint fsModifiers, uint vk);

    [LibraryImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool UnregisterHotKey(nint hWnd, int id);
}
