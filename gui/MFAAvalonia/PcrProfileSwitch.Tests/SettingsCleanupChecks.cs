using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

internal static class SettingsCleanupChecks
{
    private const BindingFlags Hidden = BindingFlags.Static | BindingFlags.Instance | BindingFlags.NonPublic;

    internal static void Run(string sourceRoot)
    {
        var count = 0;
        void Check(bool ok, string name)
        {
            if (!ok) throw new InvalidOperationException("settings_cleanup:" + name);
            count++;
        }

        var source = Path.Combine(Path.GetFullPath(sourceRoot), "gui", "MFAAvalonia", "MFAAvalonia");

        // PCR 版只有四个固定功能档案，设置页里的多开「切换配置」（新增/删除实际被策略拦截）
        // 和定时执行（TimerModel 在 PCR 模式下不创建调度器）都是永不生效的遗留入口。
        var settings = File.ReadAllText(Path.Combine(source, "Views", "Pages", "SettingsView.axaml"));
        Check(!settings.Contains("ConfigurationMgrUserControl", StringComparison.Ordinal), "switch_configuration_entry_removed");
        Check(!settings.Contains("TimerSettingsUserControl", StringComparison.Ordinal), "timer_settings_entry_removed");
        foreach (var kept in new[]
                 {
                     "PerformanceUserControl", "GameSettingsUserControl", "ConnectSettingsUserControl",
                     "StartSettingsUserControl", "GuiSettingsUserControl", "ExternalNotificationSettingsUserControl",
                     "HotKeySettingsUserControl", "VersionUpdateSettingsUserControl", "AboutUserControl"
                 })
            Check(settings.Contains(kept, StringComparison.Ordinal), "kept_settings_entry:" + kept);

        // 「启动 MFA 后直接最小化/隐藏」只在非 PCR 的 RootView.LoadUI 里应用，PCR 模式永不生效。
        var start = File.ReadAllText(Path.Combine(source, "Views", "UserControls", "Settings", "StartSettingsUserControl.axaml"));
        Check(!start.Contains("AutoMinimize", StringComparison.Ordinal), "auto_minimize_toggle_removed");
        Check(!start.Contains("AutoHide", StringComparison.Ordinal), "auto_hide_toggle_removed");
        Check(!start.Contains("InstanceConfigTip", StringComparison.Ordinal), "start_instance_tip_removed");
        foreach (var kept in new[] { "BeforeTask", "AfterTask", "SoftwarePath", "EmulatorConfig", "WaitSoftwareTime" })
            Check(start.Contains(kept, StringComparison.Ordinal), "kept_start_setting:" + kept);

        var startModel = File.ReadAllText(Path.Combine(source, "ViewModels", "UsersControls", "Settings",
            "StartSettingsUserControlModel.cs"));
        Check(!startModel.Contains("AutoMinimize", StringComparison.Ordinal)
              && !startModel.Contains("AutoHide", StringComparison.Ordinal), "dead_start_settings_model_removed");

        // 三个页面不再显示「实例配置」提示，也不再显示被 PcrAlphaPolicy 强制成固定值的开关。
        var connect = File.ReadAllText(Path.Combine(source, "Views", "UserControls", "Settings", "ConnectSettingsUserControl.axaml"));
        Check(!connect.Contains("InstanceConfigTip", StringComparison.Ordinal), "connect_instance_tip_removed");
        foreach (var dead in new[]
                 {
                     "RetryOnDisconnected", "RetryOnDisconnectedWin32", "AllowAdbRestart", "AllowAdbHardRestart",
                     "AutoDetectOnConnectionFailed", "AutoConnectAfterRefresh", "AgentTcpMode"
                 })
            Check(!connect.Contains("{Binding " + dead + "}", StringComparison.Ordinal), "dead_connect_toggle_removed:" + dead);
        foreach (var kept in new[] { "RememberAdb", "UseFingerprintMatching", "AdbControlScreenCapType", "AdbControlInputType" })
            Check(connect.Contains("{Binding " + kept + "}", StringComparison.Ordinal), "kept_connect_setting:" + kept);

        var game = File.ReadAllText(Path.Combine(source, "Views", "UserControls", "Settings", "GameSettingsUserControl.axaml"));
        Check(!game.Contains("InstanceConfigTip", StringComparison.Ordinal), "game_instance_tip_removed");
        foreach (var dead in new[] { "Prescript", "PostScript", "ContinueRunningWhenError", "EnableRecording" })
            Check(!game.Contains("{Binding " + dead + "}", StringComparison.Ordinal), "dead_game_setting_removed:" + dead);
        foreach (var kept in new[] { "SaveDraw", "SaveOnError", "ShowHitDraw", "EnableLiveView", "LiveViewRefreshRate" })
            Check(game.Contains(kept, StringComparison.Ordinal), "kept_game_setting:" + kept);

        Console.WriteLine($"PCR_SETTINGS_CLEANUP_CHECKS={count}");
    }

