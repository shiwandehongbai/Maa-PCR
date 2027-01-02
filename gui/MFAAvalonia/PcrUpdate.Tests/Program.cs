using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using Newtonsoft.Json.Linq;
using SukiUI.MessageBox;

if (args.Length == 2 && Path.IsPathFullyQualified(args[0]) && args[1] == "--player-logs-only")
{
    PlayerLogChecks.CheckTransitionExports(args[0]);
    Console.WriteLine("Player feedback export checks passed.");
    return 0;
}

if (args.Length > 0 && args[0] == LaunchForwardingChecks.Argument)
    return LaunchForwardingChecks.Run(args[1..]);

if (args.Length == 2 && Path.IsPathFullyQualified(args[0]) && args[1] is "--startup-launch-marker" or "--startup-hold-marker")
{
    File.AppendAllText(args[0], "launched\n");
    if (args[1] == "--startup-hold-marker") await Task.Delay(TimeSpan.FromSeconds(30));
    return 0;
}

if (args.Length == 2 && Path.IsPathFullyQualified(args[0]) && args[1] == "--ocr-lock-crash")
{
    using var held = new FileStream(Path.Combine(args[0], ".quota-lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    Environment.Exit(17); // Skip managed cleanup while the test child owns the OS lock.
}

if (args.Length == 2 && Path.IsPathFullyQualified(args[0]) && args[1] == "--global-settings-peer")
{
    try { PersistenceRecoveryChecks.RunGlobalSettingsPeer(args[0]); return 0; }
    catch (Exception ex) { Console.Error.WriteLine(ex); return 1; }
}

if (args.Length is not (1 or 2 or 3) || !Path.IsPathFullyQualified(args[0])
    || args.Length == 2 && args[1] is not ("--accelerate-only" or "--controls-only" or "--persistence-only" or "--startup-actions-only" or "--startup-restart-fixture")
    || args.Length == 3 && (args[1] is not ("--startup-actions-only" or "--startup-restart-fixture") || !Path.IsPathFullyQualified(args[2])))
{
    Console.Error.WriteLine("PCR GUI update checks: an absolute evidence directory is required.");
    return 2;
}
// Any finish path reached by these checks stays display-only: no real toast or sound.
using var noticeScope = PlayerLogChecks.SilenceTaskNotice();
try
{
if (args.Length == 2 && args[1] == "--accelerate-only")
{
    var accelerated = AccelerateChecks.Run();
    Console.WriteLine($"PCR accelerate checks passed: {accelerated}; offline literals only; game inputs=0");
    return 0;
}
if (args.Length >= 2 && args[1] is "--startup-actions-only" or "--startup-restart-fixture")
{
    StartupActionsChecks.Run(args[0], args[1] == "--startup-restart-fixture", args.Length == 3 ? args[2] : null);
    return 0;
}
if (args.Length == 2 && args[1] == "--persistence-only")
{
    PersistenceRecoveryChecks.Run(args[0]);
    return 0;
}
if (args.Length == 2)
{
    UpdateViewChecks.Run(args[0]);
    return 0;
}
var count = 0;
if (LaunchForwardingChecks.Run([]) != 0) return 1;
AppPathsChecks.Run();
await FeedbackArchiveChecks.Run(args[0]);
count += NetworkProxyChecks.Run();
count += LabyrinthNetworkChecks.Run();
void Require(bool value, string test)
{
    if (!value) throw new InvalidOperationException(test);
    count++;
}
void Rejected(string json)
{
    try { PcrSoftwareUpdateService.RequireCheckResponse(JObject.Parse(json)); }
    catch (InvalidOperationException) { count++; return; }
    throw new InvalidOperationException("invalid_update_response_accepted");
}
void CreateJunction(string link, string target)
{
    var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("ComSpec") ?? "cmd.exe",
        "/d /c mklink /J \"" + link + "\" \"" + target + "\"")
    {
        UseShellExecute = false,
        CreateNoWindow = true,
        RedirectStandardOutput = true,
        RedirectStandardError = true
    };
    using var process = Process.Start(start) ?? throw new InvalidOperationException("junction_fixture_not_started");
    process.WaitForExit();
    var output = process.StandardOutput.ReadToEnd() + process.StandardError.ReadToEnd();
    if (process.ExitCode != 0 || (File.GetAttributes(link) & FileAttributes.ReparsePoint) == 0)
        throw new InvalidOperationException("junction_fixture_failed: " + output);
}
Require(!PcrSoftwareUpdateService.InstallConfirmed(null), "closed_confirmation_cancels_without_null_reference");
Require(PcrSoftwareUpdateService.InstallConfirmed(SukiMessageBoxResult.Yes), "explicit_yes_confirms_install");
Require(!PcrSoftwareUpdateService.InstallConfirmed(SukiMessageBoxResult.No), "no_cancels_install");
Require(!PcrSoftwareUpdateService.InstallConfirmed(SukiMessageBoxResult.Close), "close_cancels_install");
Require(!PcrSoftwareUpdateService.InstallConfirmed("Yes"), "untyped_confirmation_is_not_authorization");
var configureProxy = typeof(PcrSoftwareUpdateService).GetMethod("ConfigureProxy", BindingFlags.Static | BindingFlags.NonPublic)!;
var proxyModeType = typeof(VersionUpdateSettingsUserControlModel.UpdateProxyMode);
object Mode(string name) => Enum.Parse(proxyModeType, name);
foreach (var command in new[] { "inspect", "launch" })
{
    var process = new ProcessStartInfo();
    process.Environment["HTTPS_PROXY"] = "unchanged";
    configureProxy.Invoke(null, new object[] { process, command, Mode("Custom"), "broken-offline-proxy" });
    Require(process.Environment["HTTPS_PROXY"] == "unchanged", command + "_ignores_online_proxy_settings");
}
foreach (var command in new[] { "check", "download" })
{
    // 无代理：显式直连，并清掉可能继承的桌面代理。
    var none = new ProcessStartInfo();
    none.Environment["HTTPS_PROXY"] = "http://system.invalid:1";
    none.Environment["HTTP_PROXY"] = "http://system.invalid:1";
    configureProxy.Invoke(null, new object[] { none, command, Mode("None"), "127.0.0.1:7890" });
    Require(!none.Environment.ContainsKey("HTTPS_PROXY") && !none.Environment.ContainsKey("HTTP_PROXY")
        && none.Environment["NO_PROXY"] == "*", command + "_no_proxy_forces_direct");

    // 跟随系统：不改动子进程环境，由系统代理决定。
    var follow = new ProcessStartInfo();
    follow.Environment.Remove("NO_PROXY");
    follow.Environment["HTTPS_PROXY"] = "system-unchanged";
    configureProxy.Invoke(null, new object[] { follow, command, Mode("FollowSystem"), "127.0.0.1:7890" });
    Require(follow.RedirectStandardInput && follow.ArgumentList.Contains("--system-proxy"),
        command + "_follow_system_resolves_each_request");

    // 自定义代理：写入 HTTP 与 HTTPS 两个环境变量。
    var custom = new ProcessStartInfo();
    custom.Environment["NO_PROXY"] = command == "check" ? "*" : "github.com";
    configureProxy.Invoke(null, new object[] { custom, command, Mode("Custom"), "127.0.0.1:7890" });
    Require(custom.Environment["HTTPS_PROXY"] == "http://127.0.0.1:7890"
        && custom.Environment["HTTP_PROXY"] == "http://127.0.0.1:7890"
        && !custom.Environment.ContainsKey("NO_PROXY") && !custom.RedirectStandardInput,
        command + "_custom_proxy_overrides_inherited_bypass");

    try
    {
        configureProxy.Invoke(null, new object[] { custom, command, Mode("Custom"), "socks5://127.0.0.1:7890" });
        throw new InvalidOperationException("unsupported_online_proxy_accepted");
    }
    catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException { Message: "unsupported_proxy_use_http_https" }) { count++; }

    try
    {
        configureProxy.Invoke(null, new object[] { custom, command, Mode("Custom"), "   " });
        throw new InvalidOperationException("empty_custom_proxy_accepted");
    }
    catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException { Message: var message } && message.Contains("自定义代理")) { count++; }
}
var inspected = new JObject {
    ["status"] = "validated", ["current_revision"] = 52, ["current_version"] = "v0.1.8",
    ["revision"] = 53, ["version"] = "v0.1.8-r53-candidate", ["archive_kind"] = "delta",
    ["manifest_sha256"] = new string('a', 64), ["archive_sha256"] = new string('b', 64) };
