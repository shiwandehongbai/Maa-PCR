using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.RegularExpressions;
using Avalonia.Controls;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.Views.Pages;
using MFAAvalonia.Pcr;
using Newtonsoft.Json.Linq;

internal static class ChannelConfigChecks
{
    internal static void Run(string fixtureDirectory, string sourceRoot)
    {
        CapturePerformanceChecks.Run(fixtureDirectory);
        var count = 0;
        void Check(bool ok, string name) { if (!ok) throw new InvalidOperationException(name); count++; }
        var type = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrMuMuDisplay")!;
        const BindingFlags hidden = BindingFlags.Static | BindingFlags.NonPublic;
        var pattern = type.GetMethod("ComponentPattern", hidden)!;
        string Pattern(string package, string activity) => (string)pattern.Invoke(null, [package, activity])!;
        var parse = type.GetMethod("ParseMapping", hidden)!;
        var foreground = type.GetMethod("ForegroundComponent", hidden)!;
        const string package = "example.channel.client";
        const string activity = "example.sdk.GameActivity";
        var component = package + "/" + activity;
        var record = "ActivityRecord{fixture u0 " + component + " t1}";
        var window = "Window{window u0 " + component + "}";
        var modernActivity = $"""
Display #0 (activities from top to bottom):
  topResumedActivity={record}
ActivityTaskSupervisor state:
  Display: mDisplayId=0 rootTasks=1
    mFocusedApp={record}
    mCurrentFocus={window}
""";
        var modernInput = $"""
  FocusedDisplayId: 0
  FocusedApplications:
    displayId=0, name='{record}'
  FocusedWindows:
    displayId=0, name='window {component}'
""";
        void Mapping(string a, string i, string p, string c, bool expected, bool physical = false)
        {
            try
            {
                var result = parse.Invoke(null, [a, i, physical, p, c]);
                Check(expected && result != null, "channel mapping accepted");
                Check((string?)result!.GetType().GetProperty("Basis")!.GetValue(result)
                    == (physical ? "viewport_verified" : "logical_default_verified"), "mapping evidence basis");
            }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException)
            { Check(!expected, "channel mapping rejected"); }
        }
        Mapping(modernActivity, modernInput, package, activity, true);
        const string bili = "com.bilibili.priconne";
        var main = bili + "/.MainActivity";
        var notice = bili + "/com.gsc.announcement.AnnouncementActivity";
        var mainActivity = modernActivity.Replace(component, main);
        var mainInput = modernInput.Replace(component, main);
        var noticeActivity = modernActivity.Replace(component, notice);
        var noticeInput = modernInput.Replace(component, notice);
        Mapping(mainActivity, mainInput, bili, ".MainActivity", true);
        Mapping(noticeActivity, noticeInput, bili, ".MainActivity", true);
        Mapping(noticeActivity, noticeInput, bili, bili + ".MainActivity", true);
        Mapping(noticeActivity, noticeInput, package, activity, false);
        Mapping(noticeActivity, noticeInput, bili, ".DifferentActivity", false);
        Mapping(noticeActivity.Replace(notice, bili + "/com.gsc.announcement.UnknownActivity"), noticeInput, bili, ".MainActivity", false);
        Mapping(noticeActivity.Replace(notice, "example.other/com.gsc.announcement.AnnouncementActivity"), noticeInput, bili, ".MainActivity", false);
        Mapping(noticeActivity, noticeInput.Replace(notice, "example.other/.MainActivity"), bili, ".MainActivity", false);
        Mapping(noticeActivity, noticeInput.Replace(notice, main), bili, ".MainActivity", false);
        Mapping(noticeActivity, noticeInput.Replace("FocusedDisplayId: 0", "FocusedDisplayId: 1"), bili, ".MainActivity", false);
        Mapping(noticeActivity.Replace("topResumedActivity=ActivityRecord{fixture u0 " + notice + " t1}", "topResumedActivity=null"),
            noticeInput, bili, ".MainActivity", false);
        Mapping(noticeActivity.Replace("topResumedActivity=ActivityRecord{fixture u0 " + notice,
            "topResumedActivity=ActivityRecord{fixture u0 " + main), noticeInput, bili, ".MainActivity", false);
        Mapping(noticeActivity.Replace("topResumedActivity=ActivityRecord{fixture u0 " + notice,
            "topResumedActivity=ActivityRecord{fixture u0 " + main + " t1}\n  topResumedActivity=ActivityRecord{fixture2 u0 " + notice),
            noticeInput, bili, ".MainActivity", false);
        Mapping(noticeActivity.Replace("ActivityTaskSupervisor state:", "Display #1 (activities from top to bottom):\n"
            + "  topResumedActivity=ActivityRecord{fixture2 u0 " + main + " t2}\nActivityTaskSupervisor state:"),
            noticeInput, bili, ".MainActivity", false);
        var savedActivity = Path.Combine(fixtureDirectory, "real-mapping", "activity.txt");
        var savedInput = Path.Combine(fixtureDirectory, "real-mapping", "input.txt");
        if (File.Exists(savedActivity) && File.Exists(savedInput))
        {
            var recordedActivity = File.ReadAllText(savedActivity);
            var recordedInput = File.ReadAllText(savedInput);
            Check(recordedActivity.Contains("mLastPausedActivity: ActivityRecord{") && recordedActivity.Contains(notice), "historical fixture includes last paused notice");
            Mapping(recordedActivity, recordedInput, bili, ".MainActivity", true, physical: true);
            var syntheticNoticeActivity = recordedActivity.Replace(main, notice).Replace(bili + "/" + bili + ".MainActivity", notice);
            var syntheticNoticeInput = recordedInput.Replace(main, notice).Replace(bili + "/" + bili + ".MainActivity", notice);
            Mapping(syntheticNoticeActivity, syntheticNoticeInput, bili, ".MainActivity", true, physical: true);
            Console.WriteLine("historical_main_mapping=passed; synthetic_notice_mapping=passed");
        }
        // Malformed bounded snapshots must still fail closed if regex timeouts repeat.
        try
        {
            parse.Invoke(null, [modernActivity, new string('\n', 60_000) + "invalid", false, package, activity]);
            throw new InvalidOperationException("malformed mapping accepted");
        }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException or RegexMatchTimeoutException)
        { count++; }
        Mapping(modernActivity, modernInput, "com.bilibili.priconne", ".MainActivity", false);
        Mapping(modernActivity, modernInput, package, ".OtherActivity", false);
        Mapping(modernActivity, modernInput.Replace("FocusedDisplayId: 0", "FocusedDisplayId: 1"), package, activity, false);
        Mapping(modernActivity, modernInput.Replace("window " + component, "window example.other/.MainActivity"), package, activity, false);
        var organizedActivity = modernActivity.Replace("rootTasks=1", "(organized)");
        var viewport = "\n  Viewport INTERNAL: displayId=0, uniqueId=local:4619827820427265280, isActive=[1]";
        Mapping(organizedActivity, modernInput, package, activity, true);
        Mapping(organizedActivity, modernInput + viewport + viewport, package, activity, true, physical: true);
        Mapping(organizedActivity, modernInput, package, activity, false, physical: true);
        Mapping(organizedActivity, modernInput, "com.bilibili.priconne", ".MainActivity", false);
        Mapping(organizedActivity.Replace("mDisplayId=0", "mDisplayId=1"), modernInput, package, activity, false);
        Mapping(organizedActivity.Replace("mFocusedApp=" + record, "mFocusedApp=" + record.Replace("fixture", "stale")), modernInput, package, activity, false);
        Mapping(organizedActivity.Replace(window, "Window{window u0 example.other/.MainActivity}"), modernInput, package, activity, false);
        Mapping(organizedActivity + "\n  mCurrentFocus=" + window, modernInput, package, activity, false);
        Mapping(organizedActivity + "\n  Display: mDisplayId=1 (organized)\n    mFocusedApp=" + record, modernInput, package, activity, false);
        Mapping(organizedActivity.Replace("(organized)", "(unorganized)"), modernInput, package, activity, false);
        Mapping(organizedActivity, modernInput.Replace("FocusedDisplayId: 0", "FocusedDisplayId: 1"), package, activity, false);
        Mapping(organizedActivity, modernInput.Replace("ActivityRecord{fixture", "ActivityRecord{stale"), package, activity, false);
        Mapping(organizedActivity, modernInput.Replace("window " + component, "window example.other/.MainActivity"), package, activity, false);
        Mapping(organizedActivity, modernInput + viewport.Replace("isActive=[1]", "isActive=[0]"), package, activity, false, physical: true);
        Mapping(organizedActivity, modernInput + viewport + viewport.Replace("displayId=0", "displayId=1"), package, activity, false, physical: true);
        var a9 = $"""
Display #0 (activities from top to bottom):
  mResumedActivity: {record}
ActivityStackSupervisor state:
""";
        var application = "AppWindowToken{token token=Token{token " + record + "}}";
        var i9 = $"""
  FocusedApplication: name='{application}', dispatchingTimeout=5000000000
  FocusedWindow: name='{window}'
  Windows:
    0: name='{window}', displayId=0, paused=false, hasFocus=true, hasWallpaper=false, visible=true, canReceiveKeys=true,
""";
        Mapping(a9, i9, package, activity, true);
        Mapping(a9, i9, package, ".OtherActivity", false);
        Mapping(a9.Replace(component, notice), i9.Replace(component, notice), bili, ".MainActivity", true);
        Mapping(a9.Replace(component, notice), i9.Replace(component, main), bili, ".MainActivity", false);
        Check(Regex.IsMatch("com.bilibili.priconne/.MainActivity", "^" + Pattern("com.bilibili.priconne", ".MainActivity") + "$"), "legacy short component");
        Check(Regex.IsMatch("com.bilibili.priconne/com.bilibili.priconne.MainActivity", "^" + Pattern("com.bilibili.priconne", ".MainActivity") + "$"), "legacy full component");
        Check(!Regex.IsMatch("comXbilibiliXpriconne/.MainActivity", "^" + Pattern("com.bilibili.priconne", ".MainActivity") + "$"), "package dots escaped");
        Check(PcrChannelCatalog.All.Select(row => row.Id).SequenceEqual(new[] { "bilibili", "xiaomi", "tencent", "jiuyou", "huawei", "vivo", "mumu" }), "only evidenced presets shipped");
        foreach (var preset in PcrChannelCatalog.All) {
            var full = preset.Activity.StartsWith('.') ? preset.Package + preset.Activity : preset.Activity;
            var observed = preset.Package + "/" + full;
            Mapping(modernActivity.Replace(component, observed), modernInput.Replace(component, observed), preset.Package, preset.Activity, true);
            Mapping(organizedActivity.Replace(component, observed), modernInput.Replace(component, observed), preset.Package, preset.Activity, true);
        }
        var xiaomi = PcrChannelCatalog.All.Single(row => row.Id == "xiaomi");
        var splash = xiaomi.Package + "/com.bilibili.priconne.bili.SplashActivity";
        Mapping(modernActivity.Replace(component, splash), modernInput.Replace(component, splash), xiaomi.Package, xiaomi.Activity, false);
        foreach (var invalid in new[] { "example;reboot", "example.client\n", "example/other", "example.*" })
        {
            try { Pattern(invalid, ".MainActivity"); throw new Exception("invalid package accepted"); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        }
        foreach (var invalid in new[] { "", "MainActivity", ".MainActivity\n", ".Main.*", ".MainActivity;reboot" })
        {
            try { Pattern(package, invalid); throw new Exception("invalid activity accepted"); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        }
        // 打轴器不判断渠道：前台组件从输入焦点反推，再走同一套 ParseMapping 校验。
        (string Package, string Activity) Derive(string a, string i)
        {
            var result = foreground.Invoke(null, [a, i])!;
            return ((string)result.GetType().GetField("Item1")!.GetValue(result)!,
                (string)result.GetType().GetField("Item2")!.GetValue(result)!);
        }
        var derived = Derive(modernActivity, modernInput);
        Check(derived == (package, activity), "foreground_component_derived_modern");
        Mapping(modernActivity, modernInput, derived.Package, derived.Activity, true);
        Check(Derive(a9, i9) == (package, activity), "foreground_component_derived_android9");
        // 渠道服是全限定 Activity（Activity 类与包名不同包），原样反推后 ParseMapping 仍接受。
        var channelComponent = xiaomi.Package + "/com.bilibili.priconne.MainActivity";
        var channelActivityText = modernActivity.Replace(component, channelComponent);
        var channelInputText = modernInput.Replace(component, channelComponent);
        var channelDerived = Derive(channelActivityText, channelInputText);
        Check(channelDerived == (xiaomi.Package, "com.bilibili.priconne.MainActivity"),
            "foreground_component_derived_channel_full_activity");
        Mapping(channelActivityText, channelInputText, channelDerived.Package, channelDerived.Activity, true);
        try { Derive(modernActivity.Replace("topResumedActivity", "lastPausedActivity"), ""); throw new Exception("missing foreground accepted"); }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        var ambiguousActivity = modernActivity.Replace("ActivityTaskSupervisor state:",
            "Display #1 (activities from top to bottom):\n  topResumedActivity=ActivityRecord{other u0 example.other/.Main t2}\nActivityTaskSupervisor state:");
        try { Derive(ambiguousActivity, ""); throw new Exception("ambiguous foreground accepted"); }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        // Exercise the real saved draft serializer without creating a device or account.
        var settings = (PcrPlayerSettings)RuntimeHelpers.GetUninitializedObject(typeof(PcrPlayerSettings));
        const BindingFlags instance = BindingFlags.NonPublic | BindingFlags.Instance;
        typeof(PcrPlayerSettings).GetField("<Schedule>k__BackingField", instance)!.SetValue(settings,
            new System.Collections.ObjectModel.ObservableCollection<PcrScheduleChoice>());
        var load = typeof(PcrPlayerSettings).GetMethod("Load", instance)!;
        var payload = typeof(PcrPlayerSettings).GetMethod("Payload", instance)!;
        load.Invoke(settings, [new JObject()]);
        Check(settings.GamePackage == "com.bilibili.priconne" && settings.GameActivity == ".MainActivity", "old draft defaults");
        Check(settings.ScreenshotBackend == "raw-gzip"
            && settings.ScreenshotBackendNote.Contains("ADB gzip", StringComparison.Ordinal),
            "screenshot_backend_defaults_to_raw_gzip");
        load.Invoke(settings, [new JObject { ["screenshotBackend"] = "emulator-extras" }]);
        Check(settings.ScreenshotBackend == "emulator-extras"
            && settings.ScreenshotBackendNote.Contains("模拟器原生", StringComparison.Ordinal),
            "screenshot_backend_setting_round_trip");
        try
        {
            load.Invoke(settings, [new JObject { ["screenshotBackend"] = "bogus" }]);
            throw new Exception("invalid screenshot backend accepted");
        }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        load.Invoke(settings, [new JObject { ["gamePackage"] = package, ["gameActivity"] = activity }]);
        var saved = (JObject)payload.Invoke(settings, null)!;
        Check((string?)saved["gamePackage"] == package && (string?)saved["gameActivity"] == activity, "channel draft roundtrip");
        Check(settings.SelectedChannel == null, "unlisted draft remains unselected");
        try {
            typeof(PcrPlayerSettings).GetMethod("Config", instance)!.Invoke(settings, [Array.Empty<string>()]);
            throw new Exception("unlisted draft executed");
        } catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        settings.SelectedChannel = xiaomi;
        Check(settings.GamePackage == xiaomi.Package && settings.GameActivity == xiaomi.Activity, "preset selection supplies exact component");
        var oldIdentity = new JObject { ["app_package"] = "com.bilibili.priconne" };
        typeof(PcrPlayerSettings).GetField("managerIdentity", instance)!.SetValue(settings, oldIdentity);
        typeof(PcrPlayerSettings).GetField("managerConnection", instance)!.SetValue(settings, new JObject());
        typeof(PcrPlayerSettings).GetField("ledgerIdentity", instance)!.SetValue(settings, oldIdentity);
        typeof(PcrPlayerSettings).GetField("identityConnection", instance)!.SetValue(settings, new JObject());
        var exported = (JObject)typeof(PcrPlayerSettings).GetMethod("Config", instance)!.Invoke(settings, [Array.Empty<string>()])!;
        Check((string?)exported["controller"]?["app_package"] == xiaomi.Package
            && (string?)exported["controller"]?["app_activity"] == xiaomi.Activity, "channel export identity");
        Check(exported["controller"]?["manager_identity"] == null && exported["controller"]?["ledger_identity"] == null,
            "channel cannot inherit B-server ledger identity");
        saved = (JObject)payload.Invoke(settings, null)!;
        Check(JToken.DeepEquals(saved["managerIdentity"], oldIdentity) && JToken.DeepEquals(saved["ledgerIdentity"], oldIdentity),
            "old identities preserved in draft");
        // 打轴器不判断渠道：渠道选择已从打轴器页移除，配置里的渠道值按原草稿保留、
        // 不参与前台识别，也不要求是已收录渠道；历史实例身份不能带进打轴器配置。
        var axisProcessor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
        typeof(MaaProcessor).GetField("<InstanceId>k__BackingField", instance)!.SetValue(axisProcessor, PcrAxisRunner.ProfileId);
        var axisVm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        typeof(TaskQueueViewModel).GetField("_processorField", instance)!.SetValue(axisVm, axisProcessor);
        var axisSettings = (PcrPlayerSettings)RuntimeHelpers.GetUninitializedObject(typeof(PcrPlayerSettings));
        typeof(PcrPlayerSettings).GetField("<Schedule>k__BackingField", instance)!.SetValue(axisSettings,
            new System.Collections.ObjectModel.ObservableCollection<PcrScheduleChoice>());
        typeof(PcrPlayerSettings).GetField("vm", instance)!.SetValue(axisSettings, axisVm);
        Check(axisVm.IsAxisProfile, "axis fixture resolves to the axis profile");
        load.Invoke(axisSettings, [new JObject { ["gamePackage"] = xiaomi.Package, ["gameActivity"] = xiaomi.Activity }]);
        typeof(PcrPlayerSettings).GetField("managerIdentity", instance)!.SetValue(axisSettings, new JObject { ["app_package"] = xiaomi.Package });
        typeof(PcrPlayerSettings).GetField("managerConnection", instance)!.SetValue(axisSettings, new JObject());
        Check(axisSettings.SelectedChannel == xiaomi, "axis draft keeps the legacy channel value");
        var axisExport = (JObject)typeof(PcrPlayerSettings).GetMethod("Config", instance)!
            .Invoke(axisSettings, [Array.Empty<string>()])!;
        Check((string?)axisExport["controller"]?["app_package"] == xiaomi.Package
            && (string?)axisExport["controller"]?["app_activity"] == xiaomi.Activity,
            "axis export keeps the draft component without requiring a known channel");
        Check(axisExport["controller"]?["manager_identity"] == null && axisExport["controller"]?["ledger_identity"] == null,
            "axis export inherits no channel identity");
        load.Invoke(axisSettings, [new JObject { ["gamePackage"] = "com.example.unlisted", ["gameActivity"] = ".MainActivity" }]);
        Check(axisSettings.SelectedChannel == null, "axis draft keeps an unlisted legacy package");
        axisExport = (JObject)typeof(PcrPlayerSettings).GetMethod("Config", instance)!
            .Invoke(axisSettings, [Array.Empty<string>()])!;
        Check((string?)axisExport["controller"]?["app_package"] == "com.example.unlisted"
            && axisExport["controller"]?["app_activity"] == null,
            "axis export accepts an unlisted draft because the foreground is derived");
        var cache = (System.Collections.Concurrent.ConcurrentDictionary<Type, Lazy<object>>)
            typeof(MFAAvalonia.Helper.Instances).GetField("ServiceCache", hidden)!.GetValue(null)!;
        var rootType = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.ViewModels.Windows.RootViewModel")!;
        var hadRoot = cache.TryGetValue(rootType, out var previousRoot);
        cache[rootType] = new Lazy<object>(() => RuntimeHelpers.GetUninitializedObject(rootType));
        var resources = Avalonia.Application.Current!.Resources;
        var hadPlugins = resources.TryGetValue("MdXamlPlugin", out var previousPlugins);
        resources["MdXamlPlugin"] = new Markdown.Avalonia.MdAvPlugins();
        TaskQueueView view;
        try { view = new TaskQueueView(); }
        finally {
            if (hadRoot) cache[rootType] = previousRoot!; else cache.TryRemove(rootType, out _);
            if (hadPlugins) resources["MdXamlPlugin"] = previousPlugins!; else resources.Remove("MdXamlPlugin");
        }
        InvestigationSettingsChecks.Run(view, sourceRoot, fixtureDirectory);
        var channel = view.FindControl<Expander>("PcrChannelSettings")!;
        var selector = view.FindControl<ComboBox>("PcrChannelSelector")!;
        Check(view.FindControl<ComboBox>("PcrAxisChannelSelector") == null
            && view.FindControl<CheckBox>("PcrAxisDisplayMappingCheckBox") != null,
            "axis page keeps display mapping and drops the channel selector");
        Check(view.FindControl<TextBox>("PcrGamePackage") == null && view.FindControl<TextBox>("PcrGameActivity") == null,
            "players do not fill package or Activity");
        ((Panel)channel.Parent!).Children.Remove(channel);
        var model = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        typeof(TaskQueueViewModel).GetField("_pcrSettings", instance)!.SetValue(model, settings);
        channel.DataContext = model; channel.IsExpanded = true;
        var windowView = new Window { Width = 600, Height = 400, ShowActivated = false, ShowInTaskbar = false,
            RequestedThemeVariant = Avalonia.Styling.ThemeVariant.Light,
            WindowStartupLocation = WindowStartupLocation.Manual, Position = new Avalonia.PixelPoint(-32000, -32000),
            Content = new Border { Padding = new Avalonia.Thickness(18), Background = Avalonia.Media.Brushes.White, Child = channel } };
        windowView.Show();
        Dispatcher.UIThread.RunJobs(); windowView.UpdateLayout();
        Check(ReferenceEquals(selector.SelectedItem, xiaomi) && selector.ItemCount == 7, "actual selector loads saved channel");
        foreach (var preset in PcrChannelCatalog.All) {
            selector.SelectedItem = preset;
            Dispatcher.UIThread.RunJobs();
            Check(settings.SelectedChannel == preset && settings.GamePackage == preset.Package
                && settings.GameActivity == preset.Activity, "actual selector updates exact component");
            exported = (JObject)typeof(PcrPlayerSettings).GetMethod("Config", instance)!.Invoke(settings, [Array.Empty<string>()])!;
            Check((string?)exported["controller"]?["app_package"] == preset.Package
                && ((string?)exported["controller"]?["app_activity"] ?? ".MainActivity") == preset.Activity, "each preset exports exact component");
            saved = (JObject)payload.Invoke(settings, null)!;
            load.Invoke(settings, [saved]);
            Check(settings.SelectedChannel == preset, "selected preset survives draft reload");
        }
        Directory.CreateDirectory(Path.Combine(fixtureDirectory, "channel-config"));
        System.Threading.Thread.Sleep(250); Dispatcher.UIThread.RunJobs();
        windowView.UpdateLayout();
        using (var frame = new RenderTargetBitmap(new Avalonia.PixelSize(600, 400)))
        {
            frame.Render((Avalonia.Visual)windowView.Content!);
            frame.Save(Path.Combine(fixtureDirectory, "channel-config", "settings.png"));
        }
        windowView.Close();
        Console.WriteLine($"PCR channel config checks passed: {count}; real device inputs=0");
    }
}
