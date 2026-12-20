// SPDX-License-Identifier: GPL-2.0-only
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using System.Threading;
using NovaWebcam.Engine;
using NovaWebcam.ViewModels;

namespace NovaWebcam.Tests;

internal static class Program
{
    private static int _failed;

    private static void Check(bool condition, string name)
    {
        if (condition) { Console.WriteLine("ok   " + name); return; }
        _failed++;
        Console.WriteLine("FAIL " + name);
    }

    private static EngineMessage Msg(string type, string json)
    {
        using var doc = JsonDocument.Parse(json);
        return new EngineMessage(type, doc.RootElement.Clone());
    }

    private sealed class FakeEngine : EngineClient
    {
        public bool IsRunning { get; set; }
        public bool StartStreamResult { get; set; } = true;
        public bool StopStreamResult { get; set; } = true;
        public int Starts, StartStreams, StopStreams, Helps, Envs, Quits, Disposes;
        public int QuitDelayMs;
        public bool? LastVirtual;
        public bool StartThrows { get; set; }
        public override bool Running => IsRunning;
        public override void Start()
        {
            Starts++;
            if (StartThrows) throw new FileNotFoundException("The webcam engine was not found next to the application.");
        }
        public override bool StartStream(string res, bool test, bool hud, bool virt) { StartStreams++; LastVirtual = virt; return StartStreamResult; }
        public override bool StopStream() { StopStreams++; return StopStreamResult; }
        public override bool RequestHelp() { Helps++; return true; }
        public override bool RequestEnv() { Envs++; return true; }
        public override bool Send(object o) => true;
        public override void Quit(int waitMs = 12000) { Quits++; if (QuitDelayMs > 0) Thread.Sleep(QuitDelayMs); }
        public override void Dispose() => Disposes++;
    }

    private static bool ProcessAlive(int pid)
    {
        try
        {
            if (OperatingSystem.IsLinux())
            {
                var path = "/proc/" + pid + "/stat";
                if (!File.Exists(path)) return false;
                string stat;
                try { stat = File.ReadAllText(path); }
                catch (IOException) { return false; }
                catch (UnauthorizedAccessException) { return false; }
                var end = stat.LastIndexOf(')');
                return end < 0 || end + 2 >= stat.Length || stat[end + 2] != 'Z';
            }
            using var p = Process.GetProcessById(pid);
            return !p.HasExited;
        }
        catch (ArgumentException) { return false; }
        catch (InvalidOperationException) { return false; }
    }

