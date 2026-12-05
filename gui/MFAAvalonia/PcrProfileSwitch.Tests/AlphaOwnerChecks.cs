using System;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Threading.Tasks;
using MaaFramework.Binding;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Pcr;
using Newtonsoft.Json.Linq;

internal static class AlphaOwnerChecks
{
    internal static void Run()
    {
        var count = 0;
        void Require(bool value, string check)
        {
            if (!value) throw new InvalidOperationException(check);
            count++;
        }
        void Rejected(Action action, string check)
        {
            try { action(); }
            catch (Exception error) when (error.GetBaseException() is InvalidOperationException)
            { count++; return; }
            throw new InvalidOperationException(check);
        }

        const BindingFlags hidden = BindingFlags.NonPublic | BindingFlags.Static;
        var validate = typeof(PcrStartConsent).GetMethod("Validate", hidden)!;
        var schedule = JObject.Parse("{\"selected_modules\":[\"schedule_onekey\"]}");
        var rewards = JObject.Parse("{\"selected_modules\":[\"rewards\"]}");
        var sweep = JObject.Parse("{\"selected_modules\":[\"event\"]}");
        var config = JObject.Parse("{\"version\":3,\"presets\":[]}");
        var gui = new PcrStartConsent("", "gui-current-state", ["arena_coins"], false, true);
        PcrStartConsent Validate(JObject selection, PcrStartConsent consent)
            => (PcrStartConsent)validate.Invoke(null, [selection, config, consent])!;
        Require(Validate(schedule, gui) == gui, "gui_schedule_preserves_current_state_and_explicit_recovery");
        config["version"] = 4;
        Require(Validate(schedule, gui) == gui, "v4_gui_schedule_accepted");
        config["version"] = 2;
        Rejected(() => Validate(schedule, gui), "legacy_config_cannot_assert_gui_current_state");
        config["version"] = 3;
        Rejected(() => Validate(schedule, gui with { GameDay = "2026-10-13" }), "gui_cannot_supply_its_own_day");
        var cli = gui with { GameDay = "2026-10-13", CountContext = "user-reported-unreset", AttestCurrentPlan = true, ConfirmNewCycle = false };
        Require(Validate(schedule, cli).CountContext == "", "schedule_only_cli_does_not_invent_counter_assertion");
        Rejected(() => Validate(schedule, cli with { AttestCurrentPlan = false }), "cli_schedule_requires_plan_attestation");
        Rejected(() => Validate(schedule, cli with { GameDay = "bad-date" }), "cli_schedule_requires_valid_day");
        Rejected(() => Validate(schedule, cli with { ConfirmNewCycle = true }), "cli_cannot_confirm_gui_recovery");
        foreach (var authorizations in new string[][] { [], ["arena_coins", "arena_coins"], ["unknown_item"], null! })
            Rejected(() => Validate(schedule, gui with { ScheduleAuthorizations = authorizations }), "invalid_schedule_authorizations_rejected");
        var empty = new PcrStartConsent("2026-10-13", "user-reported-unreset", [], false);
        Require(Validate(rewards, empty) == empty with { GameDay = "", CountContext = "" }, "reward_only_removes_irrelevant_assertions");
        Rejected(() => Validate(rewards, gui with { ConfirmNewCycle = false }), "non_schedule_cannot_carry_authorization");
        Rejected(() => Validate(rewards, empty with { AttestCurrentPlan = true }), "non_schedule_cannot_attest_plan");
        Rejected(() => Validate(rewards, empty with { ConfirmNewCycle = true }), "non_schedule_cannot_confirm_recovery");
        Require(Validate(sweep, empty) == empty, "sweep_preserves_explicit_day_and_counter_context");
        Rejected(() => Validate(sweep, empty with { CountContext = "" }), "sweep_requires_counter_context");
        var guiSweep = gui with { ScheduleAuthorizations = [], ConfirmNewCycle = false };
        Require(Validate(sweep, guiSweep) == guiSweep, "gui_sweep_uses_fresh_state");

        var owner = typeof(PcrAlphaOwner);
        var current = owner.GetField("current", hidden)!;
        var pending = owner.GetField("pendingStart", hidden)!;
        var cleanup = owner.GetField("cleanupRevoke", hidden)!;
        Require(current.GetValue(null) == null && pending.GetValue(null) == null, "fixture_requires_idle_owner");
        var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
        var other = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
        var sessionType = owner.GetNestedType("Session", BindingFlags.NonPublic)!;
        var configType = owner.GetNestedType("ValidatedConfig", BindingFlags.NonPublic)!;
        object Construct(Type type, params object?[] values)
            => Activator.CreateInstance(type, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic, null, values, null)!;
        object Field(object value, string name) => value.GetType().GetField(name)!.GetValue(value)!;
        void Set(object value, string name, object content) => value.GetType().GetField(name)!.SetValue(value, content);
        var oldBuilder = owner.GetProperty(nameof(PcrAlphaOwner.ControllerBuilder))!.GetValue(null);
        var oldScript = owner.GetProperty(nameof(PcrAlphaOwner.OfflineAgentScript))!.GetValue(null);
        var oldMuMu = owner.GetProperty(nameof(PcrAlphaOwner.OfflineMuMuFactory))!.GetValue(null);
        Func<JObject, MaaController> neverAllocate = _ => throw new InvalidOperationException("fixture_must_never_allocate_controller");
        object? session = null;
        object? attempt = null;
        try
        {
            PcrAlphaOwner.ControllerBuilder = neverAllocate;
            PcrAlphaOwner.OfflineMuMuFactory = null;
            PcrAlphaOwner.OfflineAgentScript = "inert-offline-fixture";
            session = Construct(sessionType, processor, schedule, Construct(configType, "{}"), gui, PcrAxisRunner.RawGzipBackend);
            current.SetValue(null, session);
            PcrAlphaOwner.ControllerBuilder = null;
            PcrAlphaOwner.OfflineAgentScript = null;
            Require((bool)sessionType.GetProperty("IsOffline")!.GetValue(session)!
                && ReferenceEquals(Field(session, "OfflineControllerBuilder"), neverAllocate), "session_captures_construction_seam_once");
            Require(!ReferenceEquals(Field(session, "Selection"), schedule)
                && JToken.DeepEquals((JObject)Field(session, "Selection"), schedule), "session_owns_selection_snapshot");
            int MaxSeconds() => (int)sessionType.GetProperty("MaxSeconds")!.GetValue(session)!;
            var ownedSelection = (JObject)Field(session, "Selection");
            Require(MaxSeconds() == 1800, "daily_owner_keeps_thirty_minute_limit");
            ownedSelection["selected_modules"] = new JArray("clan_battle_daily");
            Require(MaxSeconds() == 3600, "formal_clan_owner_has_one_hour_limit");
            sessionType.GetProperty("PreparationOnly")!.SetValue(session, true);
            Require(MaxSeconds() == 1800, "read_only_preparation_keeps_thirty_minute_limit");
            sessionType.GetProperty("PreparationOnly")!.SetValue(session, false);
            ownedSelection["selected_modules"] = new JArray("clan_battle_daily", "rewards");
            Require(MaxSeconds() == 1800, "mixed_selection_cannot_extend_owner");
            ownedSelection["selected_modules"] = schedule["selected_modules"]!.DeepClone();
            Require(!PcrAlphaOwner.ClaimStart(other), "other_processor_cannot_claim_start");
            Set(session, "Preparing", true);
            Require(!PcrAlphaOwner.ClaimStart(processor), "preparing_cannot_start");
            Set(session, "Preparing", false);
            sessionType.GetProperty("PreparationOnly")!.SetValue(session, true);
            Require(!PcrAlphaOwner.ClaimStart(processor), "read_only_preparation_cannot_start");
            sessionType.GetProperty("PreparationOnly")!.SetValue(session, false);
            PcrAlphaOwner.Require(processor);
            Require(PcrAlphaOwner.ClaimStart(processor) && !PcrAlphaOwner.ClaimStart(processor), "session_start_is_single_use");
            PcrAlphaOwner.Revoke(other);
            Require(!(bool)Field(session, "Revoked"), "other_processor_cannot_revoke_session");
            PcrAlphaOwner.Revoke(processor);
            Require((bool)Field(session, "Revoked") && ((CancellationTokenSource)Field(session, "Cancel")).IsCancellationRequested,
                "stop_revokes_and_cancels_session");
            Require(!PcrAlphaOwner.ClaimStart(processor), "revoked_session_cannot_restart");
            Rejected(() => PcrAlphaOwner.Require(processor), "revoked_session_cannot_authorize_work");
            Set(session, "Preparing", true);
            PcrAlphaOwner.Release(processor);
            Require(ReferenceEquals(current.GetValue(null), session), "inflight_preparation_retains_owner_until_cleanup");
            Set(session, "Preparing", false);
            PcrAlphaOwner.Release(other);
            Require(ReferenceEquals(current.GetValue(null), session), "other_processor_cannot_release_owner");
            PcrAlphaOwner.Release(processor);
            Require(current.GetValue(null) == null && !PcrAlphaOwner.ClaimStart(processor), "released_session_cannot_restart");

            attempt = Construct(owner.GetNestedType("PendingStart", BindingFlags.NonPublic)!, processor);
            pending.SetValue(null, attempt);
            PcrAlphaOwner.Revoke(other);
            Require(!(bool)Field(attempt, "Revoked"), "other_processor_cannot_cancel_pending_start");
            cleanup.SetValue(null, attempt);
            PcrAlphaOwner.Revoke(processor);
            Require(cleanup.GetValue(null) == null && !(bool)Field(attempt, "Revoked"), "tasker_cleanup_consumes_only_its_own_revocation");
            PcrAlphaOwner.Revoke(processor);
            Require((bool)Field(attempt, "Revoked") && ((CancellationTokenSource)Field(attempt, "Cancel")).IsCancellationRequested,
                "subsequent_stop_cancels_pending_start");
            Rejected(() => owner.GetMethod("RequirePendingStart", hidden)!.Invoke(null, [attempt]), "canceled_start_cannot_resume");
        }
        finally
        {
            current.SetValue(null, null);
            pending.SetValue(null, null);
            cleanup.SetValue(null, null);
            if (session != null) ((CancellationTokenSource)Field(session, "Cancel")).Dispose();
            if (attempt != null) ((CancellationTokenSource)Field(attempt, "Cancel")).Dispose();
            owner.GetProperty(nameof(PcrAlphaOwner.ControllerBuilder))!.SetValue(null, oldBuilder);
            owner.GetProperty(nameof(PcrAlphaOwner.OfflineAgentScript))!.SetValue(null, oldScript);
            owner.GetProperty(nameof(PcrAlphaOwner.OfflineMuMuFactory))!.SetValue(null, oldMuMu);
        }
        Require(PcrAlphaOwner.ControllerCreations == 0 && PcrAlphaOwner.AgentCreations == 0
            && PcrAlphaOwner.Grants == 0 && PcrAlphaOwner.SessionCreations == 0, "contracts_never_start_controller_agent_or_grant");

        var parseIdentity = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrMuMuIdentity")!
            .GetMethod("Parse", hidden)!;
        var connection = new JObject {
            ["adb_path"] = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "mumu-compat-fixture",
                "nx_device", "12.0", "shell", "adb.exe"),
            ["serial"] = "127.0.0.1:16384"
        };
        var info = new JObject {
            ["index"] = "0", ["is_android_started"] = true, ["is_process_started"] = true,
            ["player_state"] = "start_finished", ["adb_host_ip"] = "127.0.0.1", ["adb_port"] = 16384,
            ["error_code"] = 0, ["launch_err_code"] = 0, ["created_timestamp"] = 1712076133630062L
        };
        var app = new JObject { ["state"] = "running" };
        JObject ParseIdentity() => (JObject)parseIdentity.Invoke(null, [info.ToString(), app.ToString(), connection])!;
        Require((int?)ParseIdentity()["index"] == 0, "mumu_without_info_source_accepted_when_running");
        info["info_source"] = JValue.CreateNull();
        Require((int?)ParseIdentity()["index"] == 0, "mumu_null_info_source_accepted_when_running");
        info["info_source"] = "rpc";
        Require((int?)ParseIdentity()["index"] == 0, "mumu_rpc_source_still_accepted");
        info["info_source"] = "cache";
        Rejected(() => ParseIdentity(), "mumu_explicit_non_rpc_source_rejected");
        info.Remove("info_source");
        info["player_state"] = "starting_rom";
        Rejected(() => ParseIdentity(), "mumu_missing_source_requires_finished_player");
        info["player_state"] = "start_finished";
        app["state"] = "stopped";
        Rejected(() => ParseIdentity(), "mumu_stopped_app_still_rejected");
        app["state"] = "running";
        connection["serial"] = "127.0.0.1:16416";
        Rejected(() => ParseIdentity(), "mumu_endpoint_mismatch_still_rejected");

