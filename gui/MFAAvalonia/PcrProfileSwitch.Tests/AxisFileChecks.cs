using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Text;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Pcr;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

// The share code is the only import carrier (there is no .json file yet): a strict
// wrapper around the saved 角色 + 轴 document plus the exporter's digest, gzipped and
// base64url-encoded. These checks cover round-trip, tamper refusal, legacy migration,
// the display-only Markdown card, and the view's 导出/导入 dialogs and two import modes.
internal static class AxisFileChecks
{
    internal static void Run(string sourceRoot, string directory)
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("axis_file_" + name);
            count++;
        }
        void Reject(Action action, string fragment, string name)
        {
            try { action(); }
            catch (InvalidDataException ex) when (ex.Message.Contains(fragment, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_file_expected_invalid_" + name);
        }

        var root = Path.Combine(Path.GetFullPath(directory), "axis-file", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        var repository = Path.GetFullPath(sourceRoot);
        var catalog = PcrAxisCatalog.Load(repository);
        Check(catalog.Units.Count >= 5, "catalog_available");
        var units = catalog.Units.Take(5).Select(unit => unit.UnitId).ToArray();
        var document = SampleDocument(units);
        PcrAxisRunner.Validate(document, catalog);
        var at = new DateTimeOffset(2026, 12, 1, 19, 30, 0, TimeSpan.FromHours(8));

        // ---- share code: round trip and wrapping tolerance -------------------
        var package = PcrAxisFile.Create(document, "分享轴 2倍", at);
        var code = PcrAxisFile.ToCode(package);
        Check(code.StartsWith(PcrAxisFile.CodePrefix, StringComparison.Ordinal) && code.Length < 4096,
            "code_prefix_and_size");
        var parsed = PcrAxisFile.ParseCode(code, catalog);
        Check(parsed.Name == "分享轴 2倍" && parsed.ExportedAt == "2026-12-01T19:30:00+08:00", "code_metadata");
        Check(PcrAxisRunner.Fingerprint(parsed.Document) == PcrAxisRunner.Fingerprint(document),
            "code_round_trips");
        Check(parsed.Document.ConfirmedFor == null, "code_never_carries_confirmation");
        Check(parsed.Document.Axis.Count == 3 && parsed.Document.Axis[1].UnitId == PcrAxisRunner.DelayUnitId
            && parsed.Document.Axis[1].DelayMs == 200 && parsed.Document.Axis[2].RemainingSeconds == 75,
            "code_step_order_and_delay");
        var spaced = code[..40] + "\r\n  \n" + code[40..];
        Check(PcrAxisRunner.Fingerprint(PcrAxisFile.ParseCode(spaced, catalog).Document)
            == PcrAxisRunner.Fingerprint(document), "code_tolerates_wrapped_whitespace");
        Reject(() => PcrAxisFile.ParseCode("hello", catalog), "不是打轴器分享码", "code_prefix");
        Reject(() => PcrAxisFile.ParseCode(code[..^4] + "!!!!", catalog), "无效字符", "code_chars");

        // ---- tamper and wrapper validation ----------------------------------
        var tampered = DecodeCode(code);
        ((JObject)((JArray)tampered["document"]!["axis"]!)[0]!)["remaining_seconds"] = 79;
        Reject(() => PcrAxisFile.ParseCode(EncodeCode(tampered), catalog), "摘要不一致", "tampered_document");
        var unknown = DecodeCode(code);
        unknown["extra"] = 1;
        Reject(() => PcrAxisFile.ParseCode(EncodeCode(unknown), catalog), "未知字段", "unknown_wrapper_field");
        var wrongFormat = DecodeCode(code);
        wrongFormat["format"] = "something-else";
        Reject(() => PcrAxisFile.ParseCode(EncodeCode(wrongFormat), catalog),
            "不是打轴器分享码", "wrong_format");
        var brokenDocument = DecodeCode(code);
        ((JObject)brokenDocument["document"]!)["units"] = new JArray(units.Take(4));
        Reject(() => PcrAxisFile.ParseCode(EncodeCode(brokenDocument), catalog),
            "摘要不一致", "invalid_document");

        // ---- legacy v1 migration reuses the saved-document parser -----------
        var legacyDocument = new JObject
        {
            ["version"] = 1,
            ["units"] = new JArray(units),
            ["stars"] = new JArray(5, 5, 5, 5, 5),
            ["battle_speed"] = 1,
            ["auto"] = true,
            ["set_by_unit"] = new JObject(units.Select(unit =>
                new JProperty(unit.ToString(CultureInfo.InvariantCulture), false))),
            ["axis"] = new JArray(
                new JObject
                {
                    ["remaining_seconds"] = 80, ["unit_id"] = units[0], ["action"] = "ub",
                    ["auto"] = JValue.CreateNull(), ["set_by_unit"] = new JObject()
                },
                new JObject
                {
                    ["remaining_seconds"] = 70, ["unit_id"] = 0, ["action"] = "ub",
                    ["auto"] = JValue.CreateNull(), ["set_by_unit"] = new JObject()
                }),
            ["confirmed_for"] = JValue.CreateNull()
        };
        var migrated = PcrAxisRunner.ParseDocument((JObject)legacyDocument.DeepClone());
        var legacyCode = CodeFor(legacyDocument, "旧版轴", PcrAxisRunner.Fingerprint(migrated));
        var legacyPackage = PcrAxisFile.ParseCode(legacyCode, catalog);
        Check(legacyPackage.Document.Version == PcrAxisDocument.CurrentVersion
            && legacyPackage.Document.Axis[0].DelayMs == null
            && legacyPackage.Document.Axis[1].DelayMs == PcrAxisRunner.LegacyDelayMs,
            "legacy_v1_migrates_delay_rows");

        // ---- Markdown card (display only) -----------------------------------
        var card = PcrAxisCard.Markdown(document, catalog, "分享轴 2倍", false, at);
        Check(card.Contains("打轴器轴卡", StringComparison.Ordinal)
            && card.Contains("未核对", StringComparison.Ordinal)
            && card.Contains("| 游戏时间 | 剩余 | 触发 | ⑤ | ④ | ③ | ② | ① | AUTO |", StringComparison.Ordinal),
            "card_header_and_table");
        Check(card.Contains("| 1:20 | 80 | " + catalog.NameOf(units[0]) + "（"
                + units[0].ToString(CultureInfo.InvariantCulture) + "）UB |", StringComparison.Ordinal)
            && card.Contains("| 1:15 | 75 | 跳秒 200ms |", StringComparison.Ordinal),
            "card_rows_show_game_time_and_trigger");
        Check(card.Contains("同一游戏时间有多行时按表中从上到下依次执行", StringComparison.Ordinal)
            && card.Contains("复制分享码", StringComparison.Ordinal),
            "card_explains_import_and_order");
        var overWindow = SampleDocument(units);
        overWindow.Axis[0].RemainingSeconds = 86;
        var overCard = PcrAxisCard.Markdown(overWindow, catalog, "超窗轴", true, at);
        Check(overCard.Contains("超过 85", StringComparison.Ordinal)
            && overCard.Contains("已核对保存", StringComparison.Ordinal), "card_warns_about_unexecutable_steps");
        Check(card.Split('\n').First(line => line.StartsWith("- ⑤ ", StringComparison.Ordinal))
                .Contains(catalog.NameOf(units[4]), StringComparison.Ordinal),
            "card_team_is_ordered_fifth_to_first");

        // ---- view: 导出/导入按钮、弹窗、导入两种落盘 ------------------------
        var configDirectory = Path.Combine(root, "config");
        var viewType = typeof(PcrAxisRunner).Assembly.GetType("MFAAvalonia.Pcr.PcrAxisView", true)!;
        var constructor = viewType.GetConstructor(BindingFlags.Instance | BindingFlags.NonPublic, null,
            new[] { typeof(string), typeof(string), typeof(string) }, null)!;
        var view = (PcrAxisView)constructor.Invoke(new object?[]
            { repository, PcrAxisRunner.StatePath(configDirectory), configDirectory });
        object? Call(string name, params object?[]? arguments)
            => viewType.GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(view, arguments);
        T Field<T>(string name) => (T)viewType.GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!
            .GetValue(view)!;
        string Status() => view.StatusText;
        PcrAxisLibrarySession Library() => view.Library!;

        var exportButton = Field<Button>("exportButton");
        var importButton = Field<Button>("importButton");
        // 导出/导入在“配置”栏那一行（删除右侧），不是轴表下方操作行。
        var configSelector = Field<ComboBox>("configSelector");
        var configBar = configSelector.GetLogicalParent() as WrapPanel;
        var deleteButton = Field<Button>("deleteConfigButton");
        Check(exportButton.Content is "导出" && importButton.Content is "导入"
            && configBar != null
            && ReferenceEquals(exportButton.GetLogicalParent(), configBar)
            && ReferenceEquals(importButton.GetLogicalParent(), configBar)
            && configBar.Children.IndexOf(deleteButton) < configBar.Children.IndexOf(exportButton)
            && configBar.Children.IndexOf(exportButton) + 1 == configBar.Children.IndexOf(importButton)
            && exportButton.IsEnabled && importButton.IsEnabled,
            "config_bar_has_export_left_of_import");

        // 没有五人时导出在弹窗前就被拒绝，页面内弹窗不会打开。
        Call("OpenExportDialog");
        Check(Status().StartsWith("不能导出", StringComparison.Ordinal)
            && !Field<Grid>("dialogOverlay").IsVisible, "export_requires_five_units");

        // 新建配置/覆盖当前配置是导入弹窗里的两个动作；空库时只能新建。
        var emptyImport = view.CreateImportDialogContent();
        Check(DialogContent(emptyImport).OfType<TextBlock>().Any(text => text.Text == "导入打轴器轴"),
            "import_dialog_heading");
        var emptyButtons = DialogButtons(emptyImport).ToArray();
        Check(emptyButtons.Select(button => button.Content as string)
                .SequenceEqual(new[] { "覆盖当前配置", "新建配置", "取消" }),
            "import_dialog_options");
        Check(!emptyButtons[0].IsEnabled && emptyButtons[1].IsEnabled,
            "import_dialog_disables_overwrite_without_active_config");
        Check(emptyImport.GetLogicalDescendants().OfType<TextBox>().Count(box => box.AcceptsReturn) == 1,
            "import_dialog_has_share_code_box");
        Check(!DialogButtons(emptyImport)
                .Any(button => (button.Content as string ?? "").Contains("选择轴文件", StringComparison.Ordinal)),
            "import_dialog_has_no_file_picker");
        // 导入弹窗是页面内遮罩＋卡片，不另开系统窗口。
        Call("OpenImportDialog");
        Check(Field<Grid>("dialogOverlay").IsVisible
            && Field<Border>("dialogCard").Child is StackPanel
            && Field<bool>("exchangeDialogOpen"), "import_dialog_opens_in_page");
        Call("CloseExchangeDialogs");
        Check(!Field<Grid>("dialogOverlay").IsVisible && Field<Border>("dialogCard").Child == null,
            "in_page_dialog_closes");

        // 导入分享码可以直接创建第一个配置（不需要先“新建配置”）。
        var createError = view.TryImportShareCode(code, overwrite: false);
        Check(createError == null && Library().Configs.Count == 1 && Library().ActiveName == "分享轴 2倍",
            "import_new_creates_first_config");
        Check(Status().Contains("尚未核对", StringComparison.Ordinal), "import_new_reports_unconfirmed");
        var imported = (PcrAxisDocument)Call("Capture")!;
        Check(PcrAxisRunner.Fingerprint(imported) == PcrAxisRunner.Fingerprint(document),
            "import_new_loads_file_into_editor");
        Check(!view.HasConfirmedPlan, "imported_axis_is_not_confirmed");
        Call("Persist", true);
        var firstConfigId = Library().ActiveId!;
        Check(PcrAxisRunner.Read(PcrAxisLibrarySession.ConfigPath(configDirectory, firstConfigId), out _)
            .ConfirmedFor != null, "import_fixture_confirmed");

        // 用页面刚刚保存的“现有配置数据”再走一遍导出/导入：不是另造文档，而是直接
        // 读取磁盘上的确认配置，生成分享码再解回来，并渲染轴卡。
        var savedDocument = PcrAxisRunner.Read(
            PcrAxisLibrarySession.ConfigPath(configDirectory, firstConfigId), out _);
        Check(savedDocument.ConfirmedFor != null && savedDocument.Units.Count == 5,
            "saved_config_has_existing_data");
        var savedPackage = PcrAxisFile.Create(savedDocument, "已保存配置", at);
        var savedRoundTrip = PcrAxisFile.ParseCode(PcrAxisFile.ToCode(savedPackage), catalog);
        Check(savedRoundTrip.Document.ConfirmedFor == null
            && PcrAxisRunner.Fingerprint(savedRoundTrip.Document)
                == PcrAxisRunner.Fingerprint(savedDocument),
            "saved_config_share_code_round_trips");
        var savedCard = PcrAxisCard.Markdown(savedRoundTrip.Document, catalog,
            savedRoundTrip.Name, false, at);
        Check(savedCard.Contains("打轴器轴卡", StringComparison.Ordinal)
            && savedCard.Contains("| 1:20 | 80 |", StringComparison.Ordinal),
            "saved_config_card_renders");

        // 界面上的“导入”会先询问未保存修改；这里直接调用内部导入，验证被丢弃的是
        // 内存编辑，旧配置已保存的确认不受影响。
        Call("AddStep", new PcrAxisStep
        {
            RemainingSeconds = 70, UnitId = units[0], Action = PcrAxisRunner.UbAction
        });
        var secondError = view.TryImportShareCode(code, overwrite: false);
        Check(secondError == null && Library().Configs.Count == 2 && Library().ActiveName == "分享轴 2倍（2）",
            "import_new_uses_unique_name");
        Check(PcrAxisRunner.Read(PcrAxisLibrarySession.ConfigPath(configDirectory, firstConfigId), out _)
            .ConfirmedFor != null, "import_new_keeps_current_saved_config");

        // 页面级结束设置不属于分享码，导入/覆盖都不应改动它。
        var endModeSelector = Field<ComboBox>("endModeSelector");
        endModeSelector.SelectedIndex = 1;
        Avalonia.Threading.Dispatcher.UIThread.RunJobs();
        Check(Library().EndMode == PcrAxisRunner.EndModeResult, "import_fixture_end_mode_changed");

        var secondConfigId = Library().ActiveId!;
        var overwriteError = view.TryImportShareCode(code, overwrite: true);
        Check(overwriteError == null && Library().Configs.Count == 2 && Library().ActiveId == secondConfigId
            && Library().ActiveName == "分享轴 2倍（2）", "import_overwrite_keeps_config");
        Check(Status().Contains("已覆盖当前配置", StringComparison.Ordinal), "import_overwrite_reports_status");
        var (activeDocument, _) = Library().ReadActive();
        Check(activeDocument.ConfirmedFor == null
            && PcrAxisRunner.Fingerprint(activeDocument) == PcrAxisRunner.Fingerprint(document),
            "import_overwrite_replaces_axis_as_unconfirmed");
        Check(Library().EndMode == PcrAxisRunner.EndModeResult
            && PcrAxisLibrarySession.Load(configDirectory).EndMode == PcrAxisRunner.EndModeResult,
            "import_keeps_page_level_settings");

        // 坏分享码只返回原因，不改变配置与编辑器。
        var brokenError = view.TryImportShareCode(PcrAxisFile.CodePrefix + "not-base64!", overwrite: false);
        Check(brokenError != null && Library().Configs.Count == 2
            && PcrAxisRunner.Fingerprint((PcrAxisDocument)Call("Capture")!) == PcrAxisRunner.Fingerprint(document),
            "broken_code_reports_and_changes_nothing");

        // 导出弹窗只有分享码与轴卡，没有 .json 文件选项；导出取当前编辑内容。
        var exportedPackage = view.CaptureExportFile();
        Check(exportedPackage.Name == "分享轴 2倍（2）"
            && PcrAxisRunner.Fingerprint(exportedPackage.Document) == PcrAxisRunner.Fingerprint(imported),
            "export_uses_current_editor_content");
        var exportDialog = view.CreateExportDialogContent(exportedPackage);
        Check(DialogContent(exportDialog).OfType<TextBlock>().Any(text => text.Text == "导出打轴器轴"),
            "export_dialog_heading");
        var exportButtons = DialogButtons(exportDialog)
            .Select(button => button.Content as string ?? "").ToArray();
        Check(exportButtons.SequenceEqual(new[] { "复制分享码", "保存轴卡（.md）", "取消" }),
            "export_dialog_options");
        Check(!exportButtons.Any(label => label.Contains("json", StringComparison.OrdinalIgnoreCase)
                || label.Contains("轴文件", StringComparison.Ordinal)),
            "export_dialog_has_no_json_file_option");
        var exportedCard = PcrAxisCard.Markdown(exportedPackage.Document, catalog, exportedPackage.Name,
            false, at);
        Check(exportedCard.Contains("未核对", StringComparison.Ordinal), "exported_card_marks_unconfirmed");
        Call("OpenExportDialog");
        Check(Field<Grid>("dialogOverlay").IsVisible, "export_dialog_opens_in_page");
        Call("CloseExchangeDialogs");
        Check(!Field<Grid>("dialogOverlay").IsVisible, "export_dialog_closes");

        // 导入弹窗在有当前配置时允许覆盖。
        var importDialog = view.CreateImportDialogContent();
        var importButtons = DialogButtons(importDialog).ToArray();
        Check(importButtons[0].IsEnabled && importButtons[1].IsEnabled, "import_dialog_enables_both_modes");

        // 把“页面内弹窗”实际渲染出来，确认遮罩和卡片在页面里显示。
        var theme = Application.Current!.Styles.OfType<SukiUI.SukiTheme>().FirstOrDefault();
        if (theme != null) theme.ThemeColor = SukiUI.Enums.SukiColor.Blue;
        var page = (PcrAxisView)constructor.Invoke(new object?[]
            { repository, PcrAxisRunner.StatePath(configDirectory), configDirectory });
        page.Background = Brushes.White;
        var host = new Window
        {
            Content = page, Width = 1180, Height = 900,
            ShowInTaskbar = false, ShowActivated = false, Opacity = 0
        };
        host.Show();
        try
        {
            Dispatcher.UIThread.RunJobs();
            viewType.GetMethod("OpenImportDialog", BindingFlags.Instance | BindingFlags.NonPublic)!
                .Invoke(page, null);
            page.Measure(new Size(1180, 900));
            page.Arrange(new Rect(0, 0, 1180, 900));
            page.UpdateLayout();
            Dispatcher.UIThread.RunJobs();
            using var bitmap = new RenderTargetBitmap(new PixelSize(1180, 900), new Vector(96, 96));
            bitmap.Render(page);
            bitmap.Save(Path.Combine(root, "axis-import-dialog.png"));
        }
        finally { host.Close(); }
        Check(File.Exists(Path.Combine(root, "axis-import-dialog.png")), "import_dialog_renders_in_page");


        Check(PcrAlphaOwner.ControllerCreations == 0 && PcrAlphaOwner.AgentCreations == 0
            && PcrAlphaOwner.Grants == 0 && PcrAlphaOwner.SessionCreations == 0,
            "axis_file_creates_no_controller_agent_grant_or_session");
        Console.WriteLine($"Axis file checks passed: {count}; fixture={root}; controller/agent/grant/session starts=0");
    }

    private static IEnumerable<ILogical> DialogContent(StackPanel panel)
        => panel.GetLogicalDescendants();
    private static IEnumerable<Button> DialogButtons(StackPanel panel)
        => DialogContent(panel).OfType<Button>();

    private static string CodeFor(JObject document, string name, string digest)
        => EncodeCode(new JObject
        {
            ["format"] = PcrAxisFile.Format,
            ["version"] = PcrAxisFile.Version,
            ["name"] = name,
            ["exported_at"] = "2026-12-01T00:00:00+08:00",
            ["sha256"] = digest,
            ["document"] = document
        });

    private static string EncodeCode(JObject wrapper)
    {
        using var buffer = new MemoryStream();
        var json = Encoding.UTF8.GetBytes(wrapper.ToString(Formatting.None));
        using (var gzip = new GZipStream(buffer, CompressionLevel.Optimal, leaveOpen: true))
            gzip.Write(json, 0, json.Length);
        return PcrAxisFile.CodePrefix + Convert.ToBase64String(buffer.ToArray())
            .TrimEnd('=').Replace('+', '-').Replace('/', '_');
    }

    private static JObject DecodeCode(string code)
    {
        var body = code[PcrAxisFile.CodePrefix.Length..];
        var encoded = body.Replace('-', '+').Replace('_', '/');
        while (encoded.Length % 4 != 0) encoded += "=";
        using var input = new MemoryStream(Convert.FromBase64String(encoded));
        using var gzip = new GZipStream(input, CompressionMode.Decompress);
        using var reader = new StreamReader(gzip, Encoding.UTF8);
        return JObject.Parse(reader.ReadToEnd());
    }

    private static PcrAxisDocument SampleDocument(int[] units)
    {
        var result = new PcrAxisDocument
        {
            BattleSpeed = 2, Auto = true, ConfirmedFor = null
        };
        foreach (var unit in units)
        {
            result.Units.Add(unit);
            result.Stars.Add(5);
            result.SetByUnit[unit.ToString(CultureInfo.InvariantCulture)] = false;
        }
        // Opening AUTO on resolves step rows: row 1 keeps it, the 跳秒 row turns it off,
        // the last row turns it back on. Same-second 75/75 rows keep their order.
        result.Axis.Add(new PcrAxisStep
        {
            RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction
        });
        result.Axis.Add(new PcrAxisStep
        {
            RemainingSeconds = 75, UnitId = PcrAxisRunner.DelayUnitId, DelayMs = 200,
            Action = PcrAxisRunner.UbAction, Auto = false,
            SetByUnit = new Dictionary<string, bool>(StringComparer.Ordinal)
            { [units[1].ToString(CultureInfo.InvariantCulture)] = true }
        });
        result.Axis.Add(new PcrAxisStep
        {
            RemainingSeconds = 75, UnitId = units[2], Action = PcrAxisRunner.UbAction, Auto = true
        });
        return result;
    }
}
