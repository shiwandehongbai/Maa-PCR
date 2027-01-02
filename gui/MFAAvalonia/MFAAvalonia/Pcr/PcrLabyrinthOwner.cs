using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Media;
using MaaFramework.Binding;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Utilities;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

// Shares the start boundary with daily execution. The private Job remains owned
// through Stop and failed cleanup; editability returns only after verified exit.
internal static class PcrLabyrinthOwner
{
    private sealed class Run(TaskQueueViewModel vm) {
        internal readonly TaskQueueViewModel ViewModel = vm;
        internal bool FastCapture { get; init; }
        internal readonly CancellationTokenSource Cancel = new();
        internal readonly TaskCompletionSource Completion = new(TaskCreationOptions.RunContinuationsAsynchronously);
        internal PcrWindowsChild? Child;
    }
    private static Run? current;
    internal static bool IsActive => Volatile.Read(ref current) != null;
    internal static TimeSpan? StartupWait(string? stage) => stage switch {
        "validating" or "dependencies" or "adapters" or "local_cache"=>TimeSpan.FromSeconds(30),
        "ledger"=>TimeSpan.FromSeconds(120),
        // The optional ADB probe has its own 30-second budget. Once the local
        // setting is being changed, allow the bounded commands and readback to finish.
        "token_probe"=>TimeSpan.FromSeconds(45),
        "animation_probe"=>TimeSpan.FromSeconds(45), "animation_apply"=>TimeSpan.FromSeconds(240),
        "resources" or "ocr_warmup" or "ocr_ready"=>TimeSpan.FromSeconds(120), "connecting"=>TimeSpan.FromSeconds(45),
        "authenticating"=>TimeSpan.FromSeconds(200),
        "recovering" or "retiring"=>TimeSpan.FromSeconds(120),
        "retrying"=>TimeSpan.FromSeconds(60),
        "ready" or "opening" or "handoff" or "playing" or "cleared" or "moving" or "team" or "battle" or "shop" or "reward"
            =>Timeout.InfiniteTimeSpan, _=>null };
    private static string? StartupLabel(string? stage) => stage switch {
        "validating"=>"校验黎明界配置", "dependencies"=>"加载黎明界执行组件",
        "ledger"=>"核对黎明界账本", "adapters"=>"加载路线与战斗组件",
        "token_probe"=>"读取模拟器登录令牌",
        "animation_probe"=>"检查角色加入动画设置", "animation_apply"=>"更新并核对角色加入动画设置",
        "local_cache"=>"初始化本地数据库与诊断记录", "resources"=>"加载本地识别资源",
        "connecting"=>"连接所选设备", "ocr_warmup"=>"首次预热文字识别", _=>null };
    internal static void Stop(TaskQueueViewModel vm) {
        lock (PcrProfileRunGate.StartGate) {
            if (current?.ViewModel != vm) return;
            current.Cancel.Cancel();
            vm.LabyrinthSettings.Progress = "正在等待当前操作记账，然后停止执行组件…";
        }
    }
    internal static Task StopForExitAsync() {
        lock (PcrProfileRunGate.StartGate) {
            if (current is not { } run) return PcrLabyrinthModelSetup.StopForExitAsync();
            Stop(run.ViewModel);
            return run.Completion.Task;
        }
    }
    internal static async Task TogglePauseAsync(TaskQueueViewModel vm) {
        Run? run;
        string command;
        lock (PcrProfileRunGate.StartGate) {
            run=current;
            if (run?.ViewModel!=vm || run.Cancel.IsCancellationRequested || run.Child is not { Exited:false }
                || vm.LabyrinthSettings.PausePending) return;
            command=vm.LabyrinthSettings.IsPaused ? "resume" : "pause";
            vm.LabyrinthSettings.PausePending=true;
        }
        try {
            await run.Child.Send(new JObject { ["kind"]=command }.ToString(Formatting.None)).WaitAsync(TimeSpan.FromSeconds(2));
        } catch {
            lock (PcrProfileRunGate.StartGate) {
                if (ReferenceEquals(current,run)) {
                    vm.LabyrinthSettings.PausePending=false;
                    Stop(vm);
                }
            }
        }
    }
    // 设置卡片沿用原有文案：运行细节只进实时日志，避免设置区被运行信息淹没。
    private static string SettingsStatusFor(string? outcome) => outcome switch {
        "execution_not_qualified"=>"候选尚未完成地图交接、编组和连续执行验收；本次未连接或操作设备。",
        "blocked_in_flight"=>"上次存在结果未知的操作，请先核对原记录；不会自动重发。",
        "gateway_active_run"=>"重新登录后发现活动局，已保留，请先在游戏内确认。",
        "gateway_retry_exhausted"=>"开图连续遇网关错误，已停止，请稍后重试。",
        "score_opening_below_floor"=>"选中路线的预计分低于开打门槛，已保留本图并停止。请先在游戏内确认本局。",
        "score_opening_unverified"=>"无法确认选中路线的预计分达到开打门槛，已保留本图并停止。请先在游戏内确认本局。",
        "score_time_limit"=>"智能冲分已到本次任务的运行时限。请核对当前进度。",
        "score_ticket_limit"=>"已达本次任务的开图上限，不代表通行证已用完。请先核对游戏进度。",
        "score_filter_ticket_limit"=>"已达开图上限，末图不符合条件。可放宽 Boss 或路线条件，重试会放弃旧局。",
        "score_filter_reroll_limit"=>"已达重刷上限，末图不符合条件。可放宽 Boss 或路线条件，重试会放弃旧局。",
        "score_filter_goals_reserved"=>"余下开图额度需留给后续目标。可放宽 Boss 或路线条件，重试会放弃旧局。",
        "score_filter_kept"=>"开局不符合条件。可放宽 Boss、遗物／事件或最低 EX 限制，重试会放弃旧局。",
        "score_reroll_limit"=>"本次任务已达到重刷上限。可放宽筛图条件后再开始。",
        "score_budget_unknown"=>"无法确认本次任务的开图和重刷次数，已停止。请核对运行记录。",
        "score_retire_unknown" or "score_retire_unverified"=>"未确认智能冲分的撤退结果，已停止。请先核对游戏进度，不会重复撤退。",
        "score_old_run_protected"=>"当前局状态无法确认，已停止。请核对游戏进度，账号模式重新开始将放弃旧局。",
        "mid_run_not_supported" or "kept_existing_run"=>"当前状态无法继续，请核对进度。账号模式重新开始将放弃旧局。",
        "kept_run_unknown"=>"上次操作结果尚未确认，请先核对进度。账号模式重新开始将放弃旧局。",
        "screen_display_focus_unknown" or "screen_display_activity_unknown"=>
            "未能确认游戏在前台，已停止。请等游戏窗口稳定。账号模式重新开始将放弃旧局。",
        "screen_display_viewport_unknown" or "screen_display_read_failed"=>
            "无法确认游戏窗口与输入屏幕对应，已停止。请检查模拟器和设备连接。账号模式重新开始将放弃旧局。",
        "opening_changed"=>"两次核对的开局信息不一致，已停止。请保留原记录，确认账号、设备和游戏进度。",
        "game_session_unknown"=>"无法确认本局对应的设备或进度，已停止。请保留现场，核对账号、模拟器和当前关卡。",
        "battle_model_context_changed"=>"战前信息已变化或过期，模型选队已停止。请保留现场，核对当前关卡和队伍。",
        "model_selection_stopped"=>"无法确认当前队伍仍与模型方案一致，已停止。请保留现场，核对出战角色和队伍顺序。",
        "model_inventory_busy"=>"上一次遗物读取尚未结束，已停止。请保留现场，核对是否有其他任务在操作游戏。",
        "model_inventory_input_unknown"=>"遗物页操作结果未确认，已停止。请保留现场，核对当前页面，不要重复点击或滑动。",
        "model_inventory_panel_unknown"=>"无法确认遗物面板，已停止。请保留现场，核对当前标签页和弹窗。",
        "model_inventory_return_unknown"=>"无法确认已回到原地图，已停止。请保留现场，核对地图区域和遗物数量。",
        "restart_retire_unknown"=>"撤退结果尚未确认，已停止自动重试。请核对游戏进度，账号模式重新开始将放弃旧局。",
        "restart_state_unknown"=>"旧局状态未确认，本次没有开新局。请检查网络和游戏状态后再次开始。",
        "restart_state_changed"=>"准备期间出现了新的活动局，本次没有再次撤退。请确认没有其他人或程序在操作，再次开始。",
        "restart_target_mismatch"=>"上次未结束任务属于其他账号或设备。请切回对应账号和设备后再次开始。",
        "restart_records_invalid"=>"上次任务记录无法核对，本次没有开新局。请导出诊断记录，保留原数据。",
        "network_or_protocol_failed" or "top_invalid"=>"旧局状态或网络请求未确认，本次没有开新局。请检查网络后再次开始核对。",
        "defeated"=>"已确认战败，本次批次结束。", "stopped"=>"已停止本次任务。",
        "account_mismatch"=>"协议账号与期望游戏玩家 ID 不一致，本次已停止。",
        "screen_checkpoint_binding_changed"=>"旧记录的账号或设备不匹配，请切回原账号和设备核对。",
        "screen_checkpoint_invalid"=>"无法读取旧记录，已保留原件。请导出诊断记录。",
        "screen_pending_readback_unknown"=>"旧局有待核对的结果。请先在游戏里确认进度，在账号设置中选择只核对旧局。",
        "legacy_no_pending"=>"没有需要核对的旧记录。本次没有开图。",
        "legacy_idle_confirmed"=>"已核对旧记录并确认空局。本次没有撤退或开图。",
        "passport_unverified"=>"未能核实通行证余额，已停止。请在游戏中核对票数和当前进度。",
        "score_settlement_unverified"=>"本局已通关，未能核实结算分。已停止后续开局，请核对实际得分。",
        "score_settlement_mismatch"=>"实际得分与末战前核分不符或低于底线，已记录实际结算并停止后续开局。",
        "score_final_unverified"=>"末战前无法确认胜场或收集数量，已保留当前进度。",
        "score_final_below_minimum" or "score_restart_limit"=>"未达到结算条件或重打次数已用完，已保留本局。",
        "score_final_refund_unverified"=>"本渠道尚未验证末战前返票，已保留低于最低分的对局。",
        "runtime_components_missing"=>"黎明界运行组件或依赖缺失，请核对完整候选包。",
        "character_data_missing"=>"角色图鉴与头像尚未初始化。请联网后重新打开程序完成自动初始化，或运行 scripts/init-character-data.py，完成后重新开始。",
        "runtime_resources_timeout"=>"本地识别资源加载超时，本次已停止。请核对完整程序包与本机资源占用。",
        "runtime_ocr_preparation_failed"=>"本地文字识别初始化未通过，本次未开始游戏任务。请导出黎明界诊断记录。",
        "channel_window_dump_timeout"=>"读取渠道服窗口树超时，请检查游戏启动画面。",
        "channel_window_dump_failed"=>"模拟器未能返回渠道服窗口树，请检查游戏启动画面。",
        "controller_connection_timeout" or "controller_connection_failed"=>"连接所选设备失败或超时，本次已停止。请核对设备与 ADB 目标。",
        "capture_backend_display_unsupported"=>"当前截图方式无法核对游戏画面。请将游戏切到前台并使用默认屏，或在连接设置中选择默认截图方式。",
        "capture_instance_unverified"=>"无法核对 MuMu 实例或游戏屏。请检查设备和游戏渠道，或在连接设置中选择默认截图方式。",
        "content_update_required"=>"游戏资源版本已更新，当前程序需匹配新版数据；本次未开始游戏任务。",
        "protocol_version_invalid"=>"服务器资源版本信息未通过校验，本次未开始游戏任务。请稍后重试或导出诊断记录。",
        "game_version_unavailable"=>"无法核对所选设备上已安装的游戏版本，本次未开始登录。请确认已安装所选渠道的游戏，并核对设备。",
        "invalid_server"=>"所选游戏渠道无效，本次未开始登录。",
        "channel_credentials_required"=>"所选渠道仅支持从模拟器读取登录令牌，不再接受渠道 UID 和 access_key。",
        "channel_credentials_invalid"=>"所选渠道仅支持从模拟器读取登录令牌；仅国服 Bilibili 支持账号密码登录。",
        "device_token_adb_missing"=>"未找到可用的 ADB 程序，无法从模拟器读取登录令牌；请检查设备绑定。",
        "device_token_root_unavailable"=>"无法获得模拟器的 root 权限；请在模拟器设置里开启 root 后重试。",
        "device_token_database_missing"=>"这台模拟器上没有找到已登录的游戏账号；请先在模拟器里打开游戏并登录一次后再开始。",
        "device_token_schema_unknown"=>"模拟器里的登录数据格式与本版本不符；请导出本次日志反馈。",
        "device_token_unreadable"=>"无法读取模拟器的登录数据；请重试。",
        "device_token_expired"=>"模拟器里的登录令牌已过期；请在游戏里重新登录一次后再开始。",
        "device_token_ambiguous"=>"模拟器里登录了多个账号，无法确定使用哪一个；请只保留当前游戏账号。",
        "device_token_timeout"=>"读取模拟器的登录数据超时；请检查模拟器状态后重试。",
        "device_token_rejected"=>"游戏服务器没有接受从模拟器读取的登录令牌；请在游戏里重新登录一次后再开始。本次没有改用密码登录。",
        "device_token_exchange_failed"=>"未能用模拟器里的应用宝或 OPPO 登录状态换取渠道登录令牌；请确认网络正常、在游戏里重新登录一次后再开始。",
        "device_token_channel_unsupported"=>"当前渠道仅支持从模拟器读取登录令牌，但该渠道的令牌读取暂未适配；本次没有登录，也没有回退到账号密码。目前仅国服 Bilibili、应用宝与 OPPO 渠道服已适配设备令牌读取。",
        "channel_client_close_required"=>"所选渠道需要先关闭游戏客户端，关闭状态尚未确认，本次已停止。",
        "login_failed"=>"协议登录未通过校验，本次未开始游戏任务。请检查网络或导出黎明界诊断记录。",
        "sdk_login_failed"=>"账号登录服务未接受本次登录，本次未开始游戏任务。请核对账号资料；若刚完成人工验证码，请稍后重新开始。",
        "manual_verification_required"=>"登录需要人工验证码；本次已停止，没有自动重试。",
        "captcha_cancelled" or "captcha_timeout"=>"人工验证码已取消或超时，本次已停止。",
        "captcha_failed" or "captcha_rejected" or "captcha_network_failed" or "captcha_network_or_protocol_failed"=>"人工验证码未通过或加载失败，本次已停止。",
        "captcha_response_invalid" or "captcha_proof_invalid" or "captcha_request_invalid"=>"人工验证码数据或验证结果不完整，本次已停止。请重新开始验证；仍失败时导出本次日志。",
        "captcha_type_unsupported"=>"登录服务要求的验证码类型暂不支持，本次已停止。请导出本次日志反馈。",
        "game_session_readback_unknown"=>"未识别到游戏页面，已停止。请检查弹窗或黑屏，仍无法进入时请导出诊断记录。账号模式重新开始将放弃旧局。",
        "battle_timeout"=>"未能及时确认战斗结算。请核对进度并导出本次诊断记录。账号模式重新开始将放弃旧局。",
        "role_reward_readback_unknown"=>"选人后未能确认角色奖励。若卡在动画，请在黎明界右上角「菜单 → 设定」将「角色加入动画」设为「不播放」，再试一次。",
        "sdk_login_timeout" or "protocol_login_timeout"=>"协议账号登录网络超时，本次已停止；不会自动重试。请检查网络后重新点击开始。",
        "complete"=>"已完成本次目标。",
        _=>"本次未确认完成，请查看独立黎明界运行记录。" };

