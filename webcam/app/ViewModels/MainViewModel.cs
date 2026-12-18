// SPDX-License-Identifier: GPL-2.0-only
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using NovaWebcam.Engine;

namespace NovaWebcam.ViewModels;

public sealed record HelpAction(string Label, string Kind, string Value);

public sealed class MainViewModel : Observable
{
    private readonly EngineClient _engine = new();
    private string _resolution = "1920x1080";
    private bool _starting, _running, _stopping;
    private string _status = "Starting…";
    private string _ready = "";
    private string _outputs = "", _readout = "", _warn = "";
    private string _problemTitle = "", _problemText = "";
    private Bitmap? _preview;
    private int _frameBusy;
    private bool _useTest, _useHud;

    public event Action<string, string, IReadOnlyList<HelpAction>>? HelpReceived;

    public MainViewModel()
    {
        StartStopCommand = new RelayCommand(StartStop, () => !_stopping && _engine.Running);
        HelpCommand = new RelayCommand(() => _engine.RequestHelp(), () => _engine.Running);
        DismissProblemCommand = new RelayCommand(DismissProblem);
        _engine.Message += m =>
        {
            if (m.Type == "frame") { HandleFrame(m); return; }
            Dispatcher.UIThread.Post(() => OnMessage(m));
        };
        _engine.Exited += (code, err) => Dispatcher.UIThread.Post(() =>
        {
            if (_closing) return;
            SetIdle();
            ProblemTitle = "The webcam engine stopped";
            ProblemText = "The helper program behind this window ended unexpectedly (code " + code + "). Close NOVA Webcam " +
                          "and open it again.\n" + err.Trim();
            Status = "Not running";
        });
        try { _engine.Start(); }
        catch (Exception e)
        {
            Status = "Not running";
            ProblemTitle = "The webcam engine was not found";
            ProblemText = e.Message + " Download NOVA Webcam again; the engine comes inside the same folder.";
            Refresh();
        }
        UseTest = Environment.GetEnvironmentVariable("GX80_TESTPICTURE") == "1";
    }

    private void DismissProblem()
    {
        ProblemTitle = ""; ProblemText = "";
        Status = DismissedStatus(_running, _starting);
        if (!_running && !_starting && _engine.Running) _engine.RequestEnv();
    }

    internal static string DismissedStatus(bool running, bool starting) =>
        running ? "Live. Choose the webcam in your video app." : starting ? "Starting…" : "Stopped";

    private volatile bool _closing;
    private int _shutDown;
    public RelayCommand StartStopCommand { get; }
    public RelayCommand HelpCommand { get; }
    public RelayCommand DismissProblemCommand { get; }

    public string Status { get => _status; set => Set(ref _status, value); }
    public string Ready { get => _ready; set { if (Set(ref _ready, value)) Raise(nameof(ShowReady)); } }
    public bool ShowReady => !_running && !_starting && _ready.Length > 0;
    public string Outputs { get => _outputs; set { if (Set(ref _outputs, value)) Raise(nameof(HasOutputs)); } }
    public bool HasOutputs => _outputs.Length > 0;
    public string Readout { get => _readout; set => Set(ref _readout, value); }
    public string Warn { get => _warn; set { if (Set(ref _warn, value)) Raise(nameof(HasWarn)); } }
    public bool HasWarn => _warn.Length > 0;
    public string ProblemTitle { get => _problemTitle; set { if (Set(ref _problemTitle, value)) Raise(nameof(HasProblem)); } }
    public string ProblemText { get => _problemText; set => Set(ref _problemText, value); }
    public bool HasProblem => _problemTitle.Length > 0;
    public bool UseTest { get => _useTest; set => Set(ref _useTest, value); }
    public bool UseHud { get => _useHud; set => Set(ref _useHud, value); }
    public Bitmap? Preview { get => _preview; private set { var old = _preview; if (Set(ref _preview, value)) { Raise(nameof(HasPreview)); old?.Dispose(); } } }
    public bool HasPreview => _preview != null;

    public string ButtonText => _stopping ? "Stopping…" : (_running || _starting) ? "Stop" : "Start";
    public bool IsBusy => _running || _starting;
    public bool Idle => !IsBusy;
    public IBrush StatusDot => _running ? Brushes.LimeGreen : _starting ? Brushes.Orange : Brushes.Gray;

