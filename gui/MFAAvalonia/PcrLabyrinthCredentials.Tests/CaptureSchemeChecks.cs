using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Xml.Linq;
using Avalonia.Controls;
using MFAAvalonia.Configuration;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.Pages;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

// The active connection owns capture. No device, controller or network is used here.
internal static class CaptureSchemeChecks
{
    private const string DefaultBackend = "raw-gzip";

    internal static void Run(string sourceRoot, Func<InstanceConfiguration, TaskQueueViewModel> owner,
        Action<bool, string> require)
    {
        var gui = Path.Combine(sourceRoot, "gui", "MFAAvalonia", "MFAAvalonia");
        var page = XDocument.Load(Path.Combine(gui, "Pcr", "PcrLabyrinthView.axaml"));
        require(!page.Descendants().Any(node => node.Name.LocalName == "PcrCaptureSchemeSelector"
                || (string?)node.Attribute("Name") == "CaptureSettings"),
            "labyrinth_has_no_second_capture_selector");

        // The shared selector must show the player-facing label and note, not the
        // option record's ToString().
        var selectorControl = new PcrCaptureSchemeSelector();
        var combo = selectorControl.FindControl<ComboBox>("Selector")!;
        require(combo.ItemsSource is { } source && source.Cast<object>().Count() == 4
            && combo.ItemTemplate != null
            && combo.SelectedItem is PcrScreenshotBackendOption { Value: DefaultBackend } defaultOption
            && defaultOption.Label.Contains(DefaultBackend, StringComparison.Ordinal),
            "capture_selector_renders_four_labelled_options");
        require(selectorControl.FindControl<TextBlock>("Note")!.Text!.Contains("ADB gzip", StringComparison.Ordinal),
            "capture_selector_shows_the_performance_note");

        // The emulator-native extras instance is matched from the selected ADB
        // port, so a non-zero MuMu instance (for example index 2) works the same
        // as index 0. Missing or ambiguous matches still fail closed.
        var extrasType = typeof(PcrLabyrinthSettings).Assembly.GetType("MFAAvalonia.Pcr.PcrCaptureExtras")!;
        var match = extrasType.GetMethod("MuMuInstance", BindingFlags.Static | BindingFlags.NonPublic)!;
        JObject Instance(string index, int port) => new() {
            ["index"] = index, ["adb_host_ip"] = "127.0.0.1", ["adb_port"] = port,
            ["is_process_started"] = true, ["is_android_started"] = true, ["player_state"] = "start_finished" };
        var inventory = new JObject { ["0"] = Instance("0", 16384), ["2"] = Instance("2", 16448) };
        JObject Match(int port) => (JObject)match.Invoke(null, [inventory, port])!;
        require((string?)Match(16384)["index"] == "0" && (string?)Match(16448)["index"] == "2",
            "mumu_instance_matched_by_selected_adb_port");
        require((string?)((JObject)match.Invoke(null, [Instance("2", 16448), 16448])!)["index"] == "2",
            "single_instance_inventory_supported");
        bool Refused(object value, int port)
        {
            try { match.Invoke(null, [value, port]); return false; }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { return true; }
        }
        require(Refused(inventory, 16000), "unmatched_instance_rejected");
        require(Refused(new JObject { ["0"] = Instance("0", 16448), ["2"] = Instance("2", 16448) }, 16448),
            "ambiguous_instance_rejected");

        const string id = "pcr-capture-scheme";
        const string adbPath = @"C:\fixture\adb.exe";
        const string serial = "127.0.0.1:16384";
        var connection = new InstanceConfiguration(id);
        var settings = new PcrLabyrinthSettings(owner(connection));
        settings.ExpectedPlayerId = "123456789";
        settings.Username = "fixture-user";
        settings.Password = "fixture-password";
        var request = settings.BuildStartRequest(adbPath, serial, false, true);
        require((string?)request["capture_backend"] == DefaultBackend
            && !request.ContainsKey("capture_extras"), "labyrinth_start_request_defaults_to_raw_gzip");

        foreach (var (method, expected) in new[] {
            ("Encode", "encode"), ("RawByNetcat", "raw-netcat"), ("MinicapStream", "minicap-stream"),
            ("MinicapDirect", "minicap-direct"), ("EncodeToFileAndPull", "encode-pull"),
            ("RawWithGzip", "raw-gzip-only"), ("None", DefaultBackend) })
        {
            connection.SetValueAndPersist(ConfigurationKeys.AdbControlScreenCapType, method);
            var next = settings.BuildStartRequest(adbPath, serial, false, true);
            require((string?)next["capture_backend"] == expected && !next.ContainsKey("capture_extras")
                    && next["settings"]?["capture_backend"] == null,
                "labyrinth_follows_connection_at_next_start_" + method);
        }
        require((string?)request["capture_backend"] == DefaultBackend, "existing_start_snapshot_is_unchanged");

        var stale = new InstanceConfiguration("pcr-capture-scheme-stale");
        stale.SetValueAndPersist(PcrLabyrinthSettings.Key, new JObject {
            ["goals"] = new JArray(new JObject { ["guild_id"] = 1, ["clears"] = 1 }),
            ["draft_access_mode"] = "protocol", ["capture_backend"] = "emulator-extras" }.ToString(Formatting.None));
        stale.SetValueAndPersist(ConfigurationKeys.AdbControlScreenCapType, "Encode");
        var migrated = new PcrLabyrinthSettings(owner(stale));
        migrated.ExpectedPlayerId = "123456789";
        migrated.Username = "fixture-user";
        migrated.Password = "fixture-password";
        migrated.Save();
        var saved = InstanceConfiguration.ReadValueFromFile("pcr-capture-scheme-stale", PcrLabyrinthSettings.Key);
        require(saved != null && !JObject.Parse(saved).ContainsKey("capture_backend")
                && (string?)migrated.BuildStartRequest(adbPath, serial, false, true)["capture_backend"] == "encode",
            "old_capture_override_is_ignored_and_not_resaved");
        require((string?)settings.BuildStartRequest(adbPath, serial, false, true)["capture_backend"] == DefaultBackend,
            "connections_do_not_share_instance_overrides");

        // emulator-extras needs a resolved vendor; without one Start refuses before
        // any device work instead of silently falling back to another scheme.
        var extraConfig = new InstanceConfiguration("pcr-capture-scheme-extras");
        extraConfig.SetValueAndPersist(ConfigurationKeys.AdbControlScreenCapType, "EmulatorExtras");
        var extras = new PcrLabyrinthSettings(owner(extraConfig));
        extras.ExpectedPlayerId = "123456789";
        extras.Username = "fixture-user";
        extras.Password = "fixture-password";
        require((string?)extras.BuildStartRequest(adbPath, serial, false, true, deferCapture: true)["capture_backend"]
            == "emulator-extras", "explicit_mumu_is_resolved_by_the_owner");
        var refused = false;
        try { extras.BuildStartRequest(adbPath, serial, false, true); }
        catch (InvalidOperationException) { refused = true; }
        require(refused, "labyrinth_emulator_extras_fails_closed_before_start");

        // Only the verified local MuMu 12 route is open. An LDPlayer install on
        // a LAN address that reuses the local instance-0 port (5555) must be
        // refused before any instance lookup or controller/child work. LDPlayer
        // and Androws stay closed even for local addresses because ldconsole's
        // list2 does not prove which instance owns the selected ADB serial.
        var resolve = extrasType.GetMethod("Resolve", BindingFlags.Static | BindingFlags.NonPublic)!;
        bool ResolveRefused(JObject binding, string messagePart)
        {
            try { resolve.Invoke(null, [binding]); return false; }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner)
            { return inner.Message.Contains(messagePart, StringComparison.Ordinal); }
        }
        JObject Binding(string adb, string target) => new() {
            ["connection"] = new JObject { ["adb_path"] = adb, ["serial"] = target } };
        var fixtureRoot = Path.Combine(Path.GetTempPath(), "pcr-capture-extras-" + Guid.NewGuid().ToString("N"));
        try
        {
            var ldplayer = Path.Combine(fixtureRoot, "LDPlayer9");
            Directory.CreateDirectory(ldplayer);
            var ldAdb = Path.Combine(ldplayer, "adb.exe");
            File.WriteAllBytes(ldAdb, []);
            File.WriteAllBytes(Path.Combine(ldplayer, "ldconsole.exe"), []);
            File.WriteAllBytes(Path.Combine(ldplayer, "ldopengl64.dll"), []);
            require(ResolveRefused(Binding(ldAdb, "192.168.1.20:5555"), "只开放已验证的 MuMu 12"),
                "ldplayer_lan_address_with_local_port_rejected_before_resolving_instance");
            require(ResolveRefused(Binding(ldAdb, "127.0.0.1:5555"), "只开放已验证的 MuMu 12"),
                "ldplayer_route_stays_closed_until_serial_instance_mapping_is_verified");
            var startRefused = false;
            try { extras.BuildStartRequest(ldAdb, "192.168.1.20:5555", false, true); }
            catch (InvalidOperationException ex) when (ex.Message.Contains("只开放已验证的 MuMu 12", StringComparison.Ordinal))
            { startRefused = true; }
            require(startRefused, "labyrinth_ldplayer_lan_target_rejected_before_controller_connection");

            var androwsAdb = Path.Combine(fixtureRoot, "Androws", "adb.exe");
            Directory.CreateDirectory(Path.GetDirectoryName(androwsAdb)!);
            File.WriteAllBytes(androwsAdb, []);
            require(ResolveRefused(Binding(androwsAdb, "127.0.0.1:5555"), "只开放已验证的 MuMu 12"),
                "androws_route_stays_closed_until_serial_instance_mapping_is_verified");

            var identify = extrasType.GetMethod("MuMuRoot", BindingFlags.Static | BindingFlags.NonPublic)!;
            var mumuRoot = Path.Combine(fixtureRoot, "MuMu Player 12");
            foreach (var layout in new[] { "nx_main", "shell", Path.Combine("nx_device", "12.0", "shell") })
            {
                var ada = Path.Combine(mumuRoot, layout, "adb.exe");
                Directory.CreateDirectory(Path.GetDirectoryName(ada)!);
                File.WriteAllText(ada, "inert adb fixture");
                var found = (string)identify.Invoke(null, [ada])!;
                require(Path.GetFullPath(found) == Path.GetFullPath(mumuRoot), "MuMu root " + layout);
                require(ResolveRefused(Binding(ada, "192.0.2.5:16384"), "只支持本机 MuMu"),
                    "MuMu rejects non-local serial " + layout);
            }
            var mumuAdb = Path.Combine(fixtureRoot, "MuMu Player 12", "shell", "adb.exe");
            Directory.CreateDirectory(Path.GetDirectoryName(mumuAdb)!);
            File.WriteAllBytes(mumuAdb, []);
            require(ResolveRefused(Binding(mumuAdb, "192.168.1.20:16384"), "只支持本机 MuMu"),
                "mumu_lan_address_rejected_before_reading_the_instance_inventory");

            // Publisher trust is verified in-process (Authenticode); an unsigned
            // or non-NetEase manager must fail closed before any manager command.
            var requireTrusted = extrasType.GetMethod("RequireTrustedManager", BindingFlags.Static | BindingFlags.NonPublic)!;
            var trustedAuthenticode = extrasType.GetMethod("IsTrustedNetEaseAuthenticode", BindingFlags.Static | BindingFlags.NonPublic)!;
            var unsignedManager = Path.Combine(fixtureRoot, "未签名 [1] $name's", "MuMuManager.exe");
            Directory.CreateDirectory(Path.GetDirectoryName(unsignedManager)!);
            File.WriteAllBytes(unsignedManager, [1, 2, 3]);
            require(trustedAuthenticode.Invoke(null, [unsignedManager]) is false,
                "unsigned_manager_is_not_trusted_authenticode");
            var untrustedRefused = false;
            try { requireTrusted.Invoke(null, [unsignedManager]); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message == "无法验证 MuMuManager.exe 的发布者，请检查 MuMu 安装或选择 ADB 截图。")
            { untrustedRefused = true; }
            require(untrustedRefused, "untrusted_manager_fails_closed_before_start");
        }
        finally { try { Directory.Delete(fixtureRoot, true); } catch { } }
    }
}