    // 实时日志里的原因：补充更具体的原因；未列出的沿用设置区文案并带上原因代码。
    private static string? SmartStopHint(string? outcome) => outcome switch {
        "mid_run_not_supported" or "kept_existing_run" => SettingsStatusFor("score_old_run_protected"),
        "kept_run_unknown" => "上次操作结果未确认。请先核对游戏进度，不会自动重发操作。",
        "opening_not_matching" => SettingsStatusFor("score_filter_kept"),
        "score_opening_below_floor" or "score_opening_unverified" => SettingsStatusFor(outcome),
        "failed_max_retry" => "已确认战败，当前设置不允许自动重刷。请先手动处理本局。",
        "screen_display_focus_unknown" or "screen_display_activity_unknown" or "screen_display_viewport_unknown" or "screen_display_read_failed"
            => "无法确认游戏是否在所选设备的前台。请核对模拟器和游戏画面，账号模式重新开始将放弃旧局。",
        "restart_retire_unknown" => SettingsStatusFor("score_retire_unknown"),
        _ => null
    };

    private static string StatusFor(string? outcome) => outcome switch {
        "opening_not_matching"=>"当前开局不符合路线条件，已停止。可放宽条件或提高刷开局次数上限后再次开始。",
        "reroll_attempt_limit"=>"已达到开局重试次数上限，本次已停止。请放宽路线条件或提高上限后再次开始。",
        "reroll_time_limit"=>"已达到开局重试时间上限，本次已停止。请放宽路线条件或提高上限后再次开始。",
        "opening_slots_invalid" or "opening_identity_required" or "opening_creation_identity_required"=>"开局识别出的可选角色不符合配置，本次已停止。",
        "opening_roster_required"=>"所选公会没有可用的上游默认开局候选，请在「各公会开局三人候选」里为三个槽位各选一个角色后再次开始。",
        "opening_selection_unknown"=>"选人界面初始状态未确认，本次已停止。请确认界面停在“角色选择”后再次开始。",
        "character_identity_unknown"=>"“角色加入”弹窗里的角色名无法匹配图鉴（多为文字识别错误），本次已停止。请导出黎明界诊断记录，保留现场截图。",
        "character_identity_ambiguous"=>"“角色加入”弹窗里的角色名匹配到多个角色，无法唯一确认，本次已停止。",
        "opening_joined_unknown" or "game_port_invitation_unknown"=>"已加入的角色与所选角色不一致，本次已停止。",
        "portrait_joined_unknown" or "portrait_joined_layout_unknown" or "portrait_ambiguous" or "portrait_conflicting"=>"“角色加入”弹窗的布局或头像校验未通过，本次已停止。",
        "character_not_visible"=>"筛选后找不到目标角色，本次已停止。请核对角色筛选条件与账号角色。",
        "character_acquisition_click_limit"=>"选人点击次数超出上限，本次已停止。",
        "character_readback_unknown" or "character_count_unknown" or "character_page_unknown"=>"选人界面未通过校验，本次已停止。",
        "battle_result_unknown" or "battle_wait_restore_failed"=>"战斗结果未确认，本次已停止；不会重复进入战斗。请核对本局后再次开始。",
        "team_identity_unknown" or "team_readback_unknown" or "team_selection_changed"=>"编组页面未通过校验，本次已停止。",
        "special_equipment_result_unknown" or "special_equipment_input_unknown"=>"已尝试操作特别装备，结果未确认。请核对游戏中的装备和编队，程序已停止，不会补点。",
        "special_equipment_dialog_unresolved" or "special_equipment_unowned_dialog" or "special_equipment_timeout"
            or "special_equipment_guard_failed" or "special_equipment_readback_unknown" or "special_equipment_already_attempted"
            =>"无法确认特别装备页面或原编队，已停止。请保留现场，核对当前队伍和装备。",
        "special_equipment_install_failed" or "special_equipment_resources_invalid"=>"特别装备识别资源加载失败，请检查安装文件。",
        "observation_unknown"=>"页面观察结果未通过校验，本次已停止。",
        "native_input_not_sent"=>"本次输入没有发出，已停止。",
        "shop_blocked" or "shop_readback_unknown"=>"商店页面未通过校验，本次已停止。",
        "scene_unhandled" or "scene_unknown"=>"出现了程序未处理的界面，本次已停止。请导出黎明界诊断记录。",
        null or "" or "legacy_idle_confirmed" or "legacy_no_pending"=>SettingsStatusFor(outcome),
        _=>SettingsStatusFor(outcome)+$"（原因代码：{outcome}）" };

