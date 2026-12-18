using System;
using System.Linq;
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
        Check(MainViewModel.DismissedStatus(false, false) == "Stopped", "dismissing an error while idle resets the status");
        Check(MainViewModel.DismissedStatus(true, false) == "Live. Choose the webcam in your video app.",
              "dismissing an error while live restores the live status");
        Check(MainViewModel.DismissedStatus(false, true) == "Starting…", "dismissing while starting keeps the start status");
        Console.WriteLine(_failed == 0 ? "ALL PASS" : _failed + " FAILED");
        return _failed == 0 ? 0 : 1;
    }
}
