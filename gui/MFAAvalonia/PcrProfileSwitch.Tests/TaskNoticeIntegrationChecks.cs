using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Threading;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.Pages;
using Newtonsoft.Json.Linq;

// Drives the real finish funnel of TaskQueueViewModel (BeginPcrRunFeedback ->
// FinishPlayerLogWithSummary) and observes the shared PCR task notice through its
// test seams. No window, device, network, toast manager or sound is touched.
internal static class TaskNoticeIntegrationChecks
{
    private const BindingFlags Hidden = BindingFlags.Static | BindingFlags.Instance | BindingFlags.NonPublic;

    internal static void Run()
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("task_notice_integration_" + name);
            count++;
        }
        var type = typeof(TaskQueueViewModel);
        var noticeType = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrTaskNotice", true)!;
        var store = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrPlayerRunLog", true)!;
        var beginLog = store.GetMethod("Begin", Hidden)!;
        var directoryPath = store.GetProperty("DirectoryPath", Hidden)!;
        var runId = store.GetProperty("RunId", Hidden)!;
        var begin = type.GetMethod("BeginPcrRunFeedback", Hidden)!;
        var receive = type.GetMethod("ReceivePlayerLog", Hidden)!;
        var receiveOutput = type.GetMethod("ReceivePcrRunOutput", Hidden)!;
        var finish = type.GetMethod("FinishPlayerLogWithSummary", Hidden)!;
        var businessSummary = type.GetMethod("PcrBusinessSummary", Hidden)!;
        var noticeRunProperty = type.GetProperty("CurrentPcrNoticeRun", Hidden)!;
        var finalize = typeof(MaaProcessor).GetMethod("FinalizePcrRunAsync", Hidden)!;
        var feedbackRunField = type.GetField("_pcrFeedbackRun", Hidden)!;
        var playerLogField = type.GetField("playerLog", Hidden)!;
        var showField = noticeType.GetField("ShowSink", Hidden)!;
        var soundField = noticeType.GetField("SoundSink", Hidden)!;
        var enabledField = noticeType.GetField("EnabledSink", Hidden)!;
        var reset = noticeType.GetMethod("Reset", Hidden)!;
        var previousShow = showField.GetValue(null);
        var previousSound = soundField.GetValue(null);
        var previousEnabled = enabledField.GetValue(null);
        var repositoryField = typeof(PcrAlphaOwner).GetField("repository", Hidden)!;
        var previousRepository = repositoryField.GetValue(null);
        var root = Path.Combine(Path.GetTempPath(), "pcr-task-notice-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        repositoryField.SetValue(null, root);
        var shown = new List<(string Kind, string Title, string Body, int Duration)>();
        var sounds = 0;
        var enabled = true;
        Action<string, string, string, int> show = (kind, title, body, duration) => shown.Add((kind, title, body, duration));
        Action soundSink = () => sounds++;
        Func<bool> enabledSink = () => enabled;
        showField.SetValue(null, show);
        soundField.SetValue(null, soundSink);
        enabledField.SetValue(null, enabledSink);
        TaskQueueViewModel ViewModel(string profile)
        {
            var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
            typeof(MaaProcessor).GetField("<InstanceId>k__BackingField", Hidden)!.SetValue(processor, profile);
            var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(type);
            type.GetField("_processorField", Hidden)!.SetValue(vm, processor);
            return vm;
        }
        long Begin(TaskQueueViewModel vm) => (long)begin.Invoke(vm, null)!;
        void Finish(TaskQueueViewModel vm, string outcome, string? summary) =>
            finish.Invoke(vm, new object?[] { outcome, summary, null });
        void FinishFor(TaskQueueViewModel vm, string outcome, string? summary, long? noticeRun) =>
            finish.Invoke(vm, new object?[] { outcome, summary, noticeRun });
        void Complete(Task task)
        {
            var until = DateTime.UtcNow.AddSeconds(20);
            while (!task.IsCompleted && DateTime.UtcNow < until)
            {
                Dispatcher.UIThread.RunJobs();
                Thread.Sleep(2);
            }
            Dispatcher.UIThread.RunJobs();
            if (!task.IsCompleted) throw new InvalidOperationException("task_notice_integration_finalize_timeout");
            task.GetAwaiter().GetResult();
            Dispatcher.UIThread.RunJobs();
        }
        void NewField(object target, string name)
        {
            var field = target.GetType().GetField(name, Hidden)!;
            field.SetValue(target, Activator.CreateInstance(field.FieldType, nonPublic: true));
        }
        void Fresh()
        {
            reset.Invoke(null, null);
            shown.Clear();
            sounds = 0;
            enabled = true;
        }
        string Manifest(TaskQueueViewModel vm)
        {
            var log = playerLogField.GetValue(vm)!;
            return File.ReadAllText(Path.Combine((string)directoryPath.GetValue(log)!, "manifest.json"));
        }
        try
        {
            // Success keeps one first line in the notice body and plays sound once.
            Fresh();
            var daily = ViewModel("pcr-alpha-v1");
            Begin(daily);
            Finish(daily, "complete", "已完成：每日任务与礼物领取。\n第二行只留在完整记录\n第三行");
            Check(shown.Count == 1 && shown[0].Kind == "success" && shown[0].Title == "日常 · 任务完成"
                && shown[0].Body == "已完成：每日任务与礼物领取。" && shown[0].Duration == 8 && sounds == 1,
                "daily_complete_maps_to_success_notice");
            var dailyManifest = JObject.Parse(Manifest(daily));
            Check((string?)dailyManifest["outcome"] == "complete"
                && ((string?)dailyManifest["summary"])?.Contains("第二行只留在完整记录") == true,
                "manifest_keeps_the_full_business_summary");

            // Failure is an interrupted run that stays until dismissed.
            Fresh();
            var failed = ViewModel("pcr-alpha-v1");
            Begin(failed);
            Finish(failed, "failed", "执行失败：原因一\n原因二");
            Check(shown.Count == 1 && shown[0].Kind == "error" && shown[0].Title == "日常 · 任务异常中断"
                && shown[0].Body == "执行失败：原因一\n原因二" && shown[0].Duration == -1 && sounds == 1,
                "daily_failed_maps_to_interrupted_notice");

            // Labyrinth success outcomes use the terminal message as the summary.
            Fresh();
            var labyrinth = ViewModel("pcr-labyrinth-v1");
            Begin(labyrinth);
            Finish(labyrinth, "complete", "目标次数已全部完成。（目标已完成 2/2 次）");
            Check(shown.Count == 1 && shown[0].Kind == "success" && shown[0].Title == "黎明界 · 任务完成"
                && shown[0].Body == "目标次数已全部完成。（目标已完成 2/2 次）" && shown[0].Duration == 8 && sounds == 1,
                "labyrinth_complete_maps_to_success_notice");
            Fresh();
            var legacy = ViewModel("pcr-labyrinth-v1");
            Begin(legacy);
            Finish(legacy, "legacy_idle_confirmed", "旧局核对结束。");
            Check(shown.Count == 1 && shown[0].Kind == "success" && shown[0].Title == "黎明界 · 任务完成"
                && shown[0].Body == "旧局核对结束。" && shown[0].Duration == 8 && sounds == 1,
                "labyrinth_legacy_maps_to_success_notice");

            // A user stop is informational, fades automatically and stays silent.
            Fresh();
            var stopped = ViewModel("pcr-alpha-v1");
            Begin(stopped);
            Finish(stopped, "stopped", null);
            Check(shown.Count == 1 && shown[0].Kind == "info" && shown[0].Title == "日常 · 任务已停止"
                && shown[0].Body == "本次任务已停止，执行资源已释放。" && shown[0].Duration == 8 && sounds == 0,
                "stopped_maps_to_manual_stop_without_sound");

            // A refused start keeps its reason and stays until dismissed.
            Fresh();
            var refused = ViewModel("pcr-axis-v1");
            Begin(refused);
            Finish(refused, "not_started", "打轴器拒绝启动：合成校验原因");
            Check(shown.Count == 1 && shown[0].Kind == "warn" && shown[0].Title == "打轴器 · 未能开始"
                && shown[0].Body.Contains("打轴器拒绝启动：合成校验原因") && shown[0].Duration == -1 && sounds == 1,
                "not_started_maps_to_refusal_notice_with_reason");

            Fresh();
            var cleanup = ViewModel("pcr-alpha-v1");
            Begin(cleanup);
            Finish(cleanup, "cleanup_unconfirmed", "执行资源退出尚未确认，请重启 Maa-PCR 后继续。原记录已保留。");
            Check(shown.Count == 1 && shown[0].Kind == "error" && shown[0].Title == "日常 · 任务异常中断"
                && shown[0].Body == "执行资源退出尚未确认，请重启 Maa-PCR 后继续。原记录已保留。"
                && shown[0].Duration == -1 && sounds == 1, "cleanup_unconfirmed_maps_to_interrupted_notice");

            // The notification switch controls finish notices only; the field notice
            // and the manifest still behave exactly as before.
            Fresh();
            enabled = false;
            var disabled = ViewModel("pcr-alpha-v1");
            Begin(disabled);
            Finish(disabled, "complete", "关闭通知时不应弹出");
            Check(shown.Count == 0 && sounds == 0, "disabled_switch_suppresses_finish_notice");
            Fresh();
            enabled = false;
            var axis = ViewModel("pcr-axis-v1");
            var axisRun = Begin(axis);
            var axisLog = playerLogField.GetValue(axis)!;
            var noticeText = "打轴器：未能确认记录的第 43 秒 UB 释放，已暂停战斗，请手动接手。";
            receive.Invoke(axis, new object?[] { axisRun, new JObject {
                ["run_id"] = (string)runId.GetValue(axisLog)!, ["function"] = "axis", ["event"] = "notice",
                ["level"] = "warn", ["kind"] = "player_log", ["text"] = noticeText } });
            Dispatcher.UIThread.RunJobs();
            Check(shown.Count == 1 && shown[0].Kind == "warn" && shown[0].Title == "打轴器通知"
                && shown[0].Body == noticeText && shown[0].Duration == -1 && sounds == 0
                && axis.LabyrinthLogRows.Any(row => row.Content == noticeText),
                "field_notice_bypasses_switch_without_sound");
            Finish(axis, "failed", "现场通知后的普通结束不应再弹");
            Check(shown.Count == 1 && sounds == 0, "finish_after_field_notice_is_suppressed");

            // Q15: output parsed on the receiving thread is authoritative before the
            // queued UI update runs, so a background finish still carries the summary.
            Fresh();
            var race = ViewModel("pcr-alpha-v1");
            var raceRun = Begin(race);
            receiveOutput.Invoke(race, new object?[] { raceRun, "info: PCR Alpha " + new JObject {
                ["outcome"] = "unknown", ["action_success"] = false,
                ["summary"] = "Python 摘要：合成失败原因" }.ToString() });
            Check(race.PcrRunSummary == "" && race.PcrStartError == "", "q15_ui_update_is_still_queued");
            Finish(race, "failed", null);
            Check(shown.Count == 1 && shown[0].Kind == "error" && shown[0].Title == "日常 · 任务异常中断"
                && shown[0].Body.Contains("Python 摘要：合成失败原因") && shown[0].Duration == -1,
                "q15_background_finish_uses_parsed_summary_before_ui_post");
            Dispatcher.UIThread.RunJobs();
            Check(race.PcrRunSummary.Contains("Python 摘要：合成失败原因")
                && race.PcrStartError.Contains("Python 摘要：合成失败原因"),
                "q15_queued_ui_update_still_applies");

            // Notice tokens are globally unique: a late finish for run A must neither
            // notify nor consume run B's pending end notice.
            Fresh();
            var oldRun = ViewModel("pcr-alpha-v1");
            Begin(oldRun);
            var tokenA = (long)noticeRunProperty.GetValue(oldRun)!;
            var newRun = ViewModel("pcr-alpha-v1");
            Begin(newRun);
            var tokenB = (long)noticeRunProperty.GetValue(newRun)!;
            Check(tokenA > 0 && tokenB > 0 && tokenA != tokenB, "notice_tokens_are_globally_unique");
            FinishFor(oldRun, "failed", "旧运行失败", tokenA);
            Check(shown.Count == 0 && sounds == 0, "late_old_run_finish_does_not_notify");
            Finish(newRun, "complete", "B 完成");
            Check(shown.Count == 1 && shown[0].Kind == "success" && shown[0].Title == "日常 · 任务完成"
                && shown[0].Body == "B 完成" && shown[0].Duration == 8 && sounds == 1,
                "new_run_notice_survives_late_old_finish");

            // An old token must not read the new run's UI/snapshot summary either, and
            // finishing it with no explicit summary must not consume the new run.
            Fresh();
            var oldSummaryVm = ViewModel("pcr-alpha-v1");
            var oldSummaryRun = Begin(oldSummaryVm);
            var oldSummaryToken = (long)noticeRunProperty.GetValue(oldSummaryVm)!;
            receiveOutput.Invoke(oldSummaryVm, new object?[] { oldSummaryRun, "info: PCR Alpha " + new JObject {
                ["outcome"] = "unknown", ["action_success"] = false,
                ["summary"] = "旧运行摘要" }.ToString() });
            var newSummaryVm = ViewModel("pcr-alpha-v1");
            var newSummaryRun = Begin(newSummaryVm);
            var newSummaryToken = (long)noticeRunProperty.GetValue(newSummaryVm)!;
            Check(oldSummaryToken != newSummaryToken, "summary_tokens_are_globally_unique");
            receiveOutput.Invoke(newSummaryVm, new object?[] { newSummaryRun, "info: PCR Alpha " + new JObject {
                ["outcome"] = "unknown", ["action_success"] = false,
                ["summary"] = "新运行摘要" }.ToString() });
            Dispatcher.UIThread.RunJobs();
            var oldTokenSummary = businessSummary.Invoke(newSummaryVm, new object?[] { null, oldSummaryToken });
            Check(oldTokenSummary == null, "old_token_business_summary_does_not_read_new_run_summary");
            FinishFor(oldSummaryVm, "failed", null, oldSummaryToken);
            Check(shown.Count == 0 && sounds == 0, "old_token_normal_finish_does_not_notify");
            Finish(newSummaryVm, "complete", null);
            Check(shown.Count == 1 && shown[0].Kind == "success" && shown[0].Title == "日常 · 任务完成"
                && shown[0].Body == "新运行摘要" && shown[0].Duration == 8 && sounds == 1,
                "new_run_finish_uses_its_own_summary_after_old_token_finish");

            // A view that never armed a run (connection diagnostics / onlyStart) does
            // not notify, but its diagnostic record still finishes normally.
            Fresh();
            var unarmed = ViewModel("pcr-alpha-v1");
            var connectionLog = beginLog.Invoke(null, new object?[] { root, "daily", "task" })!;
            feedbackRunField.SetValue(unarmed, 1L);
            playerLogField.SetValue(unarmed, connectionLog);
            Finish(unarmed, "complete", "连接或预检结果不应弹窗");
            Check(shown.Count == 0 && sounds == 0, "unarmed_run_does_not_notify");
            var connectionManifest = JObject.Parse(File.ReadAllText(
                Path.Combine((string)directoryPath.GetValue(connectionLog)!, "manifest.json")));
            Check((string?)connectionManifest["outcome"] == "complete"
                && ((string?)connectionManifest["summary"])?.Contains("连接或预检结果不应弹窗") == true,
                "unarmed_run_still_finishes_manifest");
            Dispatcher.UIThread.RunJobs();

            // The MaaProcessor finish funnel captures the notice token before cleanup:
            // a FAILED run without any business summary shows the fixed failure text
            // and keeps the same text in its manifest.
            Fresh();
            var manager = MaaProcessorManager.Instance;
            var viewModels = (Dictionary<string, TaskQueueViewModel>)typeof(MaaProcessorManager)
                .GetField("_viewModels", Hidden)!.GetValue(manager)!;
            var finalizeProfile = "pcr-notice-finalize-" + Guid.NewGuid().ToString("N");
            var finalizeVm = ViewModel(finalizeProfile);
            NewField(finalizeVm, "_pcrDiscovery");
            var processor = finalizeVm.Processor;
            foreach (var name in new[] { "_agentContexts", "_screenshotTaskerInitLock", "_liveViewScreencapJobLock",
                         "_screencapLogLock", "_detachedScreenshotTaskersLock", "_detachedScreenshotTaskers" })
                NewField(processor, name);
            var taskQueueField = typeof(MaaProcessor).GetField("<TaskQueue>k__BackingField", Hidden)!;
            taskQueueField.SetValue(processor, Activator.CreateInstance(taskQueueField.FieldType, nonPublic: true));
            viewModels[finalizeProfile] = finalizeVm;
            try
            {
                Begin(finalizeVm);
                finalizeVm.IsRunning = true;
                finalizeVm.PcrCleanupPending = true;
                var task = (Task)finalize.Invoke(processor, new object?[] { MFATask.MFATaskStatus.FAILED })!;
                Complete(task);
                Check(shown.Count == 1 && shown[0].Kind == "error" && shown[0].Title == "日常 · 任务异常中断"
                    && shown[0].Body == "本次任务未完成，请查看本次实时日志。" && shown[0].Duration == -1
                    && sounds == 1, "finalize_failed_without_summary_notifies_interrupted");
                var finalizeManifest = JObject.Parse(Manifest(finalizeVm));
                Check((string?)finalizeManifest["outcome"] == "failed"
                    && (string?)finalizeManifest["summary"] == "本次任务未完成，请查看本次实时日志。",
                    "finalize_failed_without_summary_keeps_default_manifest_summary");
            }
            finally
            {
                viewModels.Remove(finalizeProfile);
                Dispatcher.UIThread.RunJobs();
            }
        }
        finally
        {
            reset.Invoke(null, null);
            showField.SetValue(null, previousShow);
            soundField.SetValue(null, previousSound);
            enabledField.SetValue(null, previousEnabled);
            repositoryField.SetValue(null, previousRepository);
            try { if (Directory.Exists(root)) Directory.Delete(root, true); } catch { }
        }
        Console.WriteLine($"Task notice integration checks passed: {count}");
    }
}

