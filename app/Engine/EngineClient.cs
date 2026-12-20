using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;

namespace Gx80Installer.Engine;

/// <summary>One message from the installer engine (see gx80inst/engine.py for the protocol).</summary>
public sealed record EngineMessage(string Type, JsonElement Json)
{
    public string Str(string name, string def = "") =>
        Json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? def : def;
    public int Int(string name, int def = 0) =>
        Json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt32(out var n) ? n : def;
    public long Long(string name, long def = 0) =>
        Json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out var n) ? n : def;
    public bool Bool(string name, bool def = false) =>
        Json.TryGetProperty(name, out var v) && (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False)
            ? v.GetBoolean() : def;
    public List<string> Lines(string name)
    {
        var r = new List<string>();
        if (Json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Array)
            foreach (var x in v.EnumerateArray())
                if (x.ValueKind == JsonValueKind.String) r.Add(x.GetString() ?? "");
        return r;
    }
}

/// <summary>Starts the installer engine (a hidden helper program) and talks to it in JSON lines.</summary>
public class EngineClient : IDisposable
{
    private Process? _proc;
    private readonly object _writeLock = new();
    public event Action<EngineMessage>? Message;
    public event Action<int, string>? Exited;      // exit code, last stderr text
    public virtual bool Running
    {
        get { try { return _proc is { HasExited: false }; } catch (Exception) { return false; } }
    }

