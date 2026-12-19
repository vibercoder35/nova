using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Gx80Installer.Engine;
using Gx80Installer.ViewModels;

namespace Gx80Installer.Tests;

internal static class Program
{
    private static int _failed;

    private static void Check(bool condition, string name)
    {
        if (condition) { Console.WriteLine("ok   " + name); return; }
        _failed++;
        Console.WriteLine("FAIL " + name);
    }

    private static void Finish(MainViewModel vm, bool ok, string result, string log = "")
    {
        var m = typeof(MainViewModel).GetMethod("Finish", BindingFlags.Instance | BindingFlags.NonPublic)!;
        m.Invoke(vm, new object[] { ok, result, Array.Empty<string>(), Array.Empty<string>(), log });
    }

    private static EngineMessage Msg(string type, string json)
    {
        using var doc = JsonDocument.Parse(json);
        return new EngineMessage(type, doc.RootElement.Clone());
    }

    private sealed class FakeEngine : EngineClient
    {
        public bool IsRunning { get; set; }
        public override bool Running => IsRunning;
        public int StartCalls, CancelCalls, ReplyCalls, QuitCalls, DisposeCalls;
        public int QuitDelayMs;
        public override void Start(bool demo, string? nova = null, string? mode = null)
        {
            StartCalls++;
            IsRunning = true;
        }
        public override void Reply(string id, object? value) => ReplyCalls++;
        public override void Cancel() => CancelCalls++;
        public override void Quit(int waitMs = 5000) { QuitCalls++; if (QuitDelayMs > 0) Thread.Sleep(QuitDelayMs); }
        public override void Dispose() => DisposeCalls++;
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
        // Result text must follow the engine result, not the requested action.
        Check(MainViewModel.ResultIsFailure("NOT DONE: the camera was not changed."), "NOT DONE is a failure");
        Check(MainViewModel.ResultIsFailure("NOT INSTALLED: the camera has no NOVA."), "NOT INSTALLED is a failure");
        Check(!MainViewModel.ResultIsFailure("DONE: NOVA was removed."), "DONE is not a failure");

        Check(MainViewModel.ResultText(false, false, true, "NOT DONE: the camera did not offer the update.")
              == "NOT DONE: the camera did not offer the update.", "failed remove keeps the engine failure text");
        Check(MainViewModel.ResultText(true, false, true, "DONE: NOVA was removed; the camera is back to Panasonic firmware v1.3.")
              == "DONE: NOVA was removed; the camera is back to Panasonic firmware v1.3.", "successful remove shows the engine result");
        Check(!MainViewModel.ResultText(true, false, true, "DONE: NOVA was removed.").Contains("ready for NOVA", StringComparison.Ordinal),
              "successful remove does not say ready for NOVA");
        Check(MainViewModel.ResultText(true, true, false, "DONE: demo") == "Demo finished. Nothing was changed.", "demo keeps its own success text");
        Check(MainViewModel.ResultText(true, false, true, "DONE.") == "All done. NOVA was removed and Panasonic's firmware is back on your camera.",
              "generic DONE uses an uninstall fallback");
        Check(MainViewModel.ResultText(true, false, false, "DONE.") == "All done. Your camera is ready for NOVA.",
              "generic DONE uses an install fallback");
        Check(MainViewModel.ResultText(false, false, false, "") .Length > 0, "empty failure result gets a fallback text");

        var vm = new MainViewModel();
        Finish(vm, true, "DONE: NOVA was removed; the camera is back to Panasonic firmware v1.3.");
        Check(vm.Success && vm.IsDone && vm.Result.StartsWith("DONE: NOVA was removed", StringComparison.Ordinal),
              "Finish on a successful remove does not show the install success text");
        Check(!vm.HasLogPath, "empty log path hides the log label and button");
        Finish(vm, true, "DONE.", "/tmp/gx80.log");
        Check(vm.HasLogPath && vm.LogPath == "/tmp/gx80.log", "non-empty log path shows the log label and button");
        Finish(vm, true, "NOT DONE: the update did not finish normally.");
        Check(!vm.Success && vm.Failed && vm.Result.StartsWith("NOT DONE:", StringComparison.Ordinal),
              "Finish treats a NOT DONE result as failure even with ok=true");
        Finish(vm, false, "NOT DONE: the camera changed unexpectedly.");
        Check(!vm.Success && vm.Result.StartsWith("NOT DONE:", StringComparison.Ordinal), "Finish shows the failure text");