Require(PcrSoftwareUpdateService.LocalPackageSummary(inspected).Contains("增量补丁")
    && PcrSoftwareUpdateService.LocalPackageSummary(inspected).EndsWith("v0.1.8 → v0.1.8-r53-candidate。"), "verified_local_target_before_confirmation");
inspected["archive_kind"] = "full";
Require(PcrSoftwareUpdateService.LocalPackageSummary(inspected).Contains("完整运行包"), "verified_full_package_summary");
foreach (var field in new[] { "status", "current_revision", "current_version", "revision", "version", "archive_kind", "manifest_sha256", "archive_sha256" })
{
    var invalid = (JObject)inspected.DeepClone();
    invalid.Remove(field);
    try { PcrSoftwareUpdateService.LocalPackageSummary(invalid); }
    catch (InvalidOperationException) { count++; continue; }
    throw new InvalidOperationException("invalid_local_summary_accepted:" + field);
}
Require(PcrSoftwareUpdateService.FailureMessage("archive_manifest_missing").Contains("交付 ZIP"), "delivery_wrapper_guidance");
Require(PcrSoftwareUpdateService.FailureMessage("update_not_newer").Contains("专用替换工具"), "same_revision_test_package_guidance");
Require(PcrSoftwareUpdateService.FailureMessage("patch_base_or_target_mismatch").Contains("不匹配"), "wrong_patch_guidance");
Require(PcrSoftwareUpdateService.FailureMessage("unexpected_error").Contains("unexpected_error"), "unknown_error_keeps_diagnostic_code");
var operation = typeof(PcrSoftwareUpdateService).GetField("operation", BindingFlags.Static | BindingFlags.NonPublic)!;
operation.SetValue(null, 1);
try
{
    await PcrSoftwareUpdateService.InstallOnlineAsync();
    await PcrSoftwareUpdateService.RecoverAsync();
    Require((int)operation.GetValue(null)! == 1, "busy_update_does_not_open_another_confirmation");
}
finally { operation.SetValue(null, 0); }
PcrSoftwareUpdateService.RequireCheckResponse(JObject.Parse("{\"status\":\"up_to_date\",\"current_revision\":39}"));
count++;
PcrSoftwareUpdateService.RequireCheckResponse(JObject.Parse("{\"status\":\"update_available\",\"current_revision\":39,\"revision\":40,\"version\":\"v0.1.1\",\"asset\":{}}"));
count++;
Rejected("{\"status\":\"up_to_date\",\"current_revision\":\"39\"}");
Rejected("{\"status\":\"update_available\",\"current_revision\":39,\"revision\":38,\"version\":\"v0.1.1\",\"asset\":{}}");
Rejected("{\"status\":\"update_available\",\"current_revision\":39,\"revision\":39,\"version\":\"v0.1.1\",\"asset\":{}}");
Rejected("{\"status\":\"update_available\",\"current_revision\":39,\"revision\":40,\"version\":\"\",\"asset\":{}}");
Rejected("{\"status\":\"update_available\",\"current_revision\":39,\"revision\":40,\"version\":\"v0.1.1\"}");
Rejected("{\"status\":\"failed\",\"current_revision\":39}");
Require(PcrSoftwareUpdateService.DownloadProgress(JObject.Parse("{\"phase\":\"download\",\"bytes\":50,\"total\":100}")) == 50,
    "python_download_progress_contract");
