using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using Avalonia.Threading;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.Pages;
using Newtonsoft.Json.Linq;

// When the axis runner cannot continue it pauses the battle and leaves it paused,
// then emits a display-only player-log notice for the player. These checks drive the
// real GUI receive path with synthetic protocol packets and replace the SukiUI toast
// sink, so no window, device, network or toast manager is touched.
internal static class AxisNoticeChecks
{
    private const BindingFlags Hidden = BindingFlags.Static | BindingFlags.Instance | BindingFlags.NonPublic;

    internal static void Run(string directory)
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("axis_notice_" + name);
            count++;
        }
        var type = typeof(TaskQueueViewModel);
        var store = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrPlayerRunLog", true)!;
        var begin = store.GetMethod("Begin", Hidden)!;
        var receive = type.GetMethod("ReceivePlayerLog", Hidden)!;
        var sinkField = type.GetField("playerNoticeToast", Hidden)!;
        var feedbackRun = type.GetField("_pcrFeedbackRun", Hidden)!;
        var playerLogField = type.GetField("playerLog", Hidden)!;
        var disposed = type.GetField("_isDisposed", Hidden)!;
        var directoryPath = store.GetProperty("DirectoryPath", Hidden)!;
        var runId = store.GetProperty("RunId", Hidden)!;
        var root = Path.Combine(Path.GetFullPath(directory), "axis-notice", Guid.NewGuid().ToString("N"));
        var log = begin.Invoke(null, new object?[] { root, "axis", "task" })!;
        var id = (string)runId.GetValue(log)!;
        var eventsPath = Path.Combine((string)directoryPath.GetValue(log)!, "events.log");
        var toasts = new List<(string Level, string Text)>();
        Action<string, string> sink = (level, text) => toasts.Add((level, text));
        var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(type);
        feedbackRun.SetValue(vm, 1L);
        playerLogField.SetValue(vm, log);
        sinkField.SetValue(null, sink);
        void Receive(long run, JObject message) => receive.Invoke(vm, new object?[] { run, message });
        // Same envelope the owner pipe delivers: display-only, one row, no business meaning.
        JObject Notice(string? text = "打轴器：未能确认记录的 UB 释放，已暂停战斗，请手动接手。",
            string? level = "warn", string? kind = "player_log", string? function = "axis",
            string? run = null, string? eventName = "notice")
        {
            var message = new JObject
            {
                ["run_id"] = run ?? id,
                ["function"] = function ?? "axis",
                ["event"] = eventName ?? "notice"
            };
            if (text != null) message["text"] = text;
            if (level != null) message["level"] = level;
            if (kind != null) message["kind"] = kind;
            return message;
        }
        try
        {
            const string notice = "打轴器：未能确认记录的第 43 秒 UB 释放，已暂停战斗，请手动接手。";
            Receive(1, Notice(notice));
            Dispatcher.UIThread.RunJobs();
            Check(vm.LabyrinthLogRows.Count(row => row.Content == notice) == 1, "notice_is_one_log_row");
            Check(toasts.Count == 1 && toasts[0] == ("warn", notice), "warn_notice_maps_to_warning_toast");
            Check(File.ReadAllText(eventsPath).Split('\n').Count(line => line.Contains(notice)) == 1,
                "notice_is_persisted_once");

            // The child stdout envelope omits kind; the owner emit path adds it. Both accepted.
            toasts.Clear();
            Receive(1, Notice("缺少 kind 的旧协议通知", kind: null));
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 1 && toasts[0].Text == "缺少 kind 的旧协议通知", "notice_without_kind_toasts");

            foreach (var (level, expected) in new[] { ("error", "error"), ("info", "info"), ("warning", "warn") })
            {
                toasts.Clear();
                Receive(1, Notice("级别 " + level, level));
                Dispatcher.UIThread.RunJobs();
                Check(toasts.Count == 1 && toasts[0].Level == expected, "notice_level_" + expected);
            }

            // Ordinary text rows keep their existing row-only behavior.
            toasts.Clear();
            var rows = vm.LabyrinthLogRows.Count;
            Receive(1, Notice("普通日志行", level: null, kind: null, eventName: "text"));
            Dispatcher.UIThread.RunJobs();
            Check(vm.LabyrinthLogRows.Count == rows + 1
                && vm.LabyrinthLogRows[vm.LabyrinthLogRows.Count - 1].Content == "普通日志行",
                "text_event_keeps_row_only_behavior");
            Check(toasts.Count == 0, "text_event_does_not_toast");

            // Foreign, malformed and non-notice packets never reach the panel or a toast.
            toasts.Clear();
            rows = vm.LabyrinthLogRows.Count;
            Receive(0, Notice("旧运行的迟到通知"));
            Receive(1, Notice("其他功能的通知", function: "daily"));
            Receive(1, Notice("旧运行编号的通知", run: new string('b', 32)));
            Receive(1, Notice("未知类别", kind: "other"));
            Receive(1, Notice("不是通知事件", eventName: "native"));
            Receive(1, Notice("   "));
            var noText = Notice("缺少文本");
            noText.Remove("text");
            Receive(1, noText);
            var noRun = Notice("缺少运行编号");
            noRun.Remove("run_id");
            Receive(1, noRun);
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 0 && vm.LabyrinthLogRows.Count == rows,
                "foreign_and_malformed_notices_are_ignored");

            // A display failure never disturbs logging or execution.
            sinkField.SetValue(null,
                (Action<string, string>)((_, _) => throw new InvalidOperationException("synthetic toast failure")));
            rows = vm.LabyrinthLogRows.Count;
            Receive(1, Notice("提示失败仍保留日志行"));
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 0 && vm.LabyrinthLogRows.Count == rows + 1, "toast_failure_keeps_log_row");
            sinkField.SetValue(null, sink);

            // Without the sink the real SukiUI helper runs; this fixture has no toast
            // manager, so the unavailable display must stay display-only.
            sinkField.SetValue(null, null);
            toasts.Clear();
            rows = vm.LabyrinthLogRows.Count;
            Receive(1, Notice("默认提示路径不阻断日志"));
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 0 && vm.LabyrinthLogRows.Count == rows + 1,
                "unavailable_toast_manager_keeps_log_row");
            sinkField.SetValue(null, sink);

            // The same redaction used by the log file also covers the toast text.
            toasts.Clear();
            Receive(1, Notice("请手动接手 password=SECRET"));
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 1 && !toasts[0].Text.Contains("SECRET") && toasts[0].Text.Contains("[已移除]"),
                "notice_text_redacted_before_display");

            // A disposed view drops a queued notice entirely.
            toasts.Clear();
            rows = vm.LabyrinthLogRows.Count;
            disposed.SetValue(vm, 1);
            Receive(1, Notice("窗口关闭后的通知"));
            Dispatcher.UIThread.RunJobs();
            Check(toasts.Count == 0 && vm.LabyrinthLogRows.Count == rows, "disposed_view_drops_notice");
            disposed.SetValue(vm, 0);
        }
        finally
        {
            sinkField.SetValue(null, null);
        }
        Console.WriteLine($"Axis notice checks passed: {count}; toast sink replaced; game inputs=0; network=0; fixture={root}");
    }
}
