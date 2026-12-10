using System.Globalization;

namespace AIMeetings.App;

public interface IAppLogger
{
    void Info(string message);
    void Verbose(string message);
    void Error(string message, Exception exception);
}

public sealed class FileAppLogger : IAppLogger, IDisposable
{
    private readonly object _gate = new();
    private readonly string _path;
    private readonly Func<bool> _verbose;

    public FileAppLogger(AppPaths paths, Func<bool> verbose)
    {
        Directory.CreateDirectory(paths.LogsDirectory);
        _path = Path.Combine(paths.LogsDirectory, "aimeetings-" + DateTimeOffset.Now.ToString("yyyyMMdd", CultureInfo.InvariantCulture) + ".log");
        _verbose = verbose;
    }

    public string CurrentLogPath => _path;
    public void Info(string message) => Write("INFO", message);
    public void Verbose(string message) { if (_verbose()) Write("VERBOSE", message); }
    public void Error(string message, Exception exception) => Write("ERROR", message + " " + exception.GetType().Name + ": " + exception.Message);

    private void Write(string level, string message)
    {
        lock (_gate)
        {
            File.AppendAllText(_path, $"{DateTimeOffset.Now:O} [{level}] {message}{Environment.NewLine}");
        }
    }

    public void Dispose() { }
}

public sealed class NullLogger : IAppLogger
{
    public void Info(string message) { }
    public void Verbose(string message) { }
    public void Error(string message, Exception exception) { }
}

public interface IClock
{
    DateTimeOffset Now { get; }
}

public sealed class SystemClock : IClock
{
    public DateTimeOffset Now => DateTimeOffset.Now;
}