Require(PcrSoftwareUpdateService.DownloadProgress(JObject.Parse("{\"stage\":\"download\",\"bytes\":50,\"total\":100}")) == null,
    "unknown_progress_message_ignored");
Require(PcrSoftwareUpdateService.DownloadProgress(JObject.Parse("{\"phase\":\"download\",\"bytes\":\"50\",\"total\":100}")) == null,
    "non_integer_progress_ignored");
Require(PcrSoftwareUpdateService.DownloadProgress(JObject.Parse("{\"phase\":\"download\",\"bytes\":101,\"total\":100}")) == null,
    "out_of_range_progress_ignored");
Require(PcrSoftwareUpdateService.DownloadProgress(JObject.Parse("{\"phase\":\"download\",\"bytes\":0,\"total\":0}")) == null,
    "zero_total_progress_ignored");
count += AccelerateChecks.Run();
var testRoot = Path.Combine(args[0], "gui-update-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(testRoot);
Require(PcrSoftwareUpdateService.InstalledVersion(testRoot) == "Maa-PCR（开发模式）", "missing_manifest_is_not_a_release");
File.WriteAllText(Path.Combine(testRoot, "package-manifest.json"), "{\"update\":{\"revision\":39,\"version\":\"v0.1.0\"}}");
Require(PcrSoftwareUpdateService.InstalledVersion(testRoot) == "v0.1.0", "installed_business_version");
File.WriteAllText(Path.Combine(testRoot, "package-manifest.json"), "{\"update\":{\"revision\":53,\"version\":\"v0.1.9\"}}");
Require(PcrSoftwareUpdateService.InstalledVersion(testRoot) == "v0.1.9", "updated_manifest_replaces_display_version");
void CheckShopTrial()
{
    const string channel = "labyrinth-shop-v1";
    var trialRoot = Directory.CreateDirectory(Path.Combine(testRoot, "shop-trial")).FullName;
    string Display(JObject manifest)
    {
        File.WriteAllText(Path.Combine(trialRoot, "package-manifest.json"), manifest.ToString());
        return PcrSoftwareUpdateService.InstalledVersion(trialRoot);
    }
    foreach (var (revision, tag, label) in new[] {
        (4901, "v0.4.901", "v0.4.901 群测1"), (4902, "v0.4.902", "v0.4.902 群测2"),
        (4903, "v0.4.903", "v0.4.903 群测3") })
    {
        var trial = new JObject {
            ["update"] = new JObject { ["revision"] = revision, ["version"] = tag },
            ["status"] = "release_staging", ["distribution_ready"] = false, ["preview_channel"] = channel };
        Require(Display(trial) == label, "shop_trial_label_" + revision);
        foreach (var key in new[] { "status", "distribution_ready", "preview_channel" })
        {
            var missing = (JObject)trial.DeepClone();
            missing.Remove(key);
            Require(Display(missing) == tag, "unmarked_install_" + key);
        }
        foreach (var (key, value) in new (string, JToken)[] {
            ("status", "release"), ("distribution_ready", true), ("distribution_ready", "false"),
            ("preview_channel", "other"), ("update", new JObject { ["revision"] = 4900, ["version"] = "v0.4.900" }),
            ("update", new JObject { ["revision"] = 4904, ["version"] = "v0.4.904" }) })
        {
            var mismatch = (JObject)trial.DeepClone();
            mismatch[key] = value;
            Require(!Display(mismatch).Contains("群测"), "trial_label_rejects_" + key);
        }
    }
    void Check(int current, string currentTag, int target, string targetTag, string? marker, string kind, bool allowed)
    {
        var response = new JObject {
            ["status"] = "update_available", ["current_revision"] = current, ["current_version"] = currentTag,
            ["revision"] = target, ["version"] = targetTag, ["asset"] = new JObject { ["kind"] = kind } };
        if (marker != null) response["preview_channel"] = marker;
        if (allowed) { PcrSoftwareUpdateService.RequireCheckResponse(response); count++; }
        else Rejected(response.ToString());
        response.Remove("asset");
        response["status"] = "validated";
        response["archive_kind"] = kind;
        response["manifest_sha256"] = new string('a', 64);
        response["archive_sha256"] = new string('b', 64);
        try
        {
            var summary = PcrSoftwareUpdateService.LocalPackageSummary(response);
            Require(allowed && summary.EndsWith(" → " + targetTag + "。"), "trial_archive_target_" + targetTag);
        }
        catch (InvalidOperationException ex) when (!allowed && ex.Message == "invalid_update_response") { count++; }
    }
    Check(4901, "v0.4.901", 4001, "v0.4.1", channel, "full", true);
    Check(4901, "v0.4.901", 4900, "v0.4.900", channel, "full", true);
    Check(4901, "v0.4.901", 4000, "v0.4.0", channel, "full", false);
    Check(4901, "v0.4.901", 4901, "v0.4.901", channel, "full", false);
    Check(4901, "v0.4.901", 4001, "v0.4.1", channel, "delta", false);
    Check(4901, "v0.4.901", 4001, "v0.4.1", channel, "", false);
    Check(4901, "v0.4.901", 4001, "v0.4.1", null, "full", false);
    Check(4901, "v0.4.901", 4001, "v0.4.1", "other", "full", false);
    Check(4901, "v0.4.901", 4001, "v0.4.2", channel, "full", false);
    Check(4901, "v0.4.902", 4001, "v0.4.1", channel, "full", false);
    Check(4901, "v0.4.901", 4902, "v0.4.902", null, "full", true);
    Check(4902, "v0.4.902", 4001, "v0.4.1", channel, "full", true);
    Check(4902, "v0.4.902", 4900, "v0.4.900", channel, "full", true);
    Check(4902, "v0.4.902", 4000, "v0.4.0", channel, "full", false);
    Check(4902, "v0.4.902", 4901, "v0.4.901", channel, "full", false);
    Check(4902, "v0.4.902", 4902, "v0.4.902", channel, "full", false);
    Check(4902, "v0.4.902", 4001, "v0.4.1", channel, "delta", false);
    Check(4902, "v0.4.902", 4001, "v0.4.1", null, "full", false);
    Check(4902, "v0.4.902", 4001, "v0.4.1", "other", "full", false);
    Check(4902, "v0.4.901", 4001, "v0.4.1", channel, "full", false);
    Check(4000, "v0.4.0", 4903, "v0.4.903", null, "full", true);
    Check(4901, "v0.4.901", 4903, "v0.4.903", null, "full", true);
    Check(4902, "v0.4.902", 4903, "v0.4.903", null, "full", true);
    Check(4903, "v0.4.903", 4001, "v0.4.1", channel, "full", true);
    Check(4903, "v0.4.903", 4900, "v0.4.900", channel, "full", true);
    Check(4903, "v0.4.903", 4000, "v0.4.0", channel, "full", false);
    Check(4903, "v0.4.903", 4901, "v0.4.901", channel, "full", false);
    Check(4903, "v0.4.903", 4902, "v0.4.902", channel, "full", false);
    Check(4903, "v0.4.903", 4903, "v0.4.903", channel, "full", false);
    Check(4903, "v0.4.903", 4001, "v0.4.1", channel, "delta", false);
    Check(4903, "v0.4.903", 4001, "v0.4.1", null, "full", false);
    Check(4903, "v0.4.903", 4001, "v0.4.1", "other", "full", false);
    Check(4903, "v0.4.902", 4001, "v0.4.1", channel, "full", false);
    Check(4904, "v0.4.904", 4001, "v0.4.1", channel, "full", false);
    Check(4000, "v0.4.0", 4001, "v0.4.1", null, "delta", true);
    Check(4002, "v0.4.2", 4001, "v0.4.1", channel, "full", false);
}
CheckShopTrial();
var sitePackages = Path.Combine(testRoot, "runtime", "python", "Lib", "site-packages");
var oldMaaMetadata = Path.Combine(sitePackages, "maafw-5.13.0.dist-info");
var newMaaMetadata = Path.Combine(sitePackages, "maafw-5.16.1.dist-info");
Directory.CreateDirectory(Path.Combine(oldMaaMetadata, "licenses"));
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(oldMaaMetadata), "legacy_metadata_preserved_without_replacement");
Directory.CreateDirectory(newMaaMetadata);
File.WriteAllText(Path.Combine(newMaaMetadata, "METADATA"), "Version: v5.16.1\n");
var metadataUpdateMarker = Path.Combine(testRoot, ".runtime", "player-maintenance", "update-in-progress.json");
Directory.CreateDirectory(Path.GetDirectoryName(metadataUpdateMarker)!);
File.WriteAllText(metadataUpdateMarker, "{}");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(oldMaaMetadata), "legacy_metadata_preserved_while_update_incomplete");
File.Delete(metadataUpdateMarker);
var retainedLicense = Path.Combine(oldMaaMetadata, "licenses", "LICENSE.md");
File.WriteAllText(retainedLicense, "keep");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(File.ReadAllText(retainedLicense) == "keep", "legacy_metadata_with_files_preserved");
File.Delete(retainedLicense);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(oldMaaMetadata) && File.Exists(Path.Combine(newMaaMetadata, "METADATA")),
    "empty_legacy_metadata_pruned_without_touching_current_metadata");
