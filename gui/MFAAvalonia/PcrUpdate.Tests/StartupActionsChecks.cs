using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.Threading;
using MaaFramework.Binding;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.Other;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using MFAAvalonia.ViewModels.Windows;
using MFAAvalonia.Views.Windows;
using MFAAvalonia.Views.UserControls.Settings;
using Newtonsoft.Json.Linq;

internal static class StartupActionsChecks
{
    private static bool IsDotnetHost => string.Equals(Path.GetFileNameWithoutExtension(Environment.ProcessPath), "dotnet", StringComparison.OrdinalIgnoreCase);
    private static string AssemblyArgument => IsDotnetHost ? $"\"{typeof(StartupActionsChecks).Assembly.Location}\" " : "";
    private const BindingFlags Hidden = BindingFlags.Instance | BindingFlags.Static | BindingFlags.NonPublic;
    private static readonly Type Startup = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrStartupActions", true)!;
    private static readonly Type Gate = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrProfileRunGate", true)!;
    private static int checks, ownerStarts;

    private static void Require(bool value, string name)
    {
        if (!value) throw new InvalidOperationException("startup_actions:" + name);
        checks++;
    }
    private static void Set(object? target, string name, object? value, Type? type = null) =>
        (type ?? target!.GetType()).GetField(name, Hidden)!.SetValue(target, value);
    private static void New(object target, string name) => Set(target, name,
        Activator.CreateInstance(target.GetType().GetField(name, Hidden)!.FieldType, nonPublic: true));
    private static void Complete(Task task, int timeoutSeconds = 15)
    {
        var timer = Stopwatch.StartNew();
        while (!task.IsCompleted && timer.Elapsed < TimeSpan.FromSeconds(timeoutSeconds))
        {
            Dispatcher.UIThread.RunJobs();
            Thread.Sleep(2);
        }
        Require(task.IsCompleted, "bounded_task_completion");
        task.GetAwaiter().GetResult();
        Dispatcher.UIThread.RunJobs();
    }
    private static Task Start(TaskQueueViewModel vm, Func<CancellationToken, Task>? launch = null) =>
        (Task)Startup.GetMethod("RunAsync", Hidden, null, launch == null
            ? [typeof(TaskQueueViewModel)] : [typeof(TaskQueueViewModel), typeof(Func<CancellationToken, Task>)], null)!
            .Invoke(null, launch == null ? [vm] : [vm, launch])!;

