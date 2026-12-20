using System;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using Gx80Installer.ViewModels;

namespace Gx80Installer;

public partial class MainWindow : Window
{
    private readonly MainViewModel _vm = new();
    private bool _allowClose, _shutDownStarted, _scrollQueued;

    public MainWindow()
    {
        InitializeComponent();
        DataContext = _vm;
        _vm.PickFileRequested += PickFile;
        _vm.CloseRequested += Close;
        _vm.DetailsChanged += OnDetailsChanged;
        Closing += async (_, e) =>
        {
            if (_allowClose) return;
            e.Cancel = true;
            if (!_vm.CanClose) { _vm.NotifyCannotClose(); return; }      // never while the camera is writing its firmware
            if (_shutDownStarted) return;
            _shutDownStarted = true;
            _vm.BeginClose();
            IsEnabled = false;
            await ShutDownAsync(_vm);
            _allowClose = true;
            Close();
        };

        Opened += (_, _) =>
        {
            // development aid: GX80_AUTOSTART=demo skips the welcome screen
            if (Environment.GetEnvironmentVariable("GX80_AUTOSTART") == "demo") _vm.DemoCommand.Execute(null);
        };

        var drop = this.FindControl<Border>("DropZone");
        if (drop != null)
        {
            drop.AddHandler(DragDrop.DragOverEvent, (_, e) =>
            {
                e.DragEffects = e.DataTransfer.TryGetFiles()?.Any() == true ? DragDropEffects.Copy : DragDropEffects.None;
                e.Handled = true;
            });
            drop.AddHandler(DragDrop.DropEvent, (_, e) =>
            {
                e.Handled = true;
                var f = e.DataTransfer.TryGetFiles()?.FirstOrDefault();
                var path = f?.TryGetLocalPath();
                if (!string.IsNullOrEmpty(path)) _vm.ChooseFileDropped(path);
            });
        }
        var typed = this.FindControl<TextBox>("TypedBox");
        if (typed != null) typed.KeyDown += (_, e) => { if (e.Key == Key.Enter && _vm.CanPrimary) _vm.PrimaryCommand.Execute(null); };
    }

    internal static async Task ShutDownAsync(MainViewModel vm)
    {
        try { await Task.Run(() => vm.ShutDown()); }
        catch (Exception) { /* the window must still close */ }
    }

    private void OnDetailsChanged()
    {
        if (!_vm.ShowDetails || _scrollQueued) return;
        _scrollQueued = true;
        Dispatcher.UIThread.Post(() =>
        {
            _scrollQueued = false;
            if (!_vm.ShowDetails) return;
            this.FindControl<ScrollViewer>("DetailsScroll")?.ScrollToEnd();
        }, DispatcherPriority.Background);
    }

    private async Task<string?> PickFile(string hint)
    {
        var files = await StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = string.IsNullOrEmpty(hint) ? "Choose the file" : "Choose " + hint,
            AllowMultiple = false,
            FileTypeFilter = new[]
            {
                new FilePickerFileType("Firmware (.bin or .zip)") { Patterns = new[] { "*.bin", "*.BIN", "*.zip", "*.ZIP" } },
                FilePickerFileTypes.All,
            },
        });
        return files.FirstOrDefault()?.TryGetLocalPath();
    }
}