var oldDataMetadata = Path.Combine(sitePackages, "pcr_data-0.4.0.dist-info");
var newDataMetadata = Path.Combine(sitePackages, "pcr_data-0.7.1.dist-info");
Directory.CreateDirectory(Path.Combine(oldDataMetadata, "licenses"));
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(oldDataMetadata), "pcr_data_preserved_without_replacement");
Directory.CreateDirectory(newDataMetadata);
var dataMetadata = Path.Combine(newDataMetadata, "METADATA");
File.WriteAllText(dataMetadata, "Name: pcr-data\nVersion: 0.7.1\n");
File.WriteAllText(metadataUpdateMarker, "{}");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(oldDataMetadata), "pcr_data_preserved_during_update");
File.Delete(metadataUpdateMarker);
var oldNotice = Path.Combine(oldDataMetadata, "licenses", "NOTICE");
File.WriteAllText(oldNotice, "keep");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(File.ReadAllText(oldNotice) == "keep", "pcr_data_preserves_remaining_license");
File.Delete(oldNotice);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(oldDataMetadata) && File.ReadAllText(dataMetadata).Contains("Version: 0.7.1"),
    "empty_pcr_data_metadata_pruned_independently_of_maafw");
var lowerDataMetadata = Path.Combine(sitePackages, "pcr_data-0.1.0.dist-info");
Directory.CreateDirectory(lowerDataMetadata);
var nestedDataMetadata = Path.Combine(sitePackages, "pcr_data-0.3.0.dist-info");
Directory.CreateDirectory(Path.Combine(nestedDataMetadata, "licenses", "nested", "deeper"));
Directory.CreateDirectory(Path.Combine(nestedDataMetadata, "share", "empty"));
var lowerMaaMetadata = Path.Combine(sitePackages, "maafw-5.9.0.dist-info");
Directory.CreateDirectory(Path.Combine(lowerMaaMetadata, "licenses", "nested", "deeper"));
var newerDataMetadata = Path.Combine(sitePackages, "pcr_data-0.8.0.dist-info");
Directory.CreateDirectory(Path.Combine(newerDataMetadata, "licenses", "deep"));
var newerMaaMetadata = Path.Combine(sitePackages, "maafw-5.17.0.dist-info");
Directory.CreateDirectory(Path.Combine(newerMaaMetadata, "licenses"));
var unparsedDataMetadata = Path.Combine(sitePackages, "pcr_data-0.3.0rc1.dist-info");
Directory.CreateDirectory(Path.Combine(unparsedDataMetadata, "licenses"));
var shortDataMetadata = Path.Combine(sitePackages, "pcr_data-0.3.dist-info");
Directory.CreateDirectory(Path.Combine(shortDataMetadata, "licenses"));
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(lowerDataMetadata) && !Directory.Exists(nestedDataMetadata) && !Directory.Exists(lowerMaaMetadata),
    "lower_version_metadata_globs_pruned_with_arbitrary_empty_depth");