    private static bool WaitProcessGone(int pid, int timeoutMs)
    {
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < timeoutMs)
        {
            if (!ProcessAlive(pid)) return true;
            Thread.Sleep(50);
        }
        return !ProcessAlive(pid);
    }

    private static int Main()
    {
        var plain = EngineClient.SplitCommandLine("python3 -W ignore -m gx80webcam");
        Check(plain.SequenceEqual(new[] { "python3", "-W", "ignore", "-m", "gx80webcam" }), "plain command splits as before");
        var quoted = EngineClient.SplitCommandLine("'/tmp/repo with space/.venv/bin/python' -W ignore");
        Check(quoted.Count == 3 && quoted[0] == "/tmp/repo with space/.venv/bin/python",
              "single-quoted Python path with spaces stays one argument");
        var dbl = EngineClient.SplitCommandLine("\"C:\\Program Files\\Python\\python.exe\" -W ignore");
        Check(dbl.Count == 3 && dbl[0] == "C:\\Program Files\\Python\\python.exe", "double-quoted path with spaces stays one argument");
        var escaped = EngineClient.SplitCommandLine("'/tmp/it'\\''s/python' engine");
        Check(escaped.Count == 2 && escaped[0] == "/tmp/it's/python", "escaped single quote stays in the argument");
        var winPath = EngineClient.SplitCommandLine(@"C:\Python312\python.exe -W ignore");
        Check(winPath.Count == 3 && winPath[0] == @"C:\Python312\python.exe", "unquoted Windows path keeps its backslashes");
        var unc = EngineClient.SplitCommandLine("\"\\\\server\\share\\python.exe\" -W ignore");
        Check(unc.Count == 3 && unc[0] == @"\\server\share\python.exe", "double-quoted UNC path keeps both leading backslashes");
        var trailing = EngineClient.SplitCommandLine("\"C:\\Program Files\\Python\\\\\" -W");
        Check(trailing.Count == 2 && trailing[0] == @"C:\Program Files\Python\", "double backslash before the closing quote keeps one backslash");
        var trailingSingle = EngineClient.SplitCommandLine("\"C:\\Program Files\\Python\\\" -W");
        Check(trailingSingle.Count == 2 && trailingSingle[0] == @"C:\Program Files\Python\",
              "single trailing backslash before the closing quote stays literal");
        var unclosed = false;
        try { EngineClient.SplitCommandLine("\"C:\\Program Files\\Python -W ignore"); }
        catch (ArgumentException) { unclosed = true; }
        Check(unclosed, "SplitCommandLine rejects an unclosed quote");
        Check(MainViewModel.DismissedStatus(false, false) == "Stopped", "dismissing an error while idle resets the status");
        Check(MainViewModel.DismissedStatus(true, false) == "Live. Choose the webcam in your video app.",
              "dismissing an error while live restores the live status");
        Check(MainViewModel.DismissedStatus(false, true) == "Starting…", "dismissing while starting keeps the start status");
        Check(MainViewModel.DismissedStatus(true, false, true) == "Stopping…", "dismissing while stopping keeps the stopping status");

        // Bundled Python must not inherit PYTHONPATH / PYTHONHOME / PYTHONSTARTUP / other overrides.
        var envPsi = new ProcessStartInfo("python");
        envPsi.Environment["PYTHONPATH"] = "/evil";
        envPsi.Environment["PYTHONHOME"] = "/evilhome";
        envPsi.Environment["PYTHONSTARTUP"] = "/evil.py";
        envPsi.Environment["PYTHONSAFEPATH"] = "1";
        EngineClient.ConfigurePythonEnvironment(envPsi);
        Check(!envPsi.Environment.ContainsKey("PYTHONPATH") && !envPsi.Environment.ContainsKey("PYTHONHOME") &&
              !envPsi.Environment.ContainsKey("PYTHONSTARTUP") && !envPsi.Environment.ContainsKey("PYTHONSAFEPATH"),
              "webcam Python environment drops inherited PYTHON* overrides");
        Check(envPsi.Environment["PYTHONUNBUFFERED"] == "1" && envPsi.Environment["PYTHONUTF8"] == "1" &&
              envPsi.Environment["PYTHONDONTWRITEBYTECODE"] == "1" && envPsi.Environment["PYTHONNOUSERSITE"] == "1",
              "webcam Python environment keeps the controlled settings");

        // Development fallback uses the repository .venv when it exists.
        var tmpRoot = Path.Combine(Path.GetTempPath(), "nova-webcam-test-" + Guid.NewGuid().ToString("N"));
        try
        {
            var binDir = Path.Combine(tmpRoot, ".venv", OperatingSystem.IsWindows() ? "Scripts" : "bin");
            Directory.CreateDirectory(binDir);
            var pyFile = Path.Combine(binDir, OperatingSystem.IsWindows() ? "python.exe" : "python");
            File.WriteAllText(pyFile, "");
            Check(EngineClient.FindPython(tmpRoot) == Path.GetFullPath(pyFile), "webcam dev fallback uses repo .venv Python");
            var emptyRoot = Path.Combine(tmpRoot, "empty");
            Directory.CreateDirectory(emptyRoot);
            Check(EngineClient.FindPython(emptyRoot) == (OperatingSystem.IsWindows() ? "python" : "python3"),
                  "webcam dev fallback uses PATH Python without .venv");
        }
        finally { try { Directory.Delete(tmpRoot, true); } catch { } }

        // Send reports failure when there is no running engine.
        using (var idleEngine = new EngineClient())
        {
            Check(!idleEngine.StopStream() && !idleEngine.StartStream("1280x720", false, false),
                  "webcam Send reports failure without a live engine");
        }

        // Start, stop, failed start and watchdog timeout states.
        var fakeStart = new FakeEngine { IsRunning = true };
        var vmStart = new MainViewModel(fakeStart, startEngine: false);
        Check(vmStart.StartStopCommand.CanExecute(null), "webcam Start is enabled with a live engine");
        vmStart.StartStopCommand.Execute(null);
        Check(fakeStart.StartStreams == 1 && vmStart.Status == "Starting…" && vmStart.ButtonText == "Stop",
              "webcam Start sends the start request");
        vmStart.OnMessage(Msg("started", "{\"t\":\"started\",\"outputs\":[\"http\",5,null,\"v4l2\"]}"));
        Check(vmStart.Status.StartsWith("Live", StringComparison.Ordinal) && vmStart.Outputs == "Output: http, v4l2",
              "webcam started state ignores non-string outputs");
        vmStart.OnMessage(Msg("env", "{\"t\":\"env\",\"ready\":\"ready text\",\"usb\":\"ok\"}"));
        vmStart.OnMessage(Msg("warn", "{\"t\":\"warn\",\"text\":\"careful\"}"));
        vmStart.OnMessage(Msg("stats", "{\"t\":\"stats\",\"w\":1920,\"h\":1080,\"fps\":29.97}"));
        Check(vmStart.Ready == "ready text" && vmStart.Warn == "careful" && vmStart.Readout.Contains("1920", StringComparison.Ordinal),
              "webcam env, warn and stats update the view");
        fakeStart.StopStreamResult = false;
        vmStart.StartStopCommand.Execute(null);
        Check(fakeStart.StopStreams == 1 && vmStart.Idle && vmStart.ProblemTitle.Contains("not responding", StringComparison.Ordinal) &&
              vmStart.Outputs.Length == 0 && vmStart.Readout.Length == 0 && vmStart.Ready.Length == 0,
              "failed Stop request resets state and stale live data instead of sticking in Stopping");

        var fakeVirtual = new FakeEngine { IsRunning = true };
        var vmVirtual = new MainViewModel(fakeVirtual, startEngine: false);
        vmVirtual.UseVirtual = false;
        vmVirtual.StartStopCommand.Execute(null);
        Check(fakeVirtual.StartStreams == 1 && fakeVirtual.LastVirtual == false,
              "webcam Start passes the virtual-camera checkbox to the engine");

        var fakeStop = new FakeEngine { IsRunning = true };
        var vmStop = new MainViewModel(fakeStop, startEngine: false);
        vmStop.StartStopCommand.Execute(null);
        vmStop.OnMessage(Msg("started", "{\"t\":\"started\",\"outputs\":[\"http\"]}"));
        vmStop.StartStopCommand.Execute(null);
        Check(vmStop.ButtonText == "Stopping…", "webcam Stop enters Stopping state");
        var stopToken = vmStop.OperationToken;
        vmStop.CheckStartStopTimeout(stopToken);
        Check(vmStop.Idle && vmStop.Status == "Not responding" && vmStop.ProblemTitle.Contains("not responding", StringComparison.Ordinal) &&
              vmStop.Outputs.Length == 0 && vmStop.Readout.Length == 0 && vmStop.Ready.Length == 0,
              "Stop watchdog recovers a stuck Stop request and clears stale live data");

        var fakeTimeout = new FakeEngine { IsRunning = true };
        var vmTimeout = new MainViewModel(fakeTimeout, startEngine: false);
        vmTimeout.StartStopCommand.Execute(null);
        var startToken = vmTimeout.OperationToken;
        vmTimeout.CheckStartStopTimeout(startToken + 1);
        Check(!vmTimeout.Idle && vmTimeout.ProblemTitle.Length == 0, "stale watchdog token is ignored");
        vmTimeout.CheckStartStopTimeout(startToken);
        Check(vmTimeout.Idle && vmTimeout.Status == "Not responding" && vmTimeout.ProblemTitle.Contains("not responding", StringComparison.Ordinal),
              "Start watchdog recovers a stuck Start request");

        var fakeReject = new FakeEngine { IsRunning = true, StartStreamResult = false };
        var vmReject = new MainViewModel(fakeReject, startEngine: false);
        vmReject.StartStopCommand.Execute(null);
        Check(vmReject.Idle && vmReject.Status == "Not running" && vmReject.ProblemTitle.Contains("not responding", StringComparison.Ordinal),
              "failed Start request resets state and explains the problem");

        // Unexpected engine exit clears stale ready/outputs/readout/warn and disables commands.
        var fakeExit = new FakeEngine { IsRunning = true };
        var vmExit = new MainViewModel(fakeExit, startEngine: false);
        vmExit.OnMessage(Msg("env", "{\"t\":\"env\",\"ready\":\"run ready\",\"usb\":\"ok\"}"));
        vmExit.OnMessage(Msg("started", "{\"t\":\"started\",\"outputs\":[\"http\"]}"));
        vmExit.OnMessage(Msg("warn", "{\"t\":\"warn\",\"text\":\"warning\"}"));
        vmExit.OnMessage(Msg("stats", "{\"t\":\"stats\",\"w\":1280,\"h\":720,\"fps\":30}"));
        fakeExit.IsRunning = false;
        vmExit.OnEngineExited(1, "boom");
        Check(vmExit.Ready.Length == 0 && vmExit.Outputs.Length == 0 && vmExit.Readout.Length == 0 && vmExit.Warn.Length == 0,
              "engine exit clears stale ready, outputs, readout and warning");
        Check(vmExit.ProblemTitle.StartsWith("The webcam engine stopped", StringComparison.Ordinal) && vmExit.Status == "Not running" && vmExit.Idle,
              "engine exit shows the stopped problem and idle state");
        Check(!vmExit.StartStopCommand.CanExecute(null) && !vmExit.HelpCommand.CanExecute(null),
              "engine exit disables commands when the engine is gone");

        // Closing disables commands and ignores messages.
        var fakeClose = new FakeEngine { IsRunning = true };
        var vmClose = new MainViewModel(fakeClose, startEngine: false);
        vmClose.OnMessage(Msg("env", "{\"t\":\"env\",\"ready\":\"ready\",\"usb\":\"ok\"}"));
        var statusBeforeClose = vmClose.Status;
        vmClose.BeginClose();
        Check(!vmClose.StartStopCommand.CanExecute(null) && !vmClose.HelpCommand.CanExecute(null),
              "closing disables webcam commands");
        vmClose.OnMessage(Msg("status", "{\"t\":\"status\",\"text\":\"should not show\"}"));
        Check(vmClose.Status == statusBeforeClose, "closing ignores later engine messages");

        // Window shutdown runs off the UI thread and waits for the engine to finish quitting.
        var fakeQuit = new FakeEngine { QuitDelayMs = 200 };
        var vmQuit = new MainViewModel(fakeQuit, startEngine: false);
        vmQuit.BeginClose();
        var quitWatch = Stopwatch.StartNew();
        var shutdownTask = MainWindow.ShutDownAsync(vmQuit);
        Check(!shutdownTask.IsCompleted, "webcam window shutdown runs off the UI thread");
        shutdownTask.GetAwaiter().GetResult();
        Check(fakeQuit.Quits == 1 && fakeQuit.Disposes == 1 && quitWatch.ElapsedMilliseconds >= 150,
              "webcam window shutdown completes after the engine quits");

        // Protocol hello and help action validation.
        var fakeProto = new FakeEngine { IsRunning = true };
        var vmProto = new MainViewModel(fakeProto, startEngine: false);
        vmProto.OnMessage(Msg("hello", "{\"t\":\"hello\",\"protocol\":2,\"default\":\"1280x720\"}"));
        var protoQuitWait = Stopwatch.StartNew();
        while (fakeProto.Quits == 0 && protoQuitWait.ElapsedMilliseconds < 1000) Thread.Sleep(10);
        Check(vmProto.ProblemTitle.Contains("not compatible", StringComparison.Ordinal) && vmProto.Status == "Not running" &&
              !vmProto.StartStopCommand.CanExecute(null) && !vmProto.HelpCommand.CanExecute(null) && fakeProto.Quits == 1,
              "webcam shows an error, disables commands and quits the engine on protocol mismatch");
        var vmProtoOk = new MainViewModel(new FakeEngine { IsRunning = true }, startEngine: false);
        vmProtoOk.OnMessage(Msg("hello", "{\"t\":\"hello\",\"protocol\":1,\"default\":\"1280x720\"}"));
        Check(!vmProtoOk.HasProblem && vmProtoOk.StartStopCommand.CanExecute(null), "webcam accepts hello protocol 1");

        Check(MainViewModel.IsHttpUrl("https://obsproject.com") && MainViewModel.IsHttpUrl("http://example.com") &&
              !MainViewModel.IsHttpUrl("file:///etc/passwd") && !MainViewModel.IsHttpUrl("javascript:alert(1)"),
              "webcam URL validation accepts only http/https");
        var vmHelp = new MainViewModel(new FakeEngine { IsRunning = true }, startEngine: false);
        IReadOnlyList<HelpAction>? helpActions = null;
        vmHelp.HelpReceived += (_, _, acts) => helpActions = acts;
        vmHelp.OnMessage(Msg("help", "{\"t\":\"help\",\"title\":\"Set up\",\"text\":\"x\",\"actions\":[\"bad\",{\"label\":\"Copy\",\"kind\":\"copy\",\"value\":\"cmd\"},{\"label\":\"Bad URL\",\"kind\":\"url\",\"value\":\"file:///etc/passwd\"},{\"label\":\"Open\",\"kind\":\"url\",\"value\":\"https://obsproject.com\"},{\"label\":\"Other\",\"kind\":\"other\",\"value\":\"x\"},{\"label\":5,\"kind\":\"copy\",\"value\":\"x\"}]}"));
        Check(helpActions != null && helpActions.Count == 2 && helpActions[0].Kind == "copy" &&
              helpActions[1].Value == "https://obsproject.com", "help actions skip malformed entries and unsafe URLs");

        var odd = Msg("odd", "{\"n\":1e300}");
        Check(odd.Int("n", 7) == 7, "webcam EngineMessage rejects out-of-range ints");

        // Quit closes stdin so a cooperative engine can exit cleanly, and kills its whole tree if it does not.
        if (!OperatingSystem.IsWindows())
        {
            var marker = Path.Combine(Path.GetTempPath(), "nova-webcam-eof-" + Guid.NewGuid().ToString("N"));
            try
            {
                var eofInfo = new ProcessStartInfo("/bin/sh")
                {
                    UseShellExecute = false, RedirectStandardInput = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                };
                eofInfo.ArgumentList.Add("-c");
                eofInfo.ArgumentList.Add("cat >/dev/null; echo eof > \"$1\"");
                eofInfo.ArgumentList.Add("sh"); eofInfo.ArgumentList.Add(marker);
                using var eofProc = Process.Start(eofInfo)!;
                using var eofEngine = new EngineClient();
                typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(eofEngine, eofProc);
                eofEngine.Quit(2000);
                Check(File.Exists(marker), "webcam Quit closes stdin so a cooperative engine exits");
            }
            finally { try { File.Delete(marker); } catch { } }
        }
        if (OperatingSystem.IsLinux())
        {
            var pidFile = Path.Combine(Path.GetTempPath(), "nova-webcam-child-" + Guid.NewGuid().ToString("N"));
            try
            {
                var treeInfo = new ProcessStartInfo("/bin/sh")
                {
                    UseShellExecute = false, RedirectStandardInput = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                };
                treeInfo.ArgumentList.Add("-c");
                treeInfo.ArgumentList.Add("sleep 30 & echo $! > \"$1\"; wait");
                treeInfo.ArgumentList.Add("sh"); treeInfo.ArgumentList.Add(pidFile);
                using var parent = Process.Start(treeInfo)!;
                var childPid = 0;
                for (var i = 0; i < 100 && childPid == 0; i++)
                {
                    if (File.Exists(pidFile) && int.TryParse(File.ReadAllText(pidFile).Trim(), out var pid)) childPid = pid;
                    if (childPid == 0) Thread.Sleep(20);
                }
                Check(childPid > 0 && ProcessAlive(childPid), "webcam tree test child started");
                using var treeEngine = new EngineClient();
                typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(treeEngine, parent);
                treeEngine.Quit(250);
                Check(WaitProcessGone(childPid, 2500), "webcam Quit kills the engine child process tree");
                if (childPid > 0 && ProcessAlive(childPid))
                {
                    try { using var c = Process.GetProcessById(childPid); c.Kill(true); } catch { }
                }
            }
            finally { try { File.Delete(pidFile); } catch { } }
        }

        // A slow start that finishes after the watchdog fired clears the stale not-responding error.
        var fakeSlow = new FakeEngine { IsRunning = true };
        var vmSlow = new MainViewModel(fakeSlow, startEngine: false);
        vmSlow.StartStopCommand.Execute(null);
        vmSlow.CheckStartStopTimeout(vmSlow.OperationToken);
        Check(vmSlow.Idle && vmSlow.HasProblem, "start watchdog shows a problem while idle");
        vmSlow.OnMessage(Msg("started", "{\"t\":\"started\",\"outputs\":[\"http\"]}"));
        Check(!vmSlow.HasProblem && vmSlow.Status.StartsWith("Live", StringComparison.Ordinal),
              "started clears a stale watchdog problem");

        // Dismiss is only allowed while the engine is usable, so unrecoverable errors stay visible.
        var fakeDismiss = new FakeEngine { IsRunning = false };
        var vmDismissOff = new MainViewModel(fakeDismiss, startEngine: false);
        Check(!vmDismissOff.CanDismiss && !vmDismissOff.DismissProblemCommand.CanExecute(null),
              "Dismiss is disabled when the engine is not running");
        vmDismissOff.OnMessage(Msg("error", "{\"t\":\"error\",\"title\":\"Engine gone\",\"text\":\"Restart\"}"));
        vmDismissOff.DismissProblemCommand.Execute(null);
        Check(vmDismissOff.ProblemTitle == "Engine gone", "dismissing without a live engine keeps the problem");
        fakeDismiss.IsRunning = true;
        var vmDismissOn = new MainViewModel(fakeDismiss, startEngine: false);
        Check(vmDismissOn.CanDismiss && vmDismissOn.DismissProblemCommand.CanExecute(null),
              "Dismiss is enabled while the engine is running");
        vmDismissOn.OnMessage(Msg("hello", "{\"t\":\"hello\",\"protocol\":2}"));
        Check(!vmDismissOn.CanDismiss && !vmDismissOn.DismissProblemCommand.CanExecute(null),
              "Dismiss is disabled after a protocol mismatch");

        // A missing engine at startup leaves a problem the user cannot dismiss.
        var fakeNotFound = new FakeEngine { StartThrows = true };
        var vmNotFound = new MainViewModel(fakeNotFound, startEngine: true);
        Check(vmNotFound.Status == "Not running" && vmNotFound.ProblemTitle.Contains("not found", StringComparison.Ordinal) &&
              !vmNotFound.CanDismiss && !vmNotFound.DismissProblemCommand.CanExecute(null),
              "a missing engine shows a non-dismissible problem");

        // A refused Start sends warn then stopped: return to idle and keep the warning visible.
        var fakeRefused = new FakeEngine { IsRunning = true };
        var vmRefused = new MainViewModel(fakeRefused, startEngine: false);
        vmRefused.StartStopCommand.Execute(null);
        vmRefused.OnMessage(Msg("warn", "{\"t\":\"warn\",\"text\":\"the previous stream is still stopping\"}"));
        vmRefused.OnMessage(Msg("stopped", "{\"t\":\"stopped\"}"));
        Check(vmRefused.Idle && vmRefused.Status == "Stopped" && !vmRefused.HasProblem &&
              vmRefused.Warn.Contains("still stopping", StringComparison.Ordinal) && fakeRefused.Envs == 1,
              "refused Start returns to idle with the warning visible");

        // The readout badge only shows when there is a readout to show.
        var fakeReadout = new FakeEngine { IsRunning = true };
        var vmReadout = new MainViewModel(fakeReadout, startEngine: false);
        Check(!vmReadout.HasReadout, "readout badge is hidden before the first stats message");
        vmReadout.OnMessage(Msg("stats", "{\"t\":\"stats\",\"w\":1920,\"h\":1080,\"fps\":30}"));
        Check(vmReadout.HasReadout, "readout badge shows after a stats message");
        vmReadout.OnMessage(Msg("stopped", "{\"t\":\"stopped\"}"));
        Check(!vmReadout.HasReadout, "readout badge hides again when the stream stops");

        var fakeErrStop = new FakeEngine { IsRunning = true };
        var vmErrStop = new MainViewModel(fakeErrStop, startEngine: false);
        vmErrStop.StartStopCommand.Execute(null);
        vmErrStop.OnMessage(Msg("started", "{\"t\":\"started\",\"outputs\":[\"http\"]}"));
        vmErrStop.OnMessage(Msg("env", "{\"t\":\"env\",\"ready\":\"ready text\",\"usb\":\"ok\"}"));
        vmErrStop.OnMessage(Msg("stats", "{\"t\":\"stats\",\"w\":1920,\"h\":1080,\"fps\":30}"));
        vmErrStop.OnMessage(Msg("error", "{\"t\":\"error\",\"title\":\"Engine error\",\"text\":\"boom\"}"));
        vmErrStop.OnMessage(Msg("stopped", "{\"t\":\"stopped\"}"));
        Check(vmErrStop.ProblemTitle == "Engine error" && vmErrStop.Outputs.Length == 0 &&
              vmErrStop.Readout.Length == 0 && vmErrStop.Ready.Length == 0,
              "error followed by stopped keeps the problem and clears stale live data");

        // Empty GX80_ENGINE_DIR means "unset"; a custom value is used as the engine folder.
        var oldCmd = Environment.GetEnvironmentVariable("GX80_ENGINE_CMD");
        var oldDir = Environment.GetEnvironmentVariable("GX80_ENGINE_DIR");
        try
        {
            Environment.SetEnvironmentVariable("GX80_ENGINE_CMD", "python3");
            Environment.SetEnvironmentVariable("GX80_ENGINE_DIR", "");
            Check(EngineClient.Locate().workDir == Directory.GetCurrentDirectory(),
                  "webcam empty GX80_ENGINE_DIR falls back to the current directory");
            Environment.SetEnvironmentVariable("GX80_ENGINE_DIR", "   ");
            Check(EngineClient.Locate().workDir == Directory.GetCurrentDirectory(),
                  "webcam blank GX80_ENGINE_DIR falls back to the current directory");
            Environment.SetEnvironmentVariable("GX80_ENGINE_DIR", "/tmp/custom-engine-dir");
            Check(EngineClient.Locate().workDir == "/tmp/custom-engine-dir",
                  "webcam GX80_ENGINE_DIR is used for the engine command");
        }
        finally
        {
            Environment.SetEnvironmentVariable("GX80_ENGINE_CMD", oldCmd);
            Environment.SetEnvironmentVariable("GX80_ENGINE_DIR", oldDir);
        }

        // Engine discovery: bundled engine, macOS Resources engine, development tree and nothing.
        var layoutRoot = Path.Combine(Path.GetTempPath(), "nova-webcam-layout-" + Guid.NewGuid().ToString("N"));
        try
        {
            var pyRel = OperatingSystem.IsWindows() ? Path.Combine("python", "python.exe") : Path.Combine("python", "bin", "python3");
            var baseDir = Path.Combine(layoutRoot, "app");
            var bundledPy = Path.Combine(baseDir, "engine", pyRel);
            Directory.CreateDirectory(Path.GetDirectoryName(bundledPy)!);
            File.WriteAllText(bundledPy, "");
            Directory.CreateDirectory(Path.Combine(baseDir, "engine", "gx80webcam"));
            var bundled = EngineClient.LocateFrom(baseDir);
            Check(bundled.HasValue && bundled.Value.file == bundledPy && bundled.Value.workDir == Path.Combine(baseDir, "engine") &&
                  bundled.Value.args.SequenceEqual(new[] { "-W", "ignore", "-m", "gx80webcam", "engine" }),
                  "webcam LocateFrom finds the bundled engine");
            var macOsDir = Path.Combine(layoutRoot, "Contents", "MacOS");
            Directory.CreateDirectory(macOsDir);
            var resPy = Path.Combine(layoutRoot, "Contents", "Resources", "engine", pyRel);
            Directory.CreateDirectory(Path.GetDirectoryName(resPy)!);
            File.WriteAllText(resPy, "");
            Directory.CreateDirectory(Path.Combine(layoutRoot, "Contents", "Resources", "engine", "gx80webcam"));
            var mac = EngineClient.LocateFrom(macOsDir);
            Check(mac.HasValue && mac.Value.file == resPy && mac.Value.workDir == Path.Combine(layoutRoot, "Contents", "Resources", "engine"),
                  "webcam LocateFrom finds the macOS Resources engine");
            var repo = Path.Combine(layoutRoot, "repo");
            Directory.CreateDirectory(Path.Combine(repo, "webcam", "engine", "gx80webcam"));
            File.WriteAllText(Path.Combine(repo, "webcam", "engine", "gx80webcam", "__main__.py"), "");
            var devBase = Path.Combine(repo, "webcam", "app", "bin", "Release", "net8.0");
            Directory.CreateDirectory(devBase);
            var dev = EngineClient.LocateFrom(devBase);
            Check(dev.HasValue && dev.Value.workDir == Path.Combine(repo, "webcam", "engine") &&
                  dev.Value.args.SequenceEqual(new[] { "-W", "ignore", "-m", "gx80webcam", "engine" }),
                  "webcam LocateFrom finds the development tree");
            Check(!EngineClient.LocateFrom(Path.Combine(layoutRoot, "empty")).HasValue,
                  "webcam LocateFrom returns null without an engine");
        }
        finally { try { Directory.Delete(layoutRoot, true); } catch { } }

        // Start refuses a second live engine process.
        if (!OperatingSystem.IsWindows())
        {
            var liveInfo = new ProcessStartInfo("/bin/sh")
            {
                UseShellExecute = false, RedirectStandardInput = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
            };
            liveInfo.ArgumentList.Add("-c"); liveInfo.ArgumentList.Add("sleep 30");
            using var live = Process.Start(liveInfo)!;
            using var busyEngine = new EngineClient();
            typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(busyEngine, live);
            var threw = false;
            try { busyEngine.Start(); }
            catch (InvalidOperationException) { threw = true; }
            Check(threw && busyEngine.Running, "webcam EngineClient.Start refuses a second live engine");
            busyEngine.Quit(250);
        }

        Console.WriteLine(_failed == 0 ? "ALL PASS" : _failed + " FAILED");
        return _failed == 0 ? 0 : 1;
    }
}