    private void StartStop()
    {
        if (_running || _starting)
        {
            if (_engine.Running) _engine.StopStream();
            _stopping = true;
            Refresh();
            return;
        }
        if (!_engine.Running)
        {
            SetIdle();
            ProblemTitle = "The webcam engine is not running";
            ProblemText = "The helper program behind this window is not running. Close NOVA Webcam and open it again; " +
                          "if it still fails, download NOVA Webcam again: the engine comes inside the same folder.";
            Status = "Not running";
            return;
        }
        ProblemTitle = ""; ProblemText = ""; Warn = ""; Outputs = ""; Readout = "";
        _starting = true;
        Status = "Starting…";
        Refresh();
        _engine.StartStream(_resolution, UseTest, UseHud);
    }

    private void Refresh()
    {
        Raise(nameof(ButtonText)); Raise(nameof(IsBusy)); Raise(nameof(Idle)); Raise(nameof(StatusDot)); Raise(nameof(ShowReady));
        StartStopCommand.Refresh();
        HelpCommand.Refresh();
    }

    private void SetIdle()
    {
        _starting = _running = _stopping = false;
        Preview = null;
        Refresh();
    }

    private void HandleFrame(EngineMessage m)
    {
        if (Interlocked.CompareExchange(ref _frameBusy, 1, 0) != 0) return;
        Bitmap? bmp;
        try
        {
            var bytes = Convert.FromBase64String(m.Str("jpg"));
            using var ms = new MemoryStream(bytes);
            bmp = Bitmap.DecodeToWidth(ms, 720);
        }
        catch (Exception)
        {
            Interlocked.Exchange(ref _frameBusy, 0);
            return;
        }
        Dispatcher.UIThread.Post(() =>
        {
            try
            {
                if (_running || _starting) Preview = bmp;
                else bmp.Dispose();
            }
            finally
            {
                Interlocked.Exchange(ref _frameBusy, 0);
            }
        });
    }

    private void OnMessage(EngineMessage m)
    {
        switch (m.Type)
        {
            case "hello":
                _resolution = m.Str("default", "1920x1080");
                break;
            case "env":
                Ready = m.Str("ready");
                if (!_running && !_starting) Status = m.Str("usb") == "ok" ? "Camera connected" : "Ready";
                break;
            case "status":
                Status = m.Str("text");
                break;
            case "started":
                _starting = false; _running = true;
                Status = "Live. Choose the webcam in your video app.";
                Outputs = "Output: " + string.Join(", ", ListStrings(m, "outputs"));
                Refresh();
                break;
            case "warn":
                Warn = Warn.Length == 0 ? m.Str("text") : Warn + "\n" + m.Str("text");
                break;
            case "error":
                ProblemTitle = m.Str("title");
                ProblemText = m.Str("text");
                Status = ProblemTitle;
                break;
            case "stopped":
                var keep = HasProblem;
                SetIdle();
                Readout = "";
                if (!keep) { Status = "Stopped"; _engine.RequestEnv(); }
                break;
            case "stats":
                Readout = $"{m.Int("w")} × {m.Int("h")}   {m.Num("fps"):0.0} fps";
                break;
            case "help":
                var acts = new List<HelpAction>();
                foreach (var a in m.Array("actions"))
                    acts.Add(new HelpAction(a.GetProperty("label").GetString() ?? "", a.GetProperty("kind").GetString() ?? "",
                                            a.GetProperty("value").GetString() ?? ""));
                HelpReceived?.Invoke(m.Str("title", "Set up"), m.Str("text"), acts);
                break;
        }
    }

    private static List<string> ListStrings(EngineMessage m, string name)
    {
        var r = new List<string>();
        foreach (var x in m.Array(name)) r.Add(x.GetString() ?? "");
        return r;
    }

    /// <summary>Stop the camera-side stream and the engine. Waits up to ~7 s (then kills it): call from a background thread.</summary>
    public void ShutDown()
    {
        if (Interlocked.Exchange(ref _shutDown, 1) != 0) return;
        _closing = true;
        _engine.Quit();          // stops the camera-side stream first
        _engine.Dispose();
    }
}
