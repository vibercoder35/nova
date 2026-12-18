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

    public MainWindow()
    {
        InitializeComponent();
        DataContext = _vm;
        _vm.PickFileRequested += PickFile;
        _vm.CloseRequested += Close;
        _vm.DetailsChanged += () => Dispatcher.UIThread.Post(() => this.FindControl<ScrollViewer>("DetailsScroll")?.ScrollToEnd(), DispatcherPriority.Background);
        Closing += (_, e) =>
        {
            if (!_vm.CanClose) { e.Cancel = true; return; }      // never while the camera is writing its firmware
            _vm.ShutDown();
        };

        Opened += (_, _) =>
        {
            // development aid: GX80_AUTOSTART=demo skips the welcome screen
            if (Environment.GetEnvironmentVariable("GX80_AUTOSTART") == "demo") _vm.DemoCommand.Execute(null);
        };

        var drop = this.FindControl<Border>("DropZone");
        if (drop != null)
        {
            drop.AddHandler(DragDrop.DropEvent, (_, e) =>
            {
                var f = e.DataTransfer.TryGetFiles()?.FirstOrDefault();
                var path = f?.TryGetLocalPath();
                if (!string.IsNullOrEmpty(path)) _vm.ChooseFileDropped(path);
            });
        }
        var typed = this.FindControl<TextBox>("TypedBox");
        if (typed != null) typed.KeyDown += (_, e) => { if (e.Key == Key.Enter && _vm.CanPrimary) _vm.PrimaryCommand.Execute(null); };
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
