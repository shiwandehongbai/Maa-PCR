using Avalonia;
using Avalonia.Controls;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls.Settings;
using Microsoft.Extensions.DependencyInjection;
using SukiUI.Controls;
using System;

namespace MFAAvalonia.Views.Pages;

public partial class SettingsView : UserControl
{
    /// <summary>
    /// 设置页子控件的解析顺序，必须与 SettingsView.axaml 中 SettingsLayout 条目的顺序一致。
    /// 这些控件在 DI 中注册为单例：首次打开设置页时才解析，之后反复切换页面复用同一实例。
    /// </summary>
    private static readonly Type[] SettingControlTypes =
    [
        typeof(ConfigurationMgrUserControl),
        typeof(TimerSettingsUserControl),
        typeof(PerformanceUserControl),
        typeof(GameSettingsUserControl),
        typeof(ConnectSettingsUserControl),
        typeof(StartSettingsUserControl),
        typeof(GuiSettingsUserControl),
        typeof(ExternalNotificationSettingsUserControl),
        typeof(HotKeySettingsUserControl),
        typeof(VersionUpdateSettingsUserControl),
        typeof(AboutUserControl),
    ];

    private bool _settingControlsCreated;

    public SettingsView()
    {
        DataContext = Instances.SettingsViewModel;
        InitializeComponent();
        AttachedToVisualTree += (_, _) =>
        {
            EnsureSettingControls();
            Dispatcher.UIThread.Post(ForceRelayout);
        };
    }

    /// <summary>
    /// 设置控件只在用户真正打开设置页（SettingsView 首次挂载到可视树）时创建，
    /// 启动时 SettingsView 会被 SukiSideMenu 的 PageContent 提前构造，但不实例化任何设置子控件。
    /// </summary>
    private void EnsureSettingControls()
    {
        if (_settingControlsCreated)
            return;

        if (!Dispatcher.UIThread.CheckAccess())
        {
            Dispatcher.UIThread.Post(EnsureSettingControls);
            return;
        }

        var items = SettingsLayout.Items;
        if (items.Count != SettingControlTypes.Length)
        {
            LoggerHelper.Error($"设置页条目与设置控件类型数量不一致：items={items.Count}, types={SettingControlTypes.Length}");
        }

        var count = Math.Min(items.Count, SettingControlTypes.Length);
        for (var i = 0; i < count; i++)
        {
            if (items[i] is not SettingsLayoutItem item || item.Content != null)
                continue;

            var controlType = SettingControlTypes[i];
            item.Content = Design.IsDesignMode
                ? (Control)Activator.CreateInstance(controlType)!
                : (Control)App.Services.GetRequiredService(controlType);
        }

        _settingControlsCreated = true;
    }

    private void ForceRelayout()
    {
        SettingsLayout?.InvalidateMeasure();
        SettingsLayout?.InvalidateArrange();
        Settings?.InvalidateMeasure();
        Settings?.InvalidateArrange();
        InvalidateMeasure();
        InvalidateArrange();
    }
}
