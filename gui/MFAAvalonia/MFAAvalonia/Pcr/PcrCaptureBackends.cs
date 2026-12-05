using System;
using MaaFramework.Binding;

namespace MFAAvalonia.Pcr;

// Single source for screenshot backend names, the settings dropdown order, the
// MaaFramework screencap-mask mapping and the read-only performance note.
//
// The axis runner is the first consumer. Once another configuration (for example
// the labyrinth flow) has been validated with a non-default backend, this can back
// a global settings entry without touching each business module.
internal static class PcrCaptureBackends
{
    internal const string RawGzip = "raw-gzip";
    internal const string Encode = "encode";
    internal const string RawNetcat = "raw-netcat";
    internal const string MinicapStream = "minicap-stream";
    // One backend for the emulator-native path: the Owner auto-detects the vendor
    // (MuMu 12 / LDPlayer 9 / Androws) from the selected device. Only MuMu 12 has
    // device evidence here; the other routes are pre-configured but untested.
    internal const string EmulatorExtras = "emulator-extras";
    internal const string Default = RawGzip;

    // Every backend the wire protocol accepts. raw-netcat stays accepted for
    // compatibility, but it showed no benefit over raw-gzip and is unstable.
    internal static readonly string[] All = { RawGzip, Encode, RawNetcat, MinicapStream, EmulatorExtras };

    // The subset offered in the settings dropdown, in display order.
    internal static readonly string[] Ui = { RawGzip, EmulatorExtras, MinicapStream, Encode };

    // Emulator vendors the extras resolver can recognise. Only "mumu" is tested.
    internal static readonly string[] EmulatorExtrasKinds = { "mumu", "ldplayer", "androws" };
    internal const string TestedEmulatorExtrasKind = "mumu";

    // Log names MaaFramework may print for the emulator-native mask; the actual
    // vendor name is only known after the controller connects.
    internal static readonly string[] EmulatorExtrasLogNames =
        { "MuMuPlayerExtras", "LDPlayerExtras", "AndrowsExtras" };

    internal static bool IsKnown(string? backend) => backend is not null && Array.IndexOf(All, backend) >= 0;

    // Settings dropdown label for one backend.
    internal static string UiLabel(string backend) => backend switch
    {
        EmulatorExtras => "emulator-extras（模拟器原生截图，自动识别）",
        MinicapStream => "minicap-stream（快速，有损）",
        Encode => "encode（ADB PNG，最慢）",
        _ => "raw-gzip（默认，ADB 无损）"
    };

    internal static AdbScreencapMethods Methods(string backend) => backend switch
    {
        Encode => AdbScreencapMethods.Encode,
        RawGzip => AdbScreencapMethods.RawWithGzip,
        RawNetcat => AdbScreencapMethods.RawByNetcat,
        MinicapStream => AdbScreencapMethods.MinicapStream,
        EmulatorExtras => AdbScreencapMethods.EmulatorExtras,
        _ => throw new InvalidOperationException("未知的截图方案后端。")
    };

    // Names MaaFramework's speed test may print for the requested method. Only the
    // emulator-native mask has more than one possible vendor name.
    internal static string[] ExpectedMethodNames(string backend) => backend switch
    {
        EmulatorExtras => EmulatorExtrasLogNames,
        _ => new[] { MethodName(Methods(backend)) }
    };

    // Name of a single, unambiguous method (used for the non-extras backends).
    internal static string MethodName(AdbScreencapMethods methods) => methods switch
    {
        AdbScreencapMethods.Encode => "Encode",
        AdbScreencapMethods.RawWithGzip => "RawWithGzip",
        AdbScreencapMethods.RawByNetcat => "RawByNetcat",
        AdbScreencapMethods.MinicapStream => "MinicapStream",
        AdbScreencapMethods.EmulatorExtras => "MuMuPlayerExtras",
        _ => throw new InvalidOperationException("未知的截图方法。")
    };

    // Measured on this project's MuMu 12 baseline (see docs/CAPTURE_BACKENDS.md).
    // The auto-detected LDPlayer/Androws routes must stay explicit about being
    // untested.
    internal static string PerformanceNote(string backend) => backend switch
    {
        EmulatorExtras =>
            "模拟器原生截图（EmulatorExtras），自动识别 MuMu 12／LDPlayer 9／Androws；MuMu 12 实测 p50 约 6–7ms、无损，LDPlayer/Androws 为预配置但**未经本机验证**，识别或读取异常在输入前停止（MuMu 需游戏在默认显示屏（0））。",
        MinicapStream =>
            "流式 JPEG，实测 p50 约 12–16ms；有损、静屏可能返回旧帧，会改变模板/槽位阈值判定，不推荐。",
        Encode =>
            "ADB PNG，实测 p50 约 265–355ms；无损但最慢，仅作兼容兜底。",
        _ => "ADB gzip 截图，实测 p50 约 171–212ms；无损、兼容性最好（默认）。"
    };
}
