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
    internal long CurrentPcrNoticeRun => Volatile.Read(ref _pcrNoticeRun);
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
        // Connection diagnostics also increment the feedback run without starting a
        // task; they must not keep a previous run's authoritative result.
        lock (PcrResultGate) _pcrResultSnapshot = null;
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
            // reason in the log panel and hand it to the unified field notice.
            if (playerLog.ReceiveNotice(message) is { } notice)
            {
                AddPlayerLogRow(notice.Text, run);
                PcrTaskNotice.Field(Volatile.Read(ref _pcrNoticeRun), notice.Level, notice.Text);
                return;
            }
            var text = playerLog.Receive(message);
            if (!string.IsNullOrWhiteSpace(text)) AddPlayerLogRow(text, run);
        }
        catch { /* Keep the execution protocol independent of logging. */ }
    }
    internal void FinishPlayerLog(string outcome, long? noticeRun = null) => FinishPlayerLogWithSummary(outcome, null, noticeRun);

    // The text the user sees in the notice and that the exported record keeps.
    // The child result is written when output is parsed, so a run finished on a
    // background thread still reads its own summary instead of waiting for the UI.
    internal string? PcrBusinessSummary(string? explicitSummary, long? noticeRun = null)
    {
        if (!string.IsNullOrWhiteSpace(explicitSummary)) return explicitSummary;
        var current = Volatile.Read(ref _pcrNoticeRun);
        var token = noticeRun ?? current;
        if (token == current)
        {
            var startError = PcrStartError;
            // A new run may have started while the field was being read.
            if (!string.IsNullOrWhiteSpace(startError) && Volatile.Read(ref _pcrNoticeRun) == token) return startError;
        }
        lock (PcrResultGate)
        {
            if (_pcrResultSnapshot is { } snapshot && snapshot.NoticeRun == token
                && !string.IsNullOrWhiteSpace(snapshot.Summary)) return snapshot.Summary;
        }
        if (token == current)
        {
            var runSummary = PcrRunSummary;
            if (!string.IsNullOrWhiteSpace(runSummary) && Volatile.Read(ref _pcrNoticeRun) == token) return runSummary;
        }
        return null;
    }

    internal void FinishPlayerLogWithSummary(string outcome, string? summary, long? noticeRun = null)
    {
        var endMessage = outcome switch { "complete" => "本次任务已结束，执行资源已释放。",
            "cleanup_unconfirmed" => "执行资源退出尚未确认，原记录已保留。",
            "not_started" => "本次没有进入任务执行，请查看校验或启动原因。",
            _ => "本次任务已停止，执行资源已释放。" };
        var token = noticeRun ?? Volatile.Read(ref _pcrNoticeRun);
        var businessSummary = PcrBusinessSummary(summary, token);
        AddPcrLiveLog(endMessage);
        try { PcrTaskNotice.Finish(token, PlayerLogFunction, outcome, businessSummary); } catch { }
        try { playerLog?.Finish(outcome, string.IsNullOrWhiteSpace(businessSummary) ? endMessage : businessSummary); } catch { }
    }
    partial void OnPcrStartErrorChanged(string value)
    {
        if (!string.IsNullOrWhiteSpace(value)) AddPcrLiveLog(value);
    }
}
