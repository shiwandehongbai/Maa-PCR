using System;
using System.IO;
using System.Linq;
using System.Reflection;
using MaaFramework.Binding;
using MFAAvalonia.Pcr;
using Newtonsoft.Json.Linq;

internal static class CapturePerformanceChecks
{
    internal static void Run(string fixtureDirectory)
    {
        var type = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrCapturePerformance")!;
        const BindingFlags hidden = BindingFlags.Static | BindingFlags.NonPublic;
        var selected = type.GetMethod("SelectedMethod", hidden)!;
        var count = 0;
        void Check(bool value, string name) { if (!value) throw new InvalidOperationException(name); count++; }
        const int pid = 1234;
        string Create(int process = pid, int requested = 6) => $"[2026-10-16 02:42:49.958][DBG][Px{process}][Tx1][MaaAdbController.cpp][L25][MaaAdbControllerCreate] [address=fixture] [screencap_methods={requested}] [input_methods=1] [config={{}}] | enter \n";
        string Selection(string method, int process = pid) => $"[2026-10-16 02:42:50.958][INF][Px{process}][Tx1][ScreencapAgent.cpp][L251][MaaNS::CtrlUnitNs::ScreencapAgent::speed_test] The fastest method is {method} [cost=445ms] \n";
        int? Parse(string text, string serial = "fixture", int requested = 6, string[]? allowed = null)
            => ((ValueTuple<int, string>?)selected.Invoke(null, [text, pid, serial, requested,
                allowed ?? new[] { "Encode", "RawWithGzip" }]))?.Item1;
        Check(Parse(Create() + Selection("Encode")) == 2, "observed Encode");
        Check(Parse(Create() + Selection("RawWithGzip")) == 4, "observed gzip");
        Check(Parse(Create() + Selection("6")) == null, "request mask is not a backend");
        Check(Parse(Create(requested: 2) + Selection("Encode")) == null, "unexpected construction unknown");
        Check(Parse(Create() + Selection("Encode", pid + 1)) == null, "different process unknown");
        Check(Parse(Create() + Selection("Encode"), "other") == null, "different device unknown");
        Check(Parse(Create() + Create() + Selection("Encode")) == null, "multiple controllers unknown");
        Check(Parse(Create() + Selection("Encode") + Selection("RawWithGzip")) == null, "multiple selections unknown");
        Check(Parse(Create() + Selection("Encode").Replace("ScreencapAgent.cpp", "Other.cpp")) == null, "different source unknown");
        Check(Parse(Selection("Encode").Replace("02:42:50", "02:42:48") + Create()) == null, "old selection unknown");
        Check(Parse(Selection("RawWithGzip") + Create()) == 4, "rotated segments ordered by timestamps");
        Check(Parse(Create(requested: 8) + Selection("RawByNetcat"), requested: 8,
            allowed: new[] { "RawByNetcat" }) == 8, "observed raw netcat");
        Check(Parse(Create(requested: 32) + Selection("MinicapStream"), requested: 32,
            allowed: new[] { "MinicapStream" }) == 32, "observed minicap stream");
        Check(Parse(Create(requested: 64) + Selection("MuMuPlayerExtras"), requested: 64,
            allowed: new[] { "MuMuPlayerExtras" }) == 64, "observed MuMu extras");
        Check(Parse(Create(requested: 64) + Selection("LDPlayerExtras"), requested: 64,
            allowed: new[] { "LDPlayerExtras" }) == 64, "observed preconfigured LDPlayer extras");
        Check(Parse(Create(requested: 64) + Selection("AndrowsExtras"), requested: 64,
            allowed: new[] { "AndrowsExtras" }) == 64, "observed preconfigured Androws extras");
        Check(Parse(Create(requested: 64) + Selection("MuMuPlayerExtras"), requested: 6) == null,
            "extras selection outside the request mask is unknown");

        var directory = Path.Combine(fixtureDirectory, "capture-performance");
        Directory.CreateDirectory(directory);
        var display = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrMuMuDisplay+Mapping")!;
        object Mapping(int logical, string physical, string basis = "viewport_verified") =>
            Activator.CreateInstance(display, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic,
                null, [logical, physical, basis], null)!;
        var mapping = Mapping(0, "0", "logical_default_verified");
        var displayType = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrMuMuDisplay")!;
        var options = displayType.GetMethod("StandardOptions", hidden)!;
        JObject Commands(object value) => (JObject)JObject.Parse((string)options.Invoke(null, [value])!)["command"]!;
        var defaults = Commands(mapping);
        Check((string?)defaults["ScreencapEncode"]?.Last == "screencap -p 2>/dev/null", "default encoded screenshot suppresses device stderr");
        Check((string?)defaults["ScreencapRawWithGzip"]?.Last == "screencap 2>/dev/null | gzip -1", "default gzip screenshot suppresses device stderr");
        Check((string?)defaults["Click"]?.Last == "input tap {X} {Y}", "default logical input omits display flag");
        var mapped = Commands(Mapping(2, "42"));
        Check((string?)mapped["ScreencapEncode"]?.Last == "screencap -p -d 42", "encoded screenshot binds physical display");
        Check((string?)mapped["ScreencapRawWithGzip"]?.Last == "screencap -d 42 | gzip -1", "gzip screenshot binds same physical display");
        Check((string?)mapped["Click"]?.Last == "input -d 2 tap {X} {Y}", "input binds independent logical display");
        try { Commands(Mapping(2, "0")); throw new Exception("invalid screenshot mapping accepted"); }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        // Preview has no input and must drop the Android 14+ device-side warning.
        var preview = (JObject)JObject.Parse((string)displayType.GetMethod("DefaultCaptureOptions", hidden)!.Invoke(null, null)!)["command"]!;
        Check(preview.Count == 2, "preview overrides only capture commands");
        Check((string?)preview["ScreencapEncode"]?.Last == "screencap -p 2>/dev/null", "preview encoded screenshot suppresses device stderr");
        Check((string?)preview["ScreencapRawWithGzip"]?.Last == "screencap 2>/dev/null | gzip -1", "preview gzip screenshot suppresses device stderr");
        var begin = type.GetMethod("Begin", hidden)!;
        var write = type.GetMethod("Write", BindingFlags.Instance | BindingFlags.NonPublic)!;
        foreach (var rotate in new[] { false, true })
        {
            var root = Path.Combine(directory, rotate ? "rotated" : "append");
            Directory.CreateDirectory(Path.Combine(root, "debug"));
            var log = Path.Combine(root, "debug", "maafw.log");
            File.WriteAllText(log, Create(Environment.ProcessId) + Selection("Encode", Environment.ProcessId));
            var invocation = Guid.NewGuid().ToString("N");
            var boundary = begin.Invoke(null, [root, invocation, "{}", mapping, "fixture", 6,
                new[] { "Encode", "RawWithGzip" }])!;
            File.AppendAllText(log, Create(Environment.ProcessId));
            if (rotate)
            {
                File.Move(log, Path.Combine(root, "debug", "maafw.bak.2026.10.16-02.42.50.958.log"));
                File.WriteAllText(log, "");
            }
            File.AppendAllText(log, Selection("RawWithGzip", Environment.ProcessId));
            write.Invoke(boundary, null);
            var report = JObject.Parse(File.ReadAllText(Path.Combine(root, ".runtime", "capture-performance", invocation + ".json")));
            Check((int?)report["evidence_version"] == 2 && (int?)report["actual_screencap_method"] == 4,
                "startup boundary excludes old selection across rotation");
            Check((string?)report["display_binding_basis"] == "logical_default_verified"
                && (string?)report["source_manifest_sha256"] == null
                && (string?)report["observation_window"] == "connection_only", "connection scope and missing manifest stay explicit");
            Check(report["native_log_segments"] is JArray segments && segments.Count == (rotate ? 2 : 1)
                && segments[0]?["sha256"]?.Value<string>()?.Length == 64, "native segment fingerprints");
            write.Invoke(boundary, null);
            Check(Directory.GetFiles(Path.Combine(root, ".runtime", "capture-performance")).Length == 1, "write is idempotent");
        }
        // Axis capture schemes: MuMu layout parsing and mask selection, no device.
        var muMuRoot = displayType.GetMethod("MuMuRoot", BindingFlags.Static | BindingFlags.NonPublic)!;
        var layoutRoot = Path.Combine(directory, "mumu-layout");
        Directory.CreateDirectory(Path.Combine(layoutRoot, "shell"));
        File.WriteAllText(Path.Combine(layoutRoot, "shell", "adb.exe"), "");
        string Slashed(string value) => value.Replace('\\', '/');
        Check(string.Equals(Slashed((string)muMuRoot.Invoke(null, [Path.Combine(layoutRoot, "shell", "adb.exe")])!),
            Slashed(Path.GetFullPath(layoutRoot)), StringComparison.OrdinalIgnoreCase), "mumu_root_shell_layout");
        var legacyShell = Path.Combine(layoutRoot, "nx_device", "12.0", "shell");
        Directory.CreateDirectory(legacyShell);
        File.WriteAllText(Path.Combine(legacyShell, "adb.exe"), "");
        Check(string.Equals(Slashed((string)muMuRoot.Invoke(null, [Path.Combine(legacyShell, "adb.exe")])!),
            Slashed(Path.GetFullPath(layoutRoot)), StringComparison.OrdinalIgnoreCase), "mumu_root_legacy_layout");
        try
        {
            muMuRoot.Invoke(null, [Path.Combine(layoutRoot, "shell", "not-adb.exe")]);
            throw new Exception("non-MuMu adb accepted");
        }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        var axisCapture = displayType.GetMethod("AxisCapture", BindingFlags.Static | BindingFlags.NonPublic)!;
        object AxisBinding() => new JObject { ["connection"] = new JObject {
            ["adb_path"] = Path.Combine(layoutRoot, "shell", "adb.exe"), ["serial"] = "127.0.0.1:16384" } };
        (AdbScreencapMethods Methods, string Options, string[] Allowed) Axis(string backend, object target, string? verified = null)
            => ((AdbScreencapMethods, string, string[]))axisCapture.Invoke(null, [backend, AxisBinding(), target, verified])!;
        var defaultsAxis = Axis(PcrAxisRunner.RawGzipBackend, mapping);
        Check((defaultsAxis.Methods & AdbScreencapMethods.Encode) != 0
            && (defaultsAxis.Methods & AdbScreencapMethods.RawWithGzip) != 0
            && defaultsAxis.Allowed.Contains("Encode") && defaultsAxis.Allowed.Contains("RawWithGzip"),
            "default_axis_scheme_keeps_lossless_pair");
        var encodeAxis = Axis(PcrAxisRunner.EncodeBackend, mapping);
        Check(encodeAxis.Methods == AdbScreencapMethods.Encode
            && encodeAxis.Allowed.Length == 1 && encodeAxis.Allowed[0] == "Encode",
            "encode_axis_scheme_requests_one_method");
        foreach (var backend in new[] { PcrAxisRunner.RawNetcatBackend, PcrAxisRunner.MinicapStreamBackend,
                     PcrAxisRunner.EmulatorExtrasBackend })
        {
            try
            {
                Axis(backend, Mapping(2, "42"));
                throw new Exception("non-default display accepted for " + backend);
            }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }
        }
        try
        {
            Axis("bogus", mapping);
            throw new Exception("unknown capture backend accepted");
        }
        catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException) { count++; }

        // MuMu 12 v4 can report is_android_started=false on a usable instance once
        // the start sequence finished; readiness must accept the explicit process +
        // start_finished pair and still reject a missing process/error/typed flag.
        var muMuReady = displayType.GetMethod("MuMuInstanceReady", BindingFlags.Static | BindingFlags.NonPublic)!;
        bool Ready(string json) => (bool)muMuReady.Invoke(null, [JObject.Parse(json)])!;
        Check(Ready("{\"error_code\":0,\"is_android_started\":true,\"is_process_started\":true,\"player_state\":\"start_finished\"}"),
            "mumu_ready_with_android_started");
        Check(Ready("{\"error_code\":0,\"is_android_started\":false,\"is_process_started\":true,\"player_state\":\"start_finished\"}"),
            "mumu_ready_when_android_flag_lags_after_start_finished");
        Check(!Ready("{\"error_code\":0,\"is_android_started\":false,\"is_process_started\":true,\"player_state\":\"starting\"}"),
            "mumu_not_ready_before_start_finished");
        Check(!Ready("{\"error_code\":0,\"is_android_started\":true,\"is_process_started\":false,\"player_state\":\"start_finished\"}"),
            "mumu_not_ready_without_process");
        Check(!Ready("{\"error_code\":1,\"is_android_started\":true,\"is_process_started\":true,\"player_state\":\"start_finished\"}"),
            "mumu_not_ready_with_error_code");
        Check(!Ready("{\"error_code\":0,\"is_android_started\":\"true\",\"is_process_started\":true,\"player_state\":\"starting\"}"),
            "mumu_not_ready_with_non_boolean_flag");

        Console.WriteLine($"PCR capture performance checks passed: {count}; real device inputs=0");
    }
}
