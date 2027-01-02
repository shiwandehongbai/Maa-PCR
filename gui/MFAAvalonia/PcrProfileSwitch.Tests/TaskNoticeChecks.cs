using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using MFAAvalonia.Pcr;

// The PCR task notice module is the only exit for task and run toasts. These
// checks drive its real decision path with replaced display/sound/switch seams,
// so no window, device, toast manager or sound engine is touched.
internal static class TaskNoticeChecks
{
    internal static void Run()
    {
        const BindingFlags hidden = BindingFlags.Static | BindingFlags.NonPublic;
        var type = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrTaskNotice", true)!;
        var arm = type.GetMethod("Arm", hidden)!;
        var field = type.GetMethod("Field", hidden)!;
        var finish = type.GetMethod("Finish", hidden)!;
        var reset = type.GetMethod("Reset", hidden)!;
        var limitBody = type.GetMethod("LimitBody", hidden)!;
        var showField = type.GetField("ShowSink", hidden)!;
        var soundField = type.GetField("SoundSink", hidden)!;
        var enabledField = type.GetField("EnabledSink", hidden)!;
        var previousShow = showField.GetValue(null);
        var previousSound = soundField.GetValue(null);
        var previousEnabled = enabledField.GetValue(null);
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("task_notice_" + name);
            count++;
        }
        var shown = new List<(string Kind, string Title, string Body, int Duration)>();
        var sounds = 0;
        Action<string, string, string, int> show = (kind, title, body, duration) => shown.Add((kind, title, body, duration));
        Action sound = () => sounds++;
        void Arm(long run, string function) => arm.Invoke(null, [run, function]);
        void Field(long run, string? level, string? text) => field.Invoke(null, [run, level, text]);
        void Finish(long run, string function, string outcome, string? summary) => finish.Invoke(null, [run, function, outcome, summary]);
        string Limit(string text) => (string)limitBody.Invoke(null, [text])!;
        void Start()
        {
            reset.Invoke(null, null);
            shown.Clear();
            sounds = 0;
            showField.SetValue(null, show);
            soundField.SetValue(null, sound);
            enabledField.SetValue(null, (Func<bool>)(() => true));
        }
        try
        {
            // Four functions x four tiers: title, kind, duration and sound.
            var modules = new (string Function, string Name)[]
            {
                ("daily", "日常"), ("clan", "公会战"), ("labyrinth", "黎明界"), ("axis", "打轴器")
            };
            foreach (var (function, name) in modules)
            {
                var successes = function == "labyrinth"
                    ? new[] { "complete", "legacy_idle_confirmed", "legacy_no_pending" }
                    : new[] { "complete" };
                foreach (var outcome in successes)
                {
                    Start();
                    Arm(7, function);
                    Finish(7, function, outcome, "成功摘要");
                    Check(shown.Count == 1 && shown[0] == ("success", name + " · 任务完成", "成功摘要", 8),
                        "success_" + function + "_" + outcome);
                    Check(sounds == 1, "success_sound_" + function + "_" + outcome);
                }

                Start();
                Arm(8, function);
                Finish(8, function, "stopped", "不应显示");
                Check(shown.Count == 1 && shown[0] == ("info", name + " · 任务已停止", "本次任务已停止，执行资源已释放。", 8),
                    "stopped_" + function);
                Check(sounds == 0, "stopped_sound_" + function);

                foreach (var outcome in new[] { "not_started", "startup_timeout" })
                {
                    Start();
                    Arm(9, function);
                    Finish(9, function, outcome, "未开始原因");
                    Check(shown.Count == 1 && shown[0] == ("warn", name + " · 未能开始", "未开始原因", -1),
                        "not_started_" + function + "_" + outcome);
                    Check(sounds == 1, "not_started_sound_" + function + "_" + outcome);
                }

                foreach (var outcome in new[] { "failed", "unknown", "cleanup_unconfirmed", "worker_no_result", "other_error" })
                {
                    Start();
                    Arm(10, function);
                    Finish(10, function, outcome, "异常原因");
                    Check(shown.Count == 1 && shown[0] == ("error", name + " · 任务异常中断", "异常原因", -1),
                        "interrupted_" + function + "_" + outcome);
                    Check(sounds == 1, "interrupted_sound_" + function + "_" + outcome);
                }
            }
            foreach (var outcome in new[] { "legacy_idle_confirmed", "legacy_no_pending" })
            {
                Start();
                Arm(11, "daily");
                Finish(11, "daily", outcome, null);
                Check(shown.Count == 1 && shown[0].Kind == "error" && shown[0].Title == "日常 · 任务异常中断",
                    "non_labyrinth_" + outcome + "_is_interrupted");
            }
            Start();
            Arm(12, "other");
            Finish(12, "other", "complete", null);
            Check(shown.Count == 1 && shown[0] == ("success", "日常 · 任务完成", "本次任务已完成。", 8),
                "unknown_function_falls_back_to_daily");

            // Body rules.
            void Body(string function, string outcome, string? summary, string expected, string name)
            {
                Start();
                Arm(20, function);
                Finish(20, function, outcome, summary);
                Check(shown.Count == 1 && shown[0].Body == expected, "body_" + name);
            }
            Body("daily", "complete", "\r\n  \r\n  第一行结果  \r\n第二行", "第一行结果", "success_first_nonempty_line");
            Body("axis", "complete", "  首条\r次条", "首条", "success_normalizes_cr");
            Body("clan", "complete", null, "本次任务已完成。", "success_null_summary_default");
            Body("labyrinth", "legacy_no_pending", " \r\n \r\n", "本次任务已完成。", "success_blank_summary_default");
            foreach (var summary in new string?[] { null, "", "   \r\n\t" })
            {
                Body("clan", "failed", summary, "本次任务未完成，请查看本次实时日志。", "interrupted_default");
                Body("daily", "not_started", summary, "本次没有进入任务执行，请查看校验或启动原因。", "not_started_default");
            }
            Body("daily", "stopped", "不应显示", "本次任务已停止，执行资源已释放。", "stopped_fixed_body");
            Body("daily", "stopped", null, "本次任务已停止，执行资源已释放。", "stopped_fixed_body_null");

            // First three lines, at most 300 UTF-16 units, then the live-log pointer.
            Body("axis", "failed", "一\n二\n三", "一\n二\n三", "three_lines_exact_not_truncated");
            Body("axis", "failed", "一\n二\n三\n四", "一\n二\n三…详见实时日志", "over_three_lines_truncated");
            Body("axis", "startup_timeout", "一\n二\n三\n四", "一\n二\n三…详见实时日志", "over_three_lines_not_started_truncated");
            Body("axis", "failed", "一\r\n二\r\n三\r\n四", "一\n二\n三…详见实时日志", "crlf_lines_normalized_before_limit");
            Body("axis", "failed", "一\n二\n三\n", "一\n二\n三", "trailing_blank_line_not_counted");
            Body("axis", "failed", "一\n二\n三\n \n\t", "一\n二\n三", "trailing_blank_lines_not_counted");
            Body("axis", "failed", "一\n二\n三\n四\n", "一\n二\n三…详见实时日志", "four_real_lines_with_trailing_blank_still_truncated");
            Body("axis", "failed", "一\n\n三", "一\n\n三", "internal_blank_line_preserved");
            Body("axis", "failed", "\n\n\n实际原因\n第二行", "实际原因\n第二行", "leading_blank_lines_skipped");
            Body("axis", "failed", "\n\n实际原因\n第二行\n第三行\n第四行", "实际原因\n第二行\n第三行…详见实时日志",
                "leading_blank_lines_do_not_consume_line_quota");
            Body("axis", "failed", "\n\n一\n\n三\n\n", "一\n\n三", "leading_and_trailing_blank_lines_trimmed_around_middle");
            Check(Limit("\n \n\t\n") == "", "all_blank_lines_produce_empty_body");
            Check(Limit("   ") == "", "whitespace_only_produces_empty_body");
            Body("axis", "failed", new string('a', 300), new string('a', 300), "300_chars_exact_not_truncated");
            Body("axis", "failed", new string('a', 301), new string('a', 300) + "…详见实时日志", "over_300_chars_truncated");
            Body("axis", "not_started", new string('a', 301), new string('a', 300) + "…详见实时日志", "over_300_chars_not_started_truncated");
            Body("axis", "failed", "  " + new string('b', 300) + "  ", new string('b', 300), "trim_before_limit_check");
            Body("axis", "failed", new string('a', 299) + "\U0001F600", new string('a', 299) + "…详见实时日志", "surrogate_pair_not_split");
            Body("axis", "failed", "  第一行\n第二行  ", "第一行\n第二行", "surrounding_whitespace_trimmed");

            // Switch off: mark handled without display, sound or a second chance.
            Start();
            enabledField.SetValue(null, (Func<bool>)(() => false));
            Arm(30, "daily");
            Finish(30, "daily", "complete", "完成");
            Check(shown.Count == 0 && sounds == 0, "disabled_is_silent");
            enabledField.SetValue(null, (Func<bool>)(() => true));
            Finish(30, "daily", "complete", "完成");
            Check(shown.Count == 0 && sounds == 0, "disabled_marks_run_handled");
            Arm(31, "daily");
            Finish(31, "daily", "complete", "完成");
            Check(shown.Count == 1 && sounds == 1, "other_run_still_notifies_after_disabled_run");

            Start();
            enabledField.SetValue(null, (Func<bool>)(() => throw new InvalidOperationException("synthetic switch failure")));
            Arm(32, "clan");
            Finish(32, "clan", "complete", "完成");
            Check(shown.Count == 1 && shown[0].Kind == "success" && sounds == 1, "switch_failure_defaults_enabled");

            // Field notices: always shown, never controlled by the switch, no sound.
            foreach (var (level, kind) in new (string? Level, string Kind)[]
                     {
                         ("error", "error"), ("info", "info"), ("warn", "warn"),
                         ("", "warn"), (null, "warn"), ("warning", "warn")
                     })
            {
                Start();
                enabledField.SetValue(null, (Func<bool>)(() => false));
                Field(33, level, "现场文本");
                Check(shown.Count == 1 && shown[0] == (kind, "打轴器通知", "现场文本", -1),
                    "field_level_" + (level ?? "null"));
                Check(sounds == 0, "field_silent_" + (level ?? "null"));
            }
            Start();
            enabledField.SetValue(null, (Func<bool>)(() => throw new InvalidOperationException("switch must not be read")));
            Field(34, "error", "现场文本");
            Check(shown.Count == 1 && shown[0] == ("error", "打轴器通知", "现场文本", -1) && sounds == 0,
                "field_never_reads_switch");
            Start();
            Field(35, "warn", null);
            Field(35, "warn", "   ");
            Check(shown.Count == 0 && sounds == 0, "field_ignores_blank_text");
            Start();
            Arm(36, "axis");
            Field(36, "warn", "现场一");
            Field(36, "warn", "现场二");
            Check(shown.Count == 2 && shown.All(item => item.Title == "打轴器通知" && item.Duration == -1) && sounds == 0,
                "field_always_shows");
            Start();
            Field(37, "warn", "未登记的现场");
            Finish(37, "axis", "failed", null);
            Check(shown.Count == 1 && sounds == 0, "unarmed_field_shows_but_unarmed_finish_is_silent");

            // Unarmed runs, re-arming and repeated finishes.
            Start();
            Finish(40, "daily", "complete", null);
            Finish(0, "daily", "complete", null);
            Check(shown.Count == 0 && sounds == 0, "unarmed_finish_is_silent");

            Start();
            Arm(41, "daily");
            Finish(41, "daily", "complete", null);
            Check(shown.Count == 1 && sounds == 1, "armed_finish_notifies");
            Arm(42, "axis");
            Finish(41, "daily", "complete", null);
            Check(shown.Count == 1 && sounds == 1, "previous_run_is_rejected_after_new_arm");
            Finish(42, "axis", "complete", null);
            Check(shown.Count == 2 && shown[1].Title == "打轴器 · 任务完成" && sounds == 2, "new_run_notifies");

            Start();
            Arm(43, "clan");
            Finish(43, "clan", "complete", null);
            Arm(43, "clan");
            Finish(43, "clan", "complete", null);
            Check(shown.Count == 2 && sounds == 2, "rearm_same_run_resets_handled");

            Start();
            Arm(44, "labyrinth");
            Finish(44, "labyrinth", "complete", null);
            Finish(44, "labyrinth", "failed", null);
            Check(shown.Count == 1 && shown[0].Kind == "success" && sounds == 1, "repeated_finish_is_idempotent");

            // Field suppresses plain interruption, but not cleanup_unconfirmed,
            // success, stopped or not_started.
            Start();
            Arm(45, "axis");
            Field(45, "warn", "暂停原因");
            Check(shown.Count == 1 && shown[0].Title == "打轴器通知" && sounds == 0, "field_shown_before_finish");
            Finish(45, "axis", "failed", "异常摘要");
            Check(shown.Count == 1 && sounds == 0, "field_suppresses_interrupted_notice");
            Finish(45, "axis", "failed", "异常摘要");
            Check(shown.Count == 1 && sounds == 0, "suppressed_finish_marks_handled");

            Start();
            Arm(46, "axis");
            Field(46, "error", "暂停原因");
            Finish(46, "axis", "cleanup_unconfirmed", "资源未确认");
            Check(shown.Count == 2 && shown[1] == ("error", "打轴器 · 任务异常中断", "资源未确认", -1) && sounds == 1,
                "cleanup_unconfirmed_not_suppressed");

            foreach (var (outcome, kind, title, expectedSounds) in new[]
                     {
                         ("complete", "success", "打轴器 · 任务完成", 1),
                         ("stopped", "info", "打轴器 · 任务已停止", 0),
                         ("not_started", "warn", "打轴器 · 未能开始", 1),
                         ("startup_timeout", "warn", "打轴器 · 未能开始", 1)
                     })
            {
                Start();
                Arm(47, "axis");
                Field(47, "warn", "暂停原因");
                Finish(47, "axis", outcome, null);
                Check(shown.Count == 2 && shown[1].Kind == kind && shown[1].Title == title && sounds == expectedSounds,
                    "field_does_not_suppress_" + outcome);
            }

            Start();
            Arm(48, "axis");
            Field(47, "warn", "旧运行的现场");
            Finish(48, "axis", "failed", "新运行失败");
            Check(shown.Count == 2 && shown[1].Title == "打轴器 · 任务异常中断" && sounds == 1,
                "field_from_other_run_does_not_suppress");

            Start();
            Arm(49, "axis");
            Field(49, "warn", "登记前现场");
            Arm(49, "axis");
            Finish(49, "axis", "failed", "新登记后的异常");
            Check(shown.Count == 2 && shown[1].Title == "打轴器 · 任务异常中断" && sounds == 1,
                "rearm_resets_field_suppression");

            // Display and sound failures are swallowed and still mark the run handled.
            Start();
            showField.SetValue(null, (Action<string, string, string, int>)((_, _, _, _) =>
                throw new InvalidOperationException("synthetic show failure")));
            Arm(50, "daily");
            Finish(50, "daily", "complete", "完成");
            Check(sounds == 1, "show_failure_still_plays_sound");
            Finish(50, "daily", "complete", "完成");
            Check(sounds == 1, "show_failure_marks_handled");

            Start();
            soundField.SetValue(null, (Action)(() => throw new InvalidOperationException("synthetic sound failure")));
            Arm(51, "clan");
            Finish(51, "clan", "complete", "完成");
            Check(shown.Count == 1, "sound_failure_keeps_show");
            Finish(51, "clan", "complete", "完成");
            Check(shown.Count == 1, "sound_failure_marks_handled");

            Start();
            showField.SetValue(null, (Action<string, string, string, int>)((_, _, _, _) =>
                throw new InvalidOperationException("synthetic show failure")));
            soundField.SetValue(null, (Action)(() => throw new InvalidOperationException("synthetic sound failure")));
            Field(52, "warn", "现场");
            Arm(52, "axis");
            Finish(52, "axis", "failed", null);
            Check(shown.Count == 0 && sounds == 0, "all_sink_failures_are_swallowed");
        }
        finally
        {
            reset.Invoke(null, null);
            showField.SetValue(null, previousShow);
            soundField.SetValue(null, previousSound);
            enabledField.SetValue(null, previousEnabled);
        }
        Console.WriteLine($"Task notice checks passed: {count}");
    }
}