    // 实时日志面板一行；VM 会再带前缀写一份进共享日志，以便落盘与导出。
    private static void Trace(TaskQueueViewModel vm,string text) => vm.AddLabyrinthLog(text);
    private static string InferenceMode(JObject request) => request.Value<bool>("cpu_only") ? "强制 CPU"
        : request.Value<bool>("webgpu") ? "请求 WebGPU" : "自动推理";

    private static string MissingResult(string stage,string mode,uint? code)
    {
        var exit=code.HasValue ? $"0x{code.Value:X8}" : "尚不可用";
        return $"黎明界执行组件未返回有效结果。最后阶段：{stage} 推理设置：{mode}，退出码：{exit}。";
    }

    private static string ProgressCount(JObject value,JObject request) {
        if (value["completed"] is not JObject completed || request["settings"]?["goals"] is not JArray goals) return "";
        int total=0,done=0;
        foreach (var goal in goals) {
            var id=(int?)goal["guild_id"]; var target=(int?)goal["clears"];
            if (id is null || target is null || target<1 || target>999) return "";
            var current=completed[id.Value.ToString(CultureInfo.InvariantCulture)];
            if (current?.Type!=JTokenType.Integer || (int)current<0 || (int)current>target) return "";
            total+=target.Value; done+=(int)current;
        }
        return $"（目标已完成 {done}/{total} 次）";
    }
    internal static async Task RequestStartAsync(TaskQueueViewModel vm) {
        Run run;
        JObject request;
        long feedbackRun;
        long noticeRun;
        lock (PcrProfileRunGate.StartGate) {
            if (PcrProfileRunGate.Busy || !vm.CanEditPcrTarget) return;
            feedbackRun=vm.BeginPcrRunFeedback();
            noticeRun=vm.CurrentPcrNoticeRun;
            // 从点击开始就记：启动阶段失败也要在面板上有据可查。
            Trace(vm,$"—— 本次开始 {DateTime.Now:MM-dd HH:mm} ——");
            Trace(vm,"已请求开始，正在校验黎明界配置与运行资源…");
            try {
                if (!vm.IsLabyrinthProfile) throw new InvalidOperationException("黎明界配置入口无效。");
                var settings=vm.LabyrinthSettings;
                settings.HideCredentials();
                settings.Save();
                if (vm.CurrentDevice is not AdbDeviceInfo device || !AdbEditorDialogViewModel.TryNormalizePcrAdbTarget(device.AdbPath,device.AdbSerial,out var path,out var serial))
                    throw new InvalidOperationException("请先在设备栏选择有效的 ADB 目标。");
                bool webgpu=Instances.PerformanceUserControlModel.UseWebGpu;
                request=settings.BuildStartRequest(path,serial,webgpu,
                    !webgpu && Instances.PerformanceUserControlModel.GpuOption is { IsDirectML: false, Device: InferenceDevice.CPU },
                    deferCapture:true);
                current=run=new Run(vm) { FastCapture = Instances.PerformanceUserControlModel.UseMuMuCapture };
                settings.IsPaused=false;
                settings.PausePending=false;
                vm.IsRunning=true;
                settings.Progress="正在校验黎明界配置与运行资源…";
                PcrProfileRunGate.Notify();
            } catch (Exception ex) {
                vm.LabyrinthSettings.Status=ex.Message;
                vm.ShowPcrStartError(feedbackRun,"本次未能开始："+ex.Message);
                vm.FinishPlayerLog("not_started", noticeRun);
                vm.Processor.AddLog(ex.Message,(IBrush?)null);
                return;
            }
        }
        var released=false;
        Trace(vm, (bool?)request["reconcile_legacy"] == true ? "仅登录并核对旧局，不撤退、不开图。"
            : (string?)request["token_source"]=="device" ? "使用模拟器中的登录令牌读取完整地图。"
            : "使用账号密码登录并读取完整地图。");
        var cancelled=false;
        var startupTimedOut=false;
        var runTimedOut=false;
        var finished=false;
        var terminalOutcome="stopped";
        string? terminalSummary=null;
        using var timeout=new CancellationTokenSource(TimeSpan.FromHours(24));
        using var startup=new CancellationTokenSource(TimeSpan.FromSeconds(30));
        using var cancel=CancellationTokenSource.CreateLinkedTokenSource(run.Cancel.Token,timeout.Token,startup.Token);
        string? timedStage="validating";
        var stageClock=Stopwatch.StartNew();
        void RecordStartupFailure(string reason) {
            if (StartupLabel(timedStage) is not { } label || vm.PlayerLog is not { } log) return;
            vm.ReceivePlayerLog(feedbackRun,new JObject {
                ["run_id"]=log.RunId, ["function"]="labyrinth", ["event"]="diagnostic",
                ["stage"]=timedStage, ["stage_label"]=label, ["reason"]=reason,
                ["wait_ms"]=(long)stageClock.Elapsed.TotalMilliseconds,
                ["budget_ms"]=(long)(StartupWait(timedStage)?.TotalMilliseconds ?? 30_000),
                ["missing_failure"]="启动子阶段没有对应的失败原帧。"
            });
        }
        void TrackStartup(string? stage) {
            if (stage==timedStage) return;
            if (StartupLabel(timedStage) is { } previous)
                Trace(vm,$"{previous}耗时 {stageClock.Elapsed.TotalSeconds:F1} 秒。");
            timedStage=StartupLabel(stage) is null ? null : stage;
            stageClock.Restart();
        }
        try {
            var root=PcrAlphaOwner.Repository;
            PcrRuntimePaths.RequireUpdateComplete(AppContext.BaseDirectory,root);
            var script=Path.Combine(root,"scripts","start-labyrinth-owned-agent.py");
            if (!File.Exists(script)) throw new InvalidOperationException("黎明界执行组件缺失，请重新解压完整候选包。");
            var arguments = new[] { "-X", "utf8", "-B", "-u", script };
            if (vm.PlayerLog is { } playerLog) arguments = arguments.Concat(new[] { "--player-log", playerLog.RunId }).ToArray();
            async Task<PcrWindowsChild> StartWorkerAsync() {
                cancel.Token.ThrowIfCancellationRequested();
                var child=run.Child=new PcrWindowsChild();
                child.StartWithEnvironment(PcrRuntimePaths.ResolvePython(root),root,
                    PcrMuMuCapture.EnvironmentFor(run.FastCapture),arguments);
                await child.Send(request.ToString(Formatting.None)).WaitAsync(cancel.Token);
                if (request.Value<bool>("cpu_only")) request.Remove("credentials");
                return child;
            }
            if ((string?)request["capture_backend"] == PcrCaptureBackends.EmulatorExtras) {
                Trace(vm,"正在核对所选设备和 MuMu 实例…");
                await Task.Run(() => PcrCaptureScheme.BindLabExtras(request), cancel.Token);
                cancel.Token.ThrowIfCancellationRequested();
            }
            var worker=await StartWorkerAsync();
            var lastLogged=string.Empty;
            var resumeProgress=string.Empty;
            string? lastStage="validating";
            bool CanRetryCpu() => (request.ContainsKey("credentials") || (string?)request["token_source"]=="device") && !request.Value<bool>("cpu_only")
                && !vm.LabyrinthSettings.IsPaused && !vm.LabyrinthSettings.PausePending;
            async Task RetryCpuAsync(string reason) {
                vm.IsLabyrinthDeviceConnected=false;
                await Task.Run(worker.Dispose);
                cancel.Token.ThrowIfCancellationRequested();
                request["cpu_only"]=true;
                request["webgpu"]=false;
                lastStage="validating";
                TrackStartup(lastStage);
                startup.CancelAfter(StartupWait(lastStage)!.Value);
                vm.LabyrinthSettings.Progress=reason+"，本次改用 CPU 重试。";
                Trace(vm,vm.LabyrinthSettings.Progress);
                worker=await StartWorkerAsync();
            }
            while (true) {
                cancel.Token.ThrowIfCancellationRequested();
                if (!await worker.Lines.Reader.WaitToReadAsync(cancel.Token)) {
                    // The pipes may close just before Windows signals the process handle.
                    var exitCode=await Task.Run(() => worker.WaitForExitCode(1000));
                    cancel.Token.ThrowIfCancellationRequested();
                    if (exitCode==0xC0000005 && CanRetryCpu()
                        && (lastStage=="ocr_warmup" || (lastStage=="resources" && request.Value<bool>("webgpu")))) {
                        var mode=request.Value<bool>("webgpu") ? "WebGPU" : "自动推理";
                        await RetryCpuAsync(mode+"在初始化文字识别时退出（0xC0000005）");
                        continue;
                    }
                    terminalOutcome="worker_no_result";
                    RecordStartupFailure(terminalOutcome);
                    throw new InvalidOperationException(MissingResult(vm.LabyrinthSettings.Progress,InferenceMode(request),exitCode));
                }
                if (!worker.Lines.Reader.TryRead(out var line)) continue;
                if (line.Error) continue; // never display SDK exception text or tokens
                JObject value;
                try {
                    if (line.Text.Length>16384) throw new JsonException();
                    value=JObject.Parse(line.Text,new JsonLoadSettings {
                        DuplicatePropertyNameHandling=DuplicatePropertyNameHandling.Error });
                } catch { throw new InvalidOperationException("黎明界组件返回了无效消息，本次任务已停止。"); }
                var kind=(string?)value["kind"];
                // Background logs and pause notifications can arrive during the human wait.
                if (kind is "progress" or "result") PcrCaptchaHost.Hide();
                if (kind=="player_log") { vm.ReceivePlayerLog(feedbackRun,value); continue; }
                if (kind=="control") {
                    var state=(string?)value["state"];
                    if (value.Properties().Count()!=2 || state is not ("paused" or "running"))
                        throw new InvalidOperationException("黎明界暂停状态无效，本次任务已停止。");
                    if (state=="paused") {
                        stageClock.Stop();
                        resumeProgress=vm.LabyrinthSettings.Progress;
                        vm.LabyrinthSettings.IsPaused=true;
                        vm.LabyrinthSettings.Progress="已暂停，当前操作已完成记账。";
                        startup.CancelAfter(Timeout.InfiniteTimeSpan);
                    } else {
                        stageClock.Start();
                        vm.LabyrinthSettings.IsPaused=false;
                        vm.LabyrinthSettings.Progress=resumeProgress;
                        startup.CancelAfter(StartupWait(lastStage) ?? TimeSpan.FromSeconds(30));
                    }
                    vm.LabyrinthSettings.PausePending=false;
                    Trace(vm,state=="paused" ? "已暂停。" : "继续本次任务。");
                    continue;
                }
                if (kind=="log") {
                    // Live business trace from the owner; display only, no protocol meaning.
                    var text=(string?)value["text"];
                    if (text is { Length: > 0 and <= 512 }) Trace(vm,text);
                    continue;
                }
                if (kind=="captcha") {
                    request.Remove("credentials");
                    if (!PcrLabyrinthCaptchaMessage.TryParse(line.Text,out var captcha))
                        throw new InvalidOperationException("人工验证码消息无效，本次任务已停止。");
                    lock (PcrProfileRunGate.StartGate) {
                        cancel.Token.ThrowIfCancellationRequested();
                        if (!ReferenceEquals(current,run) || !vm.IsRunning || run.Child==null || run.Child.Exited)
                            throw new InvalidOperationException("人工验证码等待已结束，本次任务已停止。");
                    }
                    // Show the same loopback page inside the main window; only when the
                    // embedded window is unavailable fall back to the default browser.
                    var inApp=await PcrCaptchaHost.OpenAsync(captcha!.Url);
                    cancel.Token.ThrowIfCancellationRequested();
                    if (!inApp) {
                        // The overlay keeps the one-use page available through its
                        // player-clicked copy/open buttons; only browsers that fail to
                        // start should not stop the wait.
                        try { captcha.OpenPage(UrlUtilities.OpenUrl); } catch { }
                    }
                    // Retain the 300-second human wait plus the bounded remaining login requests.
                    startup.CancelAfter(TimeSpan.FromSeconds(600));
                    vm.LabyrinthSettings.Progress=inApp
                        ? "请在软件内的人工验证窗口完成验证码；正在等待验证结果…"
                        : "请在浏览器中手动完成验证码；正在等待验证结果…";
                    lastLogged=vm.LabyrinthSettings.Progress;
                    Trace(vm,lastLogged);
                    continue;
                }
                if (kind=="progress") {
                    var stage=(string?)value["stage"];
                    TrackStartup(stage);
                    lastStage=stage;
                    // The worker starts OCR warmup only after the ADB controller is connected and bound.
                    if (stage=="ocr_warmup") vm.IsLabyrinthDeviceConnected=true;
                    // Only a pre-login warmup crash may replay this request.
                    if (StartupLabel(stage) is null)
                        request.Remove("credentials");
                    if (StartupWait(stage) is { } wait) startup.CancelAfter(wait);
                    vm.LabyrinthSettings.Progress=stage switch {
                        "ocr_warmup"=>$"正在首次预热文字识别（{InferenceMode(request)}）…",
                        "ocr_ready"=>"首次文字识别预热完成。",
                        "authenticating"=>"正在登录协议账号并核对游戏玩家 ID…",
                        "recovering"=>"正在核对上次停止后的旧局状态…",
                        "retiring"=>"正在无报酬撤退，确认返票后开始新局…",
                        "retrying"=>"开局阶段未完成，正在自动重新登录并重试…",
                        "ready"=>"协议账号核对完成，正在准备本次任务…",
                        "opening"=>"正在读取和筛选新开局…", "handoff"=>"正在恢复客户端并核对账号、地图…",
                        "playing"=>"正在执行黎明界路线…", "cleared"=>"已确认本局通关。",
                        "moving"=>"正在移动到路线目标…", "team"=>"正在选择并核对队伍…",
                        "battle"=>"正在战斗并等待结果…", "shop"=>"正在处理商店…",
                        "reward"=>"正在选择奖励…",
                        _ when StartupLabel(stage) is { } label=>$"正在{label}…",
                        _=>"正在校验运行状态…" };
                    vm.LabyrinthSettings.Progress+=ProgressCount(value,request);
                    // One line per visible change keeps the panel readable.
                    if (vm.LabyrinthSettings.Progress!=lastLogged) {
                        lastLogged=vm.LabyrinthSettings.Progress;
                        Trace(vm,lastLogged);
                    }
                }
                if (kind=="result") {
                    if ((string?)value["outcome"]=="complete" && (bool?)value["batch_complete"]!=true)
                        throw new InvalidOperationException("黎明界通关结果不完整，本次未确认完成。");
                    var outcome=(string?)value["outcome"];
                    if (outcome=="runtime_ocr_preparation_failed" && request.Value<bool>("webgpu") && CanRetryCpu()
                        && lastStage is ("resources" or "ocr_warmup")) {
                        await RetryCpuAsync("WebGPU 未通过文字识别初始化");
                        continue;
                    }
                    terminalOutcome=outcome ?? "unknown";
                    finished=!string.IsNullOrWhiteSpace(outcome) && outcome!="stopped";
                    vm.LabyrinthSettings.Progress=outcome switch {
                        "complete"=>"目标次数已全部完成。",
                        "legacy_idle_confirmed" or "legacy_no_pending"=>"旧局核对结束。",
                        _=>"本次任务已停止。" };
                    var smartHint=(string?)request["settings"]?["route"]?["mode"]=="smart_score"
                        ? SmartStopHint(outcome) : null;
                    vm.LabyrinthSettings.Status=smartHint ?? SettingsStatusFor(outcome);
                    // 固定运行栏与日志复用同一原因；设置卡片保持原内容。
                    lastLogged=vm.LabyrinthSettings.Progress+ProgressCount(value,request);
                    vm.LabyrinthSettings.Progress=lastLogged;
                    Trace(vm,lastLogged);
                    var reason=smartHint is null ? StatusFor(outcome) : $"{smartHint}（原因代码：{outcome}）";
                    if (outcome is "complete" or "legacy_idle_confirmed" or "legacy_no_pending") Trace(vm,reason);
                    else vm.ShowPcrStartError(feedbackRun,reason);
                    terminalSummary = outcome switch {
                        "complete" => lastLogged,
                        "legacy_idle_confirmed" or "legacy_no_pending" => "旧局核对结束。",
                        "stopped" => null,
                        _ => reason };
                    break; // Terminal receipt; the owned Job closes descendant pipes in finally.
                }
            }
        } catch (OperationCanceledException) {
            startupTimedOut=startup.IsCancellationRequested && !run.Cancel.IsCancellationRequested;
            runTimedOut=timeout.IsCancellationRequested && !run.Cancel.IsCancellationRequested && !startup.IsCancellationRequested;
            if (startupTimedOut) RecordStartupFailure("startup_timeout");
            TrackStartup(null);
            cancelled=true;
            vm.PcrCleanupPending=true;
            var waiting=vm.LabyrinthSettings.Progress.TrimEnd('…');
            vm.LabyrinthSettings.Progress="已请求停止；正在回收执行组件…";
            Trace(vm,vm.LabyrinthSettings.Progress);
            vm.LabyrinthSettings.Status=startupTimedOut ? waiting+"等待超时，本次已停止。"
                : runTimedOut ? "本次任务运行超过 24 小时上限，已停止。" : "已停止本次任务。";
            if (startupTimedOut || runTimedOut) {
                vm.ShowPcrStartError(feedbackRun,vm.LabyrinthSettings.Status);
                terminalSummary=vm.LabyrinthSettings.Status;
            }
            else Trace(vm,vm.LabyrinthSettings.Status);
            if (run.Child is { Exited: false }) {
                try {
                    await run.Child.Send("{\"kind\":\"stop\"}").WaitAsync(TimeSpan.FromSeconds(1));
                    // The owned process exiting is the stop boundary: allow the bounded
                    // 90-second native action and 20-second cleanup to finish. Its stdout/
                    // stderr pipes can stay open after exit while a descendant of this
                    // private Job keeps an inherited handle, so pipe EOF is not an exit
                    // signal; Dispose terminates the Job and proves the final exit.
                    var exitedBy=DateTime.UtcNow.AddSeconds(120);
                    while (!run.Child.Exited && DateTime.UtcNow<exitedBy)
                        await Task.Delay(50);
                } catch { /* The private Job enforces final exit below. */ }
            }
        } catch (Exception ex) {
            // Only a user stop is an explicit stop; an unexpected exception, invalid
            // message or missing result is an interrupted run with its reason. An
            // exception also overrides a receipt that already claimed success.
            if (terminalOutcome is "stopped" or "complete" or "legacy_idle_confirmed" or "legacy_no_pending")
                terminalOutcome="failed";
            // Local construction failures contain no credentials. The child's
            // network errors are intentionally never interpolated into UI logs.
            vm.LabyrinthSettings.Status=ex is IOException ? "黎明界组件通信失败，请核对运行记录。" : ex.Message;
            vm.ShowPcrStartError(feedbackRun,vm.LabyrinthSettings.Status);
            terminalSummary=vm.LabyrinthSettings.Status;
        } finally {
            try {
            TrackStartup(null);
            PcrCaptchaHost.Hide();
            vm.IsLabyrinthDeviceConnected=false;
            vm.PcrCleanupPending=true;
            Trace(vm,"任务已结束，正在释放执行资源…");
            request.Remove("credentials");
            try {
                if (run.Child!=null) await Task.Run(run.Child.Dispose);
                released=true;
            } catch {
                vm.LabyrinthSettings.Status="执行组件退出尚未确认，请退出 Maa PCR 后重新打开。原记录会保留，下次开始时会核对旧局状态。";
                vm.ShowPcrStartError(feedbackRun,vm.LabyrinthSettings.Status);
                terminalSummary=vm.LabyrinthSettings.Status;
            }
            if (released) {
                if (cancelled) vm.LabyrinthSettings.Progress="本次任务已停止。";
                lock (PcrProfileRunGate.StartGate) {
                    if (ReferenceEquals(current,run)) current=null;
                    cancelled|=run.Cancel.IsCancellationRequested;
                    run.Cancel.Dispose();
                    vm.IsRunning=false;
                    vm.LabyrinthSettings.IsPaused=false;
                    vm.LabyrinthSettings.PausePending=false;
                    PcrProfileRunGate.Notify();
                }
            }
            vm.Processor.AddLog(vm.LabyrinthSettings.Status,(IBrush?)null);
            vm.PcrCleanupPending=false;
            vm.FinishPlayerLogWithSummary(!released ? "cleanup_unconfirmed" : startupTimedOut ? "startup_timeout"
                : runTimedOut ? "failed"
                : cancelled ? "stopped" : terminalOutcome, terminalSummary, noticeRun);
            } finally { run.Completion.TrySetResult(); }
        }
        if (released && finished && !cancelled)
            vm.Processor.HandleAfterTaskOperation();
    }
}
