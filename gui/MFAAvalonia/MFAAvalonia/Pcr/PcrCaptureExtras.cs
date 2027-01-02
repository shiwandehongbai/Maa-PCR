using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Globalization;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

/// <summary>
/// Resolves the emulator-native capture extras for the selected ADB endpoint.
/// Only the verified local MuMu 12 route is enabled: its MuMuManager inventory
/// maps the selected 127.0.0.1 ADB port to exactly one instance. LDPlayer 9 and
/// Androws installs are recognised only to fail closed before any vendor manager
/// runs, because their ADB serial has no verified instance correspondence.
/// It only reads the vendor installation files and manager output; it never
/// connects or sends input. The Labyrinth child receives this config without a
/// game package and binds the selected server's package itself, so a stale or
/// wrong package can never be smuggled in by the UI. Every failure throws before
/// Start; there is no silent fallback to another capture scheme.
/// </summary>
internal static class PcrCaptureExtras
{
    internal static JObject Resolve(JObject binding)
    {
        var connection = binding["connection"];
        var adb = (string?)connection?["adb_path"]
            ?? throw new InvalidOperationException("模拟器原生截图：所选设备缺少 ADB 路径。");
        var serial = (string?)connection?["serial"]
            ?? throw new InvalidOperationException("模拟器原生截图：所选设备缺少串号。");
        if (!Path.IsPathFullyQualified(adb) || adb.StartsWith(@"\\", StringComparison.Ordinal)
            || adb.StartsWith("//", StringComparison.Ordinal) || !File.Exists(adb))
            throw new InvalidOperationException("模拟器原生截图：所选 ADB 不是本机已有的模拟器安装内 adb.exe。");
        var full = Path.GetFullPath(adb);
        // Match the child-side capture_backend validator: no UNC target and no
        // path longer than it accepts. This runs before any vendor manager.
        if (full.StartsWith(@"\\", StringComparison.Ordinal) || full.StartsWith("//", StringComparison.Ordinal)
            || full.Length > 4096)
            throw new InvalidOperationException("模拟器原生截图：所选 ADB 不是本机路径。");
        var directory = Path.GetDirectoryName(full)!;
        // Fail closed before parsing an instance or running a vendor manager.
        // LDPlayer's port-derived index (for example 5555 -> instance 0) and the
        // Androws auto-detection do not prove that the selected ADB serial reaches
        // their local process; a LAN address can reuse the same port.
        if (IsLDPlayerDirectory(directory) || IsAndrowsAdb(full))
            throw new InvalidOperationException(
                "模拟器原生截图：当前只开放已验证的 MuMu 12 路径；LDPlayer 9／Androws 尚未验证串号与实例的对应关系，已在输入前停止。");
        if (!IsMuMuAdb(full))
            throw new InvalidOperationException(
                "模拟器原生截图：无法从所选设备识别 MuMu 12（当前仅开放已验证的本机 MuMu 12 路径）。");
        return MuMuExtras(full, serial);
    }