        // ---- axis foreground binding and native capture package (P1 owner review) --
        // Same display mapping but a different foreground app must stop the round:
        // the axis profile derives the foreground component from the device readback,
        // so the display mapping alone cannot prove the game is still in front.
        var readMapping = owner.GetMethod("ReadMappingAsync", hidden)!;
        var checkMapping = owner.GetMethod("CheckMappingAsync", hidden)!;
        var displayType = typeof(PcrAlphaOwner).Assembly.GetType("MFAAvalonia.Pcr.PcrMuMuDisplay")!;
        var parse = displayType.GetMethod("ParseMapping", hidden)!;
        var mappingType = sessionType.GetField("Mapping")!.FieldType;
        const string otherActivity = """
            Display #0 (activities from top to bottom):
              topResumedActivity=ActivityRecord{fixture u0 com.example.other/.MainActivity t1}
              Display: mDisplayId=0 (organized)
                mFocusedApp=ActivityRecord{fixture u0 com.example.other/.MainActivity t1}
                mCurrentFocus=Window{fixture u0 com.example.other/.MainActivity}
            """;
        const string otherInput = """
              FocusedDisplayId: 0
              FocusedApplications:
                displayId=0, name='ActivityRecord{fixture u0 com.example.other/.MainActivity t1}'
              FocusedWindows:
                displayId=0, name='fixture com.example.other/.MainActivity'
              Viewport INTERNAL: displayId=0, uniqueId=local:0, isActive=[1]
            """;
        var axisSelection = new JObject { ["kind"] = PcrAxisRunner.Kind };
        var axisConfig = Construct(configType,
            "{\"config\":{\"version\":4,\"controller\":{\"kind\":\"adb\",\"app_package\":\"com.bilibili.priconne\"}},\"connection\":{}}");
        var drift = false;
        var oldReader = owner.GetProperty(nameof(PcrAlphaOwner.OfflineDisplayReader))!.GetValue(null);
        PcrAlphaOwner.OfflineDisplayReader = (command, token) => Task.FromResult(
            command == PcrDisplayRead.Activity
                ? drift ? otherActivity : AlphaOwnerAsyncChecks.Activity
                : drift ? otherInput : AlphaOwnerAsyncChecks.Input);
        object? axisSession = null;
        object? unboundSession = null;
        try
        {
            axisSession = Construct(sessionType, processor, axisSelection, axisConfig, gui, PcrAxisRunner.RawGzipBackend);
            current.SetValue(null, axisSession);
            object ReadMappingOnce()
            {
                var task = (Task)readMapping.Invoke(null, [axisSession])!;
                task.GetAwaiter().GetResult();
                return task.GetType().GetProperty("Result")!.GetValue(task)!;
            }
            Exception? AwaitRejected(Task task)
            {
                try { task.GetAwaiter().GetResult(); }
                catch (InvalidOperationException error) { return error; }
                return null;
            }
            var bound = ReadMappingOnce();
            Require((string?)Field(axisSession, "ForegroundPackage") == "com.bilibili.priconne"
                && (string?)Field(axisSession, "ForegroundActivity") == ".MainActivity",
                "axis_foreground_bound_on_first_successful_mapping");
            Require(bound.Equals(ReadMappingOnce())
                && (string?)Field(axisSession, "ForegroundPackage") == "com.bilibili.priconne",
                "axis_same_foreground_keeps_mapping_and_binding");
            drift = true;
            var drifted = parse.Invoke(null, [otherActivity, otherInput, true, "com.example.other", ".MainActivity"])!;
            Require(drifted.Equals(bound), "axis_foreground_drift_fixture_has_identical_display_mapping");
            var readError = AwaitRejected((Task)readMapping.Invoke(null, [axisSession])!);
            Require(readError is { } readFailure && readFailure.Message.Contains("前台应用")
                && readFailure.Message.Contains("com.example.other"), "axis_same_display_different_foreground_rejected");
            Set(axisSession, "Mapping", bound);
            var watchError = AwaitRejected((Task)checkMapping.Invoke(null, [axisSession])!);
            Require(watchError is { } watchFailure && watchFailure.Message.Contains("前台应用"),
                "axis_live_round_check_stops_on_foreground_change");
            drift = false;
            var passError = AwaitRejected((Task)checkMapping.Invoke(null, [axisSession])!);
            Require(passError is { } controllerFailure
                && controllerFailure.Message == "Mapping changed, disconnected or revoked; no reconnect",
                "axis_same_foreground_passes_foreground_compare");
            unboundSession = Construct(sessionType, processor, axisSelection, axisConfig, gui, PcrAxisRunner.RawGzipBackend);
            Set(unboundSession, "Mapping", bound);
            current.SetValue(null, unboundSession);
            var guardError = AwaitRejected((Task)checkMapping.Invoke(null, [unboundSession])!);
            Require(guardError is { } guardFailure && guardFailure.Message.Contains("未在映射前绑定"),
                "axis_live_check_without_foreground_binding_fails_closed");
            // The emulator-native capture locates the game display by package. It must
            // receive the already-verified foreground package, never a later/configured
            // derivation; without a verified value the configured package stays as-is.
            var axisCapture = displayType.GetMethod("AxisCapture", hidden)!;
            var root = System.IO.Path.Combine(System.IO.Path.GetTempPath(),
                "pcr-axis-capture-fixture-" + Guid.NewGuid().ToString("N"));
            try
            {
                System.IO.Directory.CreateDirectory(System.IO.Path.Combine(root, "Androws"));
                var androwsAdb = System.IO.Path.Combine(root, "Androws", "adb.exe");
                System.IO.File.WriteAllText(androwsAdb, "OFFLINE FIXTURE - MUST NEVER EXECUTE");
                var captureBinding = new JObject {
                    ["connection"] = new JObject { ["adb_path"] = androwsAdb, ["serial"] = "127.0.0.1:16384" },
                    ["mumu"] = new JObject { ["app_package"] = "com.bilibili.priconne" } };
                var displayMapping = Activator.CreateInstance(mappingType,
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic,
                    null, [0, "0", "viewport_verified"], null)!;
                (AdbScreencapMethods Methods, string Options, string[] Allowed) Capture(string? verifiedPackage)
                    => ((AdbScreencapMethods, string, string[]))axisCapture.Invoke(null,
                        [PcrAxisRunner.EmulatorExtrasBackend, captureBinding, displayMapping, verifiedPackage])!;
                string ExtrasPackage(string options)
                    => (string)JObject.Parse(options)["extras"]!["androws"]!["app_package"]!;
                var verified = Capture("com.example.channel");
                Require(verified.Methods == AdbScreencapMethods.EmulatorExtras
                    && ExtrasPackage(verified.Options) == "com.example.channel",
                    "axis_native_capture_uses_verified_bound_package");
                Require(ExtrasPackage(Capture(null).Options) == "com.bilibili.priconne",
                    "axis_native_capture_keeps_configured_package_without_binding");
            }
            finally { try { System.IO.Directory.Delete(root, true); } catch { } }
        }
        finally
        {
            current.SetValue(null, null);
            if (axisSession != null) ((CancellationTokenSource)Field(axisSession, "Cancel")).Dispose();
            if (unboundSession != null) ((CancellationTokenSource)Field(unboundSession, "Cancel")).Dispose();
            owner.GetProperty(nameof(PcrAlphaOwner.OfflineDisplayReader))!.SetValue(null, oldReader);
        }
        Console.WriteLine($"PCR alpha owner checks passed: {count}; controller/agent/grant starts=0");
    }
}
