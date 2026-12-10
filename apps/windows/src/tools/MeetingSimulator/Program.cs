// Creates a real top-level window whose title mimics a conferencing app, so the
// detector can be exercised end to end without a real meeting. The macOS project
// ships an equivalent (tools/meeting-simulator).
//
// The explicit [STAThread] entry point matters: WinForms requires a
// single-threaded apartment, and top-level statements would otherwise generate an
// MTA Main, under which the window never becomes visible to window enumeration.
using System.Windows.Forms;

namespace AIMeetings.Tools;

internal static class SimulatorProgram
{
    [STAThread]
    private static void Main(string[] args)
    {
        var title = args.Length > 0 ? args[0] : "Simulator Meeting";
        var seconds = args.Length > 1 && int.TryParse(args[1], out var s) ? s : 30;

        ApplicationConfiguration.Initialize();

        using var form = new Form
        {
            Text = title,
            Width = 900,
            Height = 700,
            StartPosition = FormStartPosition.CenterScreen,
            TopMost = true,
        };

        using var timer = new System.Windows.Forms.Timer { Interval = seconds * 1000 };
        timer.Tick += (_, _) =>
        {
            timer.Stop();
            form.Close();
        };
        form.Shown += (_, _) => timer.Start();

        Application.Run(form);
    }
}
