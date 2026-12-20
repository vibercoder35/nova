// SPDX-License-Identifier: GPL-2.0-only
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using NovaWebcam.Engine;

namespace NovaWebcam.ViewModels;

public sealed record HelpAction(string Label, string Kind, string Value);

public sealed class MainViewModel : Observable
{
    private readonly EngineClient _engine;
    private string _resolution = "1920x1080";
    private bool _starting, _running, _stopping, _incompatible;
    private long _operationToken;
    internal int StartStopTimeoutMs { get; set; } = 20_000;
    internal long OperationToken => _operationToken;
    private string _status = "Starting…";
    private string _ready = "";
    private string _outputs = "", _readout = "", _warn = "";
    private string _problemTitle = "", _problemText = "";
    private Bitmap? _preview;
    private int _frameBusy;
    private bool _useTest, _useHud, _useVirtual = true;

    public event Action<string, string, IReadOnlyList<HelpAction>>? HelpReceived;

    public MainViewModel() : this(new EngineClient(), startEngine: true) { }

    internal MainViewModel(EngineClient engine, bool startEngine = true)
    {
        _engine = engine;
        StartStopCommand = new RelayCommand(StartStop, () => !_stopping && !_closing && !_incompatible && _engine.Running);
        HelpCommand = new RelayCommand(() => _engine.RequestHelp(), () => !_closing && !_incompatible && _engine.Running);
        DismissProblemCommand = new RelayCommand(DismissProblem, () => CanDismiss);
        _engine.Message += m =>
        {
            if (_closing) return;
            if (m.Type == "frame") { HandleFrame(m); return; }
            Dispatcher.UIThread.Post(() =>
            {
                if (_closing) return;
                try { OnMessage(m); } catch (Exception) { /* ignore malformed protocol messages */ }
            });
        };
        _engine.Exited += (code, err) => Dispatcher.UIThread.Post(() => OnEngineExited(code, err));
        if (startEngine)
        {
            try { _engine.Start(); }
            catch (Exception e)
            {
                Status = "Not running";
                ProblemTitle = "The webcam engine was not found";
                ProblemText = e.Message + " Download NOVA Webcam again; the engine comes inside the same folder.";
                Refresh();
            }
        }
        UseTest = Environment.GetEnvironmentVariable("GX80_TESTPICTURE") == "1";
    }

    /// <summary>An error can only be dismissed when the engine is still usable; otherwise the window would have no way out.</summary>
    public bool CanDismiss => _engine.Running && !_incompatible;

    private void DismissProblem()
    {
        if (!CanDismiss) return;
        ProblemTitle = ""; ProblemText = "";
        Status = DismissedStatus(_running, _starting, _stopping);
        if (!_running && !_starting && _engine.Running) _engine.RequestEnv();
    }

    internal static string DismissedStatus(bool running, bool starting, bool stopping = false) =>
        stopping ? "Stopping…" : running ? "Live. Choose the webcam in your video app." : starting ? "Starting…" : "Stopped";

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
    public string Readout { get => _readout; set { if (Set(ref _readout, value)) Raise(nameof(HasReadout)); } }
    public bool HasReadout => _readout.Length > 0;
    public string Warn { get => _warn; set { if (Set(ref _warn, value)) Raise(nameof(HasWarn)); } }
    public bool HasWarn => _warn.Length > 0;
    public string ProblemTitle { get => _problemTitle; set { if (Set(ref _problemTitle, value)) Raise(nameof(HasProblem)); } }
    public string ProblemText { get => _problemText; set => Set(ref _problemText, value); }
    public bool HasProblem => _problemTitle.Length > 0;
    public bool UseTest { get => _useTest; set => Set(ref _useTest, value); }
    public bool UseHud { get => _useHud; set => Set(ref _useHud, value); }
    public bool UseVirtual { get => _useVirtual; set => Set(ref _useVirtual, value); }
    public Bitmap? Preview { get => _preview; private set { var old = _preview; if (Set(ref _preview, value)) { Raise(nameof(HasPreview)); old?.Dispose(); } } }
    public bool HasPreview => _preview != null;

    public string ButtonText => _stopping ? "Stopping…" : (_running || _starting) ? "Stop" : "Start";
    public bool IsBusy => _running || _starting;
    public bool Idle => !IsBusy;
    public IBrush StatusDot => _running ? Brushes.LimeGreen : _starting ? Brushes.Orange : Brushes.Gray;

    private void StartStop()
    {
        if (_closing || _incompatible) return;
        if (_running || _starting)
        {
            if (!_engine.Running)
            {
                SetIdle();
                ProblemTitle = "The webcam engine is not running";
                ProblemText = "The helper program behind this window is not running. Close NOVA Webcam and open it again; " +
                              "if it still fails, download NOVA Webcam again: the engine comes inside the same folder.";
                Status = "Not running";
                Refresh();
                return;
            }
            if (!_engine.StopStream())
            {
                SetIdle();
                ProblemTitle = "The webcam engine is not responding";
                ProblemText = "The helper program behind this window did not accept the Stop request. Close NOVA Webcam and open it again.";
                Status = "Not running";
                Refresh();
                return;
            }
            _stopping = true;
            Status = "Stopping…";
            var token = ++_operationToken;
            Refresh();
            ScheduleTimeout(token);
            return;
        }
        if (!_engine.Running)
        {
            SetIdle();
            ProblemTitle = "The webcam engine is not running";
            ProblemText = "The helper program behind this window is not running. Close NOVA Webcam and open it again; " +
                          "if it still fails, download NOVA Webcam again: the engine comes inside the same folder.";
            Status = "Not running";
            Refresh();
            return;
        }
        ProblemTitle = ""; ProblemText = ""; Warn = ""; Outputs = ""; Readout = "";
        _starting = true;
        Status = "Starting…";
        var op = ++_operationToken;
        Refresh();
        if (!_engine.StartStream(_resolution, UseTest, UseHud, UseVirtual))
        {
            _starting = false;
            ProblemTitle = "The webcam engine is not responding";
            ProblemText = "The helper program behind this window did not accept the Start request. Close NOVA Webcam and open it again.";
            Status = "Not running";
            Refresh();
            return;
        }
        ScheduleTimeout(op);
    }

