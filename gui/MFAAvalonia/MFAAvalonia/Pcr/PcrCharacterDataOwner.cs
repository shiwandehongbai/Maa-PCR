using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

// Keeps assets/character-pack initialized from official CN data. Missing packs
// freeze the main window before it is shown and keep it frozen until the
// progress dialog completes; existing packs are checked against the online
// manifest version in the background and freeze the window with the same dialog
// when a newer version is needed.
internal sealed class PcrStartupWindowGate
{
    private readonly Window owner;
    private bool savedEnabled;
    private bool savedHitTestVisible;

    internal bool IsActive { get; private set; }

    internal PcrStartupWindowGate(Window owner)
    {
        this.owner = owner;
    }

    internal void Freeze()
    {
        if (IsActive) return;
        savedEnabled = owner.IsEnabled;
        savedHitTestVisible = owner.IsHitTestVisible;
        IsActive = true;
        owner.Closing += CancelCloseWhileFrozen;
        owner.IsEnabled = false;
        owner.IsHitTestVisible = false;
    }

    internal void Release()
    {
        if (!IsActive) return;
        owner.Closing -= CancelCloseWhileFrozen;
        owner.IsHitTestVisible = savedHitTestVisible;
        owner.IsEnabled = savedEnabled;
        IsActive = false;
    }

    private void CancelCloseWhileFrozen(object? sender, WindowClosingEventArgs e)
    {
        if (IsActive) e.Cancel = true;
    }
}

internal static class PcrCharacterDataOwner
{
    private const string PackRelative = "assets/character-pack";
    private const string Script = "scripts/init-character-data.py";
    private static int running;
    private static PcrStartupWindowGate? startupGate;

    internal static bool PackReady(string root) =>
        File.Exists(Path.Combine(root, PackRelative, "characters.json"))
        && File.Exists(Path.Combine(root, PackRelative, "icons.json"))
        && File.Exists(Path.Combine(root, PackRelative, "manifest.json"));

    internal static void PrepareStartup(Window owner)
    {
        if (!OperatingSystem.IsWindows() || PcrFormalPreflight.SettingsOnly) return;
        try
        {
            var root = PcrAlphaOwner.Repository;
            PcrRuntimePaths.RequireUpdateComplete(AppContext.BaseDirectory, root);
            if (PackReady(root)) return;
            startupGate ??= new PcrStartupWindowGate(owner);
            startupGate.Freeze();
        }
        catch (Exception)
        {
            // Startup runnability is reported by EnsureAtStartupAsync's existing path.
        }
    }

    internal static async Task EnsureAtStartupAsync(Window owner)
    {
        if (!OperatingSystem.IsWindows() || PcrFormalPreflight.SettingsOnly) return;
        if (Interlocked.Exchange(ref running, 1) != 0) return;
        try
        {
            string root;
            try
            {
                root = PcrAlphaOwner.Repository;
                PcrRuntimePaths.RequireUpdateComplete(AppContext.BaseDirectory, root);
            }
            catch (Exception)
            {
                return;
            }
            var ready = PackReady(root);
            var script = Path.Combine(root, Script);
            if (!File.Exists(script))
            {
                if (!ready) await ShowErrorAsync(owner, "角色数据初始化组件缺失，请重新解压完整程序包。");
                return;
            }
            await RunAsync(root, script, owner, ready);
        }
        catch (Exception error)
        {
            MFAAvalonia.Helper.LoggerHelper.Error("角色数据自动检查失败：" + error.Message, error);
        }
        finally
        {
            var gate = startupGate;
            startupGate = null;
            gate?.Release();
            Volatile.Write(ref running, 0);
        }
    }