Require(Directory.Exists(newerDataMetadata) && Directory.Exists(Path.Combine(newerDataMetadata, "licenses", "deep"))
    && Directory.Exists(newerMaaMetadata) && Directory.Exists(Path.Combine(newerMaaMetadata, "licenses"))
    && Directory.Exists(newMaaMetadata) && Directory.Exists(newDataMetadata),
    "equal_or_newer_metadata_preserved");
Require(Directory.Exists(Path.Combine(unparsedDataMetadata, "licenses")) && Directory.Exists(Path.Combine(shortDataMetadata, "licenses")),
    "unparseable_version_metadata_preserved");
var gatedMetadata = Path.Combine(sitePackages, "pcr_data-0.3.1.dist-info");
Directory.CreateDirectory(Path.Combine(gatedMetadata, "licenses", "nested"));
var otherRepository = Path.Combine(testRoot, "other-repository");
Directory.CreateDirectory(otherRepository);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, otherRepository);
Require(Directory.Exists(Path.Combine(gatedMetadata, "licenses", "nested")),
    "legacy_metadata_preserved_when_repository_differs");
var testManifest = Path.Combine(testRoot, "package-manifest.json");
var savedTestManifest = File.ReadAllBytes(testManifest);
File.Delete(testManifest);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(Path.Combine(gatedMetadata, "licenses", "nested")),
    "legacy_metadata_preserved_without_package_manifest");