        // Opening the log folder must pass the folder as one argument, including spaces.
        var psi = MainViewModel.OpenPathInfo("/tmp/NOVA logs with spaces");
        Check(!psi.UseShellExecute, "log folder opener does not use a shell");
        Check(psi.ArgumentList.Count == 1 && psi.ArgumentList[0] == "/tmp/NOVA logs with spaces",
              "log folder with spaces is one argument");
        var expected = OperatingSystem.IsWindows() ? "explorer.exe" : OperatingSystem.IsMacOS() ? "open" : "xdg-open";
        Check(psi.FileName == expected, "log folder opener uses the platform command");

        // GX80_ENGINE_CMD parsing keeps a quoted Python path with spaces in one piece.
        var plain = EngineClient.SplitCommandLine("python3 -W ignore -m gx80inst");
        Check(plain.SequenceEqual(new[] { "python3", "-W", "ignore", "-m", "gx80inst" }), "plain command splits as before");
        var quoted = EngineClient.SplitCommandLine("'/tmp/repo with space/.venv/bin/python' -W ignore -m gx80inst");
        Check(quoted.Count == 5 && quoted[0] == "/tmp/repo with space/.venv/bin/python",
              "single-quoted Python path with spaces stays one argument");
        var dbl = EngineClient.SplitCommandLine("\"C:\\Program Files\\Python\\python.exe\" -W ignore");
        Check(dbl.Count == 3 && dbl[0] == "C:\\Program Files\\Python\\python.exe", "double-quoted path with spaces stays one argument");
        var escaped = EngineClient.SplitCommandLine("'/tmp/it'\\''s/python' engine");
        Check(escaped.Count == 2 && escaped[0] == "/tmp/it's/python", "escaped single quote stays in the argument");
        var winPath = EngineClient.SplitCommandLine(@"C:\Python312\python.exe -W ignore");
        Check(winPath.Count == 3 && winPath[0] == @"C:\Python312\python.exe", "unquoted Windows path keeps its backslashes");

        // A failing file picker must report the error and return no answer.
        var reported = "";
        var picked = MainViewModel.SafePickFile(_ => Task.FromException<string?>(new InvalidOperationException("picker broke")),
                                               "hint", msg => reported = msg).GetAwaiter().GetResult();
        Check(picked == null && reported.Contains("picker broke", StringComparison.Ordinal), "file picker error is reported");
        var okPick = MainViewModel.SafePickFile(_ => Task.FromResult<string?>("/tmp/fw.bin"), "hint", _ => { })
                                          .GetAwaiter().GetResult();
        Check(okPick == "/tmp/fw.bin", "file picker returns the chosen path");

        // Shutdown must wait briefly and then kill an engine that ignores the cancel request.
        if (!OperatingSystem.IsWindows())
        {
            var procInfo = new ProcessStartInfo("/bin/sh")
            {
                UseShellExecute = false, RedirectStandardInput = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
            };
            procInfo.ArgumentList.Add("-c"); procInfo.ArgumentList.Add("sleep 30");
            using var proc = Process.Start(procInfo)!;
            using var engine = new EngineClient();
            typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(engine, proc);
            var started = Stopwatch.StartNew();
            engine.Quit(250);
            Check(proc.WaitForExit(2000) && started.ElapsedMilliseconds < 2500, "Quit stops a long-running engine within the timeout");
            if (!proc.HasExited) proc.Kill();
        }
        else
        {
            Console.WriteLine("ok   Quit process test skipped on Windows");
        }

        // Bundled Python must not inherit PYTHONPATH / PYTHONHOME / PYTHONSTARTUP / other overrides.
        var envPsi = new ProcessStartInfo("python");
        envPsi.Environment["PYTHONPATH"] = "/evil";
        envPsi.Environment["PYTHONHOME"] = "/evilhome";
        envPsi.Environment["PYTHONSTARTUP"] = "/evil.py";
        envPsi.Environment["PYTHONSAFEPATH"] = "1";
        EngineClient.ConfigurePythonEnvironment(envPsi);
        Check(!envPsi.Environment.ContainsKey("PYTHONPATH") && !envPsi.Environment.ContainsKey("PYTHONHOME") &&
              !envPsi.Environment.ContainsKey("PYTHONSTARTUP") && !envPsi.Environment.ContainsKey("PYTHONSAFEPATH"),
              "Python environment drops inherited PYTHON* overrides");
        Check(envPsi.Environment["PYTHONUNBUFFERED"] == "1" && envPsi.Environment["PYTHONUTF8"] == "1" &&
              envPsi.Environment["PYTHONDONTWRITEBYTECODE"] == "1" && envPsi.Environment["PYTHONNOUSERSITE"] == "1",
              "Python environment keeps the controlled settings");

