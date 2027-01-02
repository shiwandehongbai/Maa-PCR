using System;
using MFAAvalonia.Configuration;
using MFAAvalonia.Helper;

namespace MFAAvalonia.Pcr;

// The single exit for PCR task and run notices. Every PCR module routes its
// notices through here; notices are display-only and never change a task verdict.
internal static class PcrTaskNotice
{
    // Tests replace these sinks to observe display decisions without a window.
    internal static Action<string, string, string, int>? ShowSink;
    internal static Action? SoundSink;
    internal static Func<bool>? EnabledSink;

    private enum Tier { Success, Stopped, NotStarted, Interrupted }

    private static readonly object Gate = new();
    private static bool armed;
    private static long armedRun;
    private static bool fieldSeen;
    private static long fieldRun;
    private static bool finishHandled;

    // Register one real task run and reset its dedup state. Any thread may call.
    internal static void Arm(long run, string function)
    {
        try
        {
            lock (Gate)
            {
                armed = true;
                armedRun = run;
                fieldSeen = false;
                fieldRun = 0;
                finishHandled = false;
            }
        }
        catch { /* Notices never affect execution. */ }
    }

    // A field notice is always shown, regardless of the notification switch and
    // without sound. It records that this run already raised one, even unarmed.
    internal static void Field(long run, string level, string text)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(text)) return;
            var kind = level switch { "error" => "error", "info" => "info", _ => "warn" };
            lock (Gate)
            {
                fieldSeen = true;
                fieldRun = run;
            }
            Dispatch(kind, "通知", "打轴器通知", text, -1, sound: false);
        }
        catch { /* A field notice is display-only. */ }
    }

    internal static void Finish(long run, string function, string outcome, string? summary)
    {
        try
        {
            string kind, badge, title, body;
            int duration;
            bool sound;
            lock (Gate)
            {
                if (!armed || run != armedRun || finishHandled) return;
                // Every decision below marks the run handled, including a switch-off.
                finishHandled = true;
                var tier = TierOf(function, outcome);
                if (tier == Tier.Interrupted && outcome != "cleanup_unconfirmed" && fieldSeen && fieldRun == run) return;
                var module = ModuleName(function);
                switch (tier)
                {
                    case Tier.Success:
                        kind = "success";
                        badge = "成功";
                        title = module + " · 任务完成";
                        body = SuccessBody(summary);
                        duration = 8;
                        sound = true;
                        break;
                    case Tier.Stopped:
                        kind = "info";
                        badge = "已停止";
                        title = module + " · 任务已停止";
                        body = "本次任务已停止，执行资源已释放。";
                        duration = 8;
                        sound = false;
                        break;
                    case Tier.NotStarted:
                        kind = "warn";
                        badge = "未能开始";
                        title = module + " · 未能开始";
                        body = LimitBody(string.IsNullOrWhiteSpace(summary)
                            ? "本次没有进入任务执行，请查看校验或启动原因。" : summary);
                        duration = -1;
                        sound = true;
                        break;
                    default:
                        kind = "error";
                        badge = "异常中断";
                        title = module + " · 任务异常中断";
                        body = LimitBody(string.IsNullOrWhiteSpace(summary)
                            ? "本次任务未完成，请查看本次实时日志。" : summary);
                        duration = -1;
                        sound = true;
                        break;
                }
            }
            if (!NotificationsEnabled()) return;
            Dispatch(kind, badge, title, body, duration, sound);
        }
        catch { /* Notices never affect execution. */ }
    }

    // Test-only reset of the run state; the seams stay untouched.
    internal static void Reset()
    {
        lock (Gate)
        {
            armed = false;
            armedRun = 0;
            fieldSeen = false;
            fieldRun = 0;
            finishHandled = false;
        }
    }

    private static Tier TierOf(string function, string outcome)
    {
        if (IsSuccess(function, outcome)) return Tier.Success;
        if (outcome == "stopped") return Tier.Stopped;
        if (outcome is "not_started" or "startup_timeout") return Tier.NotStarted;
        return Tier.Interrupted;
    }

    private static bool IsSuccess(string function, string outcome) => function == "labyrinth"
        ? outcome is "complete" or "legacy_idle_confirmed" or "legacy_no_pending"
        : outcome == "complete";

    private static string ModuleName(string function) => function switch
    {
        "clan" => "公会战",
        "labyrinth" => "黎明界",
        "axis" => "打轴器",
        _ => "日常"
    };

    private static string SuccessBody(string? summary)
    {
        if (!string.IsNullOrWhiteSpace(summary))
            foreach (var line in summary.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n'))
            {
                var text = line.Trim();
                if (text.Length > 0) return text;
            }
        return "本次任务已完成。";
    }

    // Keep the first three lines and at most 300 UTF-16 units, never splitting a
    // surrogate pair. Dropping anything appends the live-log pointer.
    private static string LimitBody(string text)
    {
        var lines = text.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n');
        // Leading and trailing blank lines are not visible lines and never consume
        // the three-line quota; blank lines between real lines are preserved.
        var first = 0;
        while (first < lines.Length && string.IsNullOrWhiteSpace(lines[first])) first++;
        var last = lines.Length;
        while (last > first && string.IsNullOrWhiteSpace(lines[last - 1])) last--;
        var count = last - first;
        if (count == 0) return string.Empty;
        var dropped = count > 3;
        var prefix = string.Join("\n", lines, first, Math.Min(count, 3)).Trim();
        if (prefix.Length > 300)
        {
            var cut = 300;
            if (char.IsHighSurrogate(prefix[cut - 1])) cut--;
            prefix = prefix[..cut];
            dropped = true;
        }
        return dropped ? prefix.TrimEnd() + "…详见实时日志" : prefix;
    }

    private static bool NotificationsEnabled()
    {
        try
        {
            return EnabledSink?.Invoke()
                ?? ConfigurationManager.Current.GetValue(ConfigurationKeys.EnableToastNotification, true);
        }
        catch { return true; }
    }

    private static void Dispatch(string kind, string badge, string title, string body, int duration, bool sound)
    {
        try
        {
            if (ShowSink is { } show)
            {
                show(kind, title, body, duration);
            }
            else
            {
                // Fire-and-forget: never block a worker thread on the UI dispatcher.
                DispatcherHelper.PostOnMainThread(() =>
                {
                    try
                    {
                        ToastNotification.ShowIndependentNotice(kind, badge, title, body, duration);
                    }
                    catch { /* Display-only: a popup failure never changes execution. */ }
                });
            }
        }
        catch { /* Display-only: a popup failure never changes execution. */ }
        if (!sound) return;
        try
        {
            if (SoundSink is { } play) play();
            else ToastNotification.PlayNotificationSound();
        }
        catch { /* Display-only: a sound failure never changes execution. */ }
    }
}