    private static async Task RunAsync(string root, string script, Window owner, bool ready)
    {
        ProgressDialog? dialog = null;
        Task? dialogTask = null;
        void OpenDialog(string title, string heading, string status)
        {
            if (dialog != null) return;
            startupGate ??= new PcrStartupWindowGate(owner);
            startupGate.Freeze();
            dialog = new ProgressDialog(title, heading);
            dialog.Update(status, 0, 0);
            dialogTask = dialog.ShowDialog(owner);
        }

        if (!ready)
        {
            await Dispatcher.UIThread.InvokeAsync(() => OpenDialog(
                "初始化角色数据", "正在初始化角色数据", "首次使用需要联网下载官方角色图鉴与头像…"));
        }
        var child = new PcrWindowsChild();
        try
        {
            try
            {
                child.StartWithEnvironment(PcrRuntimePaths.ResolvePython(root), root, null,
                    "-X", "utf8", "-B", "-u", script, "--update", "--json");
            }
            catch (Exception error)
            {
                var message = "无法启动角色数据初始化：" + error.Message;
                if (dialog != null) await Dispatcher.UIThread.InvokeAsync(() => dialog.Fail(message));
                else await ShowErrorAsync(owner, message);
                return;
            }
            var result = false;
            string? failure = null;
            string? failureReason = null;
            bool? localReady = null;
            await foreach (var line in child.Lines.Reader.ReadAllAsync())
            {
                if (line.Error || line.Text.Length > 16384) continue;
                JObject row;
                try { row = JObject.Parse(line.Text); }
                catch (Exception) { continue; }
                var kind = (string?)row["kind"];
                if (kind == "progress")
                {
                    var stage = (string?)row["stage"] ?? "";
                    if (stage == "done") continue;
                    var done = row["done"]?.Type == JTokenType.Integer ? (int)row["done"]! : 0;
                    var total = row["total"]?.Type == JTokenType.Integer ? (int)row["total"]! : 0;
                    if (stage == "start" && ready && dialog == null)
                    {
                        await Dispatcher.UIThread.InvokeAsync(() => OpenDialog(
                            "更新角色数据", "发现新的官方角色数据", "正在更新角色图鉴与头像…"));
                    }
                    if (dialog != null)
                    {
                        var text = Describe(stage, done, total);
                        await Dispatcher.UIThread.InvokeAsync(() => dialog.Update(text, done, total));
                    }
                }
                else if (kind == "result")
                {
                    result = true;
                    if ((string?)row["status"] == "updated" && dialog != null)
                    {
                        var version = (string?)row["databaseVersion"] ?? "";
                        await Dispatcher.UIThread.InvokeAsync(() =>
                            dialog.Update("角色数据已更新（数据库版本 " + version + "）。", 1, 1));
                    }
                }
                else if (kind == "error")
                {
                    failureReason = (string?)row["reason"];
                    localReady = row["localReady"]?.Type == JTokenType.Boolean
                        ? (bool)row["localReady"]! : null;
                    failure = DescribeError(failureReason, (string?)row["detail"]);
                }
            }
            await Task.WhenAll(child.StdoutCompletion, child.StderrCompletion);
            while (!child.Exited) await Task.Delay(20);
            if (failure != null)
            {
                var verified = ready && (localReady ?? ready);
                if (dialog != null) await Dispatcher.UIThread.InvokeAsync(() => dialog.Fail(failure));
                else if (!(verified && failureReason == "character_data_download_failed"))
                    await ShowErrorAsync(owner, failure);
                // Only an offline version check with a verified local pack stays silent.
                return;
            }
            if (child.ExitCode is 0 && result)
            {
                if (dialog != null)
                {
                    await Task.Delay(700);
                    await Dispatcher.UIThread.InvokeAsync(() => dialog.Complete());
                    if (dialogTask != null) await dialogTask;
                }
                return;
            }
            var unexpected = "角色数据初始化进程异常退出（退出码 " + (child.ExitCode?.ToString() ?? "未知") + "）。";
            if (dialog != null) await Dispatcher.UIThread.InvokeAsync(() => dialog.Fail(unexpected));
            else await ShowErrorAsync(owner, unexpected);
        }
        catch (Exception error)
        {
            var message = "角色数据初始化异常：" + error.Message;
            if (dialog != null) await Dispatcher.UIThread.InvokeAsync(() => dialog.Fail(message));
            else await ShowErrorAsync(owner, message);
            MFAAvalonia.Helper.LoggerHelper.Error(message, error);
        }
        finally
        {
            try { child.Dispose(); } catch (Exception) { }
        }
    }