        // Malformed JSON types must not throw.
        var odd = Msg("odd", "{\"n\":1e300,\"lines\":[\"a\",3,null,\"b\"]}");
        Check(odd.Int("n", 7) == 7 && odd.Long("n", 9) == 9, "EngineMessage integer accessors reject out-of-range numbers");
        Check(odd.Lines("lines").SequenceEqual(new[] { "a", "b" }), "EngineMessage lines skip non-string items");

        // Repeated Start must launch only one engine; start commands are disabled while running.
        var fakeStart = new FakeEngine();
        var vmStart = new MainViewModel(fakeStart);
        Check(vmStart.StartCommand.CanExecute(null) && vmStart.RemoveCommand.CanExecute(null) && vmStart.DemoCommand.CanExecute(null),
              "installer start commands are enabled in welcome state");
        vmStart.StartCommand.Execute(null);
        Check(fakeStart.StartCalls == 1 && vmStart.IsWorking, "installer start launches the engine once");
        Check(!vmStart.StartCommand.CanExecute(null) && !vmStart.RemoveCommand.CanExecute(null) && !vmStart.DemoCommand.CanExecute(null),
              "installer start commands are disabled while running");
        vmStart.StartCommand.Execute(null);
        Check(fakeStart.StartCalls == 1, "installer ignores a second Start over a live engine");

        // Cancel is available while working; blocked close gives feedback and closing ignores messages.
        Check(vmStart.CancelCommand.CanExecute(null), "Cancel is enabled while working");
        vmStart.CancelCommand.Execute(null);
        Check(fakeStart.CancelCalls == 1, "Cancel asks the engine to cancel");
        vmStart.NotifyCannotClose();
        Check(vmStart.HasCloseNote && vmStart.CloseNote.Length > 0, "blocked close shows an explanation while working");
        vmStart.BeginClose();
        Check(!vmStart.CancelCommand.CanExecute(null) && !vmStart.StartCommand.CanExecute(null), "closing disables installer commands");
        vmStart.Handle(Msg("done", "{\"t\":\"done\",\"code\":0,\"result\":\"DONE.\"}"));
        Check(vmStart.IsWorking, "closing ignores later engine messages");

        // Protocol mismatch is reported; matching protocol is accepted.
        var fakeProto = new FakeEngine();
        var vmProto = new MainViewModel(fakeProto);
        vmProto.Handle(Msg("hello", "{\"t\":\"hello\",\"protocol\":2}"));
        Check(vmProto.IsDone && !vmProto.Success && vmProto.Result.Contains("not compatible", StringComparison.Ordinal) && fakeProto.CancelCalls == 1,
              "installer stops on hello protocol mismatch");
        var vmOk = new MainViewModel(new FakeEngine());
        vmOk.Handle(Msg("hello", "{\"t\":\"hello\",\"protocol\":1}"));
        Check(vmOk.IsWelcome, "installer accepts hello protocol 1");

        // Facts arrays with malformed entries must be ignored safely.
        var vmFacts = new MainViewModel(new FakeEngine());
        vmFacts.Handle(Msg("facts", "{\"t\":\"facts\",\"items\":[[\"Model\",\"GX80\"],[\"only\"],[\"K\",5],{\"x\":1},[\"Lens\",\"14-42mm\"]]}"));
        Check(vmFacts.Facts.Count == 2 && vmFacts.Facts[0].Label == "Model" && vmFacts.Facts[1].Value == "14-42mm",
              "facts list skips malformed entries");

        // URLs supplied by the engine are limited to http/https.
        Check(MainViewModel.IsHttpUrl("https://panasonic.com/support") && MainViewModel.IsHttpUrl("http://example.com") &&
              !MainViewModel.IsHttpUrl("file:///etc/passwd") && !MainViewModel.IsHttpUrl("javascript:alert(1)") &&
              !MainViewModel.IsHttpUrl("relative/path"), "URL validation accepts only http/https");
        Check(MainViewModel.SafeHttpUrl("file:///tmp/x") == "" &&
              MainViewModel.SafeHttpUrl("https://shop.panasonic.com/x") == "https://shop.panasonic.com/x",
              "file prompt URL is filtered to http/https before use");