    // The manager and device discovery can report different bundled ADB paths.
    private static bool IsMuMuAdb(string adb)
    {
        var normalized = adb.Replace('\\', '/');
        return normalized.EndsWith("/shell/adb.exe", StringComparison.OrdinalIgnoreCase)
            || normalized.EndsWith("/nx_main/adb.exe", StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsLDPlayerDirectory(string directory)
        => (File.Exists(Path.Combine(directory, "ldconsole.exe"))
            || File.Exists(Path.Combine(directory, "dnconsole.exe")))
           && File.Exists(Path.Combine(directory, "ldopengl64.dll"));

    private static bool IsAndrowsAdb(string adb)
    {
        var normalized = adb.Replace('\\', '/');
        return normalized.IndexOf("/Androws/", StringComparison.OrdinalIgnoreCase) >= 0
            || normalized.IndexOf("/Tencent/Androws", StringComparison.OrdinalIgnoreCase) >= 0;
    }

    // Resolve the local MuMu installation and instance that own this adb endpoint.
    // Every failure throws before controller creation, so a wrong/missing SDK or
    // instance never silently falls back to another capture backend.
    private static JObject MuMuExtras(string adb, string serial)
    {
        const string prefix = "127.0.0.1:";
        if (!serial.StartsWith(prefix, StringComparison.Ordinal)
            || !int.TryParse(serial[prefix.Length..], NumberStyles.None, CultureInfo.InvariantCulture, out var port)
            || port is < 1 or > 65535 || serial != prefix + port.ToString(CultureInfo.InvariantCulture))
            throw new InvalidOperationException("emulator-extras 截图方案只支持本机 MuMu（127.0.0.1:端口）。");
        var root = MuMuRoot(adb);
        var manager = new[] { Path.Combine(root, "nx_main", "MuMuManager.exe"),
                              Path.Combine(root, "shell", "MuMuManager.exe") }.FirstOrDefault(File.Exists)
            ?? throw new InvalidOperationException("emulator-extras 截图方案：未找到 MuMuManager.exe。");
        var sdk = new[] { Path.Combine(root, "nx_main", "sdk", "external_renderer_ipc.dll"),
                          Path.Combine(root, "shell", "sdk", "external_renderer_ipc.dll"),
                          Path.Combine(root, "nx_device", "12.0", "shell", "sdk", "external_renderer_ipc.dll") }.FirstOrDefault(File.Exists)
            ?? throw new InvalidOperationException("emulator-extras 截图方案：未找到 external_renderer_ipc.dll。");
        RequireTrustedManager(manager);
        var inventory = MuMuInventory(manager);
        var row = MuMuInstance(inventory, port);
        if (row["index"]?.Type != JTokenType.String
            || !int.TryParse((string?)row["index"], NumberStyles.None, CultureInfo.InvariantCulture, out var index)
            || index < 0 || index > 255 || index.ToString(CultureInfo.InvariantCulture) != (string?)row["index"])
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 实例编号无效。");
        // MuMu 12 v4 can report is_android_started=false while the instance is
        // actually usable (observed live: is_process_started=true,
        // player_state=start_finished, game in foreground). Accept the explicit
        // process + start_finished pair as equivalent readiness; a really
        // unavailable instance still fails closed in the capture path.
        if (!MuMuInstanceReady(row))
            throw new InvalidOperationException("emulator-extras 截图方案：MuMu 实例未就绪。");
        return new JObject { ["mumu"] = new JObject {
            ["enable"] = true, ["path"] = root, ["lib"] = sdk, ["index"] = index,
            ["app_cloned_index"] = 0 } };
    }

    // Match the MuMuManager inventory row for one ADB port. Several instances are
    // normal; the ADB serial selected in the device dropdown must map to exactly
    // one MuMu instance, and that row carries the index the extras config needs.
    // A missing or ambiguous match fails closed before Start.
    internal static JObject MuMuInstance(JObject inventory, int port)
    {
        var rows = inventory["index"] != null ? new[] { inventory }
            : inventory.Properties().Select(property => property.Value).OfType<JObject>().ToArray();
        var matches = rows.Where(row => (string?)row["adb_host_ip"] == "127.0.0.1"
            && row["adb_port"]?.Type == JTokenType.Integer
            && int.TryParse(row["adb_port"]!.ToString(), NumberStyles.None, CultureInfo.InvariantCulture, out var rowPort)
            && rowPort == port).ToArray();
        if (matches.Length != 1)
            throw new InvalidOperationException("emulator-extras 截图方案：所选 ADB 地址未匹配到唯一 MuMu 实例。");
        return matches[0];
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

    // nx_main, shell and nx_device/12.0/shell must resolve to the same installation.
    internal static string MuMuRoot(string adbPath)
    {
        var normalized = Path.GetFullPath(adbPath).Replace('\\', '/');
        var shell = normalized.EndsWith("/nx_main/adb.exe", StringComparison.OrdinalIgnoreCase)
            ? "/nx_main/adb.exe" : "/shell/adb.exe";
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

    private static void RequireTrustedManager(string manager)
    {
        // Do not launch a binary from an unrelated shell/ directory. A new
        // manager build needs a valid signature from the same NetEase publisher.
        // Both checks run in-process: no PowerShell child process is started, so
        // verification is not subject to PowerShell start-up/module-loading time
        // or a fixed child-process timeout.
        const string pinned = "E327B464CCE9E4D3378FD311211C4F894A8C29CA99AF69F8EABD9AD6852BA1A1";
        const string failure = "无法验证 MuMuManager.exe 的发布者，请检查 MuMu 安装或选择 ADB 截图。";
        using var stream = File.OpenRead(manager);
        if (stream.Length > 128 * 1024 * 1024) throw new InvalidOperationException(failure);
        var hash = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(stream));
        if (hash == pinned) return;
        if (!IsTrustedNetEaseAuthenticode(manager)) throw new InvalidOperationException(failure);
    }

    private const string PublisherSerialNumber = "91330000788831167A";

    private static readonly Regex PublisherSubject = new(
        @"(?:^|, )SERIALNUMBER=" + PublisherSerialNumber + @"(?:,|$)",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private const uint WinTrustUiNone = 2;
    private const uint WinTrustChoiceFile = 1;
    private const uint WinTrustStateActionVerify = 1;
    private const uint WinTrustStateActionClose = 2;
    // WTD_REVOKE_NONE | WTD_CACHE_ONLY_URL_RETRIEVAL | WTD_DISABLE_MD2_MD4:
    // verify offline so start-up never blocks on network revocation retrieval.
    private const uint WinTrustProvFlags = 0x10 | 0x1000 | 0x2000;
    private static readonly Guid WinTrustActionGenericVerifyV2 = new("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");

    [StructLayout(LayoutKind.Sequential)]
    private struct WinTrustFileInfo
    {
        public uint cbStruct;
        public IntPtr pcwszFilePath;
        public IntPtr hFile;
        public IntPtr pgKnownSubject;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct WinTrustData
    {
        public uint cbStruct;
        public IntPtr pPolicyCallbackData;
        public IntPtr pSIPClientData;
        public uint dwUIChoice;
        public uint fdwRevocationChecks;
        public uint dwUnionChoice;
        public IntPtr pFile;
        public uint dwStateAction;
        public IntPtr hWVTStateData;
        public IntPtr pwszURLReference;
        public uint dwProvFlags;
        public uint dwUIContext;
        public IntPtr pSignatureSettings;
    }

    [DllImport("wintrust.dll", ExactSpelling = true, CharSet = CharSet.Unicode, PreserveSig = true)]
    private static extern int WinVerifyTrust(IntPtr hwnd, [MarshalAs(UnmanagedType.LPStruct)] Guid pgActionID,
        ref WinTrustData pWVTData);

    // Verify the Authenticode signature and signer in-process. WinVerifyTrust
    // checks the signature and certificate chain; the signer certificate must
    // then carry NetEase's organization serial number.
    internal static bool IsTrustedNetEaseAuthenticode(string path)
    {
        if (!OperatingSystem.IsWindows()) return false;
        try
        {
            if (!VerifyAuthenticodeSignature(path)) return false;
#pragma warning disable SYSLIB0057 // No X509CertificateLoader API extracts the signer of a signed PE file.
            var certificate = X509Certificate.CreateFromSignedFile(path);
#pragma warning restore SYSLIB0057
            return PublisherSubject.IsMatch(certificate.Subject ?? string.Empty);
        }
        catch (Exception ex) when (ex is CryptographicException or IOException or UnauthorizedAccessException
            or PlatformNotSupportedException or DllNotFoundException or EntryPointNotFoundException)
        {
            return false;
        }
    }

    private static bool VerifyAuthenticodeSignature(string path)
    {
        var action = WinTrustActionGenericVerifyV2;
        IntPtr pathPointer = IntPtr.Zero;
        IntPtr fileInfoPointer = IntPtr.Zero;
        var data = new WinTrustData();
        var verifyStarted = false;
        try
        {
            pathPointer = Marshal.StringToHGlobalUni(path);
            fileInfoPointer = Marshal.AllocHGlobal(Marshal.SizeOf<WinTrustFileInfo>());
            var fileInfo = new WinTrustFileInfo
            {
                cbStruct = (uint)Marshal.SizeOf<WinTrustFileInfo>(),
                pcwszFilePath = pathPointer,
                hFile = IntPtr.Zero,
                pgKnownSubject = IntPtr.Zero
            };
            Marshal.StructureToPtr(fileInfo, fileInfoPointer, false);
            data = new WinTrustData
            {
                cbStruct = (uint)Marshal.SizeOf<WinTrustData>(),
                dwUIChoice = WinTrustUiNone,
                fdwRevocationChecks = 0,
                dwUnionChoice = WinTrustChoiceFile,
                pFile = fileInfoPointer,
                dwStateAction = WinTrustStateActionVerify,
                dwProvFlags = WinTrustProvFlags
            };
            verifyStarted = true;
            return WinVerifyTrust(IntPtr.Zero, action, ref data) == 0;
        }
        finally
        {
            if (verifyStarted)
            {
                data.dwStateAction = WinTrustStateActionClose;
                try { WinVerifyTrust(IntPtr.Zero, action, ref data); }
                catch { }
            }
            if (fileInfoPointer != IntPtr.Zero) Marshal.FreeHGlobal(fileInfoPointer);
            if (pathPointer != IntPtr.Zero) Marshal.FreeHGlobal(pathPointer);
        }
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

    // Runs one short-lived vendor manager command (MuMuManager) with a
    // hard 5 second bound. Both pipes are read concurrently while the exit is
    // awaited, so a child that keeps its pipes open (or hangs) is killed when the
    // bound expires. The GUI owner waits for this work off the UI thread.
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
}