    internal static void Run(string directory, bool restartChild = false, string? repositoryRoot = null)
    {
        // Completion/startup failures now finish through the shared PCR task notice;
        // keep this process headless without real toasts or notification sound.
        using var taskNotice = PlayerLogChecks.SilenceTaskNotice();
        // The labyrinth settings page loads data catalogs from the checkout, exactly like
        // the PcrLabyrinth test projects. Without the source root it can only report a
        // missing Boss catalog, which would mask the start-validation path under test.
        if (repositoryRoot is not null)
        {
            PcrLabyrinthBossCatalog.UseRepositoryRoot(repositoryRoot);
            PcrLabyrinthCharacterCatalog.UseRepositoryRoot(repositoryRoot);
            PcrLabyrinthEventCatalog.UseRepositoryRoot(repositoryRoot);
        }
        Console.OutputEncoding = System.Text.Encoding.UTF8;
        AppBuilder.Configure<Application>().UseWin32().UseSkia().SetupWithoutStarting();
        Application.Current!.RequestedThemeVariant = ThemeVariant.Light;
        Application.Current!.Styles.Add(new Avalonia.Themes.Fluent.FluentTheme());
        Application.Current.Styles.Add(new FluentAvalonia.Styling.FluentAvaloniaTheme());
        Application.Current.Styles.Add(new SukiUI.SukiTheme());
        SynchronizationContext.SetSynchronizationContext(new AvaloniaSynchronizationContext(Dispatcher.UIThread, DispatcherPriority.Normal));
        var root = Path.Combine(directory, "startup-actions");
        Directory.CreateDirectory(Path.Combine(root, "config", "instances"));
        Set(null, "_configDirectory", Path.Combine(root, "config"), typeof(AppPaths));
        Set(null, "_initialized", true, typeof(AppPaths));
        Set(null, "<DataRoot>k__BackingField", root, typeof(AppPaths));
        ConfigurationManager.Current = new MFAConfiguration("Default", "config", new Dictionary<string, object>
            { [PcrSoftwareUpdateService.CheckSetting] = false });
        var manager = (MaaProcessorManager)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessorManager));
        var lazy = (Lazy<MaaProcessorManager>)typeof(MaaProcessorManager).GetField("LazyInstance", Hidden)!.GetValue(null)!;
        Set(lazy, "_factory", new Func<MaaProcessorManager>(() => manager));
        _ = MaaProcessorManager.Instance;
        New(manager, "_lock");
        New(manager, "_instanceNames");
        var cache = (ConcurrentDictionary<Type, Lazy<object>>)typeof(Instances).GetField("ServiceCache", Hidden)!.GetValue(null)!;
        foreach (var type in new[] { typeof(RootViewModel), typeof(VersionUpdateSettingsUserControlModel), typeof(InstanceTabBarViewModel), typeof(GuiSettingsUserControlModel), typeof(PerformanceUserControlModel) })
            cache[type] = new Lazy<object>(() => RuntimeHelpers.GetUninitializedObject(type));
        Set(Instances.GuiSettingsUserControlModel, "_baseTheme", ThemeVariant.Light);
        LanguageHelper.Initialize();
        PcrAlphaOwner.Install(root);
        PcrAlphaOwner.SelectConfiguration = () => { ownerStarts++; return Task.FromResult<string?>(null); };
        var vm = Owner(manager, "pcr-alpha-v1");
        var config = vm.Processor.InstanceConfiguration;
        if (restartChild)
        {
            RootStartsOnce(vm);
            Require(ownerStarts == 1, "restarted_root_reaches_fresh_owner_once");
            Require(config.GetValue(ConfigurationKeys.BeforeTask, "None") == "StartupSoftwareAndScript"
                && config.GetValue(ConfigurationKeys.AfterTask, "None") == "CloseEmulatorAndMFA",
                "restart_keeps_both_actions:" + config.GetValue(ConfigurationKeys.BeforeTask, "") + "/" + config.GetValue(ConfigurationKeys.AfterTask, ""));
            Require(Effects(vm.Processor).SequenceEqual(["emulator", "application"]), "restarted_completion_dispatches_both_effects");
            CheckSettingsView(root);
            Console.WriteLine("RESTART_STARTUP_AND_COMPLETION_ACTIONS=passed");
            return;
        }
        foreach (var action in new[] { "None", "StartupSoftware", "StartupSoftwareAndScript", "StartupScriptOnly" })
        {
            config.SetValue(ConfigurationKeys.BeforeTask, action);
            var launches = 0;
            var before = ownerStarts;
            Complete(Start(vm, _ => { launches++; return Task.CompletedTask; }));
            Require(launches == (action is "StartupSoftware" or "StartupSoftwareAndScript" ? 1 : 0), "launch_selection:" + action);
            Require(ownerStarts - before == (action is "StartupSoftwareAndScript" or "StartupScriptOnly" ? 1 : 0), "owner_selection:" + action + ":" + vm.PcrStartError);
        }
        config.SetValue(ConfigurationKeys.BeforeTask, "StartupSoftwareAndScript");
        var selected = ownerStarts;
        Complete(Start(vm, _ => throw new IOException("synthetic launch failure")));
        Require(ownerStarts == selected && vm.PcrStartError.Contains("synthetic launch failure"), "failed_launch_does_not_start_script");
        var entered = false;
        var stopped = 0;
        var pending = Start(vm, token => { entered = true; return Task.Delay(Timeout.Infinite, token); });
        Require(entered && vm.IsRunning && !vm.CanEditPcrTarget, "launch_wait_is_stoppable_and_locks_target");
        Complete(Start(vm, _ => throw new Exception("duplicate launch")));
        vm.StopTask(() => stopped++);
        Complete(pending);
        Require(ownerStarts == selected && !vm.IsRunning && stopped == 1 && vm.CanEditPcrTarget, "stop_never_hands_off_and_runs_callback");
        Set(null, "UpdatePending", true, Gate);
        try { Complete(Start(vm, _ => throw new Exception("launch during update"))); }
        finally { Set(null, "UpdatePending", false, Gate); }
        Require(ownerStarts == selected, "update_blocks_startup");
        foreach (var action in new[] { "None", "StartupSoftware", "StartupSoftwareAndScript", "StartupScriptOnly" })
        {
            config.SetValue(ConfigurationKeys.BeforeTask, action);
            var savedProfile = File.ReadAllBytes(config.GetConfigFilePath());
            GlobalConfiguration.SetValue("UpdateRestartKeep", "unchanged");
            GlobalConfiguration.SetValue(ConfigurationKeys.NoAutoStart, bool.TrueString);
            Complete(Start(vm, _ => throw new Exception("suppressed launch")));
            Require(ownerStarts == selected && GlobalConfiguration.GetValue(ConfigurationKeys.NoAutoStart, "") == bool.FalseString,
                "restart_suppression_is_consumed_once:" + action);
            Require(File.ReadAllBytes(config.GetConfigFilePath()).SequenceEqual(savedProfile)
                && GlobalConfiguration.GetValue("UpdateRestartKeep", "") == "unchanged", "restart_keeps_saved_actions:" + action);
            var launches = 0;
            Complete(Start(vm, _ => { launches++; return Task.CompletedTask; }));
            Require(launches == (action is "StartupSoftware" or "StartupSoftwareAndScript" ? 1 : 0)
                && ownerStarts - selected == (action is "StartupSoftwareAndScript" or "StartupScriptOnly" ? 1 : 0),
                "next_normal_start_keeps_saved_action:" + action);
            selected = ownerStarts;
        }
        CheckLegacyUpdateRestart(vm, root);
        selected = ownerStarts;
        config.SetValue(ConfigurationKeys.BeforeTask, "invalid-action");
        Complete(Start(vm));
        Require(vm.PcrStartError.Contains("启动后操作无效"), "invalid_saved_action_is_rejected");
        config.SetValue(ConfigurationKeys.BeforeTask, "StartupSoftwareAndScript");
        foreach (var path in new[] { "", Path.Combine(root, "missing-game.exe") })
        {
            config.SetValue(ConfigurationKeys.SoftwarePath, path);
            Complete(Start(vm));
            Require(ownerStarts == selected && vm.PcrStartError.Contains("游戏路径"), "invalid_game_path_never_starts_script");
        }
        CheckAfterActions(vm.Processor);
        CheckShortcut(vm, root);
        var labyrinth = Owner(manager, "pcr-labyrinth-v1");
        labyrinth.Processor.InstanceConfiguration.SetValue(ConfigurationKeys.BeforeTask, "StartupScriptOnly");
        Complete(Start(labyrinth));
        Require(labyrinth.PcrStartError.Contains("游戏玩家 ID") && ownerStarts == selected, "labyrinth_routes_to_its_own_validation");
        CheckLabyrinthCompletion(labyrinth, root);
        vm = Owner(manager, "pcr-alpha-v1");
        config = vm.Processor.InstanceConfiguration;
        var marker = Path.Combine(root, "launches.txt");
        config.SetValue(ConfigurationKeys.BeforeTask, "StartupSoftwareAndScript");
        config.SetValue(ConfigurationKeys.AfterTask, "CloseEmulatorAndMFA");
        config.SetValue(ConfigurationKeys.SoftwarePath, Environment.ProcessPath!);
        config.SetValue(ConfigurationKeys.EmulatorConfig, $"{AssemblyArgument}\"{marker}\" --startup-launch-marker");
        config.SetValue(ConfigurationKeys.WaitSoftwareTime, 0.0);
        for (var restart = 0; restart < 2; restart++)
        {
            var info = new ProcessStartInfo(Environment.ProcessPath!) { UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = root };
            if (IsDotnetHost) info.ArgumentList.Add(typeof(StartupActionsChecks).Assembly.Location);
            info.ArgumentList.Add(directory);
            info.ArgumentList.Add("--startup-restart-fixture");
            if (repositoryRoot is not null) info.ArgumentList.Add(repositoryRoot);
            using var child = Process.Start(info)!;
            var output = child.StandardOutput.ReadToEndAsync();
            var errors = child.StandardError.ReadToEndAsync();
            if (!child.WaitForExit(30000)) { child.Kill(true); throw new TimeoutException("startup_restart_child_timeout"); }
            File.WriteAllText(Path.Combine(root, $"restart-{restart}.log"), output.GetAwaiter().GetResult() + errors.GetAwaiter().GetResult());
            Require(child.ExitCode == 0 && output.Result.Contains("RESTART_STARTUP_AND_COMPLETION_ACTIONS=passed"), "separate_restart_process:" + restart);
            var timer = Stopwatch.StartNew();
            while ((!File.Exists(marker) || File.ReadAllLines(marker).Length < restart + 1) && timer.ElapsedMilliseconds < 5000) Thread.Sleep(10);
            Require(File.Exists(marker) && File.ReadAllLines(marker).Length == restart + 1, "real_software_launch_once_per_process:" + restart);
        }
        Require(PcrAlphaOwner.ControllerCreations == 0 && PcrAlphaOwner.AgentCreations == 0 && PcrAlphaOwner.Grants == 0,
            "no_real_controller_agent_or_grant");
        PlayerLogChecks.Run(directory, id => Owner(manager, id));
        CheckUnreadableGlobalRestart(Owner(manager, "pcr-alpha-v1"));
        CheckUpdateProxySettings(root);
        CheckUpdateAccelerateSettings(root);
        checks += NoticeViewChecks.Run();
        Console.WriteLine($"PCR startup/completion actions checks passed: {checks}; two fresh processes, real harmless launch marker; game inputs=0; OS shutdowns=0");
    }

    private static void CheckUnreadableGlobalRestart(TaskQueueViewModel vm)
    {
        vm.Processor.InstanceConfiguration.SetValue(ConfigurationKeys.BeforeTask, "StartupScriptOnly");
        var before = ownerStarts;
        Complete(Start(vm));
        Require(ownerStarts == ++before, "consumed_receipt_allows_start_before_global_read_failure:"
            + vm.PcrStartError + " " + GlobalConfiguration.LastFileAccessErrorMessage);
        GlobalConfiguration.SetValue(ConfigurationKeys.NoAutoStart, bool.TrueString);
        var saved = File.ReadAllBytes(GlobalConfiguration.ConfigPath);
        using (var locked = new FileStream(GlobalConfiguration.ConfigPath, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            Complete(Start(vm));
        Require(ownerStarts == before && GlobalConfiguration.HasFileAccessError,
            "unreadable_noautostart_never_falls_back_to_autostart");
        Require(File.ReadAllBytes(GlobalConfiguration.ConfigPath).SequenceEqual(saved), "unreadable_noautostart_keeps_global_settings");
    }

    private static void CheckLegacyUpdateRestart(TaskQueueViewModel vm, string root)
    {
        var config = vm.Processor.InstanceConfiguration;
        config.SetValue(ConfigurationKeys.BeforeTask, "StartupScriptOnly");
        var savedProfile = File.ReadAllBytes(config.GetConfigFilePath());
        var manifest = Path.Combine(root, "package-manifest.json");
        File.WriteAllText(manifest, "{\"update\":{\"revision\":74,\"version\":\"synthetic-fixed\"}}");
        var digest = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(manifest))).ToLowerInvariant();
        var maintenance = Path.Combine(root, ".runtime", "player-maintenance");
        var work = Path.Combine(maintenance, "update-" + new string('a', 32));
        var receipt = Path.Combine(work, "verification.json");
        var consumed = Path.Combine(maintenance, "startup-consumed.json");
        var before = ownerStarts;
        Complete(Start(vm));
        Require(ownerStarts == ++before, "new_install_without_receipt_keeps_autostart");
        Directory.CreateDirectory(work);
        var value = new JObject
        {
            ["status"] = "rolled_back", ["version"] = "synthetic-fixed", ["revision"] = 74,
            ["manifest_sha256"] = digest, ["changed_payload_count"] = 1, ["removed_program_files"] = 0,
            ["archive_kind"] = "delta", ["base_revision"] = 73, ["backup_path"] = Path.Combine(work, "before"),
            ["private_state_preserved"] = true, ["gui_started"] = false
        };
        File.WriteAllText(receipt, value.ToString());
        Complete(Start(vm));
        Require(ownerStarts == ++before, "unsuccessful_receipt_does_not_suppress");
        value["status"] = "updated";
        value["manifest_sha256"] = new string('b', 64);
        File.WriteAllText(receipt, value.ToString());
        Complete(Start(vm));
        Require(ownerStarts == ++before, "other_manifest_receipt_does_not_suppress");
        value["manifest_sha256"] = digest;
        File.WriteAllText(receipt, value.ToString());
        Complete(Start(vm));
        Require(ownerStarts == before && File.Exists(consumed), "r73_worker_receipt_suppresses_first_fixed_gui_start");
        Complete(Start(vm));
        Require(ownerStarts == ++before, "consumed_receipt_allows_next_normal_start");
        var repeatedWork = Path.Combine(maintenance, "update-" + new string('d', 32));
        Directory.CreateDirectory(repeatedWork);
        File.WriteAllText(Path.Combine(repeatedWork, "verification.json"), value.ToString());
        Complete(Start(vm));
        Require(ownerStarts == before, "same_manifest_new_update_receipt_suppresses_again");
        Complete(Start(vm));
        Require(ownerStarts == ++before, "all_matching_receipts_consumed_together");
        File.Delete(consumed);
        GlobalConfiguration.SetValue(ConfigurationKeys.NoAutoStart, bool.TrueString);
        Complete(Start(vm));
        Require(ownerStarts == before && GlobalConfiguration.GetValue(ConfigurationKeys.NoAutoStart, "") == bool.FalseString,
            "receipt_and_noautostart_consumed_together");
        Complete(Start(vm));
        Require(ownerStarts == ++before, "combined_markers_do_not_suppress_twice");
        File.Delete(consumed);
        using (var locked = new FileStream(receipt, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            Complete(Start(vm));
        Require(ownerStarts == before && !File.Exists(consumed), "unreadable_update_receipt_never_starts_tasks");
        File.WriteAllText(consumed, new JObject { ["manifest_sha256"] = new string('c', 64) }.ToString());
        using (var locked = new FileStream(consumed, FileMode.Open, FileAccess.Read, FileShare.Read))
            Complete(Start(vm));
        Require(ownerStarts == before, "failed_consumption_write_never_starts_tasks");
        File.Delete(consumed);
        Complete(Start(vm));
        Require(ownerStarts == before && File.Exists(consumed), "repaired_receipt_consumption_remains_one_time");
        Complete(Start(vm));
        Require(ownerStarts == ++before && File.ReadAllBytes(config.GetConfigFilePath()).SequenceEqual(savedProfile),
            "legacy_update_suppression_keeps_profile_and_recovers_autostart");
    }

    private static void CheckShortcut(TaskQueueViewModel vm, string root)
    {
        var work = Path.Combine(root, "中文 启动目录\U0001F600"); Directory.CreateDirectory(work);
        var shortcutPath = Path.Combine(root, "带 参数\U0001F600.lnk");
        var marker = Path.Combine(work, "shortcut-marker.txt");
        var arguments = $"{AssemblyArgument}\"{marker}\" --startup-launch-marker";
        var link = Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046"))!)!;
        try
        {
            var contract = typeof(MaaProcessor).GetNestedType("IShellLinkW", BindingFlags.NonPublic)!;
            contract.GetMethod("SetPath")!.Invoke(link, [Environment.ProcessPath!]);
            contract.GetMethod("SetArguments")!.Invoke(link, [arguments]);
            contract.GetMethod("SetWorkingDirectory")!.Invoke(link, [work]);
            ((System.Runtime.InteropServices.ComTypes.IPersistFile)link).Save(shortcutPath, true);
        }
        finally { System.Runtime.InteropServices.Marshal.FinalReleaseComObject(link); }
        var resolved = typeof(MaaProcessor).GetMethod("ResolveShortcut", Hidden)!.Invoke(null, [shortcutPath]);
        Require(resolved is ValueTuple<string,string,string> target
            && string.Equals(target.Item1, Environment.ProcessPath, StringComparison.OrdinalIgnoreCase)
            && target.Item2 == arguments && target.Item3 == work, "unicode_shortcut_target_arguments_working_directory");
        var config = vm.Processor.InstanceConfiguration;
        config.SetValue(ConfigurationKeys.SoftwarePath, shortcutPath);
        config.SetValue(ConfigurationKeys.EmulatorConfig, "");
        config.SetValue(ConfigurationKeys.WaitSoftwareTime, 0.0);
        Complete(vm.Processor.StartSoftware());
        var timer = Stopwatch.StartNew();
        while (!File.Exists(marker) && timer.ElapsedMilliseconds < 5000) Thread.Sleep(10);
        Require(File.Exists(marker), "shortcut_keeps_its_arguments");
        var child = (Process)typeof(MaaProcessor).GetField("_softwareProcess", Hidden)!.GetValue(null)!;
        Require(child.WaitForExit(5000) && child.ExitCode == 0, "shortcut_helper_exits_cleanly");
        var explicitMarker = Path.Combine(work, "explicit.txt");
        config.SetValue(ConfigurationKeys.EmulatorConfig, $"{AssemblyArgument}\"{explicitMarker}\" --startup-launch-marker");
        Complete(vm.Processor.StartSoftware());
        child = (Process)typeof(MaaProcessor).GetField("_softwareProcess", Hidden)!.GetValue(null)!;
        Require(child.WaitForExit(5000) && child.ExitCode == 0 && File.Exists(explicitMarker)
            && File.ReadAllLines(marker).Length == 1, "explicit_arguments_override_shortcut");
        using var cancelled = new CancellationTokenSource(); cancelled.Cancel();
        try { Complete(vm.Processor.StartSoftware(cancelled.Token)); throw new Exception("cancelled_shortcut_started"); }
        catch (OperationCanceledException) { checks++; }
        Require(File.ReadAllLines(explicitMarker).Length == 1, "cancelled_shortcut_does_not_launch");
    }

    private static TaskQueueViewModel Owner(MaaProcessorManager manager, string id)
    {
        var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
        var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        Set(processor, "<InstanceId>k__BackingField", id);
        Set(processor, "<InstanceConfiguration>k__BackingField", new InstanceConfiguration(id));
        New(processor, "<Config>k__BackingField");
        New(processor, "<LogItemViewModels>k__BackingField");
        New(processor, "<TaskQueue>k__BackingField");
        Set(vm, "_processorField", processor);
        var adbPath = Path.Combine(AppPaths.DataRoot, "adb.exe");
        File.WriteAllText(adbPath, "OFFLINE FIXTURE - MUST NEVER EXECUTE");
        Set(vm, "_currentController", MaaControllerTypes.Adb);
        Set(vm, "_currentDevice", new AdbDeviceInfo("synthetic startup target", adbPath, "127.0.0.1:16384",
            AdbScreencapMethods.Encode, AdbInputMethods.None, "{}"));
        New(vm, "_pcrDiscovery");
        New(vm, "_currentResources");
        var nodes = new Dictionary<string, JToken> { ["PCRAlphaEntry"] = new JObject { ["custom_action_param"] = new JObject { ["selection_mode"] = "pi_nodes_v1" } } };
        foreach (var name in new[] { "Schedule", "Event", "Abyss", "Deep", "Rewards", "VeryHard", "Hard", "Normal", "RewardsFinal" })
            nodes["PCRAlphaSelect" + name] = new JObject { ["attach"] = new JObject { ["selected"] = name == "Rewards" } };
        var item = (DragItemViewModel)RuntimeHelpers.GetUninitializedObject(typeof(DragItemViewModel));
        Set(item, "_interfaceItem", new MaaInterface.MaaInterfaceTask { Name = "PCRAlpha", Entry = "PCRAlphaEntry", PipelineOverride = nodes,
            Option = [new MaaInterface.MaaInterfaceSelectOption { Name = "AlphaModules", SelectedCases = ["rewards"] }] });
        Set(vm, "_taskItemViewModels", new ObservableCollection<DragItemViewModel> { item });
        Set(manager, "_instances", new Dictionary<string, MaaProcessor> { [id] = processor });
        Set(manager, "_viewModels", new Dictionary<string, TaskQueueViewModel> { [id] = vm });
        Set(manager, "_instanceOrder", new List<string> { id });
        Set(manager, "<Current>k__BackingField", processor);
        var tab = (InstanceTabViewModel)RuntimeHelpers.GetUninitializedObject(typeof(InstanceTabViewModel));
        Set(tab, "<InstanceId>k__BackingField", id);
        typeof(InstanceTabViewModel).GetField("Processor")!.SetValue(tab, processor);
        Set(Instances.InstanceTabBarViewModel, "_activeTab", tab);
        return vm;
    }

    private static void RootStartsOnce(TaskQueueViewModel vm)
    {
        var root = (RootView)RuntimeHelpers.GetUninitializedObject(typeof(RootView));
        var loaded = typeof(RootView).GetMethod("InitializeAfterLoadedAsync", Hidden)!;
        Complete((Task)loaded.Invoke(root, null)!);
        Complete((Task)loaded.Invoke(root, null)!);
        Require(!vm.IsRunning, "startup_returns_to_idle_after_inert_owner");
    }

    private static List<string> Effects(MaaProcessor processor)
    {
        var effects = new List<string>();
        typeof(MaaProcessor).GetMethod("HandleAfterTaskOperation", Hidden)!.Invoke(processor,
            new object[] { (Action)(() => effects.Add("application")), (Action)(() => effects.Add("emulator")),
                (Action)(() => effects.Add("shutdown")), (Action)(() => effects.Add("restart-application")), (Action)(() => effects.Add("restart-system")) });
        return effects;
    }

    private static void CheckSettingsView(string root)
    {
        var model = new StartSettingsUserControlModel();
        var saveFailures = new List<string>();
        var profile = ConfigurationManager.CurrentInstance;
        profile.PersistenceFailed += saveFailures.Add;
        void CheckRestored(string stage)
        {
            var reopened = new InstanceConfiguration("pcr-alpha-v1");
            var before = reopened.GetValue(ConfigurationKeys.BeforeTask, "");
            var after = reopened.GetValue(ConfigurationKeys.AfterTask, "");
            Require(before == "StartupSoftwareAndScript" && after == "CloseEmulatorAndMFA" && saveFailures.Count == 0,
                $"restored_startup_settings_{stage}: disk={before}/{after}, view={model.BeforeTask}/{model.AfterTask}, errors={string.Join(" | ", saveFailures)}");
        }
        var cache = (ConcurrentDictionary<Type, Lazy<object>>)typeof(Instances).GetField("ServiceCache", Hidden)!.GetValue(null)!;
        cache[typeof(StartSettingsUserControlModel)] = new Lazy<object>(() => model);
        var view = new StartSettingsUserControl { Background = Brushes.White };
        var window = new Window { Content = view, Width = 960, Height = 720, ShowActivated = false,
            ShowInTaskbar = false, Position = new PixelPoint(-12000, -12000) };
        try
        {
            window.Show();
            Dispatcher.UIThread.RunJobs();
            var boxes = view.GetLogicalDescendants().OfType<ComboBox>().Take(2).ToArray();
            Require(boxes.Length == 2 && (string?)boxes[0].SelectedValue == "StartupSoftwareAndScript"
                && (string?)boxes[1].SelectedValue == "CloseEmulatorAndMFA", "restarted_real_settings_controls_show_saved_actions");
            Require(view.GetLogicalDescendants().OfType<TextBlock>().Any(text => text.Text == "启动游戏后等待（秒）"),
                "startup_wait_label_matches_owner_connection_order");
            boxes[0].SetCurrentValue(ComboBox.SelectedValueProperty, "StartupScriptOnly");
            boxes[1].SetCurrentValue(ComboBox.SelectedValueProperty, "None");
            Dispatcher.UIThread.RunJobs();
            var edited = new InstanceConfiguration("pcr-alpha-v1");
            Require(edited.GetValue(ConfigurationKeys.BeforeTask, "None") == "StartupScriptOnly"
                && edited.GetValue(ConfigurationKeys.AfterTask, "None") == "None", "real_settings_control_edits_are_persisted");
            boxes[0].SetCurrentValue(ComboBox.SelectedValueProperty, "StartupSoftwareAndScript");
            // A short-lived independent reader must not leave the control and the next launch out of sync.
            using (var held = new FileStream(profile.GetConfigFilePath(), FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                var release = Task.Delay(50).ContinueWith(_ => held.Dispose(), TaskScheduler.Default);
                boxes[1].SetCurrentValue(ComboBox.SelectedValueProperty, "CloseEmulatorAndMFA");
                release.GetAwaiter().GetResult();
            }
            Dispatcher.UIThread.RunJobs();
            CheckRestored("edited");
            using var frame = new RenderTargetBitmap(new PixelSize(960, 720));
            frame.Render(view);
            frame.Save(Path.Combine(root, "restarted-start-settings.png"));
        }
        finally { window.Close(); Dispatcher.UIThread.RunJobs(); profile.PersistenceFailed -= saveFailures.Add; }
        CheckRestored("closed");
    }

    private static void CheckUpdateProxySettings(string root)
    {
        var view = new VersionUpdateSettingsUserControl { Background = Brushes.White };
        var window = new Window { Content = view, Width = 720, Height = 840, ShowActivated = false,
            ShowInTaskbar = false, Position = new PixelPoint(-12000, -12000) };
        try
        {
            window.Show();
            Dispatcher.UIThread.RunJobs();
            // The settings page now holds two combo boxes and a multi-line text box;
            // select the update controls by x:Name instead of type-unique lookups.
            var proxyModeControl = view.FindControl<ComboBox>("UpdateProxyModeBox");
            var proxyAddressControl = view.FindControl<TextBox>("UpdateProxyAddressBox");
            var accelerateModeControl = view.FindControl<ComboBox>("AccelerateModeBox");
            var acceleratePrefixesControl = view.FindControl<TextBox>("AcceleratePrefixesBox");
            var accelerateErrorControl = view.FindControl<TextBlock>("AcceleratePrefixErrorText");
            var acceleratePreferredControl = view.FindControl<TextBlock>("AcceleratePreferredText");
            Require(proxyModeControl is not null && proxyAddressControl is not null
                && accelerateModeControl is not null && acceleratePrefixesControl is not null
                && accelerateErrorControl is not null && acceleratePreferredControl is not null,
                "update_settings_controls_are_addressed_by_name");
            Require(!ReferenceEquals(proxyModeControl, accelerateModeControl)
                && !ReferenceEquals(proxyAddressControl, acceleratePrefixesControl),
                "update_settings_have_second_combo_and_multiline_box");
            var mode = proxyModeControl!;
            var address = proxyAddressControl!;
            Require(mode.ItemCount == 3
                && (VersionUpdateSettingsUserControlModel.UpdateProxyMode?)mode.SelectedValue
                == VersionUpdateSettingsUserControlModel.UpdateProxyMode.FollowSystem,
                "update_proxy_defaults_to_follow_system");
            Require(!address.IsEnabled, "follow_system_disables_custom_address");
            var config = ConfigurationManager.Current;
            var previousAddress = config.GetValue(ConfigurationKeys.ProxyAddress, string.Empty);
            var previousType = config.GetValue(ConfigurationKeys.ProxyType, "Http");
            var modelType = typeof(VersionUpdateSettingsUserControlModel);
            var loadMode = modelType.GetMethod("LoadProxyMode", Hidden)!;
            var loadAddress = modelType.GetMethod("LoadUpdateProxyAddress", Hidden)!;
            config.SetValue(ConfigurationKeys.ProxyAddress, "127.0.0.1:38901");
            config.SetValue(ConfigurationKeys.ProxyType, "Http");
            Require(loadMode.Invoke(null, null)?.ToString() == "Custom"
                && (string?)loadAddress.Invoke(null, null) == "127.0.0.1:38901", "legacy_http_proxy_is_preserved");
            config.SetValue(ConfigurationKeys.ProxyType, "Socks5");
            Require((string?)loadAddress.Invoke(null, null) == "socks5://127.0.0.1:38901", "legacy_socks_scheme_is_visible");
            config.SetValue(ConfigurationKeys.ProxyType, previousType);
            config.SetValue(ConfigurationKeys.ProxyAddress, previousAddress);
            mode.SetCurrentValue(ComboBox.SelectedValueProperty, VersionUpdateSettingsUserControlModel.UpdateProxyMode.Custom);
            Dispatcher.UIThread.RunJobs();
            Require(address.IsEnabled
                && ConfigurationManager.Current.GetValue(ConfigurationKeys.UpdateProxyMode, string.Empty)
                == nameof(VersionUpdateSettingsUserControlModel.UpdateProxyMode.Custom),
                "custom_proxy_enables_address_and_saves_mode");
            var model = (VersionUpdateSettingsUserControlModel)view.DataContext!;
            model.UpdateProxyAddress = "127.0.0.1:38124";
            Dispatcher.UIThread.RunJobs();
            Require(address.Text == model.UpdateProxyAddress
                && ConfigurationManager.Current.GetValue(ConfigurationKeys.UpdateProxyAddress, string.Empty) == address.Text
                && ConfigurationManager.Current.GetValue(ConfigurationKeys.ProxyAddress, string.Empty) == previousAddress,
                "update_proxy_address_is_private_to_updates");
            mode.SetCurrentValue(ComboBox.SelectedValueProperty, VersionUpdateSettingsUserControlModel.UpdateProxyMode.None);
            Dispatcher.UIThread.RunJobs();
            Require(!address.IsEnabled
                && ConfigurationManager.Current.GetValue(ConfigurationKeys.UpdateProxyMode, string.Empty)
                == nameof(VersionUpdateSettingsUserControlModel.UpdateProxyMode.None),
                "no_proxy_disables_custom_address_and_saves_mode");
            mode.SetCurrentValue(ComboBox.SelectedValueProperty, VersionUpdateSettingsUserControlModel.UpdateProxyMode.FollowSystem);
            Dispatcher.UIThread.RunJobs();
            using var frame = new RenderTargetBitmap(new PixelSize(720, 840));
            frame.Render(view);
            frame.Save(Path.Combine(root, "update-proxy-settings.png"));
        }
        finally { window.Close(); Dispatcher.UIThread.RunJobs(); }
    }

    private static void CheckUpdateAccelerateSettings(string root)
    {
        var config = ConfigurationManager.Current;
        var previousMode = config.GetValue(ConfigurationKeys.UpdateAccelerateMode, string.Empty);
        var previousPrefixes = config.GetValue(ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty);
        try
        {
            config.SetValue(ConfigurationKeys.UpdateAccelerateMode, string.Empty);
            config.SetValue(ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty);
            var modelType = typeof(VersionUpdateSettingsUserControlModel);
            var loadMode = modelType.GetMethod("LoadAccelerateMode", Hidden)!;
            var loadPrefixes = modelType.GetMethod("LoadAcceleratePrefixes", Hidden)!;
            var loadNormalized = modelType.GetMethod("LoadNormalizedAcceleratePrefixes", Hidden)!;
            Require(loadMode.Invoke(null, null)?.ToString() == "Auto",
                "accelerate_mode_defaults_to_auto");
            Require((string?)loadPrefixes.Invoke(null, null) == string.Empty
                && (string?)loadNormalized.Invoke(null, null) == string.Empty,
                "accelerate_prefixes_default_to_empty");
            // The shared test model is created uninitialized; seed the fields the
            // real constructor initializes from the same loaders before binding.
            var model = Instances.VersionUpdateSettingsUserControlModel;
            model.AccelerateMode = VersionUpdateSettingsUserControlModel.UpdateAccelerateMode.Auto;
            model.AcceleratePrefixesInput = string.Empty;
            model.AcceleratePrefixes = string.Empty;
            model.AcceleratePrefixError = string.Empty;
            model.AcceleratePreferred = PcrSoftwareUpdateService.PreferredAccelerateLabel(
                Path.Combine(root, "accelerate-player"));
            config.SetValue(ConfigurationKeys.UpdateAccelerateMode, string.Empty);
            config.SetValue(ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty);
            var view = new VersionUpdateSettingsUserControl { Background = Brushes.White };
            var window = new Window { Content = view, Width = 720, Height = 1100, ShowActivated = false,
                ShowInTaskbar = false, Position = new PixelPoint(-12000, -12000) };
            try
            {
                window.Show();
                Dispatcher.UIThread.RunJobs();
                var modeControl = view.FindControl<ComboBox>("AccelerateModeBox");
                var prefixesControl = view.FindControl<TextBox>("AcceleratePrefixesBox");
                var errorControl = view.FindControl<TextBlock>("AcceleratePrefixErrorText");
                var preferredControl = view.FindControl<TextBlock>("AcceleratePreferredText");
                Require(modeControl is not null && prefixesControl is not null
                    && errorControl is not null && preferredControl is not null,
                    "accelerate_controls_are_addressed_by_name");
                var mode = modeControl!;
                var prefixes = prefixesControl!;
                var error = errorControl!;
                var preferred = preferredControl!;
                Require(mode.ItemCount == 3
                    && (VersionUpdateSettingsUserControlModel.UpdateAccelerateMode?)mode.SelectedValue
                    == VersionUpdateSettingsUserControlModel.UpdateAccelerateMode.Auto,
                    "accelerate_view_defaults_to_auto");
                Require(prefixes.Text == string.Empty && !error.IsVisible && preferred.Text == "无",
                    "accelerate_view_starts_empty_with_no_preferred_site");
                foreach (var (name, expected) in new[] {
                    ("Always", "Always"), ("Never", "Never"), ("Auto", "Auto") })
                {
                    mode.SetCurrentValue(ComboBox.SelectedValueProperty,
                        Enum.Parse<VersionUpdateSettingsUserControlModel.UpdateAccelerateMode>(name));
                    Dispatcher.UIThread.RunJobs();
                    Require(ConfigurationManager.Current.GetValue(
                        ConfigurationKeys.UpdateAccelerateMode, string.Empty) == expected,
                        "accelerate_mode_is_saved:" + name);
                }
                const string valid = "https://mirror.example/\nhttps://mirror.example/gh/";
                prefixes.SetCurrentValue(TextBox.TextProperty,
                    "  https://mirror.example/  \r\n\r\n  https://mirror.example/gh/  ");
                Dispatcher.UIThread.RunJobs();
                Require(!error.IsVisible && model.AcceleratePrefixError == string.Empty
                    && model.AcceleratePrefixes == valid
                    && ConfigurationManager.Current.GetValue(
                        ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty) == valid,
                    "valid_accelerate_prefixes_are_normalized_and_saved");
                prefixes.SetCurrentValue(TextBox.TextProperty,
                    "https://mirror.example/\nhttp://bad.example/");
                Dispatcher.UIThread.RunJobs();
                Require(error.IsVisible && error.Text is { } message && message.Contains("第 2 行")
                    && model.AcceleratePrefixError.Contains("第 2 行"),
                    "invalid_accelerate_prefix_draft_reports_line_number");
                Require(model.AcceleratePrefixes == valid
                    && ConfigurationManager.Current.GetValue(
                        ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty) == valid,
                    "invalid_accelerate_prefix_draft_is_not_saved");
                prefixes.SetCurrentValue(TextBox.TextProperty, "  \r\n ");
                Dispatcher.UIThread.RunJobs();
                Require(!error.IsVisible && model.AcceleratePrefixes == string.Empty
                    && ConfigurationManager.Current.GetValue(
                        ConfigurationKeys.UpdateAcceleratePrefixes, string.Empty) == string.Empty,
                    "cleared_accelerate_prefixes_are_saved_empty");
                model.AcceleratePreferred = "https://gh-proxy.com/";
                Dispatcher.UIThread.RunJobs();
                Require(preferred.Text == "https://gh-proxy.com/",
                    "preferred_accelerate_site_is_displayed");
                using var frame = new RenderTargetBitmap(new PixelSize(720, 1100));
                frame.Render(view);
                frame.Save(Path.Combine(root, "update-accelerate-settings.png"));
            }
            finally { window.Close(); Dispatcher.UIThread.RunJobs(); }
        }
        finally
        {
            config.SetValue(ConfigurationKeys.UpdateAccelerateMode, previousMode);
            config.SetValue(ConfigurationKeys.UpdateAcceleratePrefixes, previousPrefixes);
        }
    }

    private static void CheckLabyrinthCompletion(TaskQueueViewModel vm, string root)
    {
        var setup = new ProcessStartInfo(Environment.GetEnvironmentVariable("PCR_STARTUP_TEST_PYTHON") ?? "python")
            { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true };
        foreach (var arg in new[] { "-m", "venv", "--without-pip", Path.Combine(root, ".venv") }) setup.ArgumentList.Add(arg);
        using (var python = Process.Start(setup)!)
        {
            var errors = python.StandardError.ReadToEndAsync();
            if (!python.WaitForExit(30000)) { python.Kill(true); throw new TimeoutException("fixture_venv_timeout"); }
            Require(python.ExitCode == 0, "fixture_python:" + errors.GetAwaiter().GetResult());
        }
        var script = Path.Combine(root, "scripts", "start-labyrinth-owned-agent.py");
        Directory.CreateDirectory(Path.GetDirectoryName(script)!);
        vm.LabyrinthSettings.ExpectedPlayerId = "987654321";
        vm.LabyrinthSettings.Username = "synthetic-startup-user";
        vm.LabyrinthSettings.Password = "synthetic-startup-password";
        vm.Processor.InstanceConfiguration.SetValue(ConfigurationKeys.AfterTask, "CloseEmulator");
        Set(vm, "_currentController", MaaControllerTypes.Win32);
        using var noCommands = new CancellationTokenSource();
        noCommands.Cancel();
        Set(vm.Processor, "_commandThreadCts", noCommands);
        var processField = typeof(MaaProcessor).GetField("_softwareProcess", Hidden)!;
        var previous = processField.GetValue(null);
        try
        {
            foreach (var outcome in new[] { "complete", "legacy_idle_confirmed", "stopped", "defeated", "malformed", "missing-outcome", "worker-no-result", "cancelled", "controller_connection_failed" })
            {
                var cpuOnly = outcome is "complete" or "worker-no-result";
                Instances.PerformanceUserControlModel.GpuOption = cpuOnly
                    ? PerformanceUserControlModel.GpuDeviceOption.CPU : PerformanceUserControlModel.GpuDeviceOption.Auto;
                var readRequest = "import sys,json\nassert json.loads(sys.stdin.readline())['cpu_only'] is "
                    + (cpuOnly ? "True" : "False") + "\n";
                var connectionProgress = outcome is "complete" or "worker-no-result" or "controller_connection_failed"
                    ? "print(json.dumps({'kind':'progress','stage':'connecting'}),flush=True)\n" : "";
                if (outcome == "complete")
                    connectionProgress = "import time\n"
                        + "for stage in ('dependencies','ledger','adapters','animation_probe','animation_apply','local_cache','resources','connecting','ocr_warmup'):\n"
                        + "    print(json.dumps({'kind':'progress','stage':stage}),flush=True)\n"
                        + "    if stage=='ledger': time.sleep(.25)\n";
                File.WriteAllText(script, readRequest + connectionProgress + (outcome == "cancelled" ? "json.loads(sys.stdin.readline())\n" :
                    outcome == "worker-no-result" ? "import os,time\nprint(json.dumps({'kind':'progress','stage':'ocr_warmup'}),flush=True)\nos.close(1)\nos.close(2)\ntime.sleep(.25)\nsys.exit(37)\n" :
                    "print(" +
                    System.Text.Json.JsonSerializer.Serialize(outcome == "malformed" ? "invalid-json" :
                        outcome == "missing-outcome" ? "{\"kind\":\"result\"}" :
                        new JObject { ["kind"] = "result", ["outcome"] = outcome, ["batch_complete"] = outcome == "complete" }.ToString(Newtonsoft.Json.Formatting.None)) + ",flush=True)\n"));
                var info = new ProcessStartInfo(Environment.ProcessPath!) { UseShellExecute = false, CreateNoWindow = true };
                if (IsDotnetHost) info.ArgumentList.Add(typeof(StartupActionsChecks).Assembly.Location);
                foreach (var arg in new[] { Path.Combine(root, "held-helper.txt"), "--startup-hold-marker" })
                    info.ArgumentList.Add(arg);
                using var helper = Process.Start(info)!;
                processField.SetValue(null, helper);
                var connections = new List<(bool Device, bool Preview)>();
                void ObserveConnection(object? sender, PropertyChangedEventArgs args)
                {
                    if (args.PropertyName == nameof(TaskQueueViewModel.IsDeviceConnected))
                        connections.Add((vm.IsDeviceConnected, vm.IsConnected));
                }
                vm.PropertyChanged += ObserveConnection;
                try
                {
                    var notices = new List<(string Kind, string Title, string Body, int Duration)>();
                    using var noticeCapture = PlayerLogChecks.CaptureTaskNotice(
                        (kind, title, body, duration) => notices.Add((kind, title, body, duration)));
                    var request = (Task)typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrLabyrinthOwner", true)!
                        .GetMethod("RequestStartAsync", Hidden)!.Invoke(null, [vm])!;
                    if (outcome == "cancelled") vm.StopTask();
                    Complete(request);
                    var (expectedKind, expectedTitle) = outcome switch
                    {
                        "complete" or "legacy_idle_confirmed" => ("success", "黎明界 · 任务完成"),
                        "stopped" or "cancelled" => ("info", "黎明界 · 任务已停止"),
                        _ => ("error", "黎明界 · 任务异常中断")
                    };
                    Require(notices.Count == 1 && notices[0].Kind == expectedKind && notices[0].Title == expectedTitle,
                        "labyrinth_notice_kind_title:" + outcome + ":"
                        + (notices.Count == 0 ? "none" : notices[0].Kind + "/" + notices[0].Title));
                    if (outcome == "complete")
                        Require(notices[0].Body.StartsWith("目标次数已全部完成。", StringComparison.Ordinal),
                            "labyrinth_complete_notice_body:" + notices[0].Body);
                    if (outcome == "legacy_idle_confirmed")
                        Require(notices[0].Body == "旧局核对结束。", "labyrinth_legacy_notice_body:" + notices[0].Body);
                    if (outcome == "complete") PlayerLogChecks.CheckLabyrinthStartupExport(vm, root, "complete");
                    if (outcome == "worker-no-result") PlayerLogChecks.CheckMissingResult(vm);
                    if (outcome is "complete" or "legacy_idle_confirmed" or "defeated" or "controller_connection_failed")
                        Require(helper.WaitForExit(3000), "labyrinth_completion_closes_only_owned_helper:" + outcome + ":" + vm.LabyrinthSettings.Status);
                    else Require(!helper.HasExited, "labyrinth_stop_or_invalid_result_keeps_helper:" + outcome);
                    Require(!vm.IsRunning && vm.CanEditPcrTarget, "labyrinth_cleanup_finishes_before_after_action:" + outcome);
                    if (outcome is "complete" or "worker-no-result")
                        Require(connections.SequenceEqual(new[] { (true, false), (false, false) }),
                            "labyrinth_connected_without_preview_until_worker_exits:" + outcome);
                    if (outcome == "controller_connection_failed")
                        Require(connections.Count == 0 && !vm.IsDeviceConnected
                            && vm.LabyrinthSettings.Status.Contains("连接所选设备失败或超时"),
                            "labyrinth_connection_failure_never_reports_connected");
                }
                finally
                {
                    vm.PropertyChanged -= ObserveConnection;
                    if (!helper.HasExited) { helper.Kill(true); helper.WaitForExit(3000); }
                }
            }
            CheckLabyrinthStartupInterrupt(vm, root, script, timedOut: false);
            CheckLabyrinthStartupInterrupt(vm, root, script, timedOut: true);
            CheckWarmupFallback(vm, root, script);
            // Reproduce a database log arriving while the human captcha layer is open.
            var overlay = new PcrCaptchaOverlay { IsVisible = true };
            var host = typeof(PcrCaptchaOverlay).Assembly.GetType("MFAAvalonia.Pcr.PcrCaptchaHost", true)!;
            host.GetMethod("Attach", Hidden)!.Invoke(null, [overlay]);
            File.WriteAllText(script, "import sys,json\njson.loads(sys.stdin.readline())\n"
                + "print(json.dumps({'kind':'log','text':'游戏数据库已更新，下次任务将使用新数据。'}),flush=True)\n"
                + "print(json.dumps({'kind':'control','state':'paused'}),flush=True)\n"
                + "sys.stdin.readline()\n");
            var pending = (Task)typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrLabyrinthOwner", true)!
                .GetMethod("RequestStartAsync", Hidden)!.Invoke(null, [vm])!;
            try
            {
                var timer = Stopwatch.StartNew();
                while (!vm.LabyrinthSettings.IsPaused && !pending.IsCompleted && timer.Elapsed < TimeSpan.FromSeconds(15))
                {
                    Dispatcher.UIThread.RunJobs();
                    Thread.Sleep(2);
                }
                Require(vm.LabyrinthSettings.IsPaused, "captcha_fixture_background_messages_received");
                Require(overlay.IsVisible, "background_log_and_pause_keep_captcha_visible");
            }
            finally
            {
                vm.StopTask();
                Complete(pending);
                host.GetMethod("Detach", Hidden)!.Invoke(null, [overlay]);
            }
            Require(!overlay.IsVisible && !vm.IsRunning, "stopping_owner_closes_captcha");
        }
        finally { processField.SetValue(null, previous); }
    }

    private static void CheckLabyrinthStartupInterrupt(TaskQueueViewModel vm, string root, string script, bool timedOut)
    {
        var notices = new List<(string Kind, string Title, string Body, int Duration)>();
        using var noticeCapture = PlayerLogChecks.CaptureTaskNotice(
            (kind, title, body, duration) => notices.Add((kind, title, body, duration)));
        var marker = Path.Combine(root, $"animation-probe-{(timedOut ? "timeout" : "stop")}-{Guid.NewGuid():N}.txt");
        File.WriteAllText(script, $$"""
            import json, pathlib, sys
            json.loads(sys.stdin.readline())
            print(json.dumps({'kind':'progress','stage':'animation_probe'}), flush=True)
            if json.loads(sys.stdin.readline()) == {'kind':'stop'}:
                pathlib.Path({{System.Text.Json.JsonSerializer.Serialize(marker)}}).write_text('stopped')
            """);
        var pending = (Task)typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrLabyrinthOwner", true)!
            .GetMethod("RequestStartAsync", Hidden)!.Invoke(null, [vm])!;
        try
        {
            var timer = Stopwatch.StartNew();
            while (!pending.IsCompleted && !vm.LabyrinthSettings.Progress.Contains("检查角色加入动画设置")
                && timer.Elapsed < TimeSpan.FromSeconds(15))
            {
                Dispatcher.UIThread.RunJobs();
                Thread.Sleep(2);
            }
            Require(vm.IsRunning && !vm.CanEditPcrTarget && vm.LabyrinthSettings.Progress.Contains("检查角色加入动画设置"),
                "animation_probe_in_progress");
            if (!timedOut) vm.StopTask();
            // Exercise the real GUI watchdog and child shutdown on a silent probe.
            Complete(pending, timedOut ? 65 : 15);
        }
        finally
        {
            if (!pending.IsCompleted) { vm.StopTask(); Complete(pending); }
        }
        Require(File.ReadAllText(marker) == "stopped" && !vm.IsRunning && vm.CanEditPcrTarget,
            "animation_probe_worker_stopped_and_target_released");
        Require(notices.Count == 1 && notices[0].Kind == (timedOut ? "warn" : "info")
            && notices[0].Title == (timedOut ? "黎明界 · 未能开始" : "黎明界 · 任务已停止"),
            "labyrinth_interrupt_notice:" + (timedOut ? "timeout" : "stop") + ":"
            + (notices.Count == 0 ? "none" : notices[0].Kind + "/" + notices[0].Title));
        if (timedOut)
            Require(notices[0].Body.Contains("等待超时，本次已停止。"), "labyrinth_startup_timeout_notice_body:" + notices[0].Body);
        PlayerLogChecks.CheckLabyrinthStartupExport(vm, root, timedOut ? "startup_timeout" : "stopped");
    }

    private static void CheckWarmupFallback(TaskQueueViewModel vm, string root, string script)
    {
        foreach (var (scenario, stage, initialCpu, webgpu, secondFailure, code, expected) in new[] {
            ("fallback", "ocr_warmup", false, false, false, 0xC0000005u, "auto,cpu"),
            ("both-fail", "ocr_warmup", false, false, true, 0xC0000005u, "auto,cpu"),
            ("cpu-only", "ocr_warmup", true, false, true, 0xC0000005u, "cpu"),
            ("other-code", "ocr_warmup", false, false, true, 37u, "auto"),
            ("post-login", "authenticating", false, false, true, 0xC0000005u, "auto"),
            ("webgpu-crash", "ocr_warmup", true, true, false, 0xC0000005u, "webgpu,cpu"),
            ("webgpu-load-failure", "resources", false, true, false, 0u, "webgpu,cpu"),
            ("webgpu-post-login", "authenticating", false, true, true, 0xC0000005u, "webgpu") })
        {
            var gpu=initialCpu ? PerformanceUserControlModel.GpuDeviceOption.CPU : PerformanceUserControlModel.GpuDeviceOption.Auto;
            Instances.PerformanceUserControlModel.GpuOption=gpu;
            Instances.PerformanceUserControlModel.UseWebGpu=webgpu;
            var marker=Path.Combine(root, scenario+"-attempts.txt");
            File.WriteAllText(script, $$"""
                import ctypes, json, sys
                request = json.loads(sys.stdin.readline())
                assert request['credentials']['username'] == 'synthetic-startup-user'
                assert request['credentials']['password'] == 'synthetic-startup-password'
                cpu = request['cpu_only']
                webgpu = request['webgpu']
                assert not (cpu and webgpu)
                with open({{System.Text.Json.JsonSerializer.Serialize(marker)}}, 'a') as stream:
                    print('cpu' if cpu else 'webgpu' if webgpu else 'auto', file=stream)
                for step in ('ledger', 'adapters', 'animation_probe', 'local_cache'):
                    print(json.dumps({'kind':'progress','stage':step}), flush=True)
                print(json.dumps({'kind':'progress','stage':'{{stage}}'}), flush=True)
                if not cpu or {{(secondFailure ? "True" : "False")}}:
                    if {{code}} == 0:
                        print(json.dumps({'kind':'result','outcome':'runtime_ocr_preparation_failed'}), flush=True)
                    ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32({{code}}))
                print(json.dumps({'kind':'progress','stage':'ocr_ready'}), flush=True)
                print(json.dumps({'kind':'result','outcome':'stopped'}), flush=True)
                """);
            Complete((Task)typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrLabyrinthOwner", true)!
                .GetMethod("RequestStartAsync", Hidden)!.Invoke(null, [vm])!);
            Require(string.Join(",",File.ReadAllLines(marker))==expected && !vm.IsRunning
                && Instances.PerformanceUserControlModel.GpuOption==gpu && Instances.PerformanceUserControlModel.UseWebGpu==webgpu, "warmup_attempts:"+scenario);
            Require(!secondFailure ? vm.LabyrinthSettings.Status.Contains("已停止本次任务")
                : vm.LabyrinthSettings.Status.Contains($"0x{code:X8}") &&
                  vm.LabyrinthSettings.Status.Contains(expected.EndsWith("cpu") ? "强制 CPU" : webgpu ? "请求 WebGPU" : "自动推理"),
                "warmup_result:"+scenario);
        }
        Instances.PerformanceUserControlModel.UseWebGpu=false;
    }

    private static void CheckAfterActions(MaaProcessor processor)
    {
        var expected = new Dictionary<string, string[]>
        {
            ["None"] = [], ["CloseMFA"] = ["application"], ["CloseEmulator"] = ["emulator"],
            ["CloseEmulatorAndMFA"] = ["emulator", "application"], ["ShutDown"] = ["shutdown"], ["ShutDownOnce"] = ["shutdown"],
            ["CloseEmulatorAndRestartMFA"] = ["emulator", "restart-application"], ["RestartPC"] = ["restart-system"]
        };
        foreach (var (action, effects) in expected)
        {
            processor.InstanceConfiguration.SetValue(ConfigurationKeys.AfterTask, action);
            Require(Effects(processor).SequenceEqual(effects), "completion_effects:" + action);
            Require(new InstanceConfiguration(processor.InstanceId).GetValue(ConfigurationKeys.AfterTask, "None")
                == (action == "ShutDownOnce" ? "None" : action), "completion_persistence:" + action);
        }
        processor.InstanceConfiguration.SetValue(ConfigurationKeys.AfterTask, "ShutDownOnce");
        using var locked = new FileStream(processor.InstanceConfiguration.GetConfigFilePath(), FileMode.Open, FileAccess.Read, FileShare.Read);
        try { _ = Effects(processor); throw new Exception("shutdown_once_ignored_persistence_failure"); }
        catch (TargetInvocationException ex) when (ex.InnerException is IOException) { checks++; }
    }
}