    private void ScheduleTimeout(long token)
    {
        var delay = StartStopTimeoutMs;
        _ = Task.Run(async () =>
        {
            try { await Task.Delay(delay).ConfigureAwait(false); }
            catch (OperationCanceledException) { return; }
            if (_closing) return;
            Dispatcher.UIThread.Post(() => CheckStartStopTimeout(token));
        });
    }

    internal void CheckStartStopTimeout(long token)
    {
        if (_closing || token != _operationToken) return;
        if (!_starting && !_stopping) return;
        var action = _stopping ? "stop" : "start";
        SetIdle();
        ProblemTitle = "The webcam engine is not responding";
        ProblemText = "The helper program behind this window did not answer the " + action + " request. Close NOVA Webcam and open it again.\n" +
                      "If it still fails, the engine or the camera connection may be stuck.";
        Status = "Not responding";
        Refresh();
    }

    private void Refresh()
    {
        Raise(nameof(ButtonText)); Raise(nameof(IsBusy)); Raise(nameof(Idle)); Raise(nameof(StatusDot)); Raise(nameof(ShowReady));
        Raise(nameof(CanDismiss));
        StartStopCommand.Refresh();
        HelpCommand.Refresh();
        DismissProblemCommand.Refresh();
    }

    private void SetIdle()
    {
        _starting = _running = _stopping = false;
        Preview = null;
        Ready = ""; Outputs = ""; Readout = "";
        Refresh();
    }

    private void HandleFrame(EngineMessage m)
    {
        if (_closing || _incompatible) return;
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
                if (!_closing && !_incompatible && (_running || _starting)) Preview = bmp;
                else bmp.Dispose();
            }
            finally
            {
                Interlocked.Exchange(ref _frameBusy, 0);
            }
        });
    }

    internal void OnMessage(EngineMessage m)
    {
        if (_closing || _incompatible) return;
        switch (m.Type)
        {
            case "hello":
                if (m.Int("protocol", -1) != 1)
                {
                    _incompatible = true;
                    SetIdle();
                    Warn = "";
                    ProblemTitle = "The webcam engine is not compatible with this app";
                    ProblemText = "Close NOVA Webcam and download it again so the app and engine come from the same release.";
                    Status = "Not running";
                    Refresh();
                    _ = Task.Run(() =>
                    {
                        try { _engine.Quit(2000); } catch (Exception) { }
                    });
                    return;
                }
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
                _starting = false; _running = true; _stopping = false;
                ProblemTitle = ""; ProblemText = "";   // a slow start clears the watchdog's not-responding error
                Status = "Live. Choose the webcam in your video app.";
                var outs = ListStrings(m, "outputs");
                Outputs = outs.Count > 0 ? "Output: " + string.Join(", ", outs) : "";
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
                Outputs = ""; Readout = "";
                if (!keep) { Status = "Stopped"; _engine.RequestEnv(); }
                break;
            case "stats":
                Readout = $"{m.Int("w")} × {m.Int("h")}   {m.Num("fps"):0.0} fps";
                break;
            case "help":
                var acts = new List<HelpAction>();
                foreach (var a in m.Array("actions"))
                {
                    if (a.ValueKind != JsonValueKind.Object) continue;
                    var label = PropString(a, "label"); var kind = PropString(a, "kind"); var value = PropString(a, "value");
                    if (label.Length == 0 || kind.Length == 0) continue;
                    if (kind == "copy" || (kind == "url" && IsHttpUrl(value)))
                        acts.Add(new HelpAction(label, kind, value));
                }
                HelpReceived?.Invoke(m.Str("title", "Set up"), m.Str("text"), acts);
                break;
        }
    }

    internal static string PropString(JsonElement obj, string name) =>
        obj.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";

    internal static bool IsHttpUrl(string? value) =>
        Uri.TryCreate(value, UriKind.Absolute, out var uri) && (uri.Scheme == Uri.UriSchemeHttp || uri.Scheme == Uri.UriSchemeHttps);

    internal void OnEngineExited(int code, string err)
    {
        if (_closing) return;
        SetIdle();
        Ready = ""; Outputs = ""; Readout = ""; Warn = "";
        if (!_incompatible)
        {
            ProblemTitle = "The webcam engine stopped";
            ProblemText = "The helper program behind this window ended unexpectedly (code " + code + "). Close NOVA Webcam " +
                          "and open it again.\n" + (err ?? "").Trim();
        }
        Status = "Not running";
        Refresh();
    }

    private static List<string> ListStrings(EngineMessage m, string name)
    {
        var r = new List<string>();
        foreach (var x in m.Array(name))
            if (x.ValueKind == JsonValueKind.String) r.Add(x.GetString() ?? "");
        return r;
    }

    internal void BeginClose()
    {
        _closing = true;
        Refresh();
    }

    /// <summary>Stop the camera-side stream and the engine. Waits up to ~12 s (then kills the process tree): call from a background thread.</summary>
    public void ShutDown()
    {
        if (Interlocked.Exchange(ref _shutDown, 1) != 0) return;
        _closing = true;
        _engine.Quit();          // stops the camera-side stream first
        _engine.Dispose();
    }
}