File.WriteAllBytes(testManifest, savedTestManifest);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(gatedMetadata), "nested_legacy_metadata_pruned_once_gates_pass");
var fileRootMetadata = Path.Combine(sitePackages, "pcr_data-0.2.1.dist-info");
Directory.CreateDirectory(Path.Combine(fileRootMetadata, "licenses", "nested"));
File.WriteAllText(Path.Combine(fileRootMetadata, "RECORD"), "keep");
var deepFileMetadata = Path.Combine(sitePackages, "pcr_data-0.2.2.dist-info");
Directory.CreateDirectory(Path.Combine(deepFileMetadata, "licenses", "deep"));
Directory.CreateDirectory(Path.Combine(deepFileMetadata, "licenses", "empty-sibling", "deeper"));
File.WriteAllText(Path.Combine(deepFileMetadata, "licenses", "deep", "NOTICE"), "keep");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(File.Exists(Path.Combine(fileRootMetadata, "RECORD"))
    && Directory.Exists(Path.Combine(fileRootMetadata, "licenses", "nested")),
    "legacy_metadata_with_root_file_preserved_with_empty_subdirectories");
Require(File.Exists(Path.Combine(deepFileMetadata, "licenses", "deep", "NOTICE"))
    && Directory.Exists(Path.Combine(deepFileMetadata, "licenses", "empty-sibling", "deeper")),
    "legacy_metadata_with_nested_file_preserved_with_empty_subdirectories");
var junctionTarget = Path.Combine(testRoot, "legacy-junction-target");
Directory.CreateDirectory(Path.Combine(junctionTarget, "licenses", "nested"));
var junctionMetadata = Path.Combine(sitePackages, "pcr_data-0.2.3.dist-info");
CreateJunction(junctionMetadata, junctionTarget);
var nestedJunctionTarget = Path.Combine(testRoot, "nested-junction-target");
Directory.CreateDirectory(Path.Combine(nestedJunctionTarget, "empty", "deeper"));
var nestedJunctionMetadata = Path.Combine(sitePackages, "pcr_data-0.2.4.dist-info");
Directory.CreateDirectory(Path.Combine(nestedJunctionMetadata, "licenses", "empty-sibling", "deeper"));
CreateJunction(Path.Combine(nestedJunctionMetadata, "licenses", "linked"), nestedJunctionTarget);
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require((File.GetAttributes(junctionMetadata) & FileAttributes.ReparsePoint) != 0
    && Directory.Exists(Path.Combine(junctionTarget, "licenses", "nested")),
    "legacy_junction_metadata_preserved_with_target");
Require((File.GetAttributes(Path.Combine(nestedJunctionMetadata, "licenses", "linked")) & FileAttributes.ReparsePoint) != 0
    && Directory.Exists(Path.Combine(nestedJunctionMetadata, "licenses", "empty-sibling", "deeper"))
    && Directory.Exists(Path.Combine(nestedJunctionTarget, "empty", "deeper")),
    "nested_junction_preserves_entire_legacy_metadata_tree");
var maaCurrentMetadata = Path.Combine(newMaaMetadata, "METADATA");
var savedMaaCurrentMetadata = File.ReadAllBytes(maaCurrentMetadata);
File.Delete(maaCurrentMetadata);
var independentOldMaa = Path.Combine(sitePackages, "maafw-5.15.0.dist-info");
var independentOldData = Path.Combine(sitePackages, "pcr_data-0.3.2.dist-info");
Directory.CreateDirectory(Path.Combine(independentOldMaa, "licenses", "deep"));
Directory.CreateDirectory(Path.Combine(independentOldData, "licenses", "deep"));
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(Directory.Exists(independentOldMaa) && !Directory.Exists(independentOldData),
    "pcr_data_cleanup_independent_of_missing_maafw_replacement");
File.WriteAllBytes(maaCurrentMetadata, savedMaaCurrentMetadata);
File.Delete(dataMetadata);
var dependentOldData = Path.Combine(sitePackages, "pcr_data-0.3.3.dist-info");
Directory.CreateDirectory(Path.Combine(dependentOldData, "licenses", "deep"));
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(independentOldMaa) && Directory.Exists(dependentOldData),
    "maafw_cleanup_independent_of_missing_pcr_data_replacement");
File.WriteAllText(dataMetadata, "Name: pcr-data\nVersion: 0.7.1\n");
PcrRuntimePaths.RemoveEmptyLegacyMaaMetadata(testRoot, testRoot);
Require(!Directory.Exists(dependentOldData) && File.Exists(dataMetadata) && File.Exists(maaCurrentMetadata),
    "replacement_metadata_restored_and_remaining_legacy_pruned");
