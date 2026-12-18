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

    // Closing waits for the engine (up to ~7 s while it stops the camera stream). Keep the window open and the UI
    // thread free, run the wait on a background task, then close the window for real once.
    private async void OnClosing(object? sender, WindowClosingEventArgs e)
    {
        if (_allowClose) return;
        e.Cancel = true;
        if (_shutDownStarted) return;
        _shutDownStarted = true;
        try { await Task.Run(() => _vm.ShutDown()); }
        catch (Exception) { /* the window must still close */ }
        _allowClose = true;
        Close();
    }
}
