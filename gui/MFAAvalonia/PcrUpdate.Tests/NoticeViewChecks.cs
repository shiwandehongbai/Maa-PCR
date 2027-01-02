using System;
using System.Reflection;
using Avalonia.Media;
using MFAAvalonia.Extensions;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Windows;

// Lightweight smoke check for the independent notice window. It constructs the real
// view but never shows it, so no visible window, focus change or native timer reaches
// the desktop; existing callers and the new task notice share the same view.
internal static class NoticeViewChecks
{
    private const BindingFlags Hidden = BindingFlags.Instance | BindingFlags.NonPublic;

    internal static int Run()
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("notice_view_" + name);
            count++;
        }
        var type = typeof(NotificationView);
        var timeoutField = type.GetField("_timeout", Hidden)!;
        var timerField = type.GetField("_autoCloseTimer", Hidden)!;
        var startTimer = type.GetMethod("StartAutoCloseTimer", Hidden)!;
        var stopTimer = type.GetMethod("StopAutoCloseTimer", Hidden)!;
        var pointerHandler = type.GetMethod("OnWindowPointerPressed", Hidden)!;

        // Default appearance for existing callers: plain badge, no accent, click does not close.
        var plain = new NotificationView(2000);
        Check(!plain.HasAccent && plain.AccentBrush is null && !plain.CloseOnClick,
            "default_properties_keep_existing_appearance");
        Check(plain.BadgeText == LangKeys.Notification.ToLocalization(),
            "default_badge_is_the_localized_notification_label");
        Check(plain.TitleText is not null && plain.MessageText is not null, "default_texts_are_present");
        Check((TimeSpan)timeoutField.GetValue(plain)! == TimeSpan.FromMilliseconds(2000),
            "positive_duration_is_kept");
        pointerHandler.Invoke(plain, new object?[] { null, null });
        Check(!plain.IsClosing && !plain.IsClosed, "plain_notice_ignores_pointer_press");
        startTimer.Invoke(plain, null);
        Check(timerField.GetValue(plain) is not null, "timed_notice_starts_one_timer");
        stopTimer.Invoke(plain, null);
        Check(timerField.GetValue(plain) is null, "timer_can_be_stopped");

        // Non-positive durations stay until the user dismisses them: no auto-close timer.
        foreach (var duration in new[] { 0L, -1L, -4000L })
        {
            var persistent = new NotificationView(duration);
            Check((TimeSpan)timeoutField.GetValue(persistent)! == TimeSpan.Zero,
                "non_positive_duration_is_persistent_" + duration);
            startTimer.Invoke(persistent, null);
            Check(timerField.GetValue(persistent) is null, "persistent_notice_starts_no_timer_" + duration);
            pointerHandler.Invoke(persistent, new object?[] { null, null });
            Check(!persistent.IsClosing && !persistent.IsClosed, "persistent_plain_notice_ignores_pointer_" + duration);
        }

        // Property plumbing used by ToastNotification.ShowIndependentNotice.
        var accent = new SolidColorBrush(Color.Parse("#2E7D32"));
        var styled = new NotificationView(8000)
        {
            BadgeText = "成功",
            TitleText = "日常 · 任务完成",
            MessageText = "已完成：每日任务与礼物领取。",
            HasAccent = true,
            AccentBrush = accent,
            CloseOnClick = true
        };
        Check(styled.BadgeText == "成功" && (string?)styled.TitleText == "日常 · 任务完成"
            && (string?)styled.MessageText == "已完成：每日任务与礼物领取。", "text_properties_round_trip");
        Check(styled.HasAccent && ReferenceEquals(styled.AccentBrush, accent), "accent_properties_round_trip");
        Check(styled.CloseOnClick, "close_on_click_round_trip");
        Check((TimeSpan)timeoutField.GetValue(styled)! == TimeSpan.FromMilliseconds(8000),
            "independent_notice_duration_is_kept");
        Check(pointerHandler is not null, "pointer_handler_is_registered");
        Console.WriteLine($"Notification view checks passed: {count}; constructed without showing any window");
        return count;
    }
}