    private static string Describe(string stage, int done, int total) => stage switch
    {
        "start" => "正在准备角色数据…",
        "icons" => total > 0 ? $"正在下载并整理角色头像 {done}/{total}…" : "正在下载并整理角色头像…",
        "database" => "正在更新官方角色数据库…",
        _ => "正在初始化角色数据…"
    };

    private static string DescribeError(string? reason, string? detail) => reason switch
    {
        "character_data_dependency_missing" => "缺少 pcr-data 依赖，请使用完整程序包，或先安装 pcr-data 后重试。",
        "character_data_download_failed" => "无法从官方服务器获取角色数据，请检查网络后重试。",
        "character_data_database_invalid" or "character_data_database_missing" => "官方角色数据库校验失败，请稍后重试。",
        "character_data_icons_unavailable" => "官方角色头像资源不可用，请稍后重试。",
        "character_data_overrides_invalid" => "本地角色覆盖表损坏，请重新解压完整程序包。",
        "character_data_cancelled" => "角色数据初始化已取消。",
        "character_data_busy" => "另一个程序正在初始化角色数据，请稍后重试。",
        "character_data_lock_failed" => "无法创建角色数据更新锁，请检查程序目录是否可写。",
        "character_data_unexpected" => "角色数据初始化发生异常，请重试或导出日志。",
        _ => "角色数据初始化失败（" + (reason ?? "未知原因") + "）。"
    };

    private static async Task ShowErrorAsync(Window owner, string message)
    {
        await Dispatcher.UIThread.InvokeAsync(() =>
        {
            var dialog = new ProgressDialog("角色数据不可用", "角色数据初始化失败");
            dialog.Fail(message);
            _ = dialog.ShowDialog(owner);
        });
    }

    private sealed class ProgressDialog : Window
    {
        private readonly TextBlock status;
        private readonly ProgressBar bar;
        private readonly Button close;
        private bool closable;

        public ProgressDialog(string title, string heading)
        {
            Title = title;
            Width = 460;
            MinHeight = 170;
            SizeToContent = SizeToContent.Height;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            CanResize = false;
            ShowInTaskbar = false;
            var panel = new StackPanel { Margin = new Thickness(22), Spacing = 12 };
            panel.Children.Add(new TextBlock
            {
                Text = heading, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap
            });
            status = new TextBlock { Text = "正在检查官方角色数据…", TextWrapping = TextWrapping.Wrap };
            panel.Children.Add(status);
            bar = new ProgressBar { IsIndeterminate = true, Height = 6 };
            panel.Children.Add(bar);
            close = new Button
            {
                Content = "关闭", HorizontalAlignment = HorizontalAlignment.Right, IsVisible = false
            };
            close.Click += (_, _) => { closable = true; Close(); };
            panel.Children.Add(close);
            Content = panel;
            Closing += (_, e) => { if (!closable) e.Cancel = true; };
        }

        public void Update(string text, int done, int total)
        {
            status.Text = text;
            if (total > 1)
            {
                bar.IsIndeterminate = false;
                bar.Minimum = 0;
                bar.Maximum = total;
                bar.Value = Math.Clamp(done, 0, total);
            }
            else
            {
                bar.IsIndeterminate = true;
            }
        }

        public void Complete()
        {
            closable = true;
            Close();
        }

        public void Fail(string message)
        {
            status.Text = message;
            bar.IsVisible = false;
            close.IsVisible = true;
            closable = true;
        }
    }
}
