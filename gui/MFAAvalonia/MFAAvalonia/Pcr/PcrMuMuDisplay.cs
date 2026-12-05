using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using MaaFramework.Binding;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

/// <summary>Session-only standard ADB mapping and a separate legacy read-only
/// Extras candidate. Frame dimensions alone never authorize business input.</summary>
internal static class PcrMuMuDisplay
{
    internal const AdbScreencapMethods StandardCapture = AdbScreencapMethods.Encode | AdbScreencapMethods.RawWithGzip;
    internal sealed record Mapping(int Logical, string Physical, string Basis = "viewport_verified");
    // Only layout compatibility: target identity is verified independently.
    // Maa scales this landscape frame to 1280x720 and maps inputs back natively.
    internal static void RequireFrameSize(int width, int height)
    {
        if (width <= 0 || height <= 0 || (long)width * 9 != (long)height * 16)
            throw new InvalidOperationException("PCR 需要 16:9 横屏画面，请调整模拟器分辨率后重新开始。");
    }

    internal static void RequireTransport(JObject binding)
    {
        var controller = binding["controller"];
        if ((string?)controller?["kind"] == "adb")
            _ = ComponentPattern((string?)controller["app_package"] ?? "",
                (string?)controller["app_activity"] ?? ".MainActivity");
        if (!MFAAvalonia.ViewModels.UsersControls.AdbEditorDialogViewModel.TryNormalizePcrAdbTarget(
                (string?)binding["connection"]?["adb_path"], (string?)binding["connection"]?["serial"], out _, out _)
            || ((string?)binding["mumu"]?["app_package"] != Package
                && (string?)controller?["kind"] != "adb"))
            throw new InvalidOperationException("Selected ADB transport/package invalid");
    }

    internal static string ComponentPattern(string package, string activity)
    {
        const string identifier = @"[A-Za-z_][A-Za-z0-9_]*";
        const string className = @"[A-Za-z_$][A-Za-z0-9_$]*";
        if (package.Length > 255 || !Regex.IsMatch(package, @"\A" + identifier + @"(?:\." + identifier + @")+\z")
            || activity.Length > 255 || !Regex.IsMatch(activity, @"\A(?:\." + className + @"(?:\." + className
                + @")*|" + className + @"(?:\." + className + @")+)\z"))
            throw new InvalidOperationException("渠道配置无效：请填写完整包名及相对或完整的运行 Activity。");
        var full = activity.StartsWith('.') ? package + activity : activity;
        var names = full.StartsWith(package + ".", StringComparison.Ordinal)
            ? @"(?:" + Regex.Escape(full[package.Length..]) + "|" + Regex.Escape(full) + ")"
            : Regex.Escape(full);
        return Regex.Escape(package) + "/" + names;
    }

    // Parse only the current resumed/focused records, not Hist/last-paused or
    // the global ResumedActivity summary printed after the last Display #.
    internal static Mapping ParseMapping(string activity, string input, bool validatePhysicalViewport = true,
        string package = Package, string appActivity = ".MainActivity")
    {
        // Regex timeouts include GC pauses; a second parse uses the same captured snapshot.
        try { return ParseMappingOnce(activity, input, validatePhysicalViewport, package, appActivity); }
        catch (RegexMatchTimeoutException) { return ParseMappingOnce(activity, input, validatePhysicalViewport, package, appActivity); }
    }