    /// <summary>Remove inherited Python variables that can redirect imports or stop the bundled interpreter, then set
    /// the small controlled environment the engine needs.</summary>
    internal static void ConfigurePythonEnvironment(ProcessStartInfo psi)
    {
        var keys = new List<string>();
        foreach (var key in psi.Environment.Keys)
            if (key.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase)) keys.Add(key);
        foreach (var key in keys) psi.Environment.Remove(key);
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        psi.Environment["PYTHONNOUSERSITE"] = "1";
    }

    /// <summary>How the engine is started. Order: GX80_ENGINE_CMD (development), the bundled engine next to the
    /// app, then the development tree (python + the installer folder).</summary>
    public static (string file, List<string> args, string workDir) Locate(bool demo, string? nova, string? mode)
    {
        var extra = new List<string> { "engine" };
        if (demo) extra.Add("--demo");
        if (!string.IsNullOrEmpty(mode)) { extra.Add("--mode"); extra.Add(mode!); }
        if (!string.IsNullOrEmpty(nova)) { extra.Add("--nova"); extra.Add(nova!); }

        var env = Environment.GetEnvironmentVariable("GX80_ENGINE_CMD");
        if (!string.IsNullOrWhiteSpace(env))
        {
            var parts = SplitCommandLine(env);
            if (parts.Count == 0) throw new InvalidOperationException("GX80_ENGINE_CMD is empty.");
            var wd = EngineDirOrCurrent(Environment.GetEnvironmentVariable("GX80_ENGINE_DIR"));
            var a = new List<string>(parts[1..]); a.AddRange(extra);
            return (parts[0], a, wd);
        }

        return LocateFrom(AppContext.BaseDirectory, extra)
            ?? throw new FileNotFoundException("The installer engine was not found next to the application.");
    }

    /// <summary>An empty or blank GX80_ENGINE_DIR means "unset", like an empty environment variable in Python.</summary>
    internal static string EngineDirOrCurrent(string? dir) =>
        string.IsNullOrWhiteSpace(dir) ? Directory.GetCurrentDirectory() : dir!;

    /// <summary>The bundled engine writes only to the user's own folder; an empty GX80_DATADIR is treated as unset, like Python.</summary>
    internal static bool ShouldSetDataDir(string? env, bool bundled) => string.IsNullOrEmpty(env) && bundled;

    /// <summary>Find the engine relative to a base folder: the bundled layout first, then the development tree.
    /// Returns null when neither exists.</summary>
    internal static (string file, List<string> args, string workDir)? LocateFrom(string baseDir, List<string> extra)
    {
        // installed app: <app>/engine/{python, gx80inst, data, project, libusb}. On macOS the app is
        // NOVA Installer.app/Contents/MacOS/..., and the engine sits in Contents/Resources/engine.
        var pyRel = OperatingSystem.IsWindows() ? Path.Combine("python", "python.exe") : Path.Combine("python", "bin", "python3");
        foreach (var engineDir in new[] { Path.Combine(baseDir, "engine"),
                                           Path.GetFullPath(Path.Combine(baseDir, "..", "Resources", "engine")) })
        {
            var py = Path.Combine(engineDir, pyRel);
            if (File.Exists(py) && Directory.Exists(Path.Combine(engineDir, "gx80inst")))
            {
                var a = new List<string> { "-W", "ignore", "-m", "gx80inst" };
                a.AddRange(extra);
                return (py, a, engineDir);
            }
        }

        // development tree: ...\installer\gx80inst\__main__.py somewhere above the app
        for (var d = new DirectoryInfo(baseDir); d != null; d = d.Parent)
        {
            var inst = Path.Combine(d.FullName, "installer");
            if (File.Exists(Path.Combine(inst, "gx80inst", "__main__.py")))
            {
                var py = FindPython(d.FullName);
                var a = new List<string> { "-W", "ignore", "-m", "gx80inst" };
                a.AddRange(extra);
                return (py, a, inst);
            }
        }
        return null;
    }

    /// <summary>Splits a command line into arguments. Single and double quotes keep spaces inside one argument
    /// (for example a Python path under a folder whose name has spaces). Inside double quotes, backslashes are
    /// literal except before a quote (two backslashes + quote become one backslash and end the quote; one
    /// backslash + quote becomes a literal quote); backslashes directly before the last closing quote stay
    /// literal, so a path ending in a backslash works. Unclosed quotes are rejected.</summary>
    internal static List<string> SplitCommandLine(string command)
    {
        var parts = new List<string>();
        var cur = new StringBuilder();
        bool single = false, dbl = false, token = false;
        for (var i = 0; i < command.Length; i++)
        {
            var c = command[i];
            if (single)
            {
                if (c == '\'') single = false; else cur.Append(c);
                token = true;
            }
            else if (dbl)
            {
                if (c == '"') { dbl = false; token = true; }
                else if (c == '\\')
                {
                    var n = 0;
                    while (i + n < command.Length && command[i + n] == '\\') n++;
                    if (i + n < command.Length && command[i + n] == '"')
                    {
                        if ((n % 2 == 1) && command.IndexOf('"', i + n + 1) < 0)
                        {
                            // A single trailing backslash before the closing quote stays a literal backslash.
                            cur.Append('\\', n);
                            i += n - 1;
                        }
                        else
                        {
                            cur.Append('\\', n / 2);
                            if (n % 2 == 1) { cur.Append('"'); i += n; }   // an odd run escapes the inner quote
                            else i += n - 1;                                // an even run closes the quoted argument
                        }
                    }
                    else { cur.Append('\\', n); i += n - 1; }
                    token = true;
                }
                else { cur.Append(c); token = true; }
            }
            else if (c == '\'') { single = true; token = true; }
            else if (c == '"') { dbl = true; token = true; }
            else if (char.IsWhiteSpace(c))
            {
                if (token) { parts.Add(cur.ToString()); cur.Clear(); token = false; }
            }
            else if (c == '\\' && i + 1 < command.Length && (command[i + 1] == '\'' || command[i + 1] == '"')) { cur.Append(command[++i]); token = true; }
            else { cur.Append(c); token = true; }
        }
        if (single || dbl) throw new ArgumentException("The command line has an unclosed quote.", nameof(command));
        if (token) parts.Add(cur.ToString());
        return parts;
    }

    /// <summary>True when the engine folder is the packaged layout: it carries its own Python runtime next to
    /// gx80inst/ and project/. A development checkout (installer/) has no bundled python/ folder.</summary>
    private static bool IsBundled(string engineDir)
    {
        var pyRel = OperatingSystem.IsWindows() ? Path.Combine("python", "python.exe") : Path.Combine("python", "bin", "python3");
        return File.Exists(Path.Combine(engineDir, pyRel)) && Directory.Exists(Path.Combine(engineDir, "project"));
    }

    private static string FindPython(string repoRoot)
    {
        var venv = Path.GetFullPath(Path.Combine(repoRoot, ".venv", OperatingSystem.IsWindows() ? "Scripts" : "bin",
                                                 OperatingSystem.IsWindows() ? "python.exe" : "python"));
        if (File.Exists(venv)) return venv;
        return OperatingSystem.IsWindows() ? "python" : "python3";
    }

    /// <summary>The user's own folder for this app's files.</summary>
    public static string DataDir()
    {
        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if (OperatingSystem.IsWindows())
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NOVA Installer");
        if (OperatingSystem.IsMacOS())
            return Path.Combine(home, "Library", "Application Support", "NOVA Installer");
        var xdg = Environment.GetEnvironmentVariable("XDG_DATA_HOME");
        return Path.Combine(string.IsNullOrEmpty(xdg) ? Path.Combine(home, ".local", "share") : xdg, "nova-installer");
    }

    public virtual void Start(bool demo, string? nova = null, string? mode = null)
    {
        if (Running) throw new InvalidOperationException("The installer engine is already running.");
        var (file, args, wd) = Locate(demo, nova, mode);
        var psi = new ProcessStartInfo(file)
        {
            WorkingDirectory = wd,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = new UTF8Encoding(false),
            StandardErrorEncoding = new UTF8Encoding(false),
        };
        foreach (var a in args) psi.ArgumentList.Add(a);
        ConfigurePythonEnvironment(psi);
        if (ShouldSetDataDir(Environment.GetEnvironmentVariable("GX80_DATADIR"), IsBundled(wd)))
        {
            // an installed app writes only to the user's own folder (logs, calibration copy, built packages);
            // a development run from the source tree keeps its files under the checkout
            psi.Environment["GX80_DATADIR"] = DataDir();
        }
        _proc = Process.Start(psi) ?? throw new InvalidOperationException("The engine could not be started.");
        var stderr = new StringBuilder();
        _proc.ErrorDataReceived += (_, e) => { if (e.Data != null) lock (stderr) { stderr.AppendLine(e.Data); if (stderr.Length > 4000) stderr.Remove(0, stderr.Length - 4000); } };
        _proc.BeginErrorReadLine();
        var proc = _proc;
        _ = Task.Run(async () =>
        {
            try
            {
                string? line;
                while ((line = await proc.StandardOutput.ReadLineAsync()) != null)
                {
                    if (line.Length == 0) continue;
                    try
                    {
                        using var doc = JsonDocument.Parse(line);
                        var root = doc.RootElement.Clone();
                        if (!root.TryGetProperty("t", out var tv) || tv.ValueKind != JsonValueKind.String) continue;
                        var handler = Message;
                        if (handler == null) continue;
                        try { handler(new EngineMessage(tv.GetString() ?? "", root)); }
                        catch (Exception) { /* a faulty handler must not stop the reader */ }
                    }
                    catch (Exception) { /* not protocol: ignore this line */ }
                }
            }
            catch (Exception) { /* pipe closed */ }
            var exitCode = -1;
            try { await Task.Run(() => proc.WaitForExit()); exitCode = proc.ExitCode; } catch (Exception) { }
            string err; lock (stderr) err = stderr.ToString();
            try { Exited?.Invoke(exitCode, err); }
            catch (Exception) { /* a faulty handler must not leave the process handle open */ }
            finally { try { proc.Dispose(); } catch (Exception) { } }
        });
    }

    private bool Send(object o)
    {
        var line = JsonSerializer.Serialize(o);
        lock (_writeLock)
        {
            var p = _proc;
            try
            {
                if (p is not { HasExited: false }) return false;
                p.StandardInput.WriteLine(line);
                p.StandardInput.Flush();
                return true;
            }
            catch (Exception e) when (e is IOException or InvalidOperationException or ObjectDisposedException) { return false; }
        }
    }

    public virtual void Reply(string id, object? value) => Send(new Dictionary<string, object?> { ["t"] = "reply", ["id"] = id, ["value"] = value });
    public virtual void Cancel() => Send(new Dictionary<string, object?> { ["t"] = "cancel" });

    /// <summary>Stop the engine politely, wait briefly, then kill the whole process tree if it is still running.</summary>
    public virtual void Quit(int waitMs = 5000)
    {
        Cancel();
        CloseInput();
        try { if (_proc is { HasExited: false }) _proc.WaitForExit(waitMs); } catch { }
        try
        {
            if (_proc is { HasExited: false })
            {
                _proc.Kill(entireProcessTree: true);
                _proc.WaitForExit(2000);
            }
        }
        catch { }
    }

    private void CloseInput()
    {
        try { if (_proc is { HasExited: false }) _proc.StandardInput.Close(); } catch { }
    }

    public virtual void Dispose()
    {
        CloseInput();
        try { _proc?.Dispose(); } catch { }
    }
}