var displayManifest = Path.Combine(AppContext.BaseDirectory, "package-manifest.json");
if (Directory.Exists(displayManifest)) throw new InvalidOperationException("display_manifest_fixture_is_directory");
var savedDisplayManifest = File.Exists(displayManifest) ? File.ReadAllBytes(displayManifest) : null;
try
{
    var versionRoot = (MFAAvalonia.ViewModels.Windows.RootViewModel)System.Runtime.CompilerServices.RuntimeHelpers.GetUninitializedObject(
        typeof(MFAAvalonia.ViewModels.Windows.RootViewModel));
    var versionSamples = new List<(int Revision, string Version)> { (53, "v0.1.9"), (57, "v0.1.12"), (88, "v0.2.0"), (89, "v0.2.1"), (90, "v0.2.2"), (91, "v0.2.3"), (92, "v0.2.4"), (93, "v0.2.5"), (94, "v0.2.6"), (95, "v0.2.7"), (96, "v0.2.8"), (97, "v0.2.9") };
    if (savedDisplayManifest is not null)
    {
        var installed = JObject.Parse(Encoding.UTF8.GetString(savedDisplayManifest))["update"]!;
        versionSamples.Add((installed["revision"]!.Value<int>(), installed["version"]!.Value<string>()!));
    }
    foreach (var sample in versionSamples)
    {
        File.WriteAllText(displayManifest, new JObject { ["update"] = new JObject {
            ["revision"] = sample.Revision, ["version"] = sample.Version } }.ToString());
        var expectedVersion = sample.Version;
        Require(MFAAvalonia.ViewModels.Windows.RootViewModel.Version == expectedVersion,
            "pcr_version_reads_replaced_manifest_R" + sample.Revision);
        versionRoot.ShowResourceVersion("0.1.3-alpha");
        Require(versionRoot.ResourceVersion == expectedVersion,
            "pcr_header_ignores_legacy_interface_version_R" + sample.Revision);
        versionRoot.ShowResourceVersion("debug");
        Require(versionRoot.ResourceVersion == expectedVersion,
            "pcr_header_keeps_manifest_identity_on_resource_reload_R" + sample.Revision);
        var title = (string)new MFAAvalonia.Helper.Converters.TitleConverter().Convert(
            new object?[] { null, false, "Maa-PCR", MFAAvalonia.ViewModels.Windows.RootViewModel.Version,
                "PCR Alpha", versionRoot.ResourceVersion, true }, typeof(string), null, System.Globalization.CultureInfo.InvariantCulture)!;
        Require(title.Contains(expectedVersion) && !title.Contains("0.1.3-alpha")
            && (sample.Revision != 57 || !title.Contains("v0.1.9")),
            "pcr_window_title_uses_replaced_manifest_R" + sample.Revision);
        Console.WriteLine($"PCR installed version display verified: {expectedVersion}");
    }
}
finally
{
    if (savedDisplayManifest is null) File.Delete(displayManifest);
    else File.WriteAllBytes(displayManifest, savedDisplayManifest);
}
Require(savedDisplayManifest is null ? !File.Exists(displayManifest)
    : File.ReadAllBytes(displayManifest).AsSpan().SequenceEqual(savedDisplayManifest),
    "display_manifest_fixture_restored_byte_for_byte");
File.WriteAllText(Path.Combine(testRoot, "package-manifest.json"), "{\"update\":{\"revision\":\"39\",\"version\":\"v2.16.6\"}}");
Require(PcrSoftwareUpdateService.InstalledVersion(testRoot) == "Maa-PCR（版本清单无效）", "gui_semver_is_not_business_revision");
foreach (var (version, number, valid) in new[] {
    ("v0.2.23", 111, true), ("v0.3.0", 3000, true), ("v0.3.1", 3001, true),
    ("v0.3.999", 3999, true), ("v0.4.0", 4000, true), ("v1.0.0", 1000000, true),
    ("v0.3.0", 112, false), ("v0.2.23", 3000, false), ("v0.3.1", 3000, false),
    ("v0.03.0", 3000, false), ("v0.3.1000", 4000, false), ("v0.3.0-rc", 3000, false) })
{
    var pair = new JObject { ["revision"] = number, ["version"] = version };
    File.WriteAllText(Path.Combine(testRoot, "package-manifest.json"), new JObject { ["update"] = pair }.ToString());
    Require(PcrSoftwareUpdateService.InstalledVersion(testRoot) ==
        (valid ? version : "Maa-PCR（版本清单无效）"), "semantic_install_" + version + "_" + number);
    var checkResult = new JObject { ["status"] = "update_available", ["current_revision"] = 39,
        ["current_version"] = "v0.1.0", ["revision"] = number, ["version"] = version, ["asset"] = new JObject() };
    if (valid) PcrSoftwareUpdateService.RequireCheckResponse(checkResult);
    else Rejected(checkResult.ToString());
    var local = (JObject)inspected.DeepClone();
    local["revision"] = number;
    local["version"] = version;
    try
    {
        var summary = PcrSoftwareUpdateService.LocalPackageSummary(local);
        Require(valid && summary.EndsWith(" → " + version + "。"), "semantic_local_" + version + "_" + number);
    }
    catch (InvalidOperationException ex) when (!valid && ex.Message == "invalid_update_response") { count++; }
}
var recoveryPlayer = Path.Combine(testRoot, "recovery-player");
var markerRoot = Path.Combine(recoveryPlayer, ".runtime", "player-maintenance");
var beforeRoot = Path.Combine(markerRoot, "update-" + new string('1', 32), "before");
Directory.CreateDirectory(beforeRoot);
var oldManifest = Encoding.UTF8.GetBytes("{\"update\":{\"revision\":39,\"version\":\"v0.1.0\"}}");
File.WriteAllBytes(Path.Combine(beforeRoot, "package-manifest.json"), oldManifest);
var baseHash = Convert.ToHexString(SHA256.HashData(oldManifest)).ToLowerInvariant();
File.WriteAllText(Path.Combine(markerRoot, "update-in-progress.json"), new JObject {
    ["workspace"] = "update-" + new string('1', 32), ["old_manifest_sha256"] = baseHash,
    ["new_manifest_sha256"] = new string('2', 64) }.ToString());
