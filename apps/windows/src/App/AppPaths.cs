namespace AIMeetings.App;

public sealed class AppPaths
{
    public AppPaths(string root)
    {
        Root = root;
        ConfigDirectory = Path.Combine(root, "config");
        StateDirectory = Path.Combine(root, "state");
        RecordingsDirectory = Path.Combine(root, "recordings");
        LogsDirectory = Path.Combine(root, "logs");
        SettingsPath = Path.Combine(ConfigDirectory, "settings.json");
        QueueConfigPath = Path.Combine(ConfigDirectory, "queue.json");
        QueueTokenPath = Path.Combine(StateDirectory, "control-api.token");
        RuntimeStdoutLogPath = Path.Combine(LogsDirectory, "transcription-engine.stdout.log");
        RuntimeStderrLogPath = Path.Combine(LogsDirectory, "transcription-engine.stderr.log");
        RuntimeStopFilePath = Path.Combine(StateDirectory, "transcription-engine.stop");
        LegacyRuntimeMigrationMarkerPath = Path.Combine(StateDirectory, "legacy-autostart-removed");
        MobileIntakeDirectory = Path.Combine(root, "mobile");
    }

    public string Root { get; }
    public string ConfigDirectory { get; }
    public string StateDirectory { get; }
    public string RecordingsDirectory { get; }
    public string LogsDirectory { get; }
    public string SettingsPath { get; }
    public string QueueConfigPath { get; }
    public string QueueTokenPath { get; }
    public string RuntimeStdoutLogPath { get; }
    public string RuntimeStderrLogPath { get; }
    public string RuntimeStopFilePath { get; }
    public string LegacyRuntimeMigrationMarkerPath { get; }
    public string MobileIntakeDirectory { get; }

    public static AppPaths Default()
    {
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        return new AppPaths(Path.Combine(local, "AIMeetings"));
    }

    public void EnsureDirectories()
    {
        Directory.CreateDirectory(ConfigDirectory);
        Directory.CreateDirectory(StateDirectory);
        Directory.CreateDirectory(RecordingsDirectory);
        Directory.CreateDirectory(LogsDirectory);
        Directory.CreateDirectory(MobileIntakeDirectory);
    }
}