    private static Mapping ParseMappingOnce(string activity, string input, bool validatePhysicalViewport,
        string package, string appActivity)
    {
        var component = ComponentPattern(package, appActivity);
        if (package == Package && appActivity is (".MainActivity" or "com.bilibili.priconne.MainActivity"))
            component = "(?:" + component + "|" + ComponentPattern(package, "com.gsc.announcement.AnnouncementActivity") + ")";
        Match[] Matches(string text, string pattern) => Regex.Matches(text, pattern, RegexOptions.Multiline,
            TimeSpan.FromSeconds(1)).Cast<Match>().ToArray();
        int Id(string text) => int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
            && id >= 0 && id <= 255 && text == id.ToString(CultureInfo.InvariantCulture) ? id : throw new InvalidOperationException("Invalid logical display ID");
        if (activity.Length > 2_000_000 || input.Length > 2_000_000)
            throw new InvalidOperationException("Display readback too large");
        if (!Regex.IsMatch(activity, @"^\s*topResumedActivity=", RegexOptions.Multiline))
            return ParseAndroid9Default(activity, input, validatePhysicalViewport, component);
        var active = Matches(activity, @"^Display #([^\s]+) \(activities from top to bottom\):([\s\S]*?)(?=^Display #|^ActivityTaskSupervisor state:|\z)")
            .SelectMany(block => Matches(block.Groups[2].Value, @"^\s*topResumedActivity=ActivityRecord\{(\S+) u\d+ (" + component + @") t\d+\}")
                .Select(record => (Logical: Id(block.Groups[1].Value), Record: record.Groups[1].Value, Component: record.Groups[2].Value))).ToArray();
        if (active.Length != 1) throw new InvalidOperationException("PCR resumed target missing or ambiguous");
        var activeComponent = active[0].Component.Split('/');
        component = ComponentPattern(activeComponent[0], activeComponent[1]);
        var logical = active[0].Logical;
        var focused = Matches(activity, @"^  Display: mDisplayId=(\S+) (?:rootTasks=\d+|\(organized\))([\s\S]*?)(?=^  Display:|\z)")
            .Where(block => Regex.IsMatch(block.Groups[2].Value, @"mFocusedApp=ActivityRecord\{\S+ u\d+ " + component + @" t\d+\}"))
            .ToArray();
        if (focused.Length != 1 || Id(focused[0].Groups[1].Value) != logical
            || Matches(focused[0].Groups[2].Value, @"^\s*mCurrentFocus=").Length != 1
            || Matches(focused[0].Groups[2].Value, @"^\s*mFocusedApp=").Length != 1
            || !Regex.IsMatch(focused[0].Groups[2].Value, @"mFocusedApp=ActivityRecord\{" + Regex.Escape(active[0].Record) + @" u\d+ " + component + @" t\d+\}")
            || Matches(focused[0].Groups[2].Value, @"^\s*mCurrentFocus=Window\{\S+ u\d+ " + component + @"\}").Length != 1)
            throw new InvalidOperationException("PCR activity focus mismatch");
        var focusId = Matches(input, @"^\s*FocusedDisplayId: (\S+)\s*$");
        var apps = Matches(input, @"^  FocusedApplications:\r?\n([\s\S]*?)(?=^  \S|\z)");
        var windows = Matches(input, @"^  FocusedWindows:\r?\n([\s\S]*?)(?=^  \S|\z)");
        var appTargets = apps.Length == 1 ? Matches(apps[0].Groups[1].Value,
            @"^\s*displayId=(\S+), name='ActivityRecord\{(\S+) u\d+ " + component + @" t\d+\}'") : [];
        var windowTargets = windows.Length == 1 ? Matches(windows[0].Groups[1].Value,
            @"^\s*displayId=(\S+), name='\S+ " + component + @"'\s*$") : [];
        if (focusId.Length != 1 || Id(focusId[0].Groups[1].Value) != logical
            || appTargets.Length != 1 || Id(appTargets[0].Groups[1].Value) != logical
            || appTargets[0].Groups[2].Value != active[0].Record
            || Matches(apps[0].Groups[1].Value, @"^\s*displayId=" + logical + @",").Length != 1
            || windowTargets.Length != 1 || Id(windowTargets[0].Groups[1].Value) != logical
            || Matches(windows[0].Groups[1].Value, @"^\s*displayId=").Length != 1)
            throw new InvalidOperationException("PCR input focus mismatch");
        if (!validatePhysicalViewport)
        {
            if (logical != 0)
                throw new InvalidOperationException("PCR 位于非默认显示屏，请在高级设置启用“多显示屏映射校验”后重新开始。");
            // Select Maa's native default screencap/input commands. This is not
            // an assertion that a physical viewport uniqueId was observed.
            return new Mapping(0, "0", "logical_default_verified");
        }
        var viewports = Matches(input, @"^\s*Viewport (?:INTERNAL|EXTERNAL): displayId=([^,]+), uniqueId=([^,]+),[^\r\n]*isActive=\[([^\]]+)\]\s*$");
        if (viewports.Length != Matches(input, @"^\s*Viewport (?:INTERNAL|EXTERNAL):").Length
            || viewports.Any(v => !int.TryParse(v.Groups[1].Value, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
                || id < 0 || id > 255 || id.ToString(CultureInfo.InvariantCulture) != v.Groups[1].Value))
            throw new InvalidOperationException("Malformed viewport ID");
        var targets = viewports.Where(v => v.Groups[1].Value == logical.ToString(CultureInfo.InvariantCulture)).ToArray();
        var physical = targets.Select(v => v.Groups[2].Value).Distinct().ToArray();
        if (targets.Length == 0 || targets.Any(v => v.Groups[3].Value != "1") || physical.Length != 1
            || !Regex.IsMatch(physical[0], @"^local:(?:0|[1-9][0-9]{0,19})$")
            || physical[0] == "local:0" && logical != 0
            || !ulong.TryParse(physical[0][6..], NumberStyles.None, CultureInfo.InvariantCulture, out _)
            || viewports.Any(v => v.Groups[2].Value == physical[0] && v.Groups[1].Value != logical.ToString(CultureInfo.InvariantCulture)))
            throw new InvalidOperationException("Active physical viewport missing, invalid or conflicting");
        return new Mapping(logical, physical[0][6..]);
    }

    // 打轴器不判断渠道：它从游戏内页面开始，不启动或导航游戏，登录界面与运行无关。
    // 只要读回里有一个明确的输入焦点目标，就按该目标反推前台组件，再交给
    // ParseMapping 完成同一套严格的前台/输入焦点/物理显示屏校验。
    internal static (string Package, string Activity) ForegroundComponent(string activity, string input)
    {
        try { return ForegroundComponentOnce(activity, input); }
        catch (RegexMatchTimeoutException) { return ForegroundComponentOnce(activity, input); }
    }

    private static (string Package, string Activity) ForegroundComponentOnce(string activity, string input)
    {
        if (activity.Length > 2_000_000 || input.Length > 2_000_000)
            throw new InvalidOperationException("Display readback too large");
        Match[] Matches(string text, string pattern) => Regex.Matches(text, pattern, RegexOptions.Multiline,
            TimeSpan.FromSeconds(1)).Cast<Match>().ToArray();
        string? Single(string text, string pattern)
        {
            var rows = Matches(text, pattern);
            return rows.Length == 1 ? rows[0].Groups[1].Value : null;
        }
        string? component = null;
        var blocks = Matches(input, @"^  FocusedApplications:\r?\n([\s\S]*?)(?=^  \S|\z)");
        if (blocks.Length == 1)
            component = Single(blocks[0].Groups[1].Value,
                @"^\s*displayId=\S+, name='ActivityRecord\{\S+ u\d+ (\S+/\S+) t\d+\}'");
        if (component == null)
        {
            blocks = Matches(input, @"^  FocusedWindows:\r?\n([\s\S]*?)(?=^  \S|\z)");
            if (blocks.Length == 1)
                component = Single(blocks[0].Groups[1].Value,
                    @"^\s*displayId=\S+, name='\S+ (\S+/\S+)'\s*$");
        }
        component ??= Single(input,
            @"^\s*FocusedApplication: name='AppWindowToken\{\S+ token=Token\{\S+ ActivityRecord\{\S+ u0 (\S+/\S+) t\d+\}\}\}', dispatchingTimeout=\S+\s*$");
        component ??= Single(activity, @"^\s*topResumedActivity=ActivityRecord\{\S+ u\d+ (\S+/\S+) t\d+\}");
        component ??= Single(activity, @"^\s*mResumedActivity: ActivityRecord\{\S+ u0 (\S+/\S+) t\d+\}");
        if (component == null)
            throw new InvalidOperationException("PCR foreground application missing or ambiguous");
        var split = component.IndexOf('/');
        if (split <= 0 || split == component.Length - 1)
            throw new InvalidOperationException("PCR foreground application invalid");
        return (component[..split], component[(split + 1)..]);
    }

    // Android 9 has single global input focus. Accept only its uniquely verified
    // default display. Formats follow AOSP android-9.0.0_r61 AM/InputDispatcher/
    // InputReader; frame dimensions and transport ports never choose the target.
    private static Mapping ParseAndroid9Default(string activity, string input, bool validatePhysicalViewport, string component)
    {
        Match[] Matches(string text, string pattern) => Regex.Matches(text, pattern, RegexOptions.Multiline,
            TimeSpan.FromSeconds(1)).Cast<Match>().ToArray();
        var resumed = Matches(activity, @"^Display #([^\s]+) \(activities from top to bottom\):([\s\S]*?)(?=^Display #|^ActivityStackSupervisor state:|\z)")
            .SelectMany(block => Matches(block.Groups[2].Value, @"^\s*mResumedActivity: ActivityRecord\{(\S+) u0 (" + component + @") t\d+\}")
                .Select(record => (Display: block.Groups[1].Value, Record: record.Groups[1].Value, Component: record.Groups[2].Value))).ToArray();
        if (resumed.Length != 1 || resumed[0].Display != "0")
            throw new InvalidOperationException("PCR resumed target missing or ambiguous");
        var activeComponent = resumed[0].Component.Split('/');
        component = ComponentPattern(activeComponent[0], activeComponent[1]);
        var apps = Matches(input, @"^\s*FocusedApplication: name='AppWindowToken\{\S+ token=Token\{\S+ ActivityRecord\{(\S+) u0 " + component + @" t\d+\}\}\}', dispatchingTimeout=\S+\s*$");
        var focused = Matches(input, @"^\s*FocusedWindow: name='(Window\{\S+ u0 " + component + @"\})'\s*$");
        var windows = Matches(input, @"^  Windows:\r?\n([\s\S]*?)(?=^  \S|\z)");
        var focusedRows = windows.Length == 1 ? Matches(windows[0].Groups[1].Value,
            @"^\s*\d+: name='([^']+)', displayId=([^,]+), ([^\r\n]+hasFocus=true[^\r\n]*)\r?$") : [];
        if (Matches(input, @"^\s*FocusedApplication:").Length != 1
            || Matches(input, @"^\s*FocusedWindow:").Length != 1
            || apps.Length != 1 || apps[0].Groups[1].Value != resumed[0].Record || focused.Length != 1
            || focusedRows.Length != 1 || focusedRows[0].Groups[1].Value != focused[0].Groups[1].Value
            || focusedRows[0].Groups[2].Value != "0"
            || !Regex.IsMatch(focusedRows[0].Groups[3].Value, @"^paused=false, hasFocus=true, hasWallpaper=(?:true|false), visible=true, canReceiveKeys=true,"))
            throw new InvalidOperationException("PCR input focus mismatch");
        // Focus independently proves the game's logical default display.
        // Ordinary single-screen ADB does not require vendor viewport text.
        if (!validatePhysicalViewport) return new Mapping(0, "0", "logical_default_verified");
        var internalViewport = Matches(input, @"^\s*ViewportInternal:\r?\n\s*Viewport: displayId=0, orientation=[0-3], uniqueId='local:0', logicalFrame=\[[^\r\n]+\r?$");
        var externalViewport = Matches(input, @"^\s*ViewportExternal:\r?\n\s*Viewport: displayId=-1, [^\r\n]+\r?$");
        var virtualViewport = Matches(input, @"^( *)ViewportVirtual:\r?\n([\s\S]*?)(?=^\1\S|\z)");
        if (Matches(input, @"^\s*ViewportInternal:").Length != 1 || internalViewport.Length != 1
            || Matches(input, @"^\s*ViewportExternal:").Length != 1 || externalViewport.Length != 1
            || Matches(input, @"^\s*ViewportVirtual:").Length != 1 || virtualViewport.Length != 1
            || Regex.IsMatch(virtualViewport[0].Groups[2].Value, @"Viewport: displayId=(?:0|[1-9][0-9]*),"))
            throw new InvalidOperationException("Active physical viewport missing, invalid or conflicting");
        return new Mapping(0, "0");
    }

    internal static string StandardOptions(Mapping mapping)
    {
        if (mapping.Logical < 0 || mapping.Logical > 255 || !Regex.IsMatch(mapping.Physical, @"^(?:0|[1-9][0-9]{0,19})$")
            || mapping.Physical == "0" && mapping.Logical != 0
            || !ulong.TryParse(mapping.Physical, out _)) throw new InvalidOperationException("Invalid display mapping");
        JArray Cmd(params string[] tail) => new(new[] {"{ADB}", "-s", "{ADB_SERIAL}"}.Concat(tail));
        var commands = new JObject();
        foreach (var name in new[] {"Shell", "ClickKey", "InputText", "StartApp", "StartActivity", "StopApp", "Devices"})
            commands[name] = Cmd("shell", "false");
        foreach (var name in new[] {"Connect", "KillServer", "TestConnection"}) commands[name] = Cmd("get-state");
        commands["Monitor"] = Cmd("shell", "cat"); commands["UUID"] = Cmd("get-serialno");
        // Device-side stderr must be dropped on the default-display path:
        // Android 14+ `screencap` prints a multi-display warning to stderr when
        // no display id is given, and adb's non-PTY shell merges device stderr
        // into the binary stream, so Maa's PNG head/tail check would fail.
        commands["ScreencapEncode"] = Cmd("exec-out", mapping.Physical == "0" ? "screencap -p 2>/dev/null" : $"screencap -p -d {mapping.Physical}");
        commands["ScreencapRawWithGzip"] = Cmd("exec-out", mapping.Physical == "0" ? "screencap 2>/dev/null | gzip -1" : $"screencap -d {mapping.Physical} | gzip -1");
        // Android 9 input lacks -d. Its independently verified default is 0.
        var input = mapping.Logical == 0 ? "input" : $"input -d {mapping.Logical}";
        commands["Click"] = Cmd("shell", $"{input} tap {{X}} {{Y}}");
        commands["Swipe"] = Cmd("shell", $"{input} swipe {{X1}} {{Y1}} {{X2}} {{Y2}} {{DURATION}}");
        return new JObject { ["command"] = commands }.ToString(Formatting.None);
    }

    // A preview connection has no input and loads no business resources, so it
    // only overrides the two lossless capture commands. Same reason as
    // StandardOptions: drop the Android 14+ device-side screencap warning so it
    // cannot corrupt the PNG/gzip stream MaaFramework decodes.
    internal static string DefaultCaptureOptions()
    {
        JArray Cmd(params string[] tail) => new(new[] {"{ADB}", "-s", "{ADB_SERIAL}"}.Concat(tail));
        return new JObject { ["command"] = new JObject {
            ["ScreencapEncode"] = Cmd("exec-out", "screencap -p 2>/dev/null"),
            ["ScreencapRawWithGzip"] = Cmd("exec-out", "screencap 2>/dev/null | gzip -1") } }
            .ToString(Formatting.None);
    }

    internal static MaaController CreateStandardController(JObject binding, string agentPath, Mapping mapping,
        Func<string, string, AdbScreencapMethods, AdbInputMethods, string, MaaCustomController>? offlineFactory)
    {
        if (offlineFactory == null) RequireTransport(binding);
        var adb = (string)binding["connection"]!["adb_path"]!;
        var serial = (string)binding["connection"]!["serial"]!;
        var options = StandardOptions(mapping);
        return offlineFactory != null
            ? offlineFactory(adb, serial, StandardCapture, AdbInputMethods.AdbShell, options)
                ?? throw new InvalidOperationException("Offline factory returned null")
            : new MaaAdbController(adb, serial, StandardCapture, AdbInputMethods.AdbShell, options,
                agentPath, LinkOption.None, CheckStatusOption.None);
    }
    // ---- axis screenshot schemes -------------------------------------------
    // The axis profile can pick a capture scheme per saved config. The backend is
    // applied here when the Owner builds the controller; input stays AdbShell.

    internal static AdbScreencapMethods CaptureMethods(string backend) => PcrCaptureBackends.Methods(backend);

    // Resolve methods/options once, so the evidence sidecar records exactly the
    // controller the Owner is about to build. The default scheme keeps the
    // existing Encode|RawWithGzip compatibility pair. verifiedPackage is the axis
    // Owner's already-checked foreground package (ADB input focus); extras capture
    // resolves its display by package and must receive that same verified value.
    internal static (AdbScreencapMethods Methods, string Options, string[] Allowed) AxisCapture(
        string backend, JObject binding, Mapping mapping, string? verifiedPackage = null)
    {
        if (backend == PcrAxisRunner.RawGzipBackend)
            return (StandardCapture, StandardOptions(mapping), new[] { "Encode", "RawWithGzip" });
        var methods = CaptureMethods(backend);
        if ((backend is PcrAxisRunner.RawNetcatBackend or PcrAxisRunner.MinicapStreamBackend
            || backend == PcrAxisRunner.EmulatorExtrasBackend) && (mapping.Logical != 0 || mapping.Physical != "0"))
            throw new InvalidOperationException("该截图方案只支持默认显示屏（0）；请改用 raw-gzip 或 encode。");
        var options = StandardOptions(mapping);
        if (backend == PcrAxisRunner.EmulatorExtrasBackend)
            options = MergeExtras(options, AutoEmulatorExtras(binding, (string)binding["connection"]!["serial"]!, verifiedPackage));
        return (methods, options, PcrCaptureBackends.ExpectedMethodNames(backend));
    }

    // EmulatorExtras is one backend; resolve which vendor owns the selected ADB
    // endpoint from the transport itself (adb.exe location/files). MuMu 12 is the
    // tested route; LDPlayer 9 and Androws are pre-configured but untested. An
    // ambiguous or unknown endpoint fails closed before any input.
    internal static JObject AutoEmulatorExtras(JObject binding, string serial, string? verifiedPackage = null)
    {
        var adb = (string)binding["connection"]!["adb_path"]!;
        if (!Path.IsPathFullyQualified(adb) || !File.Exists(adb))
            throw new InvalidOperationException("模拟器原生截图：所选 ADB 不是本机已有的模拟器安装内 adb.exe。");
        var full = Path.GetFullPath(adb);
        var directory = Path.GetDirectoryName(full)!;
        var candidates = new List<string>();
        if (IsMuMuAdb(full)) candidates.Add("mumu");
        if (IsLDPlayerDirectory(directory)) candidates.Add("ldplayer");
        if (full.Replace('\\', '/').IndexOf("/Androws/", StringComparison.OrdinalIgnoreCase) >= 0)
            candidates.Add("androws");
        return candidates.Count switch
        {
            0 => throw new InvalidOperationException(
                "模拟器原生截图：无法从所选设备识别模拟器（仅支持 MuMu 12／LDPlayer 9／Androws；LDPlayer/Androws 为预配置未测试路径）。"),
            1 => candidates[0] switch
            {
                "mumu" => MuMuExtras(binding, serial, verifiedPackage),
                "ldplayer" => LDPlayerExtras(binding, serial),
                _ => AndrowsExtras(binding, serial, verifiedPackage)
            },
            _ => throw new InvalidOperationException(
                "模拟器原生截图：设备同时匹配多个模拟器特征，无法唯一识别，已在输入前停止。")
        };
    }

    // Package used by the emulator-native capture to locate the game display. The
    // axis Owner supplies the foreground package already verified against ADB input
    // focus; no configured/derived value may silently override it. Other profiles
    // have no verified foreground and keep the configured package behavior.
    private static string ExtrasPackage(JObject binding, string? verifiedPackage, string invalid)
    {
        var package = verifiedPackage ?? (string?)binding["mumu"]?["app_package"]
            ?? (string?)binding["controller"]?["app_package"] ?? Package;
        if (package.Length is < 1 or > 200) throw new InvalidOperationException(invalid);
        return package;
    }

    // MuMu 12 installs its adb under shell/ (new layout) or nx_device/12.0/shell/
    // (legacy); bilibili variants keep the same shape.
    private static bool IsMuMuAdb(string adb)
    {
        var normalized = adb.Replace('\\', '/');
        return normalized.EndsWith("/shell/adb.exe", StringComparison.OrdinalIgnoreCase)
            || normalized.IndexOf("/nx_device/12.0/shell/adb.exe", StringComparison.OrdinalIgnoreCase) >= 0;
    }

    private static bool IsLDPlayerDirectory(string directory)
        => (File.Exists(Path.Combine(directory, "ldconsole.exe"))
            || File.Exists(Path.Combine(directory, "dnconsole.exe")))
           && File.Exists(Path.Combine(directory, "ldopengl64.dll"));

    // Pre-configured, untested: LDPlayer 9 exposes its renderer through
    // ldopengl64.dll; the instance index/PID come from ldconsole list2, matched
    // by the ADB serial (emulator-5554 or 127.0.0.1:5555 for index 0).
    internal static JObject LDPlayerExtras(JObject binding, string serial)
    {
        var adb = (string)binding["connection"]!["adb_path"]!;
        if (!Path.IsPathFullyQualified(adb) || !File.Exists(adb))
            throw new InvalidOperationException("LDPlayer 预配置方案需要本机 LDPlayer 安装内的 adb.exe（该方案未测试）。");
        var root = Path.GetDirectoryName(Path.GetFullPath(adb))!;
        var console = new[] { Path.Combine(root, "ldconsole.exe"), Path.Combine(root, "dnconsole.exe") }
            .FirstOrDefault(File.Exists)
            ?? throw new InvalidOperationException("LDPlayer 预配置方案：未找到 ldconsole.exe（该方案未测试）。");
        var library = Path.Combine(root, "ldopengl64.dll");
        if (!File.Exists(library))
            throw new InvalidOperationException("LDPlayer 预配置方案：未找到 ldopengl64.dll（该方案未测试）。");
        var index = LDPlayerIndex(serial)
            ?? throw new InvalidOperationException("LDPlayer 预配置方案：无法从 ADB 地址推导实例索引（该方案未测试）。");
        var pid = LDPlayerVBoxPid(console, index)
            ?? throw new InvalidOperationException("LDPlayer 预配置方案：未在实例列表中找到运行中的目标实例（该方案未测试）。");
        return new JObject { ["ld"] = new JObject {
            ["enable"] = true, ["path"] = root, ["lib"] = library,
            ["index"] = index, ["pid"] = pid } };
    }

    private static int? LDPlayerIndex(string serial)
    {
        const string emulator = "emulator-";
        if (serial.StartsWith(emulator, StringComparison.Ordinal)
            && int.TryParse(serial[emulator.Length..], NumberStyles.None, CultureInfo.InvariantCulture, out var device)
            && device >= 5554 && (device - 5554) % 2 == 0)
            return (device - 5554) / 2;
        var colon = serial.LastIndexOf(':');
        if (colon > 0 && int.TryParse(serial[(colon + 1)..], NumberStyles.None, CultureInfo.InvariantCulture, out var port)
            && port >= 5555 && (port - 5555) % 2 == 0)
            return (port - 5555) / 2;
        return null;
    }

    private static int? LDPlayerVBoxPid(string console, int index)
    {
        var output = ReadManagerOutput(console, new[] { "list2" }, Encoding.Latin1,
            "LDPlayer 预配置方案：无法运行 ldconsole.exe（该方案未测试）。",
            "LDPlayer 预配置方案：读取实例列表超时（该方案未测试）。",
            "LDPlayer 预配置方案：读取实例列表失败（该方案未测试）。");
        // list2: index,title,topHandle,bindHandle,androidStarted,pid,vboxPid
        foreach (var raw in output.Split('\n'))
        {
            var line = raw.Trim().TrimEnd('\r');
            if (line.Length == 0) continue;
            var fields = line.Split(',');
            if (fields.Length < 7
                || !int.TryParse(fields[0].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var row)
                || row != index) continue;
            if (fields[4].Trim() != "1")
                throw new InvalidOperationException("LDPlayer 预配置方案：目标实例未进入 Android（该方案未测试）。");
            if (!int.TryParse(fields[5].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var pid) || pid <= 0)
                continue;
            if (int.TryParse(fields[6].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var vbox) && vbox > 0)
                return vbox;
        }
        return null;
    }

    // Pre-configured, untested: Androws identifies itself by its install path and
    // only needs the game package in the extras config.
    internal static JObject AndrowsExtras(JObject binding, string serial, string? verifiedPackage = null)
    {
        if (!serial.StartsWith("127.0.0.1:", StringComparison.Ordinal)
            && !serial.StartsWith("emulator-", StringComparison.Ordinal))
            throw new InvalidOperationException("Androws 预配置方案只支持本机 ADB 地址（该方案未测试）。");
        var adb = (string)binding["connection"]!["adb_path"]!;
        if (!Path.IsPathFullyQualified(adb) || !File.Exists(adb))
            throw new InvalidOperationException("Androws 预配置方案需要本机 Androws 安装内的 adb.exe（该方案未测试）。");
        var normalized = Path.GetFullPath(adb).Replace('\\', '/');
        if (normalized.IndexOf("/Androws/", StringComparison.OrdinalIgnoreCase) < 0
            && normalized.IndexOf("/Tencent/Androws", StringComparison.OrdinalIgnoreCase) < 0)
            throw new InvalidOperationException("Androws 预配置方案：所选 ADB 不是 Androws 安装内的 adb.exe（该方案未测试）。");
        var package = ExtrasPackage(binding, verifiedPackage, "Androws 预配置方案：游戏包名无效（该方案未测试）。");
        return new JObject { ["androws"] = new JObject {
            ["enable"] = true, ["app_package"] = package } };
    }

    internal static MaaController CreateAxisController(JObject binding, string agentPath, Mapping mapping,
        (AdbScreencapMethods Methods, string Options, string[] Allowed) capture,
        Func<string, string, AdbScreencapMethods, AdbInputMethods, string, MaaCustomController>? offlineFactory)
    {
        if (offlineFactory == null) RequireTransport(binding);
        var adb = (string)binding["connection"]!["adb_path"]!;
        var serial = (string)binding["connection"]!["serial"]!;
        return offlineFactory != null
            ? offlineFactory(adb, serial, capture.Methods, AdbInputMethods.AdbShell, capture.Options)
                ?? throw new InvalidOperationException("Offline factory returned null")
            : new MaaAdbController(adb, serial, capture.Methods, AdbInputMethods.AdbShell, capture.Options,
                agentPath, LinkOption.None, CheckStatusOption.None);
    }

    private static string MergeExtras(string options, JObject extras)
    {
        var root = JObject.Parse(options, new JsonLoadSettings
            { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
        root["extras"] = extras;
        return root.ToString(Formatting.None);
    }

    // Resolve the local MuMu installation and instance that own this adb endpoint.
    // Every failure throws before controller creation, so a wrong/missing SDK or
    // instance never silently falls back to another capture backend.
    internal static JObject MuMuExtras(JObject binding, string serial, string? verifiedPackage = null)
    {
        const string prefix = "127.0.0.1:";
        if (!serial.StartsWith(prefix, StringComparison.Ordinal)
            || !int.TryParse(serial[prefix.Length..], NumberStyles.None, CultureInfo.InvariantCulture, out var port))
            throw new InvalidOperationException("emulator-extras 截图方案只支持本机 MuMu（127.0.0.1:端口）。");
        var adb = (string)binding["connection"]!["adb_path"]!;
        if (!Path.IsPathFullyQualified(adb) || !File.Exists(adb))
            throw new InvalidOperationException("emulator-extras 截图方案需要本机 MuMu 安装内的 adb.exe。");
        var root = MuMuRoot(adb);
        var manager = new[] { Path.Combine(root, "nx_main", "MuMuManager.exe"),
                              Path.Combine(root, "shell", "MuMuManager.exe") }.FirstOrDefault(File.Exists)
            ?? throw new InvalidOperationException("emulator-extras 截图方案：未找到 MuMuManager.exe。");
        var sdk = new[] { Path.Combine(root, "nx_main", "sdk", "external_renderer_ipc.dll"),
                          Path.Combine(root, "shell", "sdk", "external_renderer_ipc.dll") }.FirstOrDefault(File.Exists)
            ?? throw new InvalidOperationException("emulator-extras 截图方案：未找到 external_renderer_ipc.dll。");
        var inventory = MuMuInventory(manager);
        var rows = inventory["index"] != null ? new[] { inventory }
            : inventory.Properties().Select(property => property.Value).OfType<JObject>().ToArray();
        var matches = rows.Where(row => (string?)row["adb_host_ip"] == "127.0.0.1"
            && row["adb_port"]?.Type == JTokenType.Integer
            && int.TryParse(row["adb_port"]!.ToString(), NumberStyles.None, CultureInfo.InvariantCulture, out var rowPort)
            && rowPort == port).ToArray();
        if (matches.Length != 1)
            throw new InvalidOperationException("emulator-extras 截图方案：所选 ADB 地址未匹配到唯一 MuMu 实例。");
        var row = matches[0];
        if (row["index"]?.Type != JTokenType.String
            || !int.TryParse((string?)row["index"], NumberStyles.None, CultureInfo.InvariantCulture, out var index)
            || index < 0)
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 实例编号无效。");
        // MuMu 12 v4 can report is_android_started=false while the instance is
        // actually usable (observed live: is_process_started=true,
        // player_state=start_finished, game in foreground). Accept the explicit
        // process + start_finished pair as equivalent readiness; a really
        // unavailable instance still fails closed in the capture/input path.
        if (!MuMuInstanceReady(row))
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 实例未就绪。");
        var package = ExtrasPackage(binding, verifiedPackage, "emulator-extras 截图方案：游戏包名无效。");
        return new JObject { ["mumu"] = new JObject {
            ["enable"] = true, ["path"] = root, ["lib"] = sdk, ["index"] = index,
            ["app_package"] = package, ["app_cloned_index"] = 0 } };
    }

    // Readiness of one MuMuManager instance row: the process must be running and
    // error-free, and either Android is reported started or the manager already
    // finished the start sequence (MuMu 12 v4 can leave is_android_started=false
    // on a usable instance).
    internal static bool MuMuInstanceReady(JObject row)
        => row["error_code"]?.Type == JTokenType.Integer && (long)row["error_code"]! == 0
           && row["is_process_started"]?.Type == JTokenType.Boolean
           && (bool?)row["is_process_started"] == true
           && ((row["is_android_started"]?.Type == JTokenType.Boolean
                    && (bool?)row["is_android_started"] == true)
               || (string?)row["player_state"] == "start_finished");

    // <root>/nx_device/12.0/shell/adb.exe (old) and <root>/shell/adb.exe (new).
    internal static string MuMuRoot(string adbPath)
    {
        var normalized = Path.GetFullPath(adbPath).Replace('\\', '/');
        const string shell = "/shell/adb.exe";
        if (!normalized.EndsWith(shell, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("emulator-extras 截图方案需要 MuMu 安装内的 adb.exe。");
        var root = normalized[..^shell.Length];
        const string legacy = "/nx_device/12.0";
        if (root.EndsWith(legacy, StringComparison.OrdinalIgnoreCase))
            root = root[..^legacy.Length];
        if (!Directory.Exists(root))
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 安装目录不存在。");
        return root;
    }

    private static JObject MuMuInventory(string manager)
    {
        var output = ReadManagerOutput(manager, new[] { "info", "--vmindex", "all" }, Encoding.UTF8,
            "emulator-extras 截图方案：无法启动 MuMuManager。",
            "emulator-extras 截图方案：读取 MuMu 实例信息超时。",
            "emulator-extras 截图方案：MuMu 实例信息读取失败。");
        try
        {
            return JObject.Parse(output, new JsonLoadSettings
                { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
        }
        catch (Exception ex)
        {
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 实例信息无法解析。", ex);
        }
    }

    // Runs one short-lived vendor manager command (MuMuManager / ldconsole) with a hard
    // 5 second bound. Both pipes are read concurrently while the exit is awaited, so a
    // child that keeps its pipes open (or hangs) is killed when the bound expires. The
    // previous shape drained stdout/stderr synchronously before WaitForExit(5000), so a
    // hung child ignored the timeout entirely - and callers hold the Owner lock while
    // this runs. On any failure the process is killed and its exit wait is bounded too.
    private static string ReadManagerOutput(string executable, IReadOnlyList<string> arguments,
        Encoding? stdoutEncoding, string startFailureMessage, string timeoutMessage, string resultFailureMessage)
    {
        var info = new ProcessStartInfo(executable)
        {
            UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true,
            CreateNoWindow = true, StandardOutputEncoding = stdoutEncoding ?? Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var argument in arguments) info.ArgumentList.Add(argument);
        using var process = Process.Start(info)
            ?? throw new InvalidOperationException(startFailureMessage);
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        try
        {
            process.WaitForExitAsync(timeout.Token).GetAwaiter().GetResult();
            var stdout = output.WaitAsync(timeout.Token).GetAwaiter().GetResult();
            _ = error.WaitAsync(timeout.Token).GetAwaiter().GetResult();
            if (process.ExitCode != 0 || stdout.Length is 0 or > 1_000_000)
                throw new InvalidOperationException(resultFailureMessage);
            return stdout;
        }
        catch (OperationCanceledException ex) when (timeout.IsCancellationRequested)
        {
            KillBounded(process);
            throw new InvalidOperationException(timeoutMessage, ex);
        }
        catch
        {
            KillBounded(process);
            throw;
        }
    }

    private static void KillBounded(Process process)
    {
        try { if (!process.HasExited) process.Kill(true); }
        catch { }
        try { process.WaitForExit(5000); }
        catch { }
    }

    internal const string Package = "com.bilibili.priconne";
    internal const string Blocked = "MuMu Start BLOCKED: SDK display resolution success, fresh package/display identity and input target are not attestable by the current binding; raw dimensions are insufficient";

    internal static void RequireProductionQualification() => throw new InvalidOperationException(Blocked);

    // Data-only construction, also used by the offline contract test. SDK file
    // presence is necessary, not proof that it loads or resolves this package.
    internal static string Options(string installRoot, string sdk, int instance, int clone, string package)
    {
        if (package != Package) throw new InvalidOperationException("MuMu package mismatch");
        if (instance < 0 || clone < 0) throw new InvalidOperationException("MuMu instance/clone missing");
        if (string.IsNullOrWhiteSpace(installRoot) || !Path.IsPathFullyQualified(installRoot) || !Directory.Exists(installRoot))
            throw new InvalidOperationException("MuMu installation root missing");
        if (string.IsNullOrWhiteSpace(sdk) || !Path.IsPathFullyQualified(sdk) || Path.GetFileName(sdk) != "external_renderer_ipc.dll" || !File.Exists(sdk))
            throw new InvalidOperationException("MuMu SDK missing");
        JArray Cmd(params string[] tail) => new(new[] {"{ADB}", "-s", "{ADB_SERIAL}"}.Concat(tail));
        var commands = new JObject();
        foreach (var name in new[] {"Shell", "Click", "Swipe", "ClickKey", "InputText", "StartApp", "StartActivity", "StopApp", "Devices", "ScreencapEncode"})
            commands[name] = Cmd("shell", "false");
        foreach (var name in new[] {"Connect", "KillServer", "TestConnection"}) commands[name] = Cmd("get-state");
        commands["Monitor"] = Cmd("shell", "cat"); commands["UUID"] = Cmd("get-serialno");
        return new JObject { ["command"] = commands, ["extras"] = new JObject { ["mumu"] = new JObject {
            ["enable"] = true, ["path"] = installRoot, ["lib"] = sdk, ["index"] = instance,
            ["app_package"] = Package, ["app_cloned_index"] = clone } } }.ToString(Formatting.None);
    }

    internal static MaaController CreateController(JObject binding, string agentPath)
    {
        // Deliberately before configuration access/native allocation. There is no
        // config, environment or screenshot override for this production block.
        RequireProductionQualification();
        return Construct(binding, agentPath, null);
    }

    // The formal Owner may prepare this candidate, but it can never be armed:
    // native input is disabled, and the business factory above remains gated.
    internal static MaaController CreatePreparationController(JObject binding, string agentPath,
        Func<string, string, AdbScreencapMethods, AdbInputMethods, string, MaaCustomController>? offlineFactory)
        => Construct(binding, agentPath, offlineFactory, AdbInputMethods.None);

    // Offline proof of the same connection/options path, never production input
    // qualification. No configuration flag or UI entry can install this factory.
    internal static MaaCustomController CreateOfflineController(JObject binding,
        Func<string, string, AdbScreencapMethods, AdbInputMethods, string, MaaCustomController> factory)
    {
        ArgumentNullException.ThrowIfNull(factory);
        return (MaaCustomController)Construct(binding, "", factory);
    }

    private static MaaController Construct(JObject binding, string agentPath,
        Func<string, string, AdbScreencapMethods, AdbInputMethods, string, MaaCustomController>? offlineFactory,
        AdbInputMethods input = AdbInputMethods.EmulatorExtras)
    {
        var mumu = binding["mumu"] ?? throw new InvalidOperationException("MuMu binding missing");
        var options = Options((string)mumu["path"]!, (string)mumu["lib"]!, (int)mumu["index"]!,
            (int)mumu["app_cloned_index"]!, (string)mumu["app_package"]!);
        var adb = (string)binding["connection"]!["adb_path"]!;
        var serial = (string)binding["connection"]!["serial"]!;
        const AdbScreencapMethods screencap = AdbScreencapMethods.EmulatorExtras;
        return offlineFactory != null
            ? offlineFactory(adb, serial, screencap, input, options)
                ?? throw new InvalidOperationException("Offline MuMu factory returned null")
            // Construction must not auto-connect under the Owner lock. The
            // Owner explicitly posts the only connection after revocation checks.
            : new MaaAdbController(adb, serial, screencap, input, options, agentPath,
                LinkOption.None, CheckStatusOption.None);
    }
}
