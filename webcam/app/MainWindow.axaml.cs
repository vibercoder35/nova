// SPDX-License-Identifier: GPL-2.0-only
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading.Tasks;
using Avalonia.Controls;
using NovaWebcam.ViewModels;

namespace NovaWebcam;

public partial class MainWindow : Window
{
    private readonly MainViewModel _vm = new();
    private bool _allowClose, _shutDownStarted;

    public MainWindow()
    {
        InitializeComponent();
        DataContext = _vm;
        _vm.HelpReceived += (title, text, actions) => new HelpWindow(title, text, actions).ShowDialog(this);
        Closing += OnClosing;
        Opened += (_, _) =>
        {
            if (Environment.GetEnvironmentVariable("GX80_AUTOSTART") == "1") _vm.StartStopCommand.Execute(null);
        };
    }

    // Closing waits for the engine (up to ~12 s while it stops the camera stream, then kills it). Keep the window
    // open and the UI thread free, disable input while closing, run the wait on a background task, then close once.
    private async void OnClosing(object? sender, WindowClosingEventArgs e)
    {
        if (_allowClose) return;
        e.Cancel = true;
        if (_shutDownStarted) return;
        _shutDownStarted = true;
        _vm.BeginClose();
        IsEnabled = false;
        await ShutDownAsync(_vm);
        _allowClose = true;
        Close();
    }

    internal static async Task ShutDownAsync(MainViewModel vm)
    {
        try { await Task.Run(() => vm.ShutDown()); }
        catch (Exception) { /* the window must still close */ }
    }
}
