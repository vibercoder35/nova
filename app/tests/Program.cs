using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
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

        Console.WriteLine(_failed == 0 ? "ALL PASS" : _failed + " FAILED");
        return _failed == 0 ? 0 : 1;
    }
}