// Headless fixtures never need the real SukiUI toast or notification sound. Other
// suites use this to keep their existing finish paths display-only; the previous
// seams (and run state) are restored on dispose.
internal sealed class TaskNoticeSeams : IDisposable
{
    private const BindingFlags Hidden = BindingFlags.Static | BindingFlags.Instance | BindingFlags.NonPublic;
    private static readonly Type Notice = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrTaskNotice", true)!;
    private readonly object? show, sound, enabled;

    private TaskNoticeSeams(object? show, object? sound, object? enabled)
    {
        this.show = show;
        this.sound = sound;
        this.enabled = enabled;
    }

    internal static TaskNoticeSeams Silence()
    {
        var seams = new TaskNoticeSeams(Notice.GetField("ShowSink", Hidden)!.GetValue(null),
            Notice.GetField("SoundSink", Hidden)!.GetValue(null), Notice.GetField("EnabledSink", Hidden)!.GetValue(null));
        Notice.GetMethod("Reset", Hidden)!.Invoke(null, null);
        Notice.GetField("ShowSink", Hidden)!.SetValue(null, (Action<string, string, string, int>)((_, _, _, _) => { }));
        Notice.GetField("SoundSink", Hidden)!.SetValue(null, (Action)(() => { }));
        Notice.GetField("EnabledSink", Hidden)!.SetValue(null, (Func<bool>)(() => true));
        return seams;
    }

    public void Dispose()
    {
        Notice.GetField("ShowSink", Hidden)!.SetValue(null, show);
        Notice.GetField("SoundSink", Hidden)!.SetValue(null, sound);
        Notice.GetField("EnabledSink", Hidden)!.SetValue(null, enabled);
        try { Notice.GetMethod("Reset", Hidden)!.Invoke(null, null); } catch { }
    }
}