        // Details stay bounded and notify only while visible.
        var vmDetails = new MainViewModel(new FakeEngine());
        var logMethod = typeof(MainViewModel).GetMethod("Log", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var detailEvents = 0;
        vmDetails.DetailsChanged += () => detailEvents++;
        for (var i = 0; i < 5000; i++) logMethod.Invoke(vmDetails, new object[] { "line " + i + " " + new string('x', 100) });
        Check(detailEvents == 0, "hidden details do not raise change events");
        Check(vmDetails.Details.Length <= 270_000, "details log length is bounded");
        var detailLines = vmDetails.Details.Split(Environment.NewLine);
        Check(detailLines.Length <= 2001, "details log line count is bounded");
        vmDetails.ShowDetails = true;
        detailEvents = 0;
        logMethod.Invoke(vmDetails, new object[] { "last line" });
        Check(detailEvents == 1 && vmDetails.Details.Contains("last line", StringComparison.Ordinal), "visible details notify once per log call");

        // Autopilot requires GX80_DEV and never bypasses locked or confirmation prompts.
        Check(MainViewModel.ShouldAutoPilot("screen", false, false, true) == false, "autopilot is disabled without GX80_DEV");
        Check(MainViewModel.ShouldAutoPilot("update", true, true, true) == false, "autopilot does not answer locked prompts");
        Check(MainViewModel.ShouldAutoPilot("screen", true, false, false) == false, "autopilot does not bypass confirmation checkboxes");
        Check(MainViewModel.ShouldAutoPilot("screen", true, false, true), "autopilot can answer an unlocked confirmation screen in dev mode");

        // Window shutdown runs off the UI thread and waits for the engine to finish quitting.
        var fakeQuit = new FakeEngine { QuitDelayMs = 200 };
        var vmQuit = new MainViewModel(fakeQuit);
        vmQuit.BeginClose();
        var quitWatch = Stopwatch.StartNew();
        var shutdownTask = MainWindow.ShutDownAsync(vmQuit);
        Check(!shutdownTask.IsCompleted, "installer window shutdown runs off the UI thread");
        shutdownTask.GetAwaiter().GetResult();
        Check(fakeQuit.QuitCalls == 1 && fakeQuit.DisposeCalls == 1 && quitWatch.ElapsedMilliseconds >= 150,
              "installer window shutdown completes after the engine quits");

        // EngineClient.Start rejects a live engine before locating a new process.
        if (!OperatingSystem.IsWindows())
        {
            var guardInfo = new ProcessStartInfo("/bin/sh")
            {
                UseShellExecute = false, RedirectStandardInput = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
            };
            guardInfo.ArgumentList.Add("-c"); guardInfo.ArgumentList.Add("sleep 30");
            using var live = Process.Start(guardInfo)!;
            using var guardEngine = new EngineClient();
            typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(guardEngine, live);
            var threw = false;
            try { guardEngine.Start(false); }
            catch (InvalidOperationException) { threw = true; }
            Check(threw && guardEngine.Running, "EngineClient.Start refuses a second live engine");
            guardEngine.Quit(250);
        }

        // Quit kills the whole process tree, including children of the engine process.
        if (OperatingSystem.IsLinux())
        {
            var pidFile = Path.Combine(Path.GetTempPath(), "nova-inst-child-" + Guid.NewGuid().ToString("N"));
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
                Check(childPid > 0 && ProcessAlive(childPid), "stubborn tree test child started");
                using var treeEngine = new EngineClient();
                typeof(EngineClient).GetField("_proc", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(treeEngine, parent);
                treeEngine.Quit(250);
                Check(WaitProcessGone(childPid, 2500), "Quit kills the engine child process tree");
                if (childPid > 0 && ProcessAlive(childPid))
                {
                    try { using var c = Process.GetProcessById(childPid); c.Kill(true); } catch { }
                }
            }
            finally { try { File.Delete(pidFile); } catch { } }
        }

        Console.WriteLine(_failed == 0 ? "ALL PASS" : _failed + " FAILED");
        return _failed == 0 ? 0 : 1;
    }
}