var workspace = Path.Combine(testRoot, "Maa-PCR-update", "update-" + new string('3', 32));
var files = new JArray();
foreach (var name in new[] { "runtime/python/python.exe", "scripts/player-update.py", "scripts/player-maintenance.py",
             "src/pcr_maa/__init__.py", "src/pcr_maa/player_update.py", "src/pcr_maa/player_maintenance.py" })
{
    var path = Path.Combine(workspace, name);
    Directory.CreateDirectory(Path.GetDirectoryName(path)!);
    var bytes = Encoding.UTF8.GetBytes("inert-fixture:" + name);
    File.WriteAllBytes(path, bytes);
    files.Add(new JObject { ["path"] = name, ["size"] = bytes.Length,
        ["sha256"] = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant() });
}
var receipt = new JObject { ["schema_version"] = 1, ["player"] = recoveryPlayer, ["workspace"] = workspace,
    ["python"] = "runtime/python/python.exe", ["script"] = "scripts/player-update.py", ["files"] = files,
    ["base_revision"] = 39, ["base_manifest_sha256"] = baseHash };
var receiptPath = Path.Combine(markerRoot, "external-updater.json");
File.WriteAllText(receiptPath, receipt.ToString());
var bootstrap = PcrSoftwareUpdateService.RecoveryBootstrap(recoveryPlayer);
Require(bootstrap.Python == Path.Combine(workspace, "runtime", "python", "python.exe")
    && !Directory.Exists(Path.Combine(recoveryPlayer, "runtime")), "recovery_does_not_require_installed_python");
void RecoveryRejected(JObject invalid)
{
    File.WriteAllText(receiptPath, invalid.ToString());
    try { PcrSoftwareUpdateService.RecoveryBootstrap(recoveryPlayer); }
    catch (InvalidOperationException) { count++; return; }
    throw new InvalidOperationException("invalid_recovery_bootstrap_accepted");
}
var wrongBase = (JObject)receipt.DeepClone();
wrongBase["base_revision"] = 38;
RecoveryRejected(wrongBase);
var wrongHash = (JObject)receipt.DeepClone();
wrongHash["base_manifest_sha256"] = new string('0', 64);
RecoveryRejected(wrongHash);
var traversal = (JObject)receipt.DeepClone();
traversal["files"]![0]!["path"] = "../escape.exe";
RecoveryRejected(traversal);
var duplicate = (JObject)receipt.DeepClone();
((JArray)duplicate["files"]!).Add(duplicate["files"]![0]!.DeepClone());
RecoveryRejected(duplicate);
var omitted = (JObject)receipt.DeepClone();
((JArray)omitted["files"]!).RemoveAt(5);
RecoveryRejected(omitted);
File.AppendAllText(Path.Combine(workspace, "runtime", "python", "python.exe"), "corrupt");
RecoveryRejected(receipt);
var assembly = typeof(PcrAlphaOwner).Assembly;
var gate = assembly.GetType("MFAAvalonia.Pcr.PcrProfileRunGate", true)!;
var pending = gate.GetField("UpdatePending", BindingFlags.Static | BindingFlags.NonPublic)!;
pending.SetValue(null, true);
try
{
    await PcrAlphaOwner.RequestStartAsync(null!);
    Require(PcrAlphaOwner.SessionCreations == 0 && PcrAlphaOwner.AgentCreations == 0
        && PcrAlphaOwner.Grants == 0, "daily_start_blocked_during_update");
    var labyrinth = assembly.GetType("MFAAvalonia.Pcr.PcrLabyrinthOwner", true)!;
    var start = labyrinth.GetMethod("RequestStartAsync", BindingFlags.Static | BindingFlags.NonPublic)!;
    await (Task)start.Invoke(null, new object?[] { null })!;
    Require((bool)gate.GetProperty("Busy", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null)!,
        "labyrinth_start_blocked_during_update");
}
finally { pending.SetValue(null, false); }
Console.WriteLine($"PCR GUI update checks passed: {count}; game inputs=0");
await DependencyChecks.RunAsync(args[0]);
OcrDiagnosticsChecks.Run(args[0]);
PersistenceRecoveryChecks.Run(args[0]);
return 0;
}
catch (Exception error)
{
    Console.Error.WriteLine("PCR GUI update checks failed: " + error);
    return 1;
}
