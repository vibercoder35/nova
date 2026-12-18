// SPDX-License-Identifier: GPL-2.0-only
using System;
using System.Collections.Generic;
using System.Diagnostics;
using Avalonia.Controls;
using Avalonia.Interactivity;
using NovaWebcam.ViewModels;

namespace NovaWebcam;

public partial class HelpWindow : Window
{
    public HelpWindow() => InitializeComponent();

    public HelpWindow(string title, string text, IReadOnlyList<HelpAction> actions) : this()
    {
        Title = "NOVA Webcam: " + title;
        this.FindControl<SelectableTextBlock>("Body")!.Text = text;
        var panel = this.FindControl<StackPanel>("Actions")!;
        foreach (var a in actions)
        {
            var b = new Button { Content = a.Label };
            b.Classes.Add("secondary");
            var act = a;
            b.Click += async (_, _) =>
            {
                try
                {
                    if (act.Kind == "copy")
                    {
                        var cb = GetTopLevel(this)?.Clipboard;
                        if (cb != null)
                        {
                            await cb.SetTextAsync(act.Value);
                            b.Content = "Copied";
                        }
                    }
                    else if (act.Kind == "url")
                    {
                        Process.Start(new ProcessStartInfo(act.Value) { UseShellExecute = true });
                    }
                }
                catch (Exception) { /* clipboard or browser not available: nothing more to do */ }
            };
            panel.Children.Add(b);
        }
    }

    private void OnClose(object? sender, RoutedEventArgs e) => Close();
}
