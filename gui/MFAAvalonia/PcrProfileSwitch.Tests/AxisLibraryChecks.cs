using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using MFAAvalonia.Pcr;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

// Offline checks for the multi-config axis library. Loading never writes; the first
// mutation imports a legacy axis-runner.json as "默认配置" and leaves the old file
// untouched. Every transition keeps the existing atomic-save/read-back contract and
// rejects a stale index, and Start reads only the confirmed active config.
internal static class AxisLibraryChecks
{
    internal static void Run(string sourceRoot, string directory)
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("axis_library_" + name);
            count++;
        }
        void RejectData(Action action, string name)
        {
            try { action(); }
            catch (InvalidDataException) { count++; return; }
            throw new InvalidOperationException("axis_library_expected_invalid_data_" + name);
        }
        void RejectIo(Action action, string name)
        {
            try { action(); }
            catch (Exception ex) when (ex.GetBaseException() is IOException) { count++; return; }
            throw new InvalidOperationException("axis_library_expected_io_" + name);
        }
        void RejectStart(Action action, string name, string code)
        {
            try { action(); }
            catch (InvalidOperationException ex) when (ex.Message.Contains(code, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_library_expected_start_rejection_" + name);
        }

        var root = Path.Combine(Path.GetFullPath(directory), "axis-library", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        var repository = Path.GetFullPath(sourceRoot);
        var catalog = PcrAxisCatalog.Load(repository);
        var team = catalog.Units.Take(5).Select(unit => unit.UnitId).ToArray();
        static string Key(int unitId) => unitId.ToString(CultureInfo.InvariantCulture);
        PcrAxisDocument Valid()
        {
            return new PcrAxisDocument
            {
                Units = team.ToList(),
                Stars = Enumerable.Repeat(5, 5).ToList(),
                BattleSpeed = 1,
                Auto = true,
                SetByUnit = team.ToDictionary(id => Key(id), _ => false, StringComparer.Ordinal),
                Axis = new List<PcrAxisStep>
                {
                    new() { RemainingSeconds = 80, UnitId = team[0], Action = PcrAxisRunner.UbAction }
                }
            };
        }
        string DirectoryOf(string name)
        {
            var path = Path.Combine(root, name);
            Directory.CreateDirectory(path);
            return path;
        }

        // 1. A fresh directory has no configs and loading writes nothing.
        var emptyDirectory = DirectoryOf("empty");
        var empty = PcrAxisLibrarySession.Load(emptyDirectory);
        Check(empty.Configs.Count == 0 && empty.ActiveId == null && empty.IndexStamp == null
            && !empty.IsLegacy, "empty_library_state");
        Check(!Directory.Exists(PcrAxisLibrarySession.DirectoryPath(emptyDirectory)),
            "loading_never_creates_library_directory");
        RejectStart(() => empty.ReadActive(), "empty_read_active", PcrAxisRunner.ConfigRequired);

        // Creating the first config writes one document and one index; the name is
        // generated and the document starts as an unconfirmed draft.
        var first = empty.Create("配置 1", new PcrAxisDocument(), catalog);
        Check(first.Config.Id.Length == 16 && first.Config.Name == "配置 1", "first_config_identity");
        Check(empty.Configs.Count == 1 && empty.ActiveId == first.Config.Id
            && empty.ActiveName == "配置 1", "first_config_is_active");
        Check(File.Exists(PcrAxisLibrarySession.IndexPath(emptyDirectory))
            && File.Exists(PcrAxisLibrarySession.ConfigPath(emptyDirectory, first.Config.Id)),
            "first_config_writes_index_and_document");
        var firstLoaded = PcrAxisLibrarySession.Load(emptyDirectory);
        var (firstDraft, firstStamp) = firstLoaded.ReadActive();
        Check(firstDraft.ConfirmedFor == null && firstStamp == first.Stamp, "first_config_round_trips_draft");
        Check(PcrAxisRunner.Read(PcrAxisLibrarySession.ConfigPath(emptyDirectory, first.Config.Id), out var fileStamp)
            .ConfirmedFor == null && fileStamp == first.Stamp, "first_config_file_is_draft");

        // 2. Create/save/select/rename/delete keep the index and active selection exact.
        var second = empty.Create("配置 2", Valid(), catalog);
        Check(empty.Configs.Count == 2 && empty.ActiveId == second.Config.Id, "second_config_is_active");
        empty.Select(first.Config.Id);
        Check(empty.ActiveId == first.Config.Id
            && PcrAxisLibrarySession.Load(emptyDirectory).ActiveId == first.Config.Id,
            "select_persists_active_config");
        Check(empty.Rename(first.Config.Id, "  我的轴  ") == "我的轴", "rename_trims_name");
        Check(PcrAxisLibrarySession.Load(emptyDirectory).ActiveName == "我的轴", "rename_persists");
        RejectData(() => empty.Rename(first.Config.Id, "配置 2"), "rename_duplicate_name");
        RejectData(() => empty.Rename(first.Config.Id, "   "), "rename_empty_name");
        RejectData(() => empty.Rename(first.Config.Id, new string('长', PcrAxisLibrarySession.MaxNameLength + 1)),
            "rename_too_long");
        RejectData(() => empty.Rename(first.Config.Id, "a\u0001"), "rename_control_character");
        RejectData(() => empty.Rename(new string('a', 16), "x"), "rename_unknown_config");

        var confirmed = Valid();
        var confirmedStamp = empty.SaveActive(confirmed, firstStamp, true, catalog);
        Check(confirmed.ConfirmedFor != null
            && PcrAxisRunner.Read(PcrAxisLibrarySession.ConfigPath(emptyDirectory, first.Config.Id), out var confirmedFileStamp)
                .ConfirmedFor == confirmed.ConfirmedFor
            && confirmedFileStamp == confirmedStamp, "confirmed_save_active_config");
        RejectData(() => empty.SaveActive(new PcrAxisDocument(), confirmedStamp, true, catalog),
            "confirmed_save_requires_five_units");

        // Selecting and deleting a config rewrites only the index.
        empty.Select(second.Config.Id);
        empty.Delete(second.Config.Id);
        Check(empty.Configs.Count == 1 && empty.ActiveId == first.Config.Id, "delete_falls_back_to_remaining_config");
        Check(!File.Exists(PcrAxisLibrarySession.ConfigPath(emptyDirectory, second.Config.Id)),
            "delete_removes_document");
        empty.Delete(first.Config.Id);
        Check(empty.Configs.Count == 0 && empty.ActiveId == null, "delete_last_leaves_empty_library");
        Check(File.Exists(PcrAxisLibrarySession.IndexPath(emptyDirectory)), "delete_last_keeps_empty_index");
        RejectStart(() => empty.ReadActive(), "deleted_last_read_active", PcrAxisRunner.ConfigRequired);

        // 3. Legacy migration: loading is read-only; the first mutation imports the
        // old document, keeps the old file bytes and preserves its confirmation.
        var legacyDirectory = DirectoryOf("legacy");
        var legacyPath = PcrAxisRunner.StatePath(legacyDirectory);
        var legacyDocument = Valid();
        PcrAxisRunner.Save(legacyDocument, legacyPath, null, true, catalog);
        var legacyBytes = File.ReadAllBytes(legacyPath);
        var legacy = PcrAxisLibrarySession.Load(legacyDirectory);
        Check(legacy.IsLegacy && legacy.Configs.Count == 1
            && legacy.Configs[0].Id == PcrAxisLibrarySession.LegacyConfigId
            && legacy.Configs[0].Name == "默认配置" && legacy.ActiveId == PcrAxisLibrarySession.LegacyConfigId,
            "legacy_single_config_visible");
        Check(!Directory.Exists(PcrAxisLibrarySession.DirectoryPath(legacyDirectory)),
            "legacy_load_does_not_write");
        Check(legacy.ReadActive().Document.ConfirmedFor == PcrAxisRunner.Fingerprint(legacyDocument),
            "legacy_read_active_keeps_confirmation");
        var migratedName = legacy.Rename(PcrAxisLibrarySession.LegacyConfigId, "旧配置");
        Check(legacy.IsLegacy == false && migratedName == "旧配置", "legacy_rename_migrates_library");
        Check(File.ReadAllBytes(legacyPath).SequenceEqual(legacyBytes), "legacy_file_is_untouched");
        Check(PcrAxisLibrarySession.Load(legacyDirectory).IsLegacy == false
            && PcrAxisLibrarySession.Load(legacyDirectory).ActiveId == PcrAxisLibrarySession.LegacyConfigId,
            "library_becomes_authoritative_after_migration");
        var imported = PcrAxisLibrarySession.Load(legacyDirectory).ReadActive();
        Check(imported.Document.ConfirmedFor == PcrAxisRunner.Fingerprint(legacyDocument),
            "legacy_import_preserves_confirmation");

        // A legacy document with an unconfirmed draft also imports as a draft.
        var legacyDraftDirectory = DirectoryOf("legacy-draft");
        var legacyDraftPath = PcrAxisRunner.StatePath(legacyDraftDirectory);
        var legacyDraft = Valid();
        PcrAxisRunner.Save(legacyDraft, legacyDraftPath, null, false, catalog);
        var legacyDraftSession = PcrAxisLibrarySession.Load(legacyDraftDirectory);
        var (legacyDraftRead, legacyDraftStamp) = legacyDraftSession.ReadActive();
        Check(legacyDraftRead.ConfirmedFor == null, "legacy_draft_reads_unconfirmed");
        legacyDraftSession.SaveActive(legacyDraft, legacyDraftStamp, false, catalog);
        Check(PcrAxisLibrarySession.Load(legacyDraftDirectory).IsLegacy == false,
            "legacy_draft_save_migrates_library");

        // 4. A stale session/index must never overwrite another window's change.
        var staleDirectory = DirectoryOf("stale");
        var staleA = PcrAxisLibrarySession.Load(staleDirectory);
        var staleB = PcrAxisLibrarySession.Load(staleDirectory);
        var staleCreated = staleA.Create("配置 1", new PcrAxisDocument(), catalog);
        RejectIo(() => staleB.Create("配置 2", new PcrAxisDocument(), catalog), "stale_create_rejected");
        RejectIo(() => staleB.Select(staleCreated.Config.Id), "stale_select_rejected");
        RejectIo(() => staleB.Rename(staleCreated.Config.Id, "改名"), "stale_rename_rejected");
        RejectIo(() => staleB.Delete(staleCreated.Config.Id), "stale_delete_rejected");
        RejectIo(() => staleB.SetEndMode(PcrAxisRunner.EndModeResult), "stale_end_mode_rejected");
        RejectIo(() => staleB.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneTraining),
            "stale_start_settings_rejected");
        Check(PcrAxisLibrarySession.Load(staleDirectory).Configs.Count == 1, "stale_rejections_keep_one_config");
        var staleSaveA = PcrAxisLibrarySession.Load(staleDirectory);
        var staleSaveB = PcrAxisLibrarySession.Load(staleDirectory);
        var (staleDocument, staleStamp) = staleSaveA.ReadActive();
        staleDocument.BattleSpeed = 2;
        staleSaveA.SaveActive(staleDocument, staleStamp, false, catalog);
        RejectIo(() => staleSaveB.SaveActive(Valid(), staleStamp, false, catalog), "stale_save_rejected");

        // 5. Malformed index shapes are rejected before anything is trusted.
        var shapeDirectory = DirectoryOf("shape");
        Directory.CreateDirectory(PcrAxisLibrarySession.DirectoryPath(shapeDirectory));
        var indexPath = PcrAxisLibrarySession.IndexPath(shapeDirectory);
        void RejectIndex(string name, string json)
        {
            File.WriteAllText(indexPath, json, new UTF8Encoding(false));
            RejectData(() => PcrAxisLibrarySession.Load(shapeDirectory), "index_" + name);
        }
        const string validId = "0123456789abcdef";
        RejectIndex("unknown_field", "{\"version\":1,\"active\":null,\"configs\":[],\"extra\":true}");
        RejectIndex("version", "{\"version\":2,\"active\":null,\"configs\":[]}");
        RejectIndex("active_without_configs", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[]}");
        RejectIndex("missing_active", "{\"version\":1,\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"配置\"}]}");
        RejectIndex("unknown_active", "{\"version\":1,\"active\":\"ffffffffffffffff\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"配置\"}]}");
        RejectIndex("bad_id", "{\"version\":1,\"active\":\"../x\",\"configs\":[{\"id\":\"../x\",\"name\":\"配置\"}]}");
        RejectIndex("duplicate_id", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"甲\"},{\"id\":\"" + validId + "\",\"name\":\"乙\"}]}");
        RejectIndex("duplicate_name", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"同名\"},{\"id\":\"fedcba9876543210\",\"name\":\"同名\"}]}");
        RejectIndex("empty_name", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"\"}]}");
        RejectIndex("padded_name", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\" 配置\"}]}");
        RejectIndex("unknown_entry_field", "{\"version\":1,\"active\":\"" + validId + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"配置\",\"extra\":1}]}");
        RejectIndex("unknown_end_mode", "{\"version\":1,\"active\":null,\"configs\":[],\"end_mode\":\"bogus\"}");
        RejectIndex("null_end_mode", "{\"version\":1,\"active\":null,\"configs\":[],\"end_mode\":null}");
        RejectIndex("non_string_end_mode", "{\"version\":1,\"active\":null,\"configs\":[],\"end_mode\":1}");
        File.WriteAllText(indexPath, "{\"version\":1,\"version\":1}", new UTF8Encoding(false));
        RejectData(() => PcrAxisLibrarySession.Load(shapeDirectory), "index_duplicate_property");

        // A syntactically valid index still fails closed if its active document is
        // missing, and the config limit is enforced before a new file is written.
        File.WriteAllText(indexPath, "{\"version\":1,\"active\":\"" + validId
            + "\",\"configs\":[{\"id\":\"" + validId + "\",\"name\":\"配置\"}]}", new UTF8Encoding(false));
        var missingDocument = PcrAxisLibrarySession.Load(shapeDirectory);
        Check(missingDocument.Configs.Count == 1 && missingDocument.ActiveId == validId,
            "valid_index_loads_without_reading_document");
        // An index written before the ending existed has no end_mode: it reads as 全流程.
        Check(missingDocument.EndMode == PcrAxisRunner.EndModeFull,
            "old_index_without_end_mode_defaults_to_full");
        RejectData(() => missingDocument.ReadActive(), "missing_active_document");
        var maxEntries = Enumerable.Range(0, PcrAxisLibrarySession.MaxConfigs)
            .Select(index => new JObject
            {
                ["id"] = index.ToString("x16", CultureInfo.InvariantCulture),
                ["name"] = "配置 " + index.ToString(CultureInfo.InvariantCulture)
            }).ToArray();
        File.WriteAllText(indexPath, new JObject
        {
            ["version"] = 1,
            ["active"] = maxEntries[0]["id"]!.DeepClone(),
            ["configs"] = new JArray(maxEntries)
        }.ToString(Formatting.Indented), new UTF8Encoding(false));
        var full = PcrAxisLibrarySession.Load(shapeDirectory);
        Check(full.Configs.Count == PcrAxisLibrarySession.MaxConfigs, "max_configs_loads");
        RejectData(() => full.Create("溢出配置", new PcrAxisDocument(), catalog), "create_rejects_max_configs");

        // 6. Start reads only the confirmed active config; switching selects the plan.
        var startDirectory = DirectoryOf("start");
        var startSession = PcrAxisLibrarySession.Load(startDirectory);
        var configured = startSession.Create("主配置", new PcrAxisDocument(), catalog);
        var configuredStamp = startSession.SaveActive(Valid(), configured.Stamp, true, catalog);
        var other = startSession.Create("备用配置", new PcrAxisDocument(), catalog);
        Check(startSession.ActiveId == other.Config.Id, "new_config_becomes_active");
        // Create a second confirmed plan with a different step count.
        var otherDocument = Valid();
        otherDocument.Axis.Add(new PcrAxisStep
            { RemainingSeconds = 70, UnitId = team[1], Action = PcrAxisRunner.UbAction });
        startSession.SaveActive(otherDocument, other.Stamp, true, catalog);
        var repositoryField = typeof(PcrAlphaOwner).GetField("repository",
            BindingFlags.Static | BindingFlags.NonPublic);
        Check(repositoryField != null, "owner_repository_field_available");
        var previousRepository = (string?)repositoryField!.GetValue(null) ?? "";
        try
        {
            repositoryField.SetValue(null, repository);
            var activeRequest = PcrAxisRunner.CreateStartRequest(startDirectory);
            var activeDocument = PcrAxisLibrarySession.Load(startDirectory).ReadActive().Document;
            Check(JToken.DeepEquals(activeRequest, PcrAxisRunner.CreateRequest(activeDocument, catalog)),
                "start_request_uses_active_config");
            Check(((JArray)activeRequest["axis"]!).Count == 2, "start_request_uses_active_axis");
            PcrAxisRunner.RequireStartAllowed(startDirectory);
            count++;
            startSession.Select(configured.Config.Id);
            var switchedRequest = PcrAxisRunner.CreateStartRequest(startDirectory);
            Check(((JArray)switchedRequest["axis"]!).Count == 1, "start_request_follows_switched_config");
            Check((string?)switchedRequest["end_mode"] == PcrAxisRunner.EndModeFull,
                "start_request_defaults_to_full_end_mode");
            // The page-level ending travels into the Start request but never into the
            // document, so the same confirmed axis is sent with a different ending.
            startSession.SetEndMode(PcrAxisRunner.EndModePause01);
            var pauseRequest = PcrAxisRunner.CreateStartRequest(startDirectory);
            Check((string?)pauseRequest["end_mode"] == PcrAxisRunner.EndModePause01
                && (string?)pauseRequest["confirmed_for"] == (string?)switchedRequest["confirmed_for"]
                && JToken.DeepEquals(pauseRequest["axis"], switchedRequest["axis"]),
                "start_request_carries_page_end_mode_only");
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest(pauseRequest), pauseRequest),
                "start_request_end_mode_round_trips");
            startSession.SetEndMode(PcrAxisRunner.EndModeResult);
            var resultRequest = PcrAxisRunner.CreateStartRequest(startDirectory);
            Check((string?)resultRequest["end_mode"] == PcrAxisRunner.EndModeResult,
                "start_request_carries_result_end_mode");
            startSession.SetEndMode(PcrAxisRunner.EndModeFull);
            // The starting page/scene travel into the Start request the same way: only
            // the index changes, so the confirmed axis and its confirmation stay exact.
            startSession.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
            var startSettingsRequest = PcrAxisRunner.CreateStartRequest(startDirectory);
            Check((string?)startSettingsRequest["start_page"] == PcrAxisRunner.StartPageFormation
                && (string?)startSettingsRequest["start_scene"] == PcrAxisRunner.StartSceneClanFormal
                && (string?)startSettingsRequest["end_mode"] == PcrAxisRunner.EndModeFull
                && (string?)startSettingsRequest["confirmed_for"] == (string?)resultRequest["confirmed_for"]
                && JToken.DeepEquals(startSettingsRequest["axis"], resultRequest["axis"]),
                "start_request_carries_page_start_settings_only");
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest(startSettingsRequest), startSettingsRequest),
                "start_request_start_settings_round_trips");
            startSession.SetStartSettings(PcrAxisRunner.StartPageBossDetail, PcrAxisRunner.StartSceneAuto);
            // A draft active config and a deleted last config both fail closed.
            startSession.Create("草稿配置", new PcrAxisDocument(), catalog);
            RejectStart(() => PcrAxisRunner.CreateStartRequest(startDirectory),
                "draft_active_config_rejected", PcrAxisRunner.ConfigRequired);
            RejectStart(() => PcrAxisRunner.RequireStartAllowed(startDirectory),
                "draft_active_config_requires_confirmation", PcrAxisRunner.ConfigRequired);
            var refusedDirectory = DirectoryOf("start-speed");
            var refused = PcrAxisLibrarySession.Load(refusedDirectory);
            var refusedConfig = refused.Create("四倍速", new PcrAxisDocument(), catalog);
            var refusedDocument = Valid();
            refusedDocument.BattleSpeed = 4;
            refused.SaveActive(refusedDocument, refusedConfig.Stamp, true, catalog);
            RejectStart(() => PcrAxisRunner.RequireStartAllowed(refusedDirectory),
                "library_speed_four_rejected", PcrAxisRunner.SpeedUnsupported);
            var lateDirectory = DirectoryOf("start-late");
            var late = PcrAxisLibrarySession.Load(lateDirectory);
            var lateConfig = late.Create("晚轴", new PcrAxisDocument(), catalog);
            var lateDocument = Valid();
            lateDocument.Axis = new List<PcrAxisStep>
            {
                new() { RemainingSeconds = 86, UnitId = team[0], Action = PcrAxisRunner.UbAction }
            };
            late.SaveActive(lateDocument, lateConfig.Stamp, true, catalog);
            RejectStart(() => PcrAxisRunner.RequireStartAllowed(lateDirectory),
                "library_late_step_rejected", PcrAxisRunner.StepSecondsUnsupported);
            var legacyStartDirectory = DirectoryOf("start-legacy");
            PcrAxisRunner.Save(Valid(), PcrAxisRunner.StatePath(legacyStartDirectory), null, true, catalog);
            var legacyRequest = PcrAxisRunner.CreateStartRequest(legacyStartDirectory);
            Check((string?)legacyRequest["kind"] == PcrAxisRunner.Kind, "legacy_start_still_works");
            PcrAxisRunner.RequireStartAllowed(legacyStartDirectory);
            count++;
        }
        finally { repositoryField.SetValue(null, previousRepository); }
        Check(configuredStamp.Length == 64 && configured.Config.Name == "主配置", "configured_stamp_available");

        // 7. Config paths are built from validated 16-hex ids only.
        Check(PcrAxisLibrarySession.ConfigPath(emptyDirectory, "abcdef0123456789")
            .EndsWith("abcdef0123456789.json", StringComparison.Ordinal), "config_path_uses_id");
        RejectData(() => PcrAxisLibrarySession.ConfigPath(emptyDirectory, "../escape"), "config_path_rejects_traversal");
        RejectData(() => PcrAxisLibrarySession.ConfigPath(emptyDirectory, "ABCDEF0123456789"), "config_path_rejects_uppercase");

        // 8. The ending lives only in the index: it defaults to 全流程, is validated
        // fail-closed, never edits a document, and survives create/rename/select/delete.
        var endModeDirectory = DirectoryOf("end-mode");
        var endSession = PcrAxisLibrarySession.Load(endModeDirectory);
        Check(endSession.EndMode == PcrAxisRunner.EndModeFull, "end_mode_defaults_to_full");
        var endFirst = endSession.Create("结尾配置", new PcrAxisDocument(), catalog);
        var endFirstPath = PcrAxisLibrarySession.ConfigPath(endModeDirectory, endFirst.Config.Id);
        var endFirstBytes = File.ReadAllBytes(endFirstPath);
        var endIndex = JObject.Parse(File.ReadAllText(PcrAxisLibrarySession.IndexPath(endModeDirectory)));
        Check((int)endIndex["version"]! == 1
            && (string?)endIndex["end_mode"] == PcrAxisRunner.EndModeFull
            && endIndex.Properties().Select(property => property.Name).ToHashSet(StringComparer.Ordinal)
                .SetEquals(new[] { "version", "active", "configs", "start_page", "start_scene", "end_mode" }),
            "index_records_end_mode_without_version_bump");
        // The starting settings are written explicitly and default to 魔物详情页面 + 自动识别.
        Check((string?)endIndex["start_page"] == PcrAxisRunner.DefaultStartPage
            && (string?)endIndex["start_scene"] == PcrAxisRunner.DefaultStartScene,
            "index_records_start_settings_without_version_bump");
        RejectData(() => endSession.SetEndMode("bogus"), "end_mode_rejects_unknown_value");
        RejectData(() => endSession.SetEndMode(null), "end_mode_rejects_null");
        RejectData(() => endSession.SetEndMode("FULL"), "end_mode_rejects_wrong_case");
        Check(PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModeFull,
            "rejected_end_mode_keeps_stored_value");
        endSession.SetEndMode(PcrAxisRunner.EndModePause01);
        Check(endSession.EndMode == PcrAxisRunner.EndModePause01
            && PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModePause01,
            "end_mode_persists_across_sessions");
        Check(File.ReadAllBytes(endFirstPath).SequenceEqual(endFirstBytes),
            "end_mode_change_never_edits_document");
        endSession.Rename(endFirst.Config.Id, "结尾配置改名");
        Check(PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModePause01,
            "rename_keeps_end_mode");
        var endSecond = endSession.Create("第二个配置", new PcrAxisDocument(), catalog);
        Check(endSession.EndMode == PcrAxisRunner.EndModePause01
            && PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModePause01,
            "create_keeps_end_mode");
        endSession.Select(endFirst.Config.Id);
        Check(PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModePause01,
            "select_keeps_end_mode");
        endSession.Delete(endSecond.Config.Id);
        Check(endSession.EndMode == PcrAxisRunner.EndModePause01
            && PcrAxisLibrarySession.Load(endModeDirectory).EndMode == PcrAxisRunner.EndModePause01,
            "delete_keeps_end_mode");
        // An old index without the field still loads, and a session that was written by
        // this transition keeps the value rather than silently reverting it.
        var oldEndDirectory = DirectoryOf("end-mode-old");
        Directory.CreateDirectory(PcrAxisLibrarySession.DirectoryPath(oldEndDirectory));
        File.WriteAllText(PcrAxisLibrarySession.IndexPath(oldEndDirectory),
            "{\"version\":1,\"active\":null,\"configs\":[]}", new UTF8Encoding(false));
        var oldEndSession = PcrAxisLibrarySession.Load(oldEndDirectory);
        Check(oldEndSession.EndMode == PcrAxisRunner.EndModeFull, "old_index_reads_as_full_end_mode");
        oldEndSession.SetEndMode(PcrAxisRunner.EndModeResult);
        Check(PcrAxisLibrarySession.Load(oldEndDirectory).EndMode == PcrAxisRunner.EndModeResult,
            "old_index_upgrades_to_explicit_end_mode");
        oldEndSession.SetEndMode(PcrAxisRunner.EndModeFull);
        Check(File.ReadAllText(PcrAxisLibrarySession.IndexPath(oldEndDirectory))
            .Contains("\"end_mode\": \"full\"", StringComparison.Ordinal), "end_mode_full_is_written_explicitly");

        // 9. The starting page/scene are page-level settings like the ending: they
        // default to 魔物详情页面 + 自动识别, reject unknown values before writing, save
        // immediately, never edit a document, and survive create/rename/select/delete.
        var startSettingsDirectory = DirectoryOf("start-settings");
        var startSettings = PcrAxisLibrarySession.Load(startSettingsDirectory);
        Check(startSettings.StartPage == PcrAxisRunner.DefaultStartPage
            && startSettings.StartScene == PcrAxisRunner.DefaultStartScene,
            "start_settings_default_to_boss_detail_and_auto");
        var startConfig = startSettings.Create("开始配置", new PcrAxisDocument(), catalog);
        var startConfigPath = PcrAxisLibrarySession.ConfigPath(startSettingsDirectory, startConfig.Config.Id);
        var startConfigBytes = File.ReadAllBytes(startConfigPath);
        var startIndex = JObject.Parse(File.ReadAllText(PcrAxisLibrarySession.IndexPath(startSettingsDirectory)));
        Check((int)startIndex["version"]! == 1
            && (string?)startIndex["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)startIndex["start_scene"] == PcrAxisRunner.StartSceneAuto,
            "new_index_writes_start_settings_explicitly");
        RejectData(() => startSettings.SetStartSettings("detail", PcrAxisRunner.StartSceneAuto),
            "start_settings_reject_unknown_page");
        RejectData(() => startSettings.SetStartSettings(null, PcrAxisRunner.StartSceneAuto),
            "start_settings_reject_null_page");
        RejectData(() => startSettings.SetStartSettings(PcrAxisRunner.StartPageFormation, "clan"),
            "start_settings_reject_unknown_scene");
        RejectData(() => startSettings.SetStartSettings(PcrAxisRunner.StartPageFormation, null),
            "start_settings_reject_null_scene");
        RejectData(() => startSettings.SetStartSettings("BOSS_DETAIL", PcrAxisRunner.StartSceneAuto),
            "start_settings_reject_wrong_case");
        Check(PcrAxisLibrarySession.Load(startSettingsDirectory).StartPage == PcrAxisRunner.DefaultStartPage
            && PcrAxisLibrarySession.Load(startSettingsDirectory).StartScene == PcrAxisRunner.DefaultStartScene,
            "rejected_start_settings_keep_stored_values");
        startSettings.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
        var reloadedStart = PcrAxisLibrarySession.Load(startSettingsDirectory);
        Check(startSettings.StartPage == PcrAxisRunner.StartPageFormation
            && startSettings.StartScene == PcrAxisRunner.StartSceneClanFormal
            && reloadedStart.StartPage == PcrAxisRunner.StartPageFormation
            && reloadedStart.StartScene == PcrAxisRunner.StartSceneClanFormal,
            "start_settings_persist_across_sessions");
        Check(File.ReadAllBytes(startConfigPath).SequenceEqual(startConfigBytes),
            "start_settings_change_never_edits_document");
        startSettings.Rename(startConfig.Config.Id, "开始配置改名");
        Check(PcrAxisLibrarySession.Load(startSettingsDirectory).StartPage == PcrAxisRunner.StartPageFormation,
            "rename_keeps_start_settings");
        var startSecond = startSettings.Create("第二个开始配置", new PcrAxisDocument(), catalog);
        Check(startSettings.StartPage == PcrAxisRunner.StartPageFormation
            && PcrAxisLibrarySession.Load(startSettingsDirectory).StartScene == PcrAxisRunner.StartSceneClanFormal,
            "create_keeps_start_settings");
        startSettings.SetStartSettings(PcrAxisRunner.StartPageBossDetail, PcrAxisRunner.StartSceneTrainingGround);
        var changedStartIndex = JObject.Parse(File.ReadAllText(PcrAxisLibrarySession.IndexPath(startSettingsDirectory)));
        Check((string?)changedStartIndex["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)changedStartIndex["start_scene"] == PcrAxisRunner.StartSceneTrainingGround,
            "start_settings_written_explicitly");
        startSettings.Select(startConfig.Config.Id);
        Check(PcrAxisLibrarySession.Load(startSettingsDirectory).StartScene == PcrAxisRunner.StartSceneTrainingGround,
            "select_keeps_start_settings");
        startSettings.Delete(startSecond.Config.Id);
        Check(startSettings.StartPage == PcrAxisRunner.StartPageBossDetail
            && PcrAxisLibrarySession.Load(startSettingsDirectory).StartScene == PcrAxisRunner.StartSceneTrainingGround,
            "delete_keeps_start_settings");
        // A selection equal to the stored values must not rewrite the index.
        var beforeNoopBytes = File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(startSettingsDirectory));
        startSettings.SetStartSettings(PcrAxisRunner.StartPageBossDetail, PcrAxisRunner.StartSceneTrainingGround);
        Check(File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(startSettingsDirectory)).SequenceEqual(beforeNoopBytes),
            "unchanged_start_settings_do_not_rewrite_index");
        // An old index without the fields still loads, and the next save writes both explicitly.
        var oldStartDirectory = DirectoryOf("start-settings-old");
        Directory.CreateDirectory(PcrAxisLibrarySession.DirectoryPath(oldStartDirectory));
        File.WriteAllText(PcrAxisLibrarySession.IndexPath(oldStartDirectory),
            "{\"version\":1,\"active\":null,\"configs\":[]}", new UTF8Encoding(false));
        var oldStartSession = PcrAxisLibrarySession.Load(oldStartDirectory);
        Check(oldStartSession.StartPage == PcrAxisRunner.StartPageBossDetail
            && oldStartSession.StartScene == PcrAxisRunner.StartSceneAuto,
            "old_index_reads_as_boss_detail_and_auto_start");
        oldStartSession.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneTraining);
        var oldStartText = File.ReadAllText(PcrAxisLibrarySession.IndexPath(oldStartDirectory));
        Check(PcrAxisLibrarySession.Load(oldStartDirectory).StartPage == PcrAxisRunner.StartPageFormation
            && PcrAxisLibrarySession.Load(oldStartDirectory).StartScene == PcrAxisRunner.StartSceneTraining
            && oldStartText.Contains("\"start_page\": \"formation\"", StringComparison.Ordinal)
            && oldStartText.Contains("\"start_scene\": \"training\"", StringComparison.Ordinal),
            "old_index_upgrades_to_explicit_start_settings");
        // Malformed start fields are rejected before anything is trusted.
        var shapeStartDirectory = DirectoryOf("start-settings-shape");
        Directory.CreateDirectory(PcrAxisLibrarySession.DirectoryPath(shapeStartDirectory));
        var shapeStartIndex = PcrAxisLibrarySession.IndexPath(shapeStartDirectory);
        File.WriteAllText(shapeStartIndex, "{\"version\":1,\"active\":null,\"configs\":[],\"start_page\":\"detail\"}",
            new UTF8Encoding(false));
        RejectData(() => PcrAxisLibrarySession.Load(shapeStartDirectory), "index_unknown_start_page");
        File.WriteAllText(shapeStartIndex, "{\"version\":1,\"active\":null,\"configs\":[],\"start_scene\":\"clan\"}",
            new UTF8Encoding(false));
        RejectData(() => PcrAxisLibrarySession.Load(shapeStartDirectory), "index_unknown_start_scene");
        File.WriteAllText(shapeStartIndex, "{\"version\":1,\"active\":null,\"configs\":[],\"start_page\":1}",
            new UTF8Encoding(false));
        RejectData(() => PcrAxisLibrarySession.Load(shapeStartDirectory), "index_non_string_start_page");
        File.WriteAllText(shapeStartIndex, "{\"version\":1,\"active\":null,\"configs\":[],\"start_scene\":null}",
            new UTF8Encoding(false));
        RejectData(() => PcrAxisLibrarySession.Load(shapeStartDirectory), "index_non_string_start_scene");

        Check(PcrAlphaOwner.ControllerCreations == 0 && PcrAlphaOwner.AgentCreations == 0
            && PcrAlphaOwner.Grants == 0 && PcrAlphaOwner.SessionCreations == 0,
            "library_checks_create_no_controller_agent_grant_or_session");
        Console.WriteLine($"Axis library checks passed: {count}; fixture={root}; controller/agent/grant/session starts=0");
    }
}
