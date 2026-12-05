using System;
using System.Threading;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using MFAAvalonia.Helper;
using MFAAvalonia.Pcr;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.ViewModels.Pages;

public partial class TaskQueueViewModel
{
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(Idle), nameof(PcrRunStatus), nameof(CanEditPcrTarget), nameof(CanExportPlayerLog))]
    private bool pcrCleanupPending;
    private PcrPlayerRunLog? playerLog;
    internal long CurrentPcrFeedbackRun => Interlocked.Read(ref _pcrFeedbackRun);
    internal string PlayerLogFunction => IsLabyrinthProfile ? "labyrinth" : IsAgentProfile ? "clan" : IsAxisProfile ? "axis" : "daily";
    internal PcrPlayerRunLog? PlayerLog
    {
        get
        {
            if (playerLog != null) return playerLog;
            if (CurrentPcrFeedbackRun != 0) return null;
            try { return string.IsNullOrWhiteSpace(PcrAlphaOwner.Repository) ? null : PcrPlayerRunLog.Latest(PcrAlphaOwner.Repository, PlayerLogFunction); }
            catch { return null; }
        }
    }
    public bool CanExportPlayerLog => !PcrTargetBusy && !PcrCleanupPending && (!IsRunning || PcrHasStartError) && PlayerLog != null;
    internal void BeginPlayerLog(string message = "已请求开始，正在校验当前功能和运行资源…", string source = "task")
    {
        try
        {
            if (playerLog is { IsFinished: false }) playerLog.Finish("stopped");
            playerLog = PcrPlayerRunLog.Begin(PcrAlphaOwner.Repository, PlayerLogFunction, source);
        }
        catch { playerLog = null; }
        var run = CurrentPcrFeedbackRun;
        Dispatcher.UIThread.Post(() => { if (run == CurrentPcrFeedbackRun) LabyrinthLogRows.Clear(); });
        AddPcrLiveLog(message);
        OnPropertyChanged(nameof(CanExportPlayerLog));
    }
    public void AddPcrLiveLog(string content)
    {
        if (string.IsNullOrWhiteSpace(content)) return;
        content = PcrPlayerRunLog.Sanitize(content);
        try { playerLog?.Append(content); } catch { /* Diagnostics never decide business success. */ }
        AddPlayerLogRow(content, CurrentPcrFeedbackRun);
    }
    private void AddPlayerLogRow(string content, long run)
    {
        Dispatcher.UIThread.Post(() =>
        {
            if (run != CurrentPcrFeedbackRun || _isDisposed != 0) return;
            LabyrinthLogRows.Add(new LabyrinthLogRow(DateTime.Now.ToString("HH:mm:ss"), content));
            while (LabyrinthLogRows.Count > LabyrinthMaxLogCount) LabyrinthLogRows.RemoveAt(0);
        });
    }
    internal void ReceivePlayerLog(long run, JObject message)
    {
        if (run != CurrentPcrFeedbackRun || _isDisposed != 0 || playerLog == null) return;
        try
        {
            // The axis runner paused the battle and left it to the player. Keep the
            // reason in the log panel and raise one non-blocking toast for it.
            if (playerLog.ReceiveNotice(message) is { } notice)
            {
                AddPlayerLogRow(notice.Text, run);
                ShowPlayerNoticeToast(notice.Level, notice.Text);
                return;
            }
            var text = playerLog.Receive(message);
            if (!string.IsNullOrWhiteSpace(text)) AddPlayerLogRow(text, run);
        }
        catch { /* Keep the execution protocol independent of logging. */ }
    }
    // SukiUI toasts need the live application; checks replace this sink to prove the
    // notice decision without a window. Display-only: a toast failure is swallowed.
    private static Action<string, string>? playerNoticeToast = null;
    private static void ShowPlayerNoticeToast(string level, string text)
    {
        try
        {
            if (playerNoticeToast is { } toast)
            {
                toast(level, text);
                return;
            }
            // A paused battle needs a dismissal, not a toast that fades after 3 seconds.
            switch (level)
            {
                case "error": ToastHelper.Error("打轴器通知", text, -1); break;
                case "info": ToastHelper.Info("打轴器通知", text, -1); break;
                default: ToastHelper.Warn("打轴器通知", text, -1); break;
            }
        }
        catch { /* Display-only: a toast failure never changes execution. */ }
    }
    internal void FinishPlayerLog(string outcome) => FinishPlayerLogWithSummary(outcome, null);

    internal void FinishPlayerLogWithSummary(string outcome, string? summary)
    {
        var endMessage = outcome switch { "complete" => "本次任务已结束，执行资源已释放。",
            "cleanup_unconfirmed" => "执行资源退出尚未确认，原记录已保留。",
            "not_started" => "本次没有进入任务执行，请查看校验或启动原因。",
            _ => "本次任务已停止，执行资源已释放。" };
        AddPcrLiveLog(endMessage);
        if (string.IsNullOrWhiteSpace(summary)) summary = string.IsNullOrWhiteSpace(PcrStartError) ? PcrRunSummary : PcrStartError;
        try { playerLog?.Finish(outcome, string.IsNullOrWhiteSpace(summary) ? endMessage : summary); } catch { }
    }
    partial void OnPcrStartErrorChanged(string value)
    {
        if (!string.IsNullOrWhiteSpace(value)) AddPcrLiveLog(value);
    }
}