    /// <summary>
    /// Exercises the unified settings helpers in an isolated fixture: legacy profiles converge
    /// onto the daily profile once, and every shared write fans out to all four profiles.
    /// </summary>
    internal static void RunSharedSettings(string fixtureDirectory)
    {
        var count = 0;
        void Check(bool ok, string name)
        {
            if (!ok) throw new InvalidOperationException("shared_settings:" + name);
            count++;
        }

        var root = Path.Combine(Path.GetFullPath(fixtureDirectory), "shared-settings");
        if (Directory.Exists(root)) Directory.Delete(root, true);
        var configDir = Path.Combine(root, "config");
        var instancesDir = Path.Combine(configDir, "instances");
        Directory.CreateDirectory(instancesDir);

        var appPaths = typeof(ConfigurationManager).Assembly.GetType("MFAAvalonia.Helper.AppPaths", true)!;
        appPaths.GetField("_configDirectory", Hidden)!.SetValue(null, configDir);
        appPaths.GetField("_logsDirectory", Hidden)!.SetValue(null, Path.Combine(root, "logs"));
        appPaths.GetField("_tempDirectory", Hidden)!.SetValue(null, Path.Combine(root, "temp"));
        appPaths.GetField("<DataRoot>k__BackingField", Hidden)!.SetValue(null, root);
        appPaths.GetField("_initialized", Hidden)!.SetValue(null, true);

        var ids = new[] { "pcr-alpha-v1", "pcr-labyrinth-v1", "pcr-agent-v1", "pcr-axis-v1" };
        string FilePath(string id) => Path.Combine(instancesDir, id + ".json");
        var daily = new JObject
        {
            ["InstanceName"] = "日常&扫荡",
            ["BeforeTask"] = "StartupSoftwareAndScript",
            ["AfterTask"] = "CloseEmulator",
            ["SoftwarePath"] = @"C:\fixture\game.exe",
            ["WaitSoftwareTime"] = 30.0,
            ["RememberAdb"] = true,
            ["AdbDevice"] = new JObject { ["Name"] = "daily fixture target", ["AdbSerial"] = "fixture:0" },
            ["UnknownDaily"] = "keep"
        };
        var labyrinth = new JObject
        {
            ["BeforeTask"] = "None",
            ["AfterTask"] = "None",
            ["SoftwarePath"] = @"C:\fixture\old-labyrinth.exe",
            ["UnknownLabyrinth"] = new JObject { ["keep"] = 1 }
        };
        var agent = new JObject
        {
            ["BeforeTask"] = "StartupScriptOnly",
            ["EmulatorConfig"] = "--only-agent",
            ["UnknownAgent"] = new JArray(1, 2)
        };
        var axis = new JObject
        {
            ["WaitSoftwareTime"] = 0.0,
            [ConfigurationKeys.LiveViewRefreshRate] = 10.0,
            ["UnknownAxis"] = "keep"
        };
        File.WriteAllText(FilePath(ids[0]), daily.ToString(Formatting.Indented));
        File.WriteAllText(FilePath(ids[1]), labyrinth.ToString(Formatting.Indented));
        File.WriteAllText(FilePath(ids[2]), agent.ToString(Formatting.Indented));
        File.WriteAllText(FilePath(ids[3]), axis.ToString(Formatting.Indented));

        var sharedType = typeof(ConfigurationManager).Assembly.GetType("MFAAvalonia.Configuration.SharedSettings", true)!;
        sharedType.GetMethod("MigrateLegacyProfiles", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)!
            .Invoke(null, [instancesDir]);
        JObject Read(string id) => JObject.Parse(File.ReadAllText(FilePath(id)));
        foreach (var id in ids)
        {
            var document = Read(id);
            Check((string?)document[ConfigurationKeys.BeforeTask] == "StartupSoftwareAndScript"
                  && (string?)document[ConfigurationKeys.AfterTask] == "CloseEmulator"
                  && (string?)document[ConfigurationKeys.SoftwarePath] == @"C:\fixture\game.exe"
                  && (double?)document[ConfigurationKeys.WaitSoftwareTime] == 30.0
                  && (bool?)document[ConfigurationKeys.RememberAdb] == true,
                "migration_uses_daily_profile:" + id);
            Check((string?)document[ConfigurationKeys.EmulatorConfig] == "--only-agent"
                  && (double?)document[ConfigurationKeys.LiveViewRefreshRate] == 10.0,
                "migration_falls_back_to_first_owner:" + id);
            Check(JToken.DeepEquals(document[ConfigurationKeys.AdbDevice], daily[ConfigurationKeys.AdbDevice]),
                "migration_syncs_device:" + id);
        }
        Check((string?)Read(ids[0])["UnknownDaily"] == "keep"
              && (int?)Read(ids[1])["UnknownLabyrinth"]?["keep"] == 1
              && JToken.DeepEquals(Read(ids[2])["UnknownAgent"], new JArray(1, 2))
              && (string?)Read(ids[3])["UnknownAxis"] == "keep", "migration_preserves_unknown_fields");
        var originalBytes = File.ReadAllBytes(FilePath(ids[0]));
        sharedType.GetMethod("MigrateLegacyProfiles", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)!
            .Invoke(null, [instancesDir]);
        Check(File.ReadAllBytes(FilePath(ids[0])).SequenceEqual(originalBytes), "migration_is_idempotent");

        var configs = ids.ToDictionary(id => id, id => new InstanceConfiguration(id));
        var processors = ids.ToDictionary(id => id, id =>
        {
            var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
            typeof(MaaProcessor).GetField("<InstanceId>k__BackingField", Hidden)!.SetValue(processor, id);
            typeof(MaaProcessor).GetField("<InstanceConfiguration>k__BackingField", Hidden)!.SetValue(processor, configs[id]);
            return processor;
        });
        var manager = (MaaProcessorManager)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessorManager));
        typeof(MaaProcessorManager).GetField("_lock", Hidden)!.SetValue(manager, new object());
        typeof(MaaProcessorManager).GetField("_instances", Hidden)!.SetValue(manager, processors);
        typeof(MaaProcessorManager).GetField("_instanceNames", Hidden)!.SetValue(manager, new Dictionary<string, string>());
        typeof(MaaProcessorManager).GetField("_instanceOrder", Hidden)!.SetValue(manager, ids.ToList());
        typeof(MaaProcessorManager).GetField("<Current>k__BackingField", Hidden)!.SetValue(manager, processors[ids[0]]);
        var lazy = (Lazy<MaaProcessorManager>)typeof(MaaProcessorManager).GetField("LazyInstance", Hidden)!.GetValue(null)!;
        typeof(Lazy<MaaProcessorManager>).GetField("_factory", Hidden)!.SetValue(lazy, new Func<MaaProcessorManager>(() => manager));

        sharedType.GetMethod("SetValue", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)!
            .Invoke(null, [ConfigurationKeys.BeforeTask, "StartupScriptOnly"]);
        foreach (var id in ids)
        {
            Check((string?)Read(id)[ConfigurationKeys.BeforeTask] == "StartupScriptOnly", "fanout_before_task:" + id);
            Check(configs[id].GetValue(ConfigurationKeys.BeforeTask, "None") == "StartupScriptOnly", "fanout_memory:" + id);
            Check((string?)Read(id)[ConfigurationKeys.SoftwarePath] == @"C:\fixture\game.exe", "fanout_keeps_other_keys:" + id);
        }

        var device = new JObject { ["Name"] = "shared fixture target", ["AdbSerial"] = "fixture:shared" };
        sharedType.GetMethod("SetValueAndPersist", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)!
            .Invoke(null, [ConfigurationKeys.AdbDevice, device]);
        foreach (var id in ids)
            Check(JToken.DeepEquals(Read(id)[ConfigurationKeys.AdbDevice], device), "fanout_device_persisted:" + id);

        var isShared = sharedType.GetMethod("IsShared", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)!;
        Check((bool)isShared.Invoke(null, [ConfigurationKeys.BeforeTask])!
              && (bool)isShared.Invoke(null, [ConfigurationKeys.AdbDevice])!
              && !(bool)isShared.Invoke(null, [ConfigurationKeys.TaskItems])!, "shared_key_classification");

        Console.WriteLine($"PCR_SHARED_SETTINGS_CHECKS={count}; fixture={root}");
    }
}
