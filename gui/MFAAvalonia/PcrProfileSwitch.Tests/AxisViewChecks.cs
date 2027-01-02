using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.Pcr;
using MFAAvalonia.ViewModels.Pages;
using Newtonsoft.Json.Linq;

// The 打轴器 page is the only writer of the axis document. This check constructs the
// real view through its internal test constructor, edits five units and the axis
// table (开局 row, character/跳秒 trigger pick, per-step SET/AUTO, team changes),
// saves once and verifies the Start request built afterwards. It also renders the
// page to a PNG so the table layout can be reviewed without opening the whole GUI.
internal static class AxisViewChecks
{
    private sealed class AxisCaptureContext
    {
        public PcrPlayerSettings PcrSettings { get; init; } = null!;
    }

    internal static void Run(string sourceRoot, string directory)
    {
        var count = 0;
        void Check(bool value, string name)
        {
            if (!value) throw new InvalidOperationException("axis_view_" + name);
            count++;
        }
        void RejectConfig(Action action, string name)
        {
            try { action(); }
            catch (InvalidOperationException ex) when (ex.Message.Contains(PcrAxisRunner.ConfigRequired, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_expected_config_required_" + name);
        }

        var root = Path.Combine(Path.GetFullPath(directory), "axis-view", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        var repository = Path.GetFullPath(sourceRoot);
        var configDirectory = Path.Combine(root, "config");
        var statePath = PcrAxisRunner.StatePath(configDirectory);
        var viewType = typeof(PcrAxisRunner).Assembly.GetType("MFAAvalonia.Pcr.PcrAxisView", true)!;
        var constructor = viewType.GetConstructor(BindingFlags.Instance | BindingFlags.NonPublic, null,
            new[] { typeof(string), typeof(string), typeof(string) }, null);
        Check(constructor != null, "internal_test_constructor_available");
        var view = constructor!.Invoke(new object?[] { repository, statePath, configDirectory });
        var catalog = (PcrAxisCatalog?)viewType.GetProperty("Catalog",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view);
        Check(catalog is { Units.Count: >= 300 }, "view_loads_character_catalog");
        Check(!File.Exists(statePath), "opening_view_writes_no_state");
        var library = (PcrAxisLibrarySession?)viewType.GetProperty("Library",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view);
        Check(library is { Configs.Count: 0, ActiveId: null } && !library.IsLegacy,
            "view_starts_with_empty_config_library");
        var saveButtonField = (Button)viewType
            .GetField("saveButton", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(!saveButtonField.IsEnabled, "view_disables_saving_until_a_config_exists");
        // The action bar offers exactly the confirmed save and the revert that
        // discards unsaved edits; the former manual draft button is gone.
        var actionBar = saveButtonField.GetLogicalParent() as WrapPanel;
        Check(actionBar?.Children.OfType<Button>().Select(button => button.Content as string)
                .SequenceEqual(new[] { "＋添加步骤", "按剩余秒数整理", "核对保存", "还原" }) == true,
            "action_bar_offers_confirm_and_revert_only");
        var configSelector = (ComboBox)viewType
            .GetField("configSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(configSelector.PlaceholderText == "还没有配置，请先新建"
            && configSelector.ItemsSource is IEnumerable<object> configItems && !configItems.Any(),
            "config_selector_starts_empty");
        // The multi-config bar sits at the top, before the five-person section.
        var configBar = configSelector.GetLogicalParent()?.GetLogicalParent() as StackPanel;
        var pageRoot = configBar?.GetLogicalParent() as StackPanel;
        var fivePersonHeading = pageRoot?.Children.OfType<TextBlock>().FirstOrDefault(text => text.Text == "五人队伍");
        Check(configBar != null && pageRoot != null && fivePersonHeading != null
            && pageRoot.Children.IndexOf(configBar) < pageRoot.Children.IndexOf(fivePersonHeading),
            "config_bar_sits_above_five_person_section");
        // The page title is gone. The page-level 结束设置 row sits immediately above
        // the config bar, and its three choices follow the execution order.
        var endModeSelector = (ComboBox)viewType
            .GetField("endModeSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var endModeRow = endModeSelector.GetLogicalParent()?.GetLogicalParent() as StackPanel;
        Check(pageRoot != null
            && !pageRoot.Children.OfType<TextBlock>().Any(text => text.Text == "打轴器"),
            "page_has_no_axis_title");
        Check(endModeRow != null && pageRoot != null && configBar != null
            && pageRoot.Children.IndexOf(endModeRow!) >= 0
            && pageRoot.Children.IndexOf(endModeRow!) < pageRoot.Children.IndexOf(configBar),
            "end_mode_row_sits_above_config_bar");
        Check(endModeSelector.ItemsSource is IEnumerable<object> endModeItems
            && endModeItems.Select(item => item.ToString())
                .SequenceEqual(new[] { "01暂停", "结算页", "全流程" }),
            "end_mode_selector_order_and_labels");
        Check(endModeSelector.SelectedIndex == 2 && endModeSelector.SelectedItem?.ToString() == "全流程"
            && library!.EndMode == PcrAxisRunner.EndModeFull,
            "end_mode_defaults_to_full");
        // The note explains only the selected ending, not all three at once.
        var endModeNoteText = (TextBlock)viewType
            .GetField("endModeNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(endModeNoteText.Text == PcrAxisRunner.EndModeDescription(PcrAxisRunner.EndModeFull),
            "end_mode_note_explains_the_selected_mode");
        Check(!endModeNoteText.Text.Contains("01暂停", StringComparison.Ordinal)
            && !endModeNoteText.Text.Contains("结算页", StringComparison.Ordinal),
            "end_mode_note_does_not_list_other_modes");
        // 开始设置 sits left of 结束设置 in the same top row: two selectors with the
        // contract's labels/order. The page defaults to 魔物详情页面; the scene is
        // unset and must be chosen manually (there is no 自动识别 option).
        var startPageSelector = (ComboBox)viewType
            .GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var startSceneSelector = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var startNote = (TextBlock)viewType
            .GetField("startNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var settingsLine = endModeSelector.GetLogicalParent() as Panel;
        Check(settingsLine != null
            && ReferenceEquals(startPageSelector.GetLogicalParent(), settingsLine)
            && ReferenceEquals(startSceneSelector.GetLogicalParent(), settingsLine)
            && settingsLine.Children.IndexOf(startPageSelector) < settingsLine.Children.IndexOf(startSceneSelector)
            && settingsLine.Children.IndexOf(startSceneSelector) < settingsLine.Children.IndexOf(endModeSelector),
            "start_settings_sit_left_of_end_settings");
        Check(settingsLine!.Children.OfType<TextBlock>()
                .Select(text => text.Text).Contains("开始设置"),
            "start_settings_row_has_bold_label");
        Check(startPageSelector.ItemsSource is IEnumerable<object> startPageItems
            && startPageItems.Select(item => item.ToString()).SequenceEqual(new[] { "队伍编组页面", "魔物详情页面" }),
            "start_page_selector_order_and_labels");
        Check(startSceneSelector.ItemsSource is IEnumerable<object> startSceneItems
            && startSceneItems.Select(item => item.ToString())
                .SequenceEqual(new[] { "训练模式", "公会战模拟战", "公会战正式战", "大家的训练场" }),
            "start_scene_selector_order_and_labels");
        Check(startPageSelector.SelectedIndex == 1 && startPageSelector.SelectedItem?.ToString() == "魔物详情页面"
            && startSceneSelector.SelectedIndex == -1 && startSceneSelector.SelectedItem == null
            && startSceneSelector.PlaceholderText == "请选择场景"
            && library!.StartPage == PcrAxisRunner.DefaultStartPage
            && library.StartScene == PcrAxisRunner.DefaultStartScene,
            "start_settings_default_to_boss_detail_and_unselected_scene");
        Check(startNote.Text == PcrAxisRunner.StartDescription(
                PcrAxisRunner.DefaultStartPage, PcrAxisRunner.DefaultStartScene)
            && startNote.Text.Contains("必须手动选择", StringComparison.Ordinal),
            "start_note_explains_the_missing_scene_selection");
        Check(pageRoot!.Children.OfType<TextBlock>()
                .Any(text => text.Text?.Contains("开始设置", StringComparison.Ordinal) == true),
            "page_static_hint_uses_start_settings");
        // The picker keeps its filters/search in a narrow left column and limits the
        // candidate grid width so the page can be scrolled beside it.
        var searchBox = (TextBox)viewType
            .GetField("characterSearch", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(searchBox.Width == 206, "picker_search_is_narrow_left_column");
        var candidates = (WrapPanel)viewType
            .GetField("candidatePanel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(candidates.GetLogicalParent() is ScrollViewer { MaxWidth: 620d }, "picker_candidates_width_limited");

        // 截图方案不再放在 TaskQueueView 的独立卡片里：它直接嵌在打轴器内容中，
        // 并与 PcrSettings.ScreenshotBackend 双向绑定。
        var viewControl = (Control)view;
        var captureSelector = viewControl.GetLogicalDescendants().OfType<PcrCaptureSchemeSelector>().Single();
        var directContent = (Control)((ContentControl)view).Content!;
        Check(captureSelector.Name == "PcrAxisScreenshotSchemeSelector"
            && directContent.GetLogicalDescendants().Contains(captureSelector),
            "axis_content_embeds_capture_selector_directly");
        var captureSettings = (PcrPlayerSettings)RuntimeHelpers.GetUninitializedObject(typeof(PcrPlayerSettings));
        typeof(PcrPlayerSettings).GetField("screenshotBackend", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(captureSettings, "emulator-extras");
        viewControl.DataContext = new AxisCaptureContext { PcrSettings = captureSettings };
        Dispatcher.UIThread.RunJobs();
        Check(captureSelector.Backend == "emulator-extras", "capture_selector_binds_saved_backend");
        captureSettings.ScreenshotBackend = "raw-gzip";
        Dispatcher.UIThread.RunJobs();
        Check(captureSelector.Backend == "raw-gzip", "capture_selector_follows_settings");
        captureSelector.Backend = "emulator-extras";
        Dispatcher.UIThread.RunJobs();
        Check(captureSettings.ScreenshotBackend == "emulator-extras", "capture_selector_writes_backend");
        viewControl.DataContext = null;

        var select = viewType.GetMethod("SelectUnit", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var add = viewType.GetMethod("AddStep", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var capture = viewType.GetMethod("Capture", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var persist = viewType.GetMethod("Persist", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var toggleOpeningSet = viewType.GetMethod("ToggleOpeningSet", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var toggleOpeningAuto = viewType.GetMethod("ToggleOpeningAuto", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var selectStepTrigger = viewType.GetMethod("SelectStepTrigger", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var toggleStepSet = viewType.GetMethod("ToggleStepSet", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var cycleStepAuto = viewType.GetMethod("CycleStepAuto", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var normalizeSeconds = viewType.GetMethod("NormalizeStepSeconds", BindingFlags.Static | BindingFlags.NonPublic)!;
        // 战斗倍速 defaults to 1x and sits to the right of the 还原 button.
        var speedBox = (ComboBox)viewType
            .GetField("battleSpeed", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(speedBox.SelectedIndex == 0, "battle_speed_defaults_to_one");
        Check(((PcrAxisDocument)capture.Invoke(view, null)!).BattleSpeed == 1, "capture_default_battle_speed");
        var speedParent = speedBox.GetLogicalParent() as Control;
        var actionsPanel = speedParent?.GetLogicalParent() as WrapPanel;
        var rootPanel = actionsPanel?.GetLogicalParent() as StackPanel;
        var axisFrame = (Control)viewType
            .GetField("axisFrame", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var heading = rootPanel?.Children.OfType<TextBlock>().FirstOrDefault(text => text.Text == "轴顺序编辑器");
        var revertButton = actionsPanel?.Children.OfType<Button>()
            .FirstOrDefault(button => (button.Content as string) == "还原");
        Check(speedParent != null && actionsPanel != null && rootPanel != null && heading != null && revertButton != null
            && heading.GetLogicalParent() == rootPanel
            && rootPanel.Children.IndexOf(actionsPanel) > rootPanel.Children.IndexOf(axisFrame)
            && rootPanel.Children.IndexOf(actionsPanel) > rootPanel.Children.IndexOf(heading)
            && actionsPanel.Children.IndexOf(speedParent) == actionsPanel.Children.IndexOf(revertButton) + 1
            && actionsPanel.Children.IndexOf(speedParent) == actionsPanel.Children.Count - 1,
            "battle_speed_sits_right_of_revert_button");
        // 4 倍速下无法逐秒读数，选项里不再提供；标签要和下拉框文字在同一水平线。
        var speedValues = speedBox.ItemsSource!.Cast<object>()
            .Select(choice => (string)choice.GetType().GetProperty("Value")!.GetValue(choice)!)
            .ToArray();
        Check(speedValues.SequenceEqual(new[] { "1", "2" }), "battle_speed_only_offers_one_and_two");
        var speedLabel = ((Panel)speedParent!).Children.OfType<TextBlock>()
            .FirstOrDefault(text => text.Text == "战斗倍速");
        Check(speedLabel != null && speedLabel.VerticalAlignment == Avalonia.Layout.VerticalAlignment.Center,
            "battle_speed_label_is_vertically_centred");
        var offeredSpeed = viewType.GetMethod("OfferedBattleSpeed", BindingFlags.Static | BindingFlags.NonPublic)!;
        Check((int)offeredSpeed.Invoke(null, new object?[] { 4 })! == 2
            && (int)offeredSpeed.Invoke(null, new object?[] { 2 })! == 2
            && (int)offeredSpeed.Invoke(null, new object?[] { 1 })! == 1
            && (int)offeredSpeed.Invoke(null, new object?[] { 0 })! == 1,
            "legacy_four_speed_loads_as_two");
        var units = catalog!.Units.Take(5).Select(unit => unit.UnitId).ToArray();
        // SelectUnit takes the 0-based position: 0 = ①号位 (front, right-most card).
        for (var index = 0; index < 5; index++) select.Invoke(view, new object?[] { index, units[index] });
        var cardsField = viewType.GetField("unitCards", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var cards = (Array)cardsField.GetValue(view)!;
        Check(cards.Length == 5, "view_has_five_unit_cards");
        for (var index = 0; index < 5; index++)
        {
            var card = cards.GetValue(index)!;
            var cardType = card.GetType();
            var expectedUnit = units[4 - index];
            var selected = (PcrAxisUnit?)cardType.GetProperty("Selected")!.GetValue(card);
            Check(selected?.UnitId == expectedUnit, "unit_card_" + index + "_has_selected_unit");
            Check(((TextBlock)cardType.GetProperty("Name")!.GetValue(card)!).Text == selected!.DisplayName,
                "unit_card_" + index + "_shows_display_name_without_id");
            Check(selected.IconPath is { Length: > 0 }
                && ((Image)cardType.GetProperty("Avatar")!.GetValue(card)!).Source != null,
                "unit_card_" + index + "_shows_avatar");
        }
        // 已选角色卡片竖排三行并收窄：排序+图标 / 角色名称 / 角色星级。五行并排只占
        // 约 750px，名称单独居中一行，不挤在头像行里。
        for (var index = 0; index < 5; index++)
        {
            var card = cards.GetValue(index)!;
            var cardType = card.GetType();
            var cardRoot = (Border)cardType.GetProperty("Root")!.GetValue(card)!;
            var body = cardRoot.Child as StackPanel;
            var header = (Button)cardType.GetProperty("Header")!.GetValue(card)!;
            var identity = header.Content as StackPanel;
            var name = (TextBlock)cardType.GetProperty("Name")!.GetValue(card)!;
            var stars = (NumericUpDown)cardType.GetProperty("Stars")!.GetValue(card)!;
            Check(cardRoot.Width == 144 && body is { Children.Count: 3 }
                && body.Children[0] is Grid top && top.Children.Contains(header)
                && ReferenceEquals(body.Children[1], name)
                && body.Children[2] is StackPanel starRow && starRow.Children.Contains(stars)
                && starRow.HorizontalAlignment == Avalonia.Layout.HorizontalAlignment.Center
                && identity is { Children.Count: 2 }
                && ReferenceEquals(identity.Children[0], cardType.GetProperty("Order")!.GetValue(card))
                && ReferenceEquals(identity.Children[1], cardType.GetProperty("Avatar")!.GetValue(card))
                && header.HorizontalAlignment == Avalonia.Layout.HorizontalAlignment.Center
                && name.TextAlignment == Avalonia.Media.TextAlignment.Center
                && name.HorizontalAlignment == Avalonia.Layout.HorizontalAlignment.Center
                && stars.Width == 66,
                "unit_card_" + index + "_stacks_order_icon_name_stars");
        }

        var axisTable = (Grid)viewType.GetField("axisTable", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(axisTable.RowDefinitions.Count == 3, "empty_table_starts_with_header_and_opening_row");
        add.Invoke(view, new object?[] { new PcrAxisStep
        {
            RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction
        } });
        add.Invoke(view, new object?[] { new PcrAxisStep
        {
            RemainingSeconds = 70, UnitId = PcrAxisRunner.DelayUnitId, DelayMs = 200,
            Action = PcrAxisRunner.UbAction,
            SetByUnit = new System.Collections.Generic.Dictionary<string, bool>(StringComparer.Ordinal)
                { [units[1].ToString()] = true }
        } });
        var stepRows = (System.Collections.IList)viewType
            .GetField("stepRows", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(stepRows.Count == 2, "axis_rows_available");
        Check(axisTable.RowDefinitions.Count == 5, "table_has_one_row_per_step");
        // Two header rows (4 merged labels + 5 avatars + 5 station numbers), the fixed
        // 开局 row (9 cells) and one nine-cell row per step (seconds, trigger, five
        // stations, AUTO, 操作).
        Check(axisTable.Children.Count == 14 + 9 + 2 * 9, "table_builds_header_opening_and_steps");
        var tableTexts = axisTable.GetLogicalDescendants().OfType<TextBlock>()
            .Select(text => text.Text ?? "").ToArray();
        Check(tableTexts.Contains("剩余") && tableTexts.Contains("UB/跳秒") && !tableTexts.Contains("BOSS")
            && !tableTexts.Contains("角色") && tableTexts.Contains("AUTO") && tableTexts.Contains("操作")
            && tableTexts.Contains("开局"), "table_headers_match_axis_sheet_columns");
        Check(!tableTexts.Contains("不变"), "table_has_no_unchanged_option");

        var firstRow = stepRows[0]!;
        var firstRowType = firstRow.GetType();
        var positions = (Array)firstRowType.GetProperty("Positions")!.GetValue(firstRow)!;
        Check(positions.Length == 6, "five_position_cells_are_addressable_by_order");
        // The 角色 header row shows only the station numbers 5..1; the character
        // identity lives in the body cells, left of each SET plan.
        var positionHeaders = axisTable.Children.OfType<Border>()
            .Where(cell => Grid.GetRow(cell) == 1 && Grid.GetColumn(cell) is >= 2 and <= 6)
            .Select(cell => (cell.Child as TextBlock)?.Text ?? "")
            .OrderBy(text => text, StringComparer.Ordinal)
            .ToArray();
        Check(positionHeaders.SequenceEqual(new[] { "1", "2", "3", "4", "5" }),
            "position_headers_show_numbers_only");
        var headerAvatars = axisTable.Children.OfType<Border>()
            .Where(cell => Grid.GetRow(cell) == 0 && Grid.GetColumn(cell) is >= 2 and <= 6)
            .Select(cell => cell.Child).OfType<Image>().ToArray();
        Check(headerAvatars.Length == 5 && headerAvatars.All(image => image.Source != null),
            "position_headers_show_character_avatars");
        // Each 开局 cell is a single button covering the whole cell, so the 开/关
        // target is not just the small label on the right.
        var openingCells = axisTable.Children.OfType<Border>()
            .Where(cell => Grid.GetRow(cell) == 2 && Grid.GetColumn(cell) is >= 2 and <= 6).ToArray();
        Check(openingCells.Length == 5
            && openingCells.All(cell => cell.Child is Button { Content: TextBlock { Text: "○" or "×" } }),
            "opening_cell_is_one_full_width_set_toggle");
        var layoutCell = positions.GetValue(3)!;
        var layoutCellType = layoutCell.GetType();
        var layoutToggle = (Button)((Border)layoutCellType.GetProperty("Root")!.GetValue(layoutCell)!).Child!;
        Check(ReferenceEquals(layoutToggle, layoutCellType.GetProperty("Toggle")!.GetValue(layoutCell))
            && layoutToggle.Content is TextBlock { Text: "○" or "×" },
            "position_cell_is_one_set_toggle");

        // The fixed 开局 row edits each position's opening SET and the opening AUTO.
        Check((bool)toggleOpeningSet.Invoke(view, new object?[] { 2 })!, "opening_set_toggles_on");
        var withOpening = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(withOpening.SetByUnit.TryGetValue(units[1].ToString(), out var openingSet) && openingSet,
            "opening_set_captured_by_position");
        Check(!(bool)toggleOpeningAuto.Invoke(view, null)!, "opening_auto_toggles_off");
        Check(!((PcrAxisDocument)capture.Invoke(view, null)!).Auto, "opening_auto_captured");
        Check((bool)toggleOpeningAuto.Invoke(view, null)!, "opening_auto_toggles_back");
        // The fixed 开局 row uses the same plain 开/关 text button as every step row.
        var openingAutoCell = axisTable.Children.OfType<Border>()
            .FirstOrDefault(cell => Grid.GetRow(cell) == 2 && Grid.GetColumn(cell) == 7);
        Check(openingAutoCell?.Child is Button { Content: string openingAutoText } && openingAutoText == "开",
            "opening_auto_uses_text_visual");
        Check(firstRowType.GetProperty("Auto")!.GetValue(firstRow) is Button { Content: string stepAutoText }
            && stepAutoText == "开", "step_auto_uses_the_same_text_visual");

        // The trigger cell picks the character UB; the station cells only toggle the
        // absolute SET state after the step (○ = on, × = off).
        selectStepTrigger.Invoke(view, new object?[] { firstRow, units[2], null });
        Check(firstRowType.GetProperty("UnitId")!.GetValue(firstRow) is int actorId && actorId == units[2],
            "trigger_selects_character_ub");
        Check(((Button)firstRowType.GetProperty("Trigger")!.GetValue(firstRow)!).BorderThickness.Top == 1,
            "selected_trigger_is_highlighted");
        var chosenCell = positions.GetValue(3)!;
        var chosenCellType = chosenCell.GetType();
        var setButton = (Button)chosenCellType.GetProperty("Toggle")!.GetValue(chosenCell)!;
        Check((setButton.Content as TextBlock)?.Text == "×", "set_toggle_shows_off_state");
        toggleStepSet.Invoke(view, new object?[] { firstRow, 3 });
        Check((setButton.Content as TextBlock)?.Text == "○", "set_toggle_shows_on_state");
        var afterOn = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(afterOn.Axis[0].SetByUnit.TryGetValue(units[2].ToString(), out var onState) && onState,
            "set_toggle_records_change");
        toggleStepSet.Invoke(view, new object?[] { firstRow, 3 });
        Check((setButton.Content as TextBlock)?.Text == "×", "set_toggle_toggles_off");
        var backToOpening = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(!backToOpening.Axis[0].SetByUnit.ContainsKey(units[2].ToString()),
            "set_toggle_back_to_opening_writes_no_change");

        // The AUTO cell shows and toggles the step's absolute 开/关; a delta is saved
        // only when it differs from the previous row (the opening state first).
        var autoButton = (Button)firstRowType.GetProperty("Auto")!.GetValue(firstRow)!;
        Check((autoButton.Content as string) == "开", "auto_button_shows_opening_state");
        Check(((PcrAxisDocument)capture.Invoke(view, null)!).Axis[0].Auto == null,
            "auto_initial_row_inherits_opening");
        cycleStepAuto.Invoke(view, new object[] { firstRow });
        Check((autoButton.Content as string) == "关", "auto_button_toggles_off");
        Check(((PcrAxisDocument)capture.Invoke(view, null)!).Axis[0].Auto == false, "auto_toggle_records_change");
        cycleStepAuto.Invoke(view, new object[] { firstRow });
        Check((autoButton.Content as string) == "开", "auto_button_toggles_back");
        Check(((PcrAxisDocument)capture.Invoke(view, null)!).Axis[0].Auto == null,
            "auto_toggle_back_to_opening_writes_no_change");

        // The second row is the 跳秒 delay from the loaded document: no UB is
        // confirmed, the runner waits the delay after the recorded second.
        var secondRow = stepRows[1]!;
        var secondRowType = secondRow.GetType();
        Check(secondRowType.GetProperty("DelayMs")!.GetValue(secondRow) is long delay && delay == 200,
            "delay_step_loads_its_delay");
        Check(secondRowType.GetProperty("UnitId")!.GetValue(secondRow) == null, "delay_step_has_no_character");
        var triggerTexts = ((Control)secondRowType.GetProperty("Trigger")!.GetValue(secondRow)!)
            .GetLogicalDescendants().OfType<TextBlock>().Select(text => text.Text ?? "").ToArray();
        Check(triggerTexts.Contains("跳秒 200ms"), "delay_trigger_shows_delay");
        selectStepTrigger.Invoke(view, new object?[] { secondRow, null, 5000L });
        Check(secondRowType.GetProperty("DelayMs")!.GetValue(secondRow) is long changed && changed == 5000,
            "delay_trigger_accepts_value_above_old_cap");
        var bossCaptured = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(bossCaptured.Axis[1].UnitId == PcrAxisRunner.DelayUnitId
            && bossCaptured.Axis[1].DelayMs == 5000, "capture_large_delay_step");
        PcrAxisRunner.Validate(bossCaptured, catalog);
        // The picker's real NumericUpDown has no 1000ms ceiling and accepts larger
        // values without clipping. Its maximum is Avalonia's default decimal limit.
        var buildTriggerWindow = viewType.GetMethod("BuildTriggerWindow", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var triggerChoiceType = viewType.GetNestedType("TriggerChoice", BindingFlags.NonPublic)!;
        var triggerChoice = Activator.CreateInstance(triggerChoiceType, true)!;
        var triggerWindow = (Window)buildTriggerWindow.Invoke(view, new object?[] { secondRow, triggerChoice })!;
        var delayBox = ((Control)triggerWindow.Content!).GetLogicalDescendants()
            .OfType<NumericUpDown>().Single();
        Check(delayBox.Minimum == PcrAxisRunner.MinDelayMs && delayBox.Maximum == decimal.MaxValue
            && delayBox.Increment == 50 && delayBox.Value == 5000m,
            "delay_picker_removes_1000ms_ceiling");
        delayBox.Value = 60000m;
        Check(delayBox.Value == 60000m, "delay_picker_keeps_large_value_without_clipping");
        triggerWindow.Close();
        selectStepTrigger.Invoke(view, new object?[] { secondRow, null, 200L });

        // A new row copies the previous row's SET/AUTO; an untouched copied row
        // records no change and can be removed again.
        var addStepFromButton = viewType.GetMethod("AddStepFromButton", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var removeStep = viewType.GetMethod("RemoveStep", BindingFlags.Instance | BindingFlags.NonPublic)!;
        addStepFromButton.Invoke(view, null);
        Check(stepRows.Count == 3, "new_row_added");
        var addedRow = stepRows[2]!;
        var addedRowType = addedRow.GetType();
        var addedSets = (bool[])addedRowType.GetProperty("SetsByOrder")!.GetValue(addedRow)!;
        Check((bool)addedRowType.GetProperty("AutoOn")!.GetValue(addedRow)! && addedSets[2]
            && !addedSets[1] && !addedSets[3], "new_row_copies_previous_set_and_auto");
        selectStepTrigger.Invoke(view, new object?[] { addedRow, units[3], null });
        var withCopiedRow = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(withCopiedRow.Axis.Count == 3 && withCopiedRow.Axis[2].Auto == null
            && withCopiedRow.Axis[2].SetByUnit.Count == 0, "copied_row_writes_no_change");
        Check(withCopiedRow.Axis[2].RemainingSeconds == 69, "new_row_uses_previous_second_minus_one");
        removeStep.Invoke(view, new object?[] { addedRow });
        Check(stepRows.Count == 2, "copied_row_removed");

        var captured = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(captured.Units.SequenceEqual(units), "captures_five_units_in_order");
        Check(captured.Stars.Count == 5 && captured.Stars.All(star => star is >= 1 and <= 6), "captures_five_stars");
        Check(captured.SetByUnit.Count == 5
            && units.All(unitId => captured.SetByUnit.ContainsKey(unitId.ToString())), "captures_opening_sets");
        Check(captured.Axis.Count == 2 && captured.Axis[0].RemainingSeconds == 80
            && captured.Axis[1].RemainingSeconds == 70, "captures_axis_in_editor_order");
        Check(captured.Axis[0].UnitId == units[2], "captures_selected_ub_position");
        Check(captured.Axis[1].UnitId == PcrAxisRunner.DelayUnitId
            && captured.Axis[1].DelayMs == 200, "captures_delay_step");
        Check(captured.Axis[1].SetByUnit.TryGetValue(units[1].ToString(), out var secondSet) && secondSet,
            "captures_step_set_from_row");
        PcrAxisRunner.Validate(captured, catalog);

        // The first save needs a config; 新建配置 adopts the edited blank editor.
        var createConfig = viewType.GetMethod("CreateConfig", BindingFlags.Instance | BindingFlags.NonPublic)!;
        createConfig.Invoke(view, null);
        library = (PcrAxisLibrarySession?)viewType.GetProperty("Library",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view);
        Check(library is { Configs.Count: 1, ActiveId: not null },
            "new_config_becomes_active");
        Check(saveButtonField.IsEnabled, "new_config_enables_saving");
        startSceneSelector.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        Check(library.StartScene == PcrAxisRunner.StartSceneTraining,
            "start_scene_switch_saves_immediately");
        var activeId = library!.ActiveId!;
        var activePath = PcrAxisLibrarySession.ConfigPath(configDirectory, activeId);

        persist.Invoke(view, new object?[] { true });
        var saved = PcrAxisRunner.Read(activePath, out _);
        Check(saved.ConfirmedFor != null && saved.ConfirmedFor == PcrAxisRunner.Fingerprint(saved),
            "view_saves_confirmed_axis");
        Check(saved.Units.SequenceEqual(units) && saved.Stars.Count == 5, "saved_file_round_trips_team");
        Check(saved.Axis.Count == 2 && saved.Axis[0].RemainingSeconds == 80
            && saved.Axis[1].RemainingSeconds == 70, "saved_file_round_trips_axis_order");
        Check(saved.Axis[0].UnitId == units[2] && saved.Axis[0].Auto == null,
            "saved_file_round_trips_selected_position_and_auto");
        Check(saved.Axis[1].UnitId == PcrAxisRunner.DelayUnitId && saved.Axis[1].DelayMs == 200,
            "saved_file_round_trips_delay_step");
        PcrAxisRunner.RequireStartAllowed(activePath, repository);
        Check(true, "saved_view_config_allows_start");
        // CreateStartRequest resolves the repository like the production Owner; point
        // that one field at the checkout for this assertion and restore it afterwards.
        var repositoryField = typeof(PcrAlphaOwner).GetField("repository",
            BindingFlags.Static | BindingFlags.NonPublic);
        Check(repositoryField != null, "owner_repository_field_available");
        var previousRepository = (string?)repositoryField!.GetValue(null) ?? "";
        try
        {
            repositoryField.SetValue(null, repository);
            var startRequest = PcrAxisRunner.CreateStartRequest(configDirectory);
            Check((string?)startRequest["kind"] == PcrAxisRunner.Kind
                && (string?)startRequest["adapter"] == PcrAxisRunner.Adapter
                && (bool?)startRequest["execution_available"] == true
                && !startRequest.ContainsKey("blocked_reason")
                && (string?)startRequest["confirmed_for"] == saved.ConfirmedFor,
                "saved_view_builds_executable_request");
            Check((string?)startRequest["end_mode"] == PcrAxisRunner.EndModeFull,
                "saved_view_start_request_defaults_to_full_end_mode");
            Check((string?)startRequest["start_page"] == PcrAxisRunner.DefaultStartPage
                && (string?)startRequest["start_scene"] == PcrAxisRunner.StartSceneTraining,
                "saved_view_start_request_carries_the_manually_selected_scene");
            // 开始设置 saves immediately too; only the index changes, so the confirmed
            // document still allows Start and the request keeps the same axis.
            startPageSelector.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(startPageSelector.SelectedItem?.ToString() == "队伍编组页面"
                && PcrAxisLibrarySession.Load(configDirectory).StartPage == PcrAxisRunner.StartPageFormation
                && PcrAxisLibrarySession.Load(configDirectory).StartScene == PcrAxisRunner.StartSceneTraining,
                "start_page_switch_saves_immediately");
            Check(((string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
                    .GetValue(view)!).Contains("开始设置已保存", StringComparison.Ordinal),
                "start_settings_switch_reports_status");
            Check(startNote.Text == PcrAxisRunner.StartDescription(
                    PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneTraining)
                && startNote.Text.Contains("手动点“战斗开始”"),
                "start_note_follows_the_selection");
            startSceneSelector.SelectedIndex = 2;
            Dispatcher.UIThread.RunJobs();
            Check(startNote.Text == PcrAxisRunner.StartDescription(
                    PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal)
                && startNote.Text.Contains("程序自动点“战斗开始”")
                && startNote.Text.Contains("自动确认消耗挑战次数")
                && startNote.Text.Contains("返时刀填游戏内“使用延长时间”的总时长并从编队页开始")
                && startNote.Text.Contains("并确认返还时间")
                && !startNote.Text.Contains("返还确认由你手动点“战斗”")
                && startNote.Text.Contains("玛那") && !startNote.Text.Contains("必须填写")
                && !startNote.Text.Contains("默认") && !startNote.Text.Contains("留空")
                && !startNote.Text.Contains("程序内按") && !startNote.Text.Contains("90 秒")
                && !startNote.Text.Contains("1:30"),
                "formal_start_note_explains_auto_start_support_and_return_time");
            var battleSecondsBox = (TextBox)viewType
                .GetField("battleSecondsBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
            var battleSecondsLabel = (TextBlock)viewType
                .GetField("battleSecondsLabel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
            var battlePreviewNote = (TextBlock)viewType
                .GetField("battlePreviewNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
            var commitBattle = viewType.GetMethod("CommitBattleSeconds", BindingFlags.Instance | BindingFlags.NonPublic)!;
            Check(battleSecondsBox.IsVisible && battleSecondsBox.IsEnabled && battleSecondsLabel.IsVisible
                && battleSecondsLabel.Text == "返时" && battleSecondsBox.Watermark == "130"
                && battleSecondsBox.Text == "" && !battlePreviewNote.IsVisible
                && ReferenceEquals(battleSecondsBox.GetLogicalParent(), settingsLine)
                && settingsLine!.Children.IndexOf(startSceneSelector) < settingsLine.Children.IndexOf(battleSecondsBox)
                && settingsLine.Children.IndexOf(battleSecondsBox) < settingsLine.Children.IndexOf(endModeSelector),
                "formal_scene_shows_empty_return_field_beside_start_settings");
            startSceneSelector.SelectedIndex = 1;
            Dispatcher.UIThread.RunJobs();
            Check(startNote.Text == PcrAxisRunner.StartDescription(
                    PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanSimulation)
                && startNote.Text.Contains("自动点“模拟战开始”") && !startNote.Text.Contains("普通刀")
                && startNote.Text.Contains("返时刀填游戏内“使用延长时间”的总时长并从编队页开始")
                && startNote.Text.Contains("并直接进入战斗")
                && !startNote.Text.Contains("并确认返还时间")
                && !startNote.Text.Contains("返还确认由你手动点“战斗”")
                && startNote.Text.Contains("模拟战开始") && startNote.Text.Contains("支援")
                && startNote.Text.Contains("玛那") && !startNote.Text.Contains("必须填写")
                && !startNote.Text.Contains("默认") && !startNote.Text.Contains("留空")
                && !startNote.Text.Contains("程序内按") && !startNote.Text.Contains("90 秒")
                && !startNote.Text.Contains("1:30"),
                "simulation_note_explains_return_time_flow");
            Check(battleSecondsBox.IsVisible && battleSecondsBox.IsEnabled && battleSecondsLabel.IsVisible
                && battleSecondsBox.Text == "" && !battlePreviewNote.IsVisible,
                "simulation_shows_enabled_empty_return_field");
            // 返时 is optional: an empty field in a clan scene starts the standard
            // 90-second flow and never reports a "must fill" refusal.
            PcrAxisStartGuard DefaultSimulationGuard() => (PcrAxisStartGuard)(viewType
                .GetMethod("RequireStartGuard", BindingFlags.Instance | BindingFlags.NonPublic)!
                .Invoke(view, null) ?? throw new InvalidOperationException("axis_view_simulation_default_guard_missing"));
            var simulationDefaultGuard = DefaultSimulationGuard();
            Check(PcrAxisLibrarySession.Load(configDirectory).BattleSeconds == null
                && (int?)simulationDefaultGuard.Request["battle_seconds"] == 90
                && (string?)simulationDefaultGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
                && (string?)simulationDefaultGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
                && JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)simulationDefaultGuard.Request.DeepClone()),
                    simulationDefaultGuard.Request),
                "simulation_empty_return_field_starts_with_default_90");
            // Whitespace-only input is the same unfilled state: it is normalized to
            // empty, stored as null and still runs the default 90 seconds.
            battleSecondsBox.Text = "   ";
            Dispatcher.UIThread.RunJobs();
            commitBattle.Invoke(view, null);
            Dispatcher.UIThread.RunJobs();
            Check(battleSecondsBox.Text == "" && PcrAxisLibrarySession.Load(configDirectory).BattleSeconds == null
                && (int?)DefaultSimulationGuard().Request["battle_seconds"] == 90,
                "simulation_blank_return_input_is_unfilled_and_defaults_to_90");
            battleSecondsBox.Text = "130";
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(configDirectory).BattleSeconds == null,
                "simulation_typed_return_waits_for_commit");
            commitBattle.Invoke(view, null);
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(configDirectory).BattleSeconds == 90
                && battleSecondsBox.Text == "130" && battleSecondsBox.IsVisible
                && battlePreviewNote.IsVisible
                && battlePreviewNote.Text == "返时 1:30 → 整体前移 0 秒，可执行 2/2 步",
                "simulation_explicit_130_saved_as_return_mode_with_preview");
            Check(startPageSelector.SelectedItem?.ToString() == "队伍编组页面"
                && startSceneSelector.SelectedItem?.ToString() == "公会战模拟战"
                && PcrAxisLibrarySession.Load(configDirectory).StartPage == PcrAxisRunner.StartPageFormation
                && PcrAxisLibrarySession.Load(configDirectory).StartScene == PcrAxisRunner.StartSceneClanSimulation,
                "start_scene_switch_saves_immediately");
            Check((bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                    .GetValue(view)!, "start_settings_switch_keeps_confirmed_plan");
            var startSettingsRequest = PcrAxisRunner.CreateStartRequest(configDirectory);
            Check((string?)startSettingsRequest["start_page"] == PcrAxisRunner.StartPageFormation
                && (string?)startSettingsRequest["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
                && (int?)startSettingsRequest["battle_seconds"] == 90
                && (string?)startSettingsRequest["confirmed_for"] == saved.ConfirmedFor
                && JToken.DeepEquals(startSettingsRequest["axis"], startRequest["axis"]),
                "start_settings_switch_changes_only_the_start_settings");
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest(startSettingsRequest), startSettingsRequest),
                "start_settings_request_round_trips");
            startPageSelector.SelectedIndex = 1;
            Dispatcher.UIThread.RunJobs();
            startSceneSelector.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(configDirectory).StartPage == PcrAxisRunner.DefaultStartPage
                && PcrAxisLibrarySession.Load(configDirectory).StartScene == PcrAxisRunner.StartSceneTraining,
                "start_settings_switch_back_to_boss_detail_and_training");
            Check(PcrAxisLibrarySession.Load(configDirectory).BattleSeconds == 90
                && !battleSecondsBox.IsVisible && !battleSecondsBox.IsEnabled
                && battleSecondsBox.Text == "" && !battlePreviewNote.IsVisible,
                "training_hides_return_field_even_with_stored_value");
            // 结束设置 saves immediately; only the index changes, so the confirmed
            // document still allows Start and the request keeps the same axis.
            endModeSelector.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(endModeSelector.SelectedItem?.ToString() == "01暂停"
                && PcrAxisLibrarySession.Load(configDirectory).EndMode == PcrAxisRunner.EndModePause01,
                "end_mode_switch_saves_immediately");
            Check(((string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
                    .GetValue(view)!).Contains("结束设置已保存", StringComparison.Ordinal),
                "end_mode_switch_reports_status");
            Check(endModeNoteText.Text == PcrAxisRunner.EndModeDescription(PcrAxisRunner.EndModePause01),
                "end_mode_note_follows_the_selection");
            Check((bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                    .GetValue(view)!, "end_mode_switch_keeps_confirmed_plan");
            var pauseRequest = PcrAxisRunner.CreateStartRequest(configDirectory);
            Check((string?)pauseRequest["end_mode"] == PcrAxisRunner.EndModePause01
                && (string?)pauseRequest["confirmed_for"] == saved.ConfirmedFor
                && (int?)pauseRequest["battle_seconds"] == 90
                && (string?)pauseRequest["start_scene"] == PcrAxisRunner.StartSceneTraining
                && JToken.DeepEquals(pauseRequest["axis"], startRequest["axis"]),
                "end_mode_switch_changes_only_the_ending");
            endModeSelector.SelectedIndex = 1;
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(configDirectory).EndMode == PcrAxisRunner.EndModeResult,
                "end_mode_switch_saves_result");
            endModeSelector.SelectedIndex = 2;
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(configDirectory).EndMode == PcrAxisRunner.EndModeFull,
                "end_mode_switch_returns_to_full");
        }
        finally { repositoryField.SetValue(null, previousRepository); }

        // Replacing the character in a position a step uses clears that step's actor
        // (a stale unit id is never kept); picking it again restores the row.
        select.Invoke(view, new object?[] { 2, catalog.Units[5].UnitId });
        Check(firstRowType.GetProperty("UnitId")!.GetValue(firstRow) == null,
            "team_change_clears_missing_actor");
        Check(axisTable.RowDefinitions.Count == 5 && stepRows.Count == 2, "team_change_keeps_table_rows");
        select.Invoke(view, new object?[] { 2, units[2] });
        selectStepTrigger.Invoke(view, new object?[] { firstRow, units[2], null });
        persist.Invoke(view, new object?[] { false });
        Check(PcrAxisRunner.Read(activePath, out _).ConfirmedFor == null, "draft_save_clears_confirmation");
        RejectConfig(() => PcrAxisRunner.RequireStartAllowed(activePath, repository),
            "draft_view_config_requires_confirmation");

        // Picking sorts the team by normal-attack distance: the smallest distance
        // is ①号位 (front, right-most card); clicking a picked character removes it.
        var pickRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-pick", Guid.NewGuid().ToString("N"));
        var pickConfig = Path.Combine(pickRoot, "config");
        var pickView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(pickConfig), pickConfig });
        var pickCatalog = (PcrAxisCatalog?)viewType.GetProperty("Catalog",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(pickView);
        var toggle = viewType.GetMethod("ToggleCandidate", BindingFlags.Instance | BindingFlags.NonPublic)!;
        int[] ByPosition(IEnumerable<PcrAxisUnit> source) => (pickCatalog!.HasUnitFacts
                ? source.OrderBy(unit => unit.SearchAreaWidth > 0 ? unit.SearchAreaWidth : int.MaxValue)
                    .ThenBy(unit => unit.UnitId)
                : source)
            .Select(unit => unit.UnitId).ToArray();
        var picks = pickCatalog!.Units.Skip(30).Take(3).ToArray();
        foreach (var pick in picks) toggle.Invoke(pickView, new object?[] { pick });
        var pickedDocument = (PcrAxisDocument)capture.Invoke(pickView, null)!;
        Check(pickedDocument.Units.SequenceEqual(ByPosition(picks)), "picks_sort_by_normal_attack_distance");
        toggle.Invoke(pickView, new object?[] { picks[1] });
        var afterRemove = (PcrAxisDocument)capture.Invoke(pickView, null)!;
        Check(afterRemove.Units.SequenceEqual(ByPosition(picks.Where(pick => pick != picks[1]))),
            "removing_pick_keeps_distance_order");

        // Real axes can fire several ordered actions on the same remaining second
        // (UB -> SET/AUTO change -> next UB). Equal seconds are valid and the row order
        // is the execution order; sorting must keep same-second rows in place.
        add.Invoke(view, new object?[] { new PcrAxisStep
        {
            RemainingSeconds = 70, UnitId = units[3], Action = PcrAxisRunner.UbAction
        } });
        var sameSecond = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(sameSecond.Axis.Count == 3 && sameSecond.Axis[1].RemainingSeconds == 70
            && sameSecond.Axis[2].RemainingSeconds == 70, "capture_allows_same_second_rows");
        Check(sameSecond.Axis[1].UnitId == PcrAxisRunner.DelayUnitId && sameSecond.Axis[2].UnitId == units[3],
            "same_second_rows_keep_execution_order");
        PcrAxisRunner.Validate(sameSecond, catalog);
        var sortSteps = viewType.GetMethod("SortSteps", BindingFlags.Instance | BindingFlags.NonPublic)!;
        sortSteps.Invoke(view, null);
        var sorted = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(sorted.Axis.Count == 3 && sorted.Axis[0].RemainingSeconds == 80
            && sorted.Axis[1].UnitId == PcrAxisRunner.DelayUnitId && sorted.Axis[2].UnitId == units[3],
            "sort_is_stable_for_same_second_rows");
        persist.Invoke(view, new object?[] { true });

        // Render the page from the saved confirmed axis for a manual layout review;
        // opening a fresh view also proves that loading keeps the confirmation (a
        // queued text-change notification from Display must not mark it modified).
        var theme = Application.Current!.Styles.OfType<SukiUI.SukiTheme>().FirstOrDefault();
        if (theme != null) theme.ThemeColor = SukiUI.Enums.SukiColor.Blue;
        var page = (UserControl)constructor.Invoke(new object?[] { repository, statePath, configDirectory });
        page.Background = Avalonia.Media.Brushes.White;
        var host = new Window
        {
            Content = page, Width = 1180, Height = 1500,
            ShowInTaskbar = false, ShowActivated = false, Opacity = 0
        };
        host.Show();
        try
        {
            Dispatcher.UIThread.RunJobs();
            page.Measure(new Size(1180, 1500));
            page.Arrange(new Rect(0, 0, 1180, 1500));
            page.UpdateLayout();
            Dispatcher.UIThread.RunJobs();
            using var bitmap = new RenderTargetBitmap(new PixelSize(1180, 1500), new Vector(96, 96));
            bitmap.Render(page);
            bitmap.Save(Path.Combine(root, "axis-view.png"));
        }
        finally { host.Close(); }
        Check(File.Exists(Path.Combine(root, "axis-view.png")), "table_page_renders_to_image");
        Check(((string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
                .GetValue(page)!).StartsWith("已载入", StringComparison.Ordinal),
            "fresh_page_load_does_not_mark_modified");
        Check((bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(page)!,
            "fresh_page_load_keeps_confirmed_axis");

        // Multi-config bar: create/rename/select/delete. Leaving edited content asks
        // before switching (confirm-save, drop, or cancel), and deleting the last
        // config returns the page to the empty state.
        var multiRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-multi", Guid.NewGuid().ToString("N"));
        var multiConfig = Path.Combine(multiRoot, "config");
        var multiView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(multiConfig), multiConfig });
        PcrAxisLibrarySession? LibraryOf(object target) => (PcrAxisLibrarySession?)viewType
            .GetProperty("Library", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(target);
        ComboBox SelectorOf(object target) => (ComboBox)viewType
            .GetField("configSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(target)!;
        Grid OverlayOf(object target) => (Grid)viewType
            .GetField("dialogOverlay", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(target)!;
        Button? OverlayButtonOf(object target, string label) => OverlayOf(target)
            .GetLogicalDescendants().OfType<Button>().FirstOrDefault(button => (button.Content as string) == label);
        string[] OverlayTextsOf(object target) => OverlayOf(target)
            .GetLogicalDescendants().OfType<TextBlock>().Select(text => text.Text ?? "").ToArray();
        void ClickInDialog(object target, string label)
        {
            (OverlayButtonOf(target, label)
                ?? throw new InvalidOperationException("axis_view_missing_dialog_button_" + label))
                .RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Dispatcher.UIThread.RunJobs();
        }
        var renameConfig = viewType.GetMethod("RenameConfig", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var switchConfig = viewType.GetMethod("SwitchConfig", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var deleteConfig = viewType.GetMethod("DeleteConfig", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var multiSave = (Button)viewType
            .GetField("saveButton", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(multiView)!;
        Check(LibraryOf(multiView) is { Configs.Count: 0, ActiveId: null } && !multiSave.IsEnabled,
            "multi_view_starts_without_config");
        createConfig.Invoke(multiView, null);
        var multiLibrary = LibraryOf(multiView)!;
        Check(multiLibrary.Configs.Count == 1 && multiLibrary.ActiveId != null
            && SelectorOf(multiView).SelectedIndex == 0 && multiSave.IsEnabled,
            "multi_create_config_selects_new_entry");
        for (var index = 0; index < 5; index++) select.Invoke(multiView, new object?[] { index, units[index] });
        add.Invoke(multiView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(multiView, new object?[] { true });
        var multiFirstId = LibraryOf(multiView)!.ActiveId!;
        var multiFirstPath = PcrAxisLibrarySession.ConfigPath(multiConfig, multiFirstId);
        Check(PcrAxisRunner.Read(multiFirstPath, out _).ConfirmedFor != null,
            "multi_first_config_saves_confirmed");
        renameConfig.Invoke(multiView, new object?[] { "我的轴" });
        Check(LibraryOf(multiView)!.ActiveName == "我的轴", "multi_rename_updates_active_name");
        Check(((IEnumerable<object>)SelectorOf(multiView).ItemsSource!).Select(item => item.ToString())
            .Contains("我的轴"), "multi_rename_updates_selector");
        // The page-level ending is saved immediately and kept across configs.
        var multiEndMode = (ComboBox)viewType
            .GetField("endModeSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(multiView)!;
        Check(multiEndMode.SelectedIndex == 2, "multi_end_mode_starts_full");
        multiEndMode.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check(multiEndMode.SelectedItem?.ToString() == "结算页"
            && LibraryOf(multiView)!.EndMode == PcrAxisRunner.EndModeResult
            && PcrAxisLibrarySession.Load(multiConfig).EndMode == PcrAxisRunner.EndModeResult,
            "multi_end_mode_switch_persists");
        // The starting settings are page-level too and survive creating a new config.
        var multiStartPage = (ComboBox)viewType
            .GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(multiView)!;
        var multiStartScene = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(multiView)!;
        Check(multiStartPage.SelectedItem?.ToString() == "魔物详情页面"
            && multiStartScene.SelectedItem == null
            && multiStartScene.PlaceholderText == "请选择场景",
            "multi_start_settings_start_at_unselected_scene");
        multiStartPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        multiStartScene.SelectedIndex = 3;
        Dispatcher.UIThread.RunJobs();
        Check(multiStartPage.SelectedItem?.ToString() == "队伍编组页面"
            && multiStartScene.SelectedItem?.ToString() == "大家的训练场"
            && LibraryOf(multiView)!.StartPage == PcrAxisRunner.StartPageFormation
            && LibraryOf(multiView)!.StartScene == PcrAxisRunner.StartSceneTrainingGround
            && PcrAxisLibrarySession.Load(multiConfig).StartPage == PcrAxisRunner.StartPageFormation
            && PcrAxisLibrarySession.Load(multiConfig).StartScene == PcrAxisRunner.StartSceneTrainingGround,
            "multi_start_settings_switch_persists");
        createConfig.Invoke(multiView, null);
        var multiSecondId = LibraryOf(multiView)!.ActiveId!;
        Check(multiSecondId != multiFirstId && LibraryOf(multiView)!.Configs.Count == 2,
            "multi_new_config_adds_entry");
        Check(LibraryOf(multiView)!.EndMode == PcrAxisRunner.EndModeResult,
            "multi_create_config_keeps_end_mode");
        Check(LibraryOf(multiView)!.StartPage == PcrAxisRunner.StartPageFormation
            && LibraryOf(multiView)!.StartScene == PcrAxisRunner.StartSceneTrainingGround,
            "multi_create_config_keeps_start_settings");
        Check(((PcrAxisDocument)capture.Invoke(multiView, null)!).Units.Count == 0,
            "multi_new_config_starts_empty");
        // A fresh page loads the saved ending, and 还原 re-syncs the selector after
        // another window changed the index.
        var endModePage = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(multiConfig), multiConfig });
        Check(((ComboBox)viewType.GetField("endModeSelector", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(endModePage)!).SelectedItem?.ToString() == "结算页",
            "fresh_view_loads_saved_end_mode");
        Check(((ComboBox)viewType.GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(endModePage)!).SelectedItem?.ToString() == "队伍编组页面"
            && ((ComboBox)viewType.GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(endModePage)!).SelectedItem?.ToString() == "大家的训练场",
            "fresh_view_loads_saved_start_settings");
        PcrAxisLibrarySession.Load(multiConfig).SetEndMode(PcrAxisRunner.EndModeFull);
        var reload = viewType.GetMethod("Reload", BindingFlags.Instance | BindingFlags.NonPublic)!;
        reload.Invoke(multiView, null);
        Check(multiEndMode.SelectedItem?.ToString() == "全流程"
            && LibraryOf(multiView)!.EndMode == PcrAxisRunner.EndModeFull,
            "reload_refreshes_end_mode_selector");
        Check(multiStartPage.SelectedItem?.ToString() == "队伍编组页面"
            && multiStartScene.SelectedItem?.ToString() == "大家的训练场",
            "reload_refreshes_start_settings_selectors");
        switchConfig.Invoke(multiView, new object?[] { multiFirstId });
        Check(LibraryOf(multiView)!.ActiveId == multiFirstId,
            "multi_switch_restores_active_config");
        Check(((PcrAxisDocument)capture.Invoke(multiView, null)!).Axis.Count == 1,
            "multi_switch_loads_saved_axis");
        // Leaving a config with unsaved edits asks first: confirm-save and continue,
        // drop the edit and continue, or cancel and stay.
        toggleOpeningAuto.Invoke(multiView, null);
        Check(!((PcrAxisDocument)capture.Invoke(multiView, null)!).Auto, "multi_dirty_edit_captured");
        object ConfigItem(string id) => ((IEnumerable<object>)SelectorOf(multiView).ItemsSource!)
            .Single(item => (string)item.GetType().GetProperty("Value")!.GetValue(item)! == id);
        SelectorOf(multiView).SelectedItem = ConfigItem(multiSecondId);
        Dispatcher.UIThread.RunJobs();
        Check(OverlayOf(multiView).IsVisible
            && OverlayButtonOf(multiView, "核对保存并继续") != null
            && OverlayButtonOf(multiView, "不保存并继续") != null
            && OverlayButtonOf(multiView, "取消") != null
            && OverlayTextsOf(multiView).Any(text => text.Contains("未保存的修改", StringComparison.Ordinal)),
            "dirty_switch_asks_before_leaving");
        Check(LibraryOf(multiView)!.ActiveId == multiFirstId, "dirty_switch_waits_for_the_answer");
        ClickInDialog(multiView, "取消");
        Check(!OverlayOf(multiView).IsVisible && LibraryOf(multiView)!.ActiveId == multiFirstId
            && SelectorOf(multiView).SelectedIndex == 0,
            "dirty_switch_cancel_keeps_active_config");
        Check(!((PcrAxisDocument)capture.Invoke(multiView, null)!).Auto, "dirty_switch_cancel_keeps_edit");
        // Dropping the edit leaves the confirmed file untouched and it reloads later.
        SelectorOf(multiView).SelectedItem = ConfigItem(multiSecondId);
        Dispatcher.UIThread.RunJobs();
        ClickInDialog(multiView, "不保存并继续");
        Check(LibraryOf(multiView)!.ActiveId == multiSecondId, "dirty_switch_discard_changes_config");
        Check(PcrAxisRunner.Read(multiFirstPath, out _).ConfirmedFor != null,
            "dirty_switch_discard_keeps_saved_confirmation");
        SelectorOf(multiView).SelectedItem = ConfigItem(multiFirstId);
        Check(LibraryOf(multiView)!.ActiveId == multiFirstId
            && ((PcrAxisDocument)capture.Invoke(multiView, null)!).Auto,
            "dirty_switch_discard_reloads_saved_axis");
        // Confirming saves the edit before the switch.
        toggleOpeningAuto.Invoke(multiView, null);
        SelectorOf(multiView).SelectedItem = ConfigItem(multiSecondId);
        Dispatcher.UIThread.RunJobs();
        ClickInDialog(multiView, "核对保存并继续");
        Check(LibraryOf(multiView)!.ActiveId == multiSecondId, "dirty_switch_save_changes_config");
        var savedAfterPrompt = PcrAxisRunner.Read(multiFirstPath, out _);
        Check(savedAfterPrompt.ConfirmedFor != null && !savedAfterPrompt.Auto,
            "dirty_switch_save_confirms_edit");
        // A save that cannot pass 核对 keeps the question open and the config unchanged.
        toggleOpeningAuto.Invoke(multiView, null);
        SelectorOf(multiView).SelectedItem = ConfigItem(multiFirstId);
        Dispatcher.UIThread.RunJobs();
        ClickInDialog(multiView, "核对保存并继续");
        Check(OverlayOf(multiView).IsVisible && LibraryOf(multiView)!.ActiveId == multiSecondId
            && OverlayTextsOf(multiView).Any(text => text.Contains("不能保存", StringComparison.Ordinal)),
            "dirty_switch_failed_save_stays_on_current_config");
        ClickInDialog(multiView, "不保存并继续");
        Check(LibraryOf(multiView)!.ActiveId == multiFirstId, "dirty_switch_discard_after_failed_save");
        deleteConfig.Invoke(multiView, null);
        Check(LibraryOf(multiView)!.Configs.Count == 1 && LibraryOf(multiView)!.ActiveId == multiSecondId,
            "multi_delete_selects_remaining_config");
        deleteConfig.Invoke(multiView, null);
        Check(LibraryOf(multiView) is { Configs.Count: 0, ActiveId: null } && !multiSave.IsEnabled,
            "multi_delete_last_returns_to_empty_state");

        // A damaged active document must not hide the still-valid config list: the
        // page keeps the selector usable and switching to another config recovers.
        var brokenRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-broken", Guid.NewGuid().ToString("N"));
        var brokenConfig = Path.Combine(brokenRoot, "config");
        var brokenView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(brokenConfig), brokenConfig });
        createConfig.Invoke(brokenView, null);
        var brokenFirstId = LibraryOf(brokenView)!.ActiveId!;
        createConfig.Invoke(brokenView, null);
        var brokenSecondId = LibraryOf(brokenView)!.ActiveId!;
        File.WriteAllText(PcrAxisLibrarySession.ConfigPath(brokenConfig, brokenSecondId), "{broken", new UTF8Encoding(false));
        var brokenFresh = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(brokenConfig), brokenConfig });
        var brokenLibrary = LibraryOf(brokenFresh)!;
        Check(brokenLibrary.Configs.Count == 2 && brokenLibrary.ActiveId == brokenSecondId,
            "broken_active_document_keeps_config_list");
        Check(SelectorOf(brokenFresh).ItemsSource is IEnumerable<object> brokenItems && brokenItems.Count() == 2,
            "broken_active_document_keeps_selector_items");
        Check(!((Button)viewType.GetField("saveButton", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(brokenFresh)!).IsEnabled,
            "broken_active_document_disables_saving");
        Check(((string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
                .GetValue(brokenFresh)!).Contains("当前配置载入失败", StringComparison.Ordinal),
            "broken_active_document_reports_failure");
        switchConfig.Invoke(brokenFresh, new object?[] { brokenFirstId });
        Check(LibraryOf(brokenFresh)!.ActiveId == brokenFirstId
            && ((Button)viewType.GetField("saveButton", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(brokenFresh)!).IsEnabled,
            "broken_active_document_recovers_by_switching");

        // 剩余秒数：固定宽输入框、无加减箭头；显示时钟写法，数据仍按倒计时保存。
        // 1～60 原样；61～89 显示为 101～129（1:01～1:29，例如 76 显示 116）；
        // 输入 101～129 自动换回 61～89；其它超过 89 的输入压回上限 89（显示 129），
        // 非法文本在提交时回退到上一个有效值。
        var secondsBox = (TextBox)firstRowType.GetProperty("Seconds")!.GetValue(firstRow)!;
        var readSeconds = viewType.GetMethod("ReadSeconds", BindingFlags.Static | BindingFlags.NonPublic)!;
        int StoredSeconds() => (int)readSeconds.Invoke(null, new object?[] { firstRow })!;
        void SetSeconds(string text, bool commit = false)
        {
            secondsBox.Text = text;
            Dispatcher.UIThread.RunJobs();
            if (commit)
            {
                normalizeSeconds.Invoke(view, new object?[] { firstRow });
                Dispatcher.UIThread.RunJobs();
            }
        }
        Check(secondsBox.Width == 72 && secondsBox.Height == 32
            && secondsBox.TextAlignment == Avalonia.Media.TextAlignment.Center,
            "seconds_fixed_width_two_digit_box");
        var secondsTip = ToolTip.GetTip(secondsBox) as string;
        Check(secondsTip != null && secondsTip.Split('\n').Length == 5 && !secondsTip.Contains('；')
            && secondsTip.Contains("101～129", StringComparison.Ordinal)
            && secondsTip.Contains("保存为倒计时 0～89", StringComparison.Ordinal)
            && secondsTip.Contains("显示 125", StringComparison.Ordinal),
            "seconds_tooltip_breaks_into_short_lines");
        Check(secondsBox.Text == "120" && StoredSeconds() == 80,
            "seconds_high_value_displays_clock_1_20_for_80");
        SetSeconds("61");
        Check(secondsBox.Text == "101" && StoredSeconds() == 61,
            "seconds_61_auto_converts_to_clock_101");
        SetSeconds("89");
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_89_auto_converts_to_clock_129");
        SetSeconds("76");
        Check(secondsBox.Text == "116" && StoredSeconds() == 76,
            "seconds_countdown_76_normalizes_to_clock_116");
        SetSeconds("116");
        Check(secondsBox.Text == "116" && StoredSeconds() == 76,
            "seconds_clock_116_normalizes_to_76");
        SetSeconds("120");
        Check(secondsBox.Text == "120" && StoredSeconds() == 80,
            "seconds_clock_120_normalizes_to_80");
        SetSeconds("101");
        Check(secondsBox.Text == "101" && StoredSeconds() == 61,
            "seconds_clock_101_normalizes_to_61");
        SetSeconds("129");
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_clock_129_normalizes_to_89");
        SetSeconds("85");
        Check(secondsBox.Text == "125" && StoredSeconds() == 85,
            "seconds_max_executable_85_displays_as_125");
        SetSeconds("60");
        Check(secondsBox.Text == "60" && StoredSeconds() == 60,
            "seconds_1_to_60_stays_unchanged");
        SetSeconds("90");
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_90_is_not_saveable_and_clamps_to_89");
        SetSeconds("100");
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_100_is_not_saveable_and_clamps_to_89");
        SetSeconds("130");
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_typing_beyond_max_clamps_to_upper_bound");
        SetSeconds("abc", commit: true);
        Check(secondsBox.Text == "129" && StoredSeconds() == 89,
            "seconds_invalid_text_falls_back_to_valid_value");
        SetSeconds("0");
        Check(secondsBox.Text == "0" && StoredSeconds() == 0,
            "seconds_zero_stays_unchanged");
        SetSeconds("-1");
        Check(secondsBox.Text == "0" && StoredSeconds() == 0,
            "seconds_negative_clamps_to_zero");

        // P1: an inline rename/delete confirm names one specific config. Switching the
        // active config through the real config dropdown while the panel is open must
        // close the panel, and confirming must still act on the config the panel named -
        // never on the config now displayed (the old bug deleted/renamed the switched-to
        // config while its panel still said the previous config's name).
        var panelRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-panels", Guid.NewGuid().ToString("N"));
        var panelConfig = Path.Combine(panelRoot, "config");
        var panelView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(panelConfig), panelConfig });
        PcrAxisLibrarySession? PanelLibrary() => LibraryOf(panelView);
        ComboBox PanelSelector() => SelectorOf(panelView);
        object PanelConfigItem(string id) => ((IEnumerable<object>)PanelSelector().ItemsSource!)
            .Single(item => (string)item.GetType().GetProperty("Value")!.GetValue(item)! == id);
        var panelRenamePanel = (StackPanel)viewType
            .GetField("renamePanel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        var panelDeletePanel = (StackPanel)viewType
            .GetField("deletePanel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        var panelRenameBox = (TextBox)viewType
            .GetField("renameBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        var panelDeleteText = (TextBlock)viewType
            .GetField("deleteConfirmText", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        var panelRenameButton = (Button)viewType
            .GetField("renameConfigButton", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        var panelDeleteButton = (Button)viewType
            .GetField("deleteConfigButton", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(panelView)!;
        Button PanelButton(StackPanel panel, string label) => panel.Children.OfType<Button>()
            .Single(button => (button.Content as string) == label);
        void Click(Button button)
        {
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Dispatcher.UIThread.RunJobs();
        }
        void SelectConfig(string id)
        {
            PanelSelector().SelectedItem = PanelConfigItem(id);
            Dispatcher.UIThread.RunJobs();
        }
        createConfig.Invoke(panelView, null);
        var panelFirstId = PanelLibrary()!.ActiveId!;
        var panelFirstName = PanelLibrary()!.ActiveName!;
        for (var index = 0; index < 5; index++) select.Invoke(panelView, new object?[] { index, units[index] });
        add.Invoke(panelView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(panelView, new object?[] { true });
        createConfig.Invoke(panelView, null);
        var panelSecondId = PanelLibrary()!.ActiveId!;
        var panelSecondName = PanelLibrary()!.ActiveName!;
        Check(panelSecondId != panelFirstId && PanelLibrary()!.Configs.Count == 2,
            "panel_fixture_has_two_configs");
        // The config bar dropdown is the real switch path; both configs are clean, so the
        // switch happens without the unsaved-edit prompt.
        SelectConfig(panelFirstId);
        Check(PanelLibrary()!.ActiveId == panelFirstId, "panel_fixture_switched_to_first");
        // Rename: open for A through the real button, switch the dropdown to B, then the
        // (now closed) confirm must still rename A.
        Click(panelRenameButton);
        Check(panelRenamePanel.IsVisible && !panelDeletePanel.IsVisible
            && panelRenameBox.Text == panelFirstName, "rename_panel_opens_for_the_active_config");
        SelectConfig(panelSecondId);
        Check(!panelRenamePanel.IsVisible && !panelDeletePanel.IsVisible,
            "rename_panel_closes_on_config_switch");
        Check(PanelLibrary()!.ActiveId == panelSecondId, "rename_panel_switch_moves_active_config");
        panelRenameBox.Text = "改名后的A";
        Click(PanelButton(panelRenamePanel, "确定重命名"));
        Check(!panelRenamePanel.IsVisible, "rename_confirm_hides_the_panel");
        Check(PanelLibrary()!.ActiveId == panelSecondId, "rename_confirm_keeps_switched_config_active");
        Check(PanelLibrary()!.Configs.Single(config => config.Id == panelFirstId).Name == "改名后的A"
            && PanelLibrary()!.Configs.Single(config => config.Id == panelSecondId).Name == panelSecondName,
            "rename_confirm_renames_the_recorded_config_only");
        // Delete: open for A through the real button, switch to B, then the stale confirm
        // must delete A (the config the panel named) and keep B's file.
        SelectConfig(panelFirstId);
        Click(panelDeleteButton);
        Check(panelDeletePanel.IsVisible && !panelRenamePanel.IsVisible
            && panelDeleteText.Text.Contains("改名后的A", StringComparison.Ordinal),
            "delete_panel_opens_for_the_active_config");
        SelectConfig(panelSecondId);
        Check(!panelDeletePanel.IsVisible && PanelLibrary()!.Configs.Count == 2,
            "delete_panel_closes_on_config_switch");
        Click(PanelButton(panelDeletePanel, "确认删除"));
        Check(!File.Exists(PcrAxisLibrarySession.ConfigPath(panelConfig, panelFirstId)),
            "delete_confirm_removes_the_recorded_config_file");
        Check(File.Exists(PcrAxisLibrarySession.ConfigPath(panelConfig, panelSecondId)),
            "delete_confirm_keeps_the_switched_config_file");
        Check(PanelLibrary()!.ActiveId == panelSecondId && PanelLibrary()!.Configs.Count == 1
            && PanelLibrary()!.Configs[0].Id == panelSecondId,
            "delete_confirm_keeps_the_switched_config_active");
        Check(!panelDeletePanel.IsVisible, "delete_confirm_hides_the_panel");
        // Re-opening after a switch always names the config that is active now, so the
        // normal UI path cannot show text from one config while acting on another.
        Click(panelDeleteButton);
        Check(panelDeleteText.Text.Contains(panelSecondName, StringComparison.Ordinal)
            && !panelDeleteText.Text.Contains("改名后的A", StringComparison.Ordinal),
            "delete_panel_reopens_named_for_the_current_config");
        Click(PanelButton(panelDeletePanel, "取消"));
        Check(!panelDeletePanel.IsVisible, "delete_cancel_closes_the_panel");

        // P2: Start must run the axis the page shows. The guard refuses a dirty page, an
        // unconfirmed config, a library active switched in another window and a document
        // edited in another window; a clean confirmed config passes with its id/name.
        var guardRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-guard", Guid.NewGuid().ToString("N"));
        var guardConfig = Path.Combine(guardRoot, "config");
        var guardView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(guardConfig), guardConfig });
        var requireGuard = viewType.GetMethod("RequireStartGuard", BindingFlags.Instance | BindingFlags.NonPublic)!;
        PcrAxisStartGuard Guard() => (PcrAxisStartGuard)(requireGuard.Invoke(guardView, null)
            ?? throw new InvalidOperationException("axis_view_guard_missing"));
        void RejectGuard(string expected, string name)
        {
            try { requireGuard.Invoke(guardView, null); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message.Contains(expected, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_guard_expected_" + name);
        }
        RejectGuard("还没有可执行的配置", "empty_axis_library");
        createConfig.Invoke(guardView, null);
        var guardId = LibraryOf(guardView)!.ActiveId!;
        // A freshly created config is clean but not confirmed yet.
        RejectGuard("尚未核对保存", "draft_axis_config");
        for (var index = 0; index < 5; index++) select.Invoke(guardView, new object?[] { index, units[index] });
        add.Invoke(guardView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(guardView, new object?[] { true });
        RejectGuard("尚未选择开始场景", "unselected_scene_blocks_start");
        var guardSceneSelector = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(guardView)!;
        guardSceneSelector.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        Check(Guard().ConfigId == guardId && Guard().ConfigName == LibraryOf(guardView)!.ActiveName,
            "guard_allows_the_clean_confirmed_config");
        // A dirty page would make Start run the previous save: refuse, then 还原 passes.
        toggleOpeningAuto.Invoke(guardView, null);
        RejectGuard("未保存的修改", "dirty_axis_page");
        reload.Invoke(guardView, null);
        Check(Guard().ConfigId == guardId, "guard_allows_after_revert");
        // The page-level settings are independent of the document fingerprint.
        // A second window must not silently turn a simulation into a formal run,
        // change the game page, or replace the requested 01 pause with a full run.
        var settingsWriter = PcrAxisLibrarySession.Load(guardConfig);
        settingsWriter.SetStartSettings(PcrAxisRunner.StartPageBossDetail, PcrAxisRunner.StartSceneClanSimulation);
        settingsWriter.SetEndMode(PcrAxisRunner.EndModePause01);
        reload.Invoke(guardView, null);
        // Unfilled 返时 is allowed: a simulation with no stored value builds the
        // standard 90-second request from the boss detail page without any refusal.
        var defaultSimulationReviewed = Guard();
        Check((int?)defaultSimulationReviewed.Request["battle_seconds"] == 90
            && (string?)defaultSimulationReviewed.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (string?)defaultSimulationReviewed.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)defaultSimulationReviewed.Request["end_mode"] == PcrAxisRunner.EndModePause01
            && settingsWriter.BattleSeconds == null,
            "simulation_without_battle_seconds_is_allowed_and_defaults_to_90");
        settingsWriter.SetBattleSeconds(90);
        reload.Invoke(guardView, null);
        RejectGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "simulation_explicit_130_boss_detail_rejected");
        settingsWriter.ClearBattleSeconds();
        reload.Invoke(guardView, null);
        var reviewed = Guard();
        settingsWriter.SetStartSettings(PcrAxisRunner.StartPageBossDetail, PcrAxisRunner.StartSceneClanFormal);
        RejectGuard("设置已变化", "refuses_external_scene_change");
        settingsWriter.ClearBattleSeconds();
        reload.Invoke(guardView, null);
        // A formal run with no 返时 also defaults to 90 and keeps the standard flow.
        var clearedFormalReviewed = Guard();
        Check((int?)clearedFormalReviewed.Request["battle_seconds"] == 90
            && (string?)clearedFormalReviewed.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
            && (string?)clearedFormalReviewed.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)clearedFormalReviewed.Request["end_mode"] == PcrAxisRunner.EndModePause01,
            "formal_without_battle_seconds_is_allowed_and_defaults_to_90");
        settingsWriter.SetBattleSeconds(90);
        reload.Invoke(guardView, null);
        RejectGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "formal_explicit_130_boss_detail_rejected");
        settingsWriter.ClearBattleSeconds();
        reload.Invoke(guardView, null);
        Check((int?)Guard().Request["battle_seconds"] == 90
            && (bool?)Guard().Request["return_mode"] == false
            && (string?)Guard().Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)Guard().Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal,
            "formal_ordinary_unfilled_knife_allows_boss_detail_with_90");
        settingsWriter.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
        RejectGuard("设置已变化", "refuses_external_start_page_change");
        reload.Invoke(guardView, null);
        settingsWriter.SetBattleSeconds(70);
        RejectGuard("设置已变化", "refuses_external_battle_seconds_change");
        reload.Invoke(guardView, null);
        settingsWriter.SetEndMode(PcrAxisRunner.EndModeFull);
        RejectGuard("设置已变化", "refuses_external_end_mode_change");
        reload.Invoke(guardView, null);
        var changedSettings = Guard();
        Check(reviewed.ConfigId == guardId && changedSettings.ConfigId == guardId
            && (string?)reviewed.Request["confirmed_for"] == (string?)changedSettings.Request["confirmed_for"]
            && (string?)reviewed.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)reviewed.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (int?)reviewed.Request["battle_seconds"] == 90
            && (string?)reviewed.Request["end_mode"] == PcrAxisRunner.EndModePause01
            && (string?)changedSettings.Request["start_page"] == PcrAxisRunner.StartPageFormation
            && (string?)changedSettings.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
            && (int?)changedSettings.Request["battle_seconds"] == 70
            && (string?)changedSettings.Request["end_mode"] == PcrAxisRunner.EndModeFull,
            "guard_preserves_the_reviewed_request_across_library_changes");
        // Another window switches the library's active config: the page still shows the
        // old one, so the request built from disk would run a different axis.
        var externalLibrary = PcrAxisLibrarySession.Load(guardConfig, PcrAxisRunner.StatePath(guardConfig));
        _ = externalLibrary.ReadActive();
        _ = externalLibrary.Create("外部配置", new PcrAxisDocument(), catalog);
        RejectGuard("其他窗口切换", "library_active_changed_in_another_window");
        reload.Invoke(guardView, null);
        RejectGuard("尚未核对保存", "reloaded_config_is_unconfirmed");
        for (var index = 0; index < 5; index++) select.Invoke(guardView, new object?[] { index, units[index] });
        add.Invoke(guardView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 70, UnitId = units[1], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(guardView, new object?[] { true });
        var externalId = LibraryOf(guardView)!.ActiveId!;
        Check(Guard().ConfigId == externalId, "guard_allows_the_confirmed_external_config");
        // Another window rewrites the document the page shows (still valid and
        // confirmed): the page content is stale, so Start is refused until 还原.
        var externalWriter = PcrAxisLibrarySession.Load(guardConfig, PcrAxisRunner.StatePath(guardConfig));
        var (externalDocument, externalStamp) = externalWriter.ReadActive();
        externalDocument.BattleSpeed = 2;
        externalWriter.SaveActive(externalDocument, externalStamp, true, catalog);
        RejectGuard("其他窗口修改", "document_changed_in_another_window");
        reload.Invoke(guardView, null);
        Check(Guard().ConfigId == externalId, "guard_allows_after_reloading_the_external_document");

        // A saved confirmation cannot stand in for five cards the player cannot
        // see. Restoring the pack alone is insufficient until the page reloads it.
        var missingRoster = Path.Combine(guardRoot, "missing-roster");
        guardView = constructor.Invoke(new object?[] { missingRoster, PcrAxisRunner.StatePath(guardConfig), guardConfig });
        var recoveredSave = (Button)viewType.GetField("saveButton",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(guardView)!;
        bool ShowsConfirmedTeam() => (bool)viewType.GetProperty("HasConfirmedPlan",
            BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(guardView)!;
        Check(!recoveredSave.IsEnabled && !ShowsConfirmedTeam(), "missing_catalog_hides_confirmation");
        RejectGuard("角色目录", "start_without_visible_team");
        var recoveredPack = Path.Combine(missingRoster, "assets", "character-pack");
        Directory.CreateDirectory(recoveredPack);
        File.Copy(Path.Combine(repository, "assets", "character-pack", "characters.json"),
            Path.Combine(recoveredPack, "characters.json"));
        RejectGuard("角色目录", "disk_recovery_does_not_bypass_blank_page");
        reload.Invoke(guardView, null);
        Check(recoveredSave.IsEnabled && ShowsConfirmedTeam() && Guard().ConfigId == externalId
            && Guard().Request["units"] is JArray { Count: 5 },
            "reload_recovers_catalog_team_and_start_guard");

        // Owner validation re-reads the roster before accepting the page snapshot.
        // A replacement must not silently rename a selected unit or leave 还原
        // permanently stuck on the old cached roster.
        var rosterPath = Path.Combine(recoveredPack, "characters.json");
        var rosterBefore = Guard().Request;
        var replacedRoster = JObject.Parse(File.ReadAllText(rosterPath));
        var firstId = (int)rosterBefore["units"]![0]!["unit_id"]! / 100;
        var renamedUnit = replacedRoster["characters"]!.OfType<JObject>()
            .Single(entry => (string?)entry["id"] == firstId.ToString(System.Globalization.CultureInfo.InvariantCulture));
        renamedUnit["officialName"] = "图鉴更新测试角色";
        try
        {
            repositoryField.SetValue(null, missingRoster);
            File.WriteAllText(rosterPath, replacedRoster.ToString());
            try
            {
                PcrAxisRunner.RequireRequest(rosterBefore);
                throw new InvalidOperationException("axis_view_expected_stale_roster_rejection");
            }
            catch (InvalidDataException) { count++; }
            reload.Invoke(guardView, null);
            var refreshedRequest = PcrAxisRunner.RequireRequest(Guard().Request);
            Check((string?)refreshedRequest["units"]![0]!["name"] == "图鉴更新测试角色",
                "reload_updates_previously_loaded_roster");
            File.WriteAllText(rosterPath, "{}");
            try
            {
                PcrAxisRunner.RequireRequest(refreshedRequest);
                throw new InvalidOperationException("axis_view_expected_damaged_roster_rejection");
            }
            catch (InvalidOperationException ex) when (ex.Message.Contains(PcrAxisRunner.CatalogUnavailable,
                StringComparison.Ordinal)) { count++; }
            reload.Invoke(guardView, null);
            RejectGuard("角色目录", "damaged_catalog_does_not_restore_cached_team");
        }
        finally { repositoryField.SetValue(null, previousRepository); }

        // ---- 返时栏: clan formal/simulation field, input conversion, commit-time save,
        // read-only preview, start guard refusals and run-end cleanup refresh -------
        void WithAxisRepository(Action action)
        {
            try { repositoryField!.SetValue(null, repository); action(); }
            finally { repositoryField!.SetValue(null, previousRepository); }
        }
        void RejectReturnStart(Action action, string code, string name)
        {
            try { action(); }
            catch (InvalidOperationException ex) when (ex.Message.Contains(code, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_return_start_expected_" + name);
        }
        var returnRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-return-time", Guid.NewGuid().ToString("N"));
        var returnConfig = Path.Combine(returnRoot, "config");
        var returnView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(returnConfig), returnConfig });
        var returnBox = (TextBox)viewType
            .GetField("battleSecondsBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        var returnLabel = (TextBlock)viewType
            .GetField("battleSecondsLabel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        var returnPreview = (TextBlock)viewType
            .GetField("battlePreviewNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        var returnPage = (ComboBox)viewType
            .GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        var returnScene = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        var commitReturn = viewType.GetMethod("CommitBattleSeconds", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var refreshReturnAfterRun = viewType.GetMethod("RefreshAfterRunEnd", BindingFlags.Instance | BindingFlags.NonPublic)!;
        PcrAxisStartGuard ReturnGuard() => (PcrAxisStartGuard)(requireGuard.Invoke(returnView, null)
            ?? throw new InvalidOperationException("axis_view_return_guard_missing"));
        void RejectReturnGuard(string expected, string name)
        {
            try { requireGuard.Invoke(returnView, null); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message.Contains(expected, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_return_guard_expected_" + name);
        }
        void SetReturnText(string text, bool commit = true)
        {
            returnBox.Text = text;
            Dispatcher.UIThread.RunJobs();
            if (commit)
            {
                commitReturn.Invoke(returnView, null);
                Dispatcher.UIThread.RunJobs();
            }
        }
        createConfig.Invoke(returnView, null);
        for (var index = 0; index < 5; index++) select.Invoke(returnView, new object?[] { index, units[index] });
        foreach (var seconds in new[] { 85, 80, 70, 50, 30, 20, 10, 0 })
            add.Invoke(returnView, new object?[] { new PcrAxisStep
                { RemainingSeconds = seconds, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(returnView, new object?[] { true });
        var returnId = LibraryOf(returnView)!.ActiveId!;
        var returnDocPath = PcrAxisLibrarySession.ConfigPath(returnConfig, returnId);
        var returnDocBytes = File.ReadAllBytes(returnDocPath);
        var returnConfirmed = PcrAxisRunner.Read(returnDocPath, out _).ConfirmedFor;
        var returnRows = (System.Collections.IList)viewType
            .GetField("stepRows", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        TextBlock ReturnRowPreview(int index) => (TextBlock)returnRows[index]!.GetType()
            .GetProperty("Preview")!.GetValue(returnRows[index])!;
        TextBox ReturnRowSeconds(int index) => (TextBox)returnRows[index]!.GetType()
            .GetProperty("Seconds")!.GetValue(returnRows[index])!;
        double ReturnRowTriggerOpacity(int index) => ((Button)returnRows[index]!.GetType()
            .GetProperty("Trigger")!.GetValue(returnRows[index])!).Opacity;
        Check(LibraryOf(returnView) is { BattleSeconds: null } && !returnBox.IsVisible && !returnLabel.IsVisible
            && !returnBox.IsEnabled && returnBox.Text == "" && !returnPreview.IsVisible
            && returnRows.Cast<object>().All(row => !((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).IsVisible),
            "return_field_hidden_for_training_scene");
        returnScene.SelectedIndex = 2;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(returnView)!.StartScene == PcrAxisRunner.StartSceneClanFormal
            && returnLabel.IsVisible && returnLabel.Text == "返时"
            && returnBox.IsVisible && returnBox.IsEnabled && returnBox.Watermark == "130"
            && returnBox.MaxLength == 3 && returnBox.Text == "" && !returnPreview.IsVisible,
            "formal_scene_shows_enabled_empty_return_field");
        var returnStartNote = (TextBlock)viewType
            .GetField("startNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(returnView)!;
        Check(returnStartNote.Text.Contains("返时刀填游戏内“使用延长时间”的总时长并从编队页开始", StringComparison.Ordinal)
            && returnStartNote.Text.Contains("并确认返还时间", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("返还确认由你手动点“战斗”", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("必须填写", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("默认", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("留空", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("程序内按", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("90 秒", StringComparison.Ordinal)
            && !returnStartNote.Text.Contains("1:30", StringComparison.Ordinal),
            "formal_note_describes_return_knife");
        // Empty 返时 is allowed: the formal guard builds the standard 90-second
        // request and neither the view nor the library/start helpers refuse it.
        var unfilledReturnGuard = ReturnGuard();
        Check(LibraryOf(returnView)!.BattleSeconds == null && returnBox.Text == ""
            && (int?)unfilledReturnGuard.Request["battle_seconds"] == 90
            && (string?)unfilledReturnGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
            && (string?)unfilledReturnGuard.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)unfilledReturnGuard.Request["confirmed_for"] == returnConfirmed,
            "formal_empty_return_field_starts_with_default_90");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(returnConfig);
            count++;
            var defaultRequest = PcrAxisRunner.CreateStartRequest(returnConfig);
            Check((int?)defaultRequest["battle_seconds"] == 90
                && (string?)defaultRequest["start_scene"] == PcrAxisRunner.StartSceneClanFormal
                && (string?)defaultRequest["start_page"] == PcrAxisRunner.StartPageBossDetail
                && JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)defaultRequest.DeepClone()), defaultRequest),
                "formal_missing_return_builds_default_90_start_request");
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)unfilledReturnGuard.Request.DeepClone()),
                unfilledReturnGuard.Request), "formal_default_90_guard_request_round_trips");
        });
        // Typing is free-form: nothing is saved or rewritten mid-edit. Only the
        // commit paths (LostFocus / Enter / Start guard) validate and save.
        returnBox.Text = "7";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "7" && LibraryOf(returnView)!.BattleSeconds == null
            && !returnPreview.IsVisible, "typing_prefix_is_not_saved_or_rejected_mid_edit");
        returnBox.Text = "70";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "70" && LibraryOf(returnView)!.BattleSeconds == null
            && !returnPreview.IsVisible, "typing_full_value_waits_for_commit");
        commitReturn.Invoke(returnView, null);
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.IsVisible && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "commit_valid_countdown_saves_and_normalizes_to_clock");
        returnBox.Text = "7";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "7" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "uncommitted_valid_prefix_keeps_previous_valid_preview");
        commitReturn.Invoke(returnView, null);
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "7" && LibraryOf(returnView)!.BattleSeconds == 7
            && returnPreview.IsVisible && returnPreview.Text == "返时 0:07 → 整体前移 83 秒，可执行 1/8 步",
            "committing_single_digit_valid_value_saves_it");
        SetReturnText("110");
        Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.IsVisible && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "return_mode_restored_to_70_for_preview_checks");
        Check(ReturnRowPreview(0).IsVisible && ReturnRowPreview(0).Text == "本次 1:05"
            && ReturnRowSeconds(0).Text == "125" && ReturnRowTriggerOpacity(0) == 1,
            "row_preview_shows_actual_target_under_editable_original");
        Check(ReturnRowPreview(4).Text == "本次 0:10" && ReturnRowTriggerOpacity(4) == 1
            && ReturnRowPreview(5).Text == "本场不执行" && ReturnRowPreview(5).IsVisible
            && ReturnRowTriggerOpacity(5) < 1 && ReturnRowSeconds(5).Text == "20"
            && ReturnRowPreview(7).Text == "本场不执行" && ReturnRowSeconds(7).Text == "0",
            "row_preview_marks_zero_or_negative_targets_gray_and_not_executed");
        Check(File.ReadAllBytes(returnDocPath).SequenceEqual(returnDocBytes)
            && PcrAxisRunner.Read(returnDocPath, out _).ConfirmedFor == returnConfirmed
            && (bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(returnView)!, "return_preview_never_changes_document_or_confirmation");
        foreach (var (input, shown, stored, header) in new (string, string, int, string)[]
        {
            ("6", "6", 6, "返时 0:06 → 整体前移 84 秒，可执行 1/8 步"),
            ("49", "49", 49, "返时 0:49 → 整体前移 41 秒，可执行 4/8 步"),
            ("60", "60", 60, "返时 1:00 → 整体前移 30 秒，可执行 4/8 步"),
            ("61", "101", 61, "返时 1:01 → 整体前移 29 秒，可执行 5/8 步"),
            ("101", "101", 61, "返时 1:01 → 整体前移 29 秒，可执行 5/8 步"),
            ("110", "110", 70, "返时 1:10 → 整体前移 20 秒，可执行 5/8 步"),
            ("70", "110", 70, "返时 1:10 → 整体前移 20 秒，可执行 5/8 步")
        })
        {
            SetReturnText(input);
            Check(returnBox.Text == shown && LibraryOf(returnView)!.BattleSeconds == stored
                && returnPreview.IsVisible && returnPreview.Text == header,
                "return_input_" + input + "_saves_and_displays_" + shown);
        }
        Check(ReturnRowPreview(3).Text == "本次 0:30" && ReturnRowPreview(5).Text == "本场不执行",
            "row_preview_uses_clock_text_for_actual_targets");
        // Explicit 130/90 is a return-time run with zero offset: preview is shown
        // and every saved row is executable at its original target.
        SetReturnText("90");
        Check(returnBox.Text == "130" && LibraryOf(returnView)!.BattleSeconds == 90
            && returnPreview.IsVisible
            && returnPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 8/8 步"
            && ReturnRowPreview(0).IsVisible && ReturnRowPreview(0).Text == "本次 1:25"
            && ReturnRowPreview(7).Text == "本次 0:00" && ReturnRowTriggerOpacity(7) == 1,
            "explicit_130_90_shows_zero_offset_return_preview");
        SetReturnText("130");
        Check(returnBox.Text == "130" && LibraryOf(returnView)!.BattleSeconds == 90
            && returnPreview.IsVisible
            && returnPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 8/8 步",
            "clock_130_saves_return_mode_90");
        // Invalid inputs are rejected and fall back to the last valid value 70; they
        // are never clamped to 90. The index is not rewritten by an invalid commit.
        SetReturnText("110");
        var validIndexBytes = File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(returnConfig));
        foreach (var invalid in new[] { "91", "100", "131", "5", "0", "abc", "1:10", "1:1", "70a", "+70" })
        {
            SetReturnText(invalid, commit: false);
            Check(returnBox.Text == invalid && LibraryOf(returnView)!.BattleSeconds == 70
                && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
                "invalid_typed_text_waits_for_commit_" + invalid.Replace(":", "_colon_").Replace("+", "_plus_"));
            commitReturn.Invoke(returnView, null);
            Dispatcher.UIThread.RunJobs();
            Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70
                && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步"
                && File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(returnConfig)).SequenceEqual(validIndexBytes),
                "invalid_commit_falls_back_without_clamping_" + invalid.Replace(":", "_colon_").Replace("+", "_plus_"));
        }
        var invalidReturnStatus = (string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
            .GetValue(returnView)!;
        Check(invalidReturnStatus.Contains("返时输入无效", StringComparison.Ordinal)
            && invalidReturnStatus.Contains("6～90 或 101～130", StringComparison.Ordinal)
            && invalidReturnStatus.Contains("不要带冒号", StringComparison.Ordinal)
            && invalidReturnStatus.Contains("已回退", StringComparison.Ordinal)
            && !invalidReturnStatus.Contains("必须填写", StringComparison.Ordinal),
            "invalid_return_status_is_short_and_reports_rollback");
        // An extra invalid digit while typing stays visible until commit, then falls
        // back to the previous valid value (countdown 70 -> clock 110).
        SetReturnText("70", commit: false);
        returnBox.Text = "701";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "701" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "invalid_extra_digit_is_not_reverted_mid_typing");
        commitReturn.Invoke(returnView, null);
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70,
            "commit_after_invalid_extra_digit_restores_previous_valid_value");
        // Empty is an allowed unfilled state; with no previous valid value an
        // invalid commit also falls back to empty, never to a clamped number.
        SetReturnText("");
        Check(returnBox.Text == "" && LibraryOf(returnView)!.BattleSeconds == null && !returnPreview.IsVisible,
            "empty_return_value_clears_saved_setting_and_preview");
        var clearedReturnStatus = (string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
            .GetValue(returnView)!;
        Check(clearedReturnStatus == "返时已留空。"
            && !clearedReturnStatus.Contains("必须填写", StringComparison.Ordinal)
            && !clearedReturnStatus.Contains("允许留空", StringComparison.Ordinal)
            && !clearedReturnStatus.Contains("程序内按", StringComparison.Ordinal)
            && !clearedReturnStatus.Contains("90 秒", StringComparison.Ordinal)
            && !clearedReturnStatus.Contains("默认", StringComparison.Ordinal),
            "clearing_return_field_reports_left_blank_without_must_fill");
        // Whitespace-only text is the same unfilled state: normalized to empty,
        // stored as null, no preview and still the default 90 seconds.
        SetReturnText("   ");
        Check(returnBox.Text == "" && LibraryOf(returnView)!.BattleSeconds == null && !returnPreview.IsVisible,
            "whitespace_return_value_is_unfilled_and_blanked");
        SetReturnText("91");
        Check(returnBox.Text == "" && LibraryOf(returnView)!.BattleSeconds == null && !returnPreview.IsVisible,
            "invalid_without_previous_value_falls_back_to_empty_after_whitespace");
        SetReturnText("91");
        Check(returnBox.Text == "" && LibraryOf(returnView)!.BattleSeconds == null && !returnPreview.IsVisible,
            "invalid_without_previous_value_falls_back_to_empty");
        SetReturnText("119");
        Check(returnBox.Text == "119" && LibraryOf(returnView)!.BattleSeconds == 79
            && returnPreview.Text == "返时 1:19 → 整体前移 11 秒，可执行 6/8 步",
            "clock_119_normalizes_to_79");
        SetReturnText("110");
        Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "return_mode_restored_to_70_before_page_checks");
        // Lead-review regression: with saved 70 shown as 110, selecting all and typing
        // "91" character by character must fall back to 70 (the value before editing),
        // never to the valid prefix 9. Nothing is saved until commit.
        returnPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(returnView)!.StartPage == PcrAxisRunner.StartPageFormation
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "formation_page_ready_for_return_guard_regression");
        var beforeTyped91 = File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(returnConfig));
        returnBox.Text = "9";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "9" && LibraryOf(returnView)!.BattleSeconds == 70
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "char_typed_valid_prefix_9_is_not_saved");
        returnBox.Text = "91";
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "91" && LibraryOf(returnView)!.BattleSeconds == 70
            && File.ReadAllBytes(PcrAxisLibrarySession.IndexPath(returnConfig)).SequenceEqual(beforeTyped91),
            "char_typed_invalid_91_is_not_saved");
        commitReturn.Invoke(returnView, null);
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.Text == "110" && LibraryOf(returnView)!.BattleSeconds == 70
            && PcrAxisLibrarySession.Load(returnConfig).BattleSeconds == 70
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "char_typed_invalid_91_falls_back_to_previous_valid_70");
        Check((int?)ReturnGuard().Request["battle_seconds"] == 70,
            "start_after_invalid_char_typing_uses_previous_valid_70");
        // Return mode cannot start from 魔物详情页面: the guard refuses with an
        // actionable message and no request is built.
        returnPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(returnView)!.StartPage == PcrAxisRunner.StartPageBossDetail
            && (bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(returnView)!
            && returnPreview.IsVisible && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "return_preview_stays_visible_on_boss_detail_page");
        RejectReturnGuard("使用延长时间", "return_mode_rejects_boss_detail_page");
        RejectReturnGuard("队伍编组页面", "return_mode_boss_detail_message_names_formation");
        RejectReturnGuard(PcrAxisRunner.BattleSecondsStartPageInvalid, "return_mode_boss_detail_code");
        Check(LibraryOf(returnView)!.BattleSeconds == 70
            && PcrAxisLibrarySession.Load(returnConfig).BattleSeconds == 70
            && returnBox.Text == "110",
            "rejected_guard_keeps_filled_return_value");
        WithAxisRepository(() =>
        {
            RejectReturnStart(() => PcrAxisRunner.RequireStartAllowed(returnConfig),
                PcrAxisRunner.BattleSecondsStartPageInvalid, "boss_detail_requires_start_allowed");
            RejectReturnStart(() => PcrAxisRunner.CreateStartRequest(returnConfig),
                PcrAxisRunner.BattleSecondsStartPageInvalid, "boss_detail_requires_start_request");
        });
        returnPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        var returnGuard = ReturnGuard();
        Check((string?)returnGuard.Request["battle_seconds"] != null
            && (int?)returnGuard.Request["battle_seconds"] == 70
            && (string?)returnGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
            && (string?)returnGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
            && (string?)returnGuard.Request["confirmed_for"] == returnConfirmed,
            "return_guard_builds_request_with_actual_battle_seconds");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(returnConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)returnGuard.Request.DeepClone()),
                    returnGuard.Request), "return_guard_request_round_trips");
        });
        // Preview refreshes on step add/remove, seconds edits and config switches.
        add.Invoke(returnView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 65, UnitId = units[1], Action = PcrAxisRunner.UbAction } });
        Check(returnRows.Count == 9 && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 6/9 步",
            "preview_refreshes_after_step_add");
        removeStep.Invoke(returnView, new object?[] { returnRows[8]! });
        Check(returnRows.Count == 8 && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "preview_refreshes_after_step_remove");
        ReturnRowSeconds(1).Text = "20";
        Dispatcher.UIThread.RunJobs();
        Check(ReturnRowSeconds(1).Text == "20" && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 4/8 步"
            && ReturnRowPreview(1).Text == "本场不执行" && ReturnRowTriggerOpacity(1) < 1,
            "preview_refreshes_after_seconds_edit");
        ReturnRowSeconds(1).Text = "80";
        Dispatcher.UIThread.RunJobs();
        Check(ReturnRowSeconds(1).Text == "120" && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步"
            && ReturnRowPreview(1).Text == "本次 1:00" && ReturnRowTriggerOpacity(1) == 1,
            "preview_refreshes_after_seconds_restored");
        // Switching configs keeps the page-level value and refreshes the preview for
        // the newly displayed axis; switching back restores the saved axis preview.
        createConfig.Invoke(returnView, null);
        var returnEmptyId = LibraryOf(returnView)!.ActiveId!;
        Check(returnEmptyId != returnId && LibraryOf(returnView)!.BattleSeconds == 70
            && returnBox.Text == "110" && returnPreview.IsVisible && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 0/0 步",
            "config_switch_keeps_return_value_and_refreshes_preview");
        switchConfig.Invoke(returnView, new object?[] { returnId });
        Check(LibraryOf(returnView)!.ActiveId == returnId && returnBox.Text == "110"
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "switching_back_restores_saved_axis_preview");
        viewType.GetMethod("DeleteConfigAt", BindingFlags.Instance | BindingFlags.NonPublic)!
            .Invoke(returnView, new object?[] { returnEmptyId });
        Check(LibraryOf(returnView)!.ActiveId == returnId, "return_fixture_cleanup_config_removed");
        Check(File.ReadAllBytes(returnDocPath).SequenceEqual(returnDocBytes)
            && PcrAxisRunner.Read(returnDocPath, out _).ConfirmedFor == returnConfirmed,
            "preview_refresh_never_rewrites_axis_document");
        // Switching to a training scene hides/disables the field and clears the
        // preview; the stored page value is restored when switching back to a clan scene.
        returnScene.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(returnView)!.StartScene == PcrAxisRunner.StartSceneTraining,
            "leaving_clan_marks_training_scene");
        Check(LibraryOf(returnView)!.BattleSeconds == 70, "leaving_clan_keeps_stored_value");
        Check(!returnBox.IsVisible && !returnLabel.IsVisible, "leaving_clan_hides_field");
        Check(!returnBox.IsEnabled && returnBox.Text == "", "leaving_clan_disables_and_blanks_field");
        Check(!returnPreview.IsVisible, "leaving_clan_hides_preview");
        var trainingGuard = ReturnGuard();
        Check((int?)trainingGuard.Request["battle_seconds"] == 90
            && (string?)trainingGuard.Request["start_scene"] == PcrAxisRunner.StartSceneTraining
            && (string?)trainingGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
            && (string?)trainingGuard.Request["confirmed_for"] == returnConfirmed,
            "training_guard_uses_fixed_90_even_with_stored_value");
        WithAxisRepository(() =>
        {
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)trainingGuard.Request.DeepClone()),
                trainingGuard.Request), "training_fixed_90_request_round_trips");
            PcrAxisRunner.RequireStartAllowed(returnConfig);
            count++;
        });
        returnScene.SelectedIndex = 2;
        Dispatcher.UIThread.RunJobs();
        Check(returnBox.IsVisible && returnBox.IsEnabled && returnBox.Text == "110"
            && returnPreview.IsVisible && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "returning_to_formal_restores_value_and_preview");
        // Explicit 130 (T=90) is return mode and cannot start from 魔物详情页面.
        SetReturnText("130");
        returnPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check(returnPreview.IsVisible
            && returnPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 8/8 步",
            "explicit_130_preview_zero_offset_before_guard");
        RejectReturnGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "explicit_130_return_mode_rejects_boss_detail");
        // The ordinary knife is the unfilled field: 90 seconds with no preview.
        SetReturnText("");
        var ordinaryGuard = ReturnGuard();
        Check(!returnPreview.IsVisible && (int?)ordinaryGuard.Request["battle_seconds"] == 90
            && (bool?)ordinaryGuard.Request["return_mode"] == false
            && (string?)ordinaryGuard.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)ordinaryGuard.Request["confirmed_for"] == returnConfirmed,
            "ordinary_unfilled_90_without_preview_start_allowed_from_boss_detail");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(returnConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)ordinaryGuard.Request.DeepClone()),
                ordinaryGuard.Request), "ordinary_knife_guard_request_round_trips");
        });
        returnPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        SetReturnText("70");
        Check(returnBox.Text == "110" && returnPreview.IsVisible
            && returnPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "return_mode_restored_before_cleanup");
        // Run-end cleanup: disk field is removed and the page refresh blanks the
        // field, hides the preview and restores the editable rows; the axis document
        // and its confirmation remain untouched.
        Check(PcrAxisLibrarySession.ClearBattleSecondsAfterRun(returnConfig),
            "view_run_end_helper_removes_return_value");
        Check(PcrAxisLibrarySession.Load(returnConfig).BattleSeconds == null
            && !File.ReadAllText(PcrAxisLibrarySession.IndexPath(returnConfig)).Contains("battle_seconds", StringComparison.Ordinal),
            "view_run_end_field_removed_from_disk");
        refreshReturnAfterRun.Invoke(returnView, null);
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(returnView)!.BattleSeconds == null && returnBox.IsVisible && returnBox.IsEnabled
            && returnBox.Text == "" && !returnPreview.IsVisible
            && returnRows.Cast<object>().All(row =>
                !((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).IsVisible
                && ((Button)row.GetType().GetProperty("Trigger")!.GetValue(row)!).Opacity == 1)
            && LibraryOf(returnView)!.ActiveId == returnId
            && (bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(returnView)!
            && File.ReadAllBytes(returnDocPath).SequenceEqual(returnDocBytes),
            "run_end_refresh_blanks_field_hides_preview_and_keeps_axis");
        // After the real run-end clear (null on disk), the next run does not ask for
        // a 返时 again: it starts with the standard 90 seconds.
        var afterRunEndGuard = ReturnGuard();
        Check((int?)afterRunEndGuard.Request["battle_seconds"] == 90
            && (string?)afterRunEndGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
            && (string?)afterRunEndGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
            && returnBox.Text == "" && LibraryOf(returnView)!.BattleSeconds == null,
            "cleared_return_after_run_starts_next_run_with_default_90");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(returnConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)afterRunEndGuard.Request.DeepClone()),
                afterRunEndGuard.Request), "next_run_default_90_request_round_trips");
        });
        // Zero executable steps in return mode: preview shows 0/N and Start is
        // refused by the guard, RequireStartAllowed and CreateStartRequest.
        var zeroRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-return-zero", Guid.NewGuid().ToString("N"));
        var zeroConfig = Path.Combine(zeroRoot, "config");
        var zeroView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(zeroConfig), zeroConfig });
        var zeroBox = (TextBox)viewType
            .GetField("battleSecondsBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(zeroView)!;
        var zeroPreview = (TextBlock)viewType
            .GetField("battlePreviewNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(zeroView)!;
        var zeroPage = (ComboBox)viewType
            .GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(zeroView)!;
        var zeroScene = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(zeroView)!;
        void RejectZeroGuard(string expected, string name)
        {
            try { requireGuard.Invoke(zeroView, null); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message.Contains(expected, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_return_zero_guard_expected_" + name);
        }
        createConfig.Invoke(zeroView, null);
        for (var index = 0; index < 5; index++) select.Invoke(zeroView, new object?[] { index, units[index] });
        add.Invoke(zeroView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        add.Invoke(zeroView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 10, UnitId = units[1], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(zeroView, new object?[] { true });
        zeroScene.SelectedIndex = 2;
        Dispatcher.UIThread.RunJobs();
        zeroPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        zeroBox.Text = "6";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        var zeroRows = (System.Collections.IList)viewType
            .GetField("stepRows", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(zeroView)!;
        Check(zeroBox.Text == "6" && LibraryOf(zeroView)!.BattleSeconds == 6
            && zeroPreview.IsVisible && zeroPreview.Text == "返时 0:06 → 整体前移 84 秒，可执行 0/2 步",
            "zero_executable_preview_header");
        Check(zeroRows.Cast<object>().All(row =>
                ((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).Text == "本场不执行"
                && ((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).IsVisible
                && ((Button)row.GetType().GetProperty("Trigger")!.GetValue(row)!).Opacity < 1),
            "zero_executable_rows_marked_gray");
        RejectZeroGuard("没有可执行的轴步骤", "zero_executable_steps_blocks_start");
        RejectZeroGuard("调整返时", "zero_executable_message_tells_how_to_fix");
        RejectZeroGuard(PcrAxisRunner.NoExecutableSteps, "zero_executable_code");
        Check(LibraryOf(zeroView)!.BattleSeconds == 6
            && PcrAxisLibrarySession.Load(zeroConfig).BattleSeconds == 6 && zeroBox.Text == "6",
            "zero_step_refusal_keeps_filled_return_value");
        WithAxisRepository(() =>
        {
            RejectReturnStart(() => PcrAxisRunner.RequireStartAllowed(zeroConfig),
                PcrAxisRunner.NoExecutableSteps, "zero_executable_requires_start_allowed");
            RejectReturnStart(() => PcrAxisRunner.CreateStartRequest(zeroConfig),
                PcrAxisRunner.NoExecutableSteps, "zero_executable_requires_create_start_request");
        });
        // Explicit 130 (T=90) makes the same axis executable as return mode with
        // zero offset; the ordinary unfilled field still starts from 魔物详情页面.
        zeroBox.Text = "130";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(zeroBox.Text == "130" && LibraryOf(zeroView)!.BattleSeconds == 90
            && zeroPreview.IsVisible
            && zeroPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 2/2 步",
            "zero_steps_become_executable_at_explicit_130");
        zeroPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        RejectZeroGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "zero_axis_explicit_130_boss_detail_rejected");
        JObject zeroViewTypeGuard() => (JObject)((PcrAxisStartGuard)(requireGuard.Invoke(zeroView, null)
            ?? throw new InvalidOperationException("axis_view_return_zero_guard_missing"))).Request;
        zeroPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        zeroBox.Text = "";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(zeroBox.Text == "" && LibraryOf(zeroView)!.BattleSeconds == null && !zeroPreview.IsVisible,
            "zero_axis_unfilled_field_hides_preview");
        zeroPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check((int?)zeroViewTypeGuard()["battle_seconds"] == 90
            && (bool?)zeroViewTypeGuard()["return_mode"] == false
            && (string?)zeroViewTypeGuard()["start_page"] == PcrAxisRunner.StartPageBossDetail,
            "zero_axis_ordinary_unfilled_90_allowed_from_boss_detail");
        zeroPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        zeroBox.Text = "70";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(zeroBox.Text == "110" && zeroPreview.IsVisible
            && zeroPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 1/2 步",
            "partial_executable_return_preview");
        Check((int?)zeroViewTypeGuard()["battle_seconds"] == 70,
            "partial_executable_return_guard_allows_start");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(zeroConfig);
            count++;
        });
        // Simulation return mode with zero executable rows: same preview and
        // zero-input refusals as formal, plus the formation-only page rule.
        zeroScene.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        zeroBox.Text = "6";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(zeroView)!.StartScene == PcrAxisRunner.StartSceneClanSimulation
            && zeroBox.Text == "6" && LibraryOf(zeroView)!.BattleSeconds == 6
            && zeroPreview.IsVisible && zeroPreview.Text == "返时 0:06 → 整体前移 84 秒，可执行 0/2 步",
            "simulation_zero_executable_preview_header");
        Check(zeroRows.Cast<object>().All(row =>
                ((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).Text == "本场不执行"
                && ((Button)row.GetType().GetProperty("Trigger")!.GetValue(row)!).Opacity < 1),
            "simulation_zero_executable_rows_marked_gray");
        RejectZeroGuard("没有可执行的轴步骤", "simulation_zero_executable_steps_blocks_start");
        RejectZeroGuard("原轴 2 步里没有可执行的轴步骤", "simulation_zero_executable_message_counts_steps");
        RejectZeroGuard(PcrAxisRunner.NoExecutableSteps, "simulation_zero_executable_code");
        WithAxisRepository(() =>
        {
            RejectReturnStart(() => PcrAxisRunner.RequireStartAllowed(zeroConfig),
                PcrAxisRunner.NoExecutableSteps, "simulation_zero_executable_requires_start_allowed");
            RejectReturnStart(() => PcrAxisRunner.CreateStartRequest(zeroConfig),
                PcrAxisRunner.NoExecutableSteps, "simulation_zero_executable_requires_create_start_request");
        });
        zeroPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        RejectZeroGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "simulation_zero_return_boss_detail_page_rejected");
        // Explicit 130 simulation is return mode: it shows the zero-offset
        // preview and is refused from boss_detail; the unfilled field is the
        // ordinary simulation and still allows boss_detail.
        zeroBox.Text = "130";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(zeroBox.Text == "130" && LibraryOf(zeroView)!.BattleSeconds == 90
            && zeroPreview.IsVisible
            && zeroPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 2/2 步"
            && LibraryOf(zeroView)!.StartPage == PcrAxisRunner.StartPageBossDetail
            && LibraryOf(zeroView)!.StartScene == PcrAxisRunner.StartSceneClanSimulation,
            "simulation_explicit_130_shows_zero_offset_preview");
        RejectZeroGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "simulation_explicit_130_boss_detail_rejected");
        zeroBox.Text = "";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(zeroView, null);
        Dispatcher.UIThread.RunJobs();
        Check(zeroBox.Text == "" && LibraryOf(zeroView)!.BattleSeconds == null && !zeroPreview.IsVisible
            && LibraryOf(zeroView)!.StartPage == PcrAxisRunner.StartPageBossDetail
            && LibraryOf(zeroView)!.StartScene == PcrAxisRunner.StartSceneClanSimulation,
            "simulation_ordinary_unfilled_hides_preview");
        var zeroSimOrdinaryGuard = zeroViewTypeGuard();
        Check((int?)zeroSimOrdinaryGuard["battle_seconds"] == 90
            && (bool?)zeroSimOrdinaryGuard["return_mode"] == false
            && (string?)zeroSimOrdinaryGuard["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (string?)zeroSimOrdinaryGuard["start_page"] == PcrAxisRunner.StartPageBossDetail,
            "simulation_ordinary_unfilled_90_boss_detail_allowed");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(zeroConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)zeroSimOrdinaryGuard.DeepClone()),
                zeroSimOrdinaryGuard), "simulation_zero_steps_ordinary_90_request_round_trips");
        });
        // ---- 返时扩展到公会战模拟战: same field/preview/guard rules as formal ------
        var simRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-return-simulation", Guid.NewGuid().ToString("N"));
        var simConfig = Path.Combine(simRoot, "config");
        var simView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(simConfig), simConfig });
        var simBox = (TextBox)viewType
            .GetField("battleSecondsBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        var simLabel = (TextBlock)viewType
            .GetField("battleSecondsLabel", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        var simPreview = (TextBlock)viewType
            .GetField("battlePreviewNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        var simPage = (ComboBox)viewType
            .GetField("startPageSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        var simScene = (ComboBox)viewType
            .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        var simStartNote = (TextBlock)viewType
            .GetField("startNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        PcrAxisStartGuard SimGuard() => (PcrAxisStartGuard)(requireGuard.Invoke(simView, null)
            ?? throw new InvalidOperationException("axis_view_simulation_guard_missing"));
        void RejectSimGuard(string expected, string name)
        {
            try { requireGuard.Invoke(simView, null); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message.Contains(expected, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_simulation_guard_expected_" + name);
        }
        createConfig.Invoke(simView, null);
        for (var index = 0; index < 5; index++) select.Invoke(simView, new object?[] { index, units[index] });
        foreach (var seconds in new[] { 85, 80, 70, 50, 30, 20, 10, 0 })
            add.Invoke(simView, new object?[] { new PcrAxisStep
                { RemainingSeconds = seconds, UnitId = units[0], Action = PcrAxisRunner.UbAction } });
        persist.Invoke(simView, new object?[] { true });
        var simId = LibraryOf(simView)!.ActiveId!;
        var simDocPath = PcrAxisLibrarySession.ConfigPath(simConfig, simId);
        var simDocBytes = File.ReadAllBytes(simDocPath);
        var simConfirmed = PcrAxisRunner.Read(simDocPath, out _).ConfirmedFor;
        var simRows = (System.Collections.IList)viewType
            .GetField("stepRows", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(simView)!;
        TextBlock SimRowPreview(int index) => (TextBlock)simRows[index]!.GetType()
            .GetProperty("Preview")!.GetValue(simRows[index])!;
        TextBox SimRowSeconds(int index) => (TextBox)simRows[index]!.GetType()
            .GetProperty("Seconds")!.GetValue(simRows[index])!;
        double SimRowTriggerOpacity(int index) => ((Button)simRows[index]!.GetType()
            .GetProperty("Trigger")!.GetValue(simRows[index])!).Opacity;
        // Training scenes stay hidden/disabled/blank; simulation shows the field.
        simScene.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.StartScene == PcrAxisRunner.StartSceneTraining
            && !simBox.IsVisible && !simBox.IsEnabled && !simLabel.IsVisible
            && simBox.Text == "" && !simPreview.IsVisible,
            "training_scene_hides_return_field_for_simulation_axis");
        simScene.SelectedIndex = 3;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.StartScene == PcrAxisRunner.StartSceneTrainingGround
            && !simBox.IsVisible && !simBox.IsEnabled && !simLabel.IsVisible
            && simBox.Text == "" && !simPreview.IsVisible,
            "training_ground_hides_return_field_for_simulation_axis");
        simScene.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.StartScene == PcrAxisRunner.StartSceneClanSimulation
            && simBox.IsVisible && simBox.IsEnabled && simLabel.IsVisible
            && simBox.Text == "" && !simPreview.IsVisible,
            "simulation_scene_shows_enabled_empty_return_field");
        var simTip = ToolTip.GetTip(simBox) as string;
        Check(simTip != null
            && simTip.Contains("填游戏内“使用延长时间”的总时长", StringComparison.Ordinal)
            && simTip.Contains("6～90 或 101～130", StringComparison.Ordinal)
            && simTip.Contains("不要带冒号", StringComparison.Ordinal)
            && simTip.Contains("任务结束自动清空", StringComparison.Ordinal)
            && !simTip.Contains("必须填写", StringComparison.Ordinal)
            && !simTip.Contains("留空", StringComparison.Ordinal)
            && !simTip.Contains("默认", StringComparison.Ordinal)
            && !simTip.Contains("程序内按", StringComparison.Ordinal)
            && !simTip.Contains("90 秒", StringComparison.Ordinal)
            && !simTip.Contains("1:30", StringComparison.Ordinal)
            && !simTip.Contains("只对公会战正式战", StringComparison.Ordinal)
            && simTip.Split('\n').Length == 2,
            "return_tooltip_is_short_and_covers_formal_and_simulation");
        Check(simStartNote.Text == PcrAxisRunner.StartDescription(
                PcrAxisRunner.DefaultStartPage, PcrAxisRunner.StartSceneClanSimulation)
            && simStartNote.Text.Contains("自动点“模拟战开始”", StringComparison.Ordinal)
            && simStartNote.Text.Contains("返时刀填游戏内“使用延长时间”的总时长并从编队页开始", StringComparison.Ordinal)
            && simStartNote.Text.Contains("并直接进入战斗", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("并确认返还时间", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("返还确认由你手动点“战斗”", StringComparison.Ordinal)
            && simStartNote.Text.Contains("支援", StringComparison.Ordinal)
            && simStartNote.Text.Contains("可能消耗玛那", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("必须填写", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("默认", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("留空", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("程序内按", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("90 秒", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("1:30", StringComparison.Ordinal)
            && !simStartNote.Text.Contains("返时栏", StringComparison.Ordinal),
            "simulation_start_note_shows_return_flow_from_boss_detail");
        // Simulation with an empty/blank 返时 also starts with the standard 90
        // seconds from the boss detail page, through the guard and both helpers.
        simBox.Text = "   ";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(simBox.Text == "" && LibraryOf(simView)!.BattleSeconds == null && !simPreview.IsVisible,
            "simulation_blank_return_stays_unfilled");
        var simDefaultGuard = SimGuard();
        Check((int?)simDefaultGuard.Request["battle_seconds"] == 90
            && (string?)simDefaultGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (string?)simDefaultGuard.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)simDefaultGuard.Request["confirmed_for"] == simConfirmed,
            "simulation_empty_return_defaults_to_90_from_boss_detail");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(simConfig);
            count++;
            var defaultSimRequest = PcrAxisRunner.CreateStartRequest(simConfig);
            Check((int?)defaultSimRequest["battle_seconds"] == 90
                && (string?)defaultSimRequest["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
                && (string?)defaultSimRequest["start_page"] == PcrAxisRunner.StartPageBossDetail,
                "simulation_missing_return_builds_default_90_start_request");
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)simDefaultGuard.Request.DeepClone()),
                simDefaultGuard.Request), "simulation_default_90_guard_request_round_trips");
        });
        // T=70 simulation from 魔物详情页面 is refused; formation is accepted with
        // the read-only preview and a request carrying battle_seconds=70.
        simPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        simBox.Text = "70";
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.BattleSeconds == null && simBox.Text == "70" && !simPreview.IsVisible,
            "simulation_typed_return_waits_for_commit");
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(simBox.Text == "110" && LibraryOf(simView)!.BattleSeconds == 70
            && simPreview.IsVisible
            && simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "simulation_preview_header_after_return_commit");
        Check(SimRowPreview(0).IsVisible && SimRowPreview(0).Text == "本次 1:05"
            && SimRowSeconds(0).Text == "125" && SimRowTriggerOpacity(0) == 1
            && SimRowPreview(4).Text == "本次 0:10" && SimRowTriggerOpacity(4) == 1
            && SimRowPreview(5).Text == "本场不执行" && SimRowTriggerOpacity(5) < 1
            && SimRowPreview(7).Text == "本场不执行" && SimRowSeconds(7).Text == "0",
            "simulation_row_preview_shows_actual_target_and_gray_skips");
        RejectSimGuard("使用延长时间", "simulation_return_mode_rejects_boss_detail");
        RejectSimGuard("返时刀需从队伍编组页开始", "simulation_boss_detail_message_explains_formation");
        RejectSimGuard("队伍编组页面", "simulation_boss_detail_message_names_formation");
        RejectSimGuard(PcrAxisRunner.BattleSecondsStartPageInvalid, "simulation_boss_detail_rejection_code");
        WithAxisRepository(() =>
        {
            RejectReturnStart(() => PcrAxisRunner.RequireStartAllowed(simConfig),
                PcrAxisRunner.BattleSecondsStartPageInvalid, "simulation_boss_detail_start_rejected");
            RejectReturnStart(() => PcrAxisRunner.CreateStartRequest(simConfig),
                PcrAxisRunner.BattleSecondsStartPageInvalid, "simulation_boss_detail_request_rejected");
        });
        simPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        var simReturnGuard = SimGuard();
        Check((int?)simReturnGuard.Request["battle_seconds"] == 70
            && (string?)simReturnGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (string?)simReturnGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
            && (string?)simReturnGuard.Request["confirmed_for"] == simConfirmed,
            "simulation_return_guard_builds_request_with_70");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(simConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)simReturnGuard.Request.DeepClone()),
                    simReturnGuard.Request), "simulation_return_guard_request_round_trips");
        });
        Check(File.ReadAllBytes(simDocPath).SequenceEqual(simDocBytes)
            && PcrAxisRunner.Read(simDocPath, out _).ConfirmedFor == simConfirmed
            && (bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(simView)!,
            "simulation_preview_never_changes_document_or_confirmation");
        // Preview refreshes on T change, step add/remove and seconds edits.
        simBox.Text = "130";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(simBox.Text == "130" && LibraryOf(simView)!.BattleSeconds == 90
            && simPreview.IsVisible
            && simPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 8/8 步"
            && SimRowPreview(0).IsVisible && SimRowPreview(0).Text == "本次 1:25"
            && SimRowPreview(7).Text == "本次 0:00" && SimRowTriggerOpacity(7) == 1,
            "simulation_explicit_130_shows_zero_offset_preview");
        simBox.Text = "70";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(simPreview.IsVisible && simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "simulation_return_preview_restored");
        add.Invoke(simView, new object?[] { new PcrAxisStep
            { RemainingSeconds = 65, UnitId = units[1], Action = PcrAxisRunner.UbAction } });
        Check(simRows.Count == 9 && simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 6/9 步",
            "simulation_preview_refreshes_after_step_add");
        removeStep.Invoke(simView, new object?[] { simRows[8]! });
        Check(simRows.Count == 8 && simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步",
            "simulation_preview_refreshes_after_step_remove");
        SimRowSeconds(1).Text = "20";
        Dispatcher.UIThread.RunJobs();
        Check(simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 4/8 步"
            && SimRowPreview(1).Text == "本场不执行" && SimRowTriggerOpacity(1) < 1,
            "simulation_preview_refreshes_after_seconds_edit");
        SimRowSeconds(1).Text = "80";
        Dispatcher.UIThread.RunJobs();
        Check(SimRowSeconds(1).Text == "120" && simPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 5/8 步"
            && SimRowPreview(1).Text == "本次 1:00" && SimRowTriggerOpacity(1) == 1,
            "simulation_preview_refreshes_after_seconds_restored");
        persist.Invoke(simView, new object?[] { true });
        Dispatcher.UIThread.RunJobs();
        Check((bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(simView)!,
            "simulation_edit_cycle_can_be_reconfirmed_for_start");
        // Explicit 130 simulation is return mode and is refused from 魔物详情页面;
        // the unfilled field is the ordinary simulation and still allows it.
        simBox.Text = "130";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        simPage.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        Check(simPreview.IsVisible
            && simPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 8/8 步",
            "simulation_explicit_130_preview_zero_offset");
        RejectSimGuard(PcrAxisRunner.BattleSecondsStartPageInvalid,
            "simulation_explicit_130_boss_detail_rejected");
        simBox.Text = "";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        var simOrdinaryGuard = SimGuard();
        Check(!simPreview.IsVisible && (int?)simOrdinaryGuard.Request["battle_seconds"] == 90
            && (bool?)simOrdinaryGuard.Request["return_mode"] == false
            && (string?)simOrdinaryGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
            && (string?)simOrdinaryGuard.Request["start_page"] == PcrAxisRunner.StartPageBossDetail
            && (string?)simOrdinaryGuard.Request["confirmed_for"] == simConfirmed,
            "simulation_ordinary_unfilled_90_boss_detail_guard_allowed_without_preview");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(simConfig);
            count++;
            Check(JToken.DeepEquals(PcrAxisRunner.RequireRequest((JObject)simOrdinaryGuard.Request.DeepClone()),
                    simOrdinaryGuard.Request), "simulation_ordinary_90_guard_request_round_trips");
        });
        // Training ground ignores the stored value and sends the fixed 90.
        simScene.SelectedIndex = 3;
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.BattleSeconds == null && !simBox.IsVisible && !simBox.IsEnabled
            && simBox.Text == "" && !simPreview.IsVisible,
            "simulation_to_training_ground_hides_field_and_keeps_value");
        var simTrainingGuard = SimGuard();
        Check((int?)simTrainingGuard.Request["battle_seconds"] == 90
            && (string?)simTrainingGuard.Request["start_scene"] == PcrAxisRunner.StartSceneTrainingGround,
            "training_ground_guard_fixed_90_with_stored_value");
        WithAxisRepository(() =>
        {
            PcrAxisRunner.RequireStartAllowed(simConfig);
            count++;
        });
        // Ending a real simulation run clears 返时 and refreshes the page, keeping
        // the simulation scene, the active config and the confirmed document.
        simScene.SelectedIndex = 1;
        Dispatcher.UIThread.RunJobs();
        simPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        simBox.Text = "70";
        Dispatcher.UIThread.RunJobs();
        commitReturn.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(simPreview.IsVisible && simBox.Text == "110", "simulation_return_ready_for_cleanup");
        Check(PcrAxisLibrarySession.ClearBattleSecondsAfterRun(simConfig),
            "simulation_view_run_end_helper_removes_return_value");
        refreshReturnAfterRun.Invoke(simView, null);
        Dispatcher.UIThread.RunJobs();
        Check(LibraryOf(simView)!.BattleSeconds == null
            && simBox.IsVisible && simBox.IsEnabled && simBox.Text == "" && !simPreview.IsVisible
            && simRows.Cast<object>().All(row =>
                !((TextBlock)row.GetType().GetProperty("Preview")!.GetValue(row)!).IsVisible
                && ((Button)row.GetType().GetProperty("Trigger")!.GetValue(row)!).Opacity == 1)
            && LibraryOf(simView)!.ActiveId == simId
            && LibraryOf(simView)!.StartScene == PcrAxisRunner.StartSceneClanSimulation
            && (bool)viewType.GetProperty("HasConfirmedPlan", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(simView)!
            && File.ReadAllBytes(simDocPath).SequenceEqual(simDocBytes)
            && !File.ReadAllText(PcrAxisLibrarySession.IndexPath(simConfig))
                .Contains("battle_seconds", StringComparison.Ordinal),
            "simulation_run_end_refresh_blanks_field_hides_preview_and_keeps_axis");
        // Real run-end handling (P0 regression): Owner startup temporarily toggles
        // IsRunning true -> false before handing the run to the Processor, so bare
        // IsRunning must never clear 返时. Only MaaProcessor.FinishAxisRun (called
        // from the real run finalizer) clears the stored value and explicitly
        // notifies the subscribed axis page, including when Stop already set
        // IsRunning false before cleanup completed.
        var hookRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-return-hook", Guid.NewGuid().ToString("N"));
        var hookConfig = Path.Combine(hookRoot, "config");
        var hookSeed = PcrAxisLibrarySession.Load(hookConfig);
        var hookEntry = hookSeed.Create("结束清空", new PcrAxisDocument(), catalog);
        hookSeed.SaveActive(ValidDoc(), hookEntry.Stamp, true, catalog);
        hookSeed.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
        hookSeed.SetBattleSeconds(70);
        PcrAxisDocument ValidDoc()
        {
            var value = new PcrAxisDocument
            {
                Units = units.ToList(), Stars = Enumerable.Repeat(5, 5).ToList(), BattleSpeed = 1, Auto = true,
                SetByUnit = units.ToDictionary(id => id.ToString(System.Globalization.CultureInfo.InvariantCulture), _ => false, StringComparer.Ordinal),
                Axis = new List<PcrAxisStep>
                {
                    new() { RemainingSeconds = 80, UnitId = units[0], Action = PcrAxisRunner.UbAction }
                }
            };
            return value;
        }
        var appPathsType = typeof(MFAAvalonia.Helper.AppPaths);
        var configDirField = appPathsType.GetField("_configDirectory", BindingFlags.Static | BindingFlags.NonPublic)!;
        var previousConfigDirectory = (string?)configDirField.GetValue(null) ?? "";
        try
        {
            configDirField.SetValue(null, hookConfig);
            TaskQueueViewModel HookModel(string profile)
            {
                var model = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
                var processor = RuntimeHelpers.GetUninitializedObject(typeof(MFAAvalonia.Extensions.MaaFW.MaaProcessor));
                typeof(MFAAvalonia.Extensions.MaaFW.MaaProcessor).GetField("<InstanceId>k__BackingField",
                    BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(processor, profile);
                typeof(TaskQueueViewModel).GetField("_processorField", BindingFlags.Instance | BindingFlags.NonPublic)!
                    .SetValue(model, processor);
                var discoveryType = typeof(TaskQueueViewModel).Assembly.GetType("MFAAvalonia.Pcr.PcrAdbDiscovery", true)!;
                typeof(TaskQueueViewModel).GetField("_pcrDiscovery", BindingFlags.Instance | BindingFlags.NonPublic)!
                    .SetValue(model, Activator.CreateInstance(discoveryType, true));
                return model;
            }
            var hookModel = HookModel(PcrAxisRunner.ProfileId);
            var reloadHook = viewType.GetMethod("Reload", BindingFlags.Instance | BindingFlags.NonPublic)!;
            string SummaryOf(object target) => (string)viewType.GetProperty("SelectionSummary",
                BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(target)!;
            Check(hookModel.PcrSelectionSummary == "本次：正在读取轴配置",
                "run_bar_subtitle_waits_for_axis_page");
            // The subtitle is now the page's own run description: active config
            // name, battle speed, start scene and ending; no repeated help text.
            var summaryRoot = Path.Combine(Path.GetFullPath(directory), "axis-view-summary", Guid.NewGuid().ToString("N"));
            var summaryConfig = Path.Combine(summaryRoot, "config");
            var summarySeed = PcrAxisLibrarySession.Load(summaryConfig);
            var summaryEntry = summarySeed.Create("测试轴", new PcrAxisDocument(), catalog);
            var summaryDoc = ValidDoc();
            summaryDoc.BattleSpeed = 2;
            summarySeed.SaveActive(summaryDoc, summaryEntry.Stamp, true, catalog);
            summarySeed.SetStartSettings(PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
            summarySeed.SetEndMode(PcrAxisRunner.EndModePause01);
            var summaryView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(summaryConfig), summaryConfig });
            Check(SummaryOf(summaryView) == "本次：测试轴 · 2 倍速 · 公会战正式战 · 01暂停",
                "run_bar_subtitle_shows_config_speed_scene_and_ending");
            var summaryChanges = 0;
            viewType.GetEvent("SelectionSummaryChanged")!.AddEventHandler(summaryView, new EventHandler((_, _) => summaryChanges++));
            typeof(TaskQueueViewModel).GetProperty("PcrAxisSelectionSummary", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(hookModel, new Func<string?>(() => SummaryOf(summaryView)));
            hookModel.NotifyPcrSelectionChanged();
            Check(hookModel.PcrSelectionSummary == "本次：测试轴 · 2 倍速 · 公会战正式战 · 01暂停",
                "run_bar_subtitle_reads_axis_page_summary");
            var summaryEndMode = (ComboBox)viewType
                .GetField("endModeSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(summaryView)!;
            summaryEndMode.SelectedIndex = 1;
            Dispatcher.UIThread.RunJobs();
            Check(SummaryOf(summaryView) == "本次：测试轴 · 2 倍速 · 公会战正式战 · 结算页"
                && hookModel.PcrSelectionSummary == "本次：测试轴 · 2 倍速 · 公会战正式战 · 结算页"
                && summaryChanges > 0,
                "run_bar_subtitle_follows_end_mode");
            var summaryScene = (ComboBox)viewType
                .GetField("startSceneSelector", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(summaryView)!;
            summaryScene.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(SummaryOf(summaryView) == "本次：测试轴 · 2 倍速 · 训练模式 · 结算页",
                "run_bar_subtitle_follows_start_scene");
            var summarySpeed = (ComboBox)viewType
                .GetField("battleSpeed", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(summaryView)!;
            summarySpeed.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(SummaryOf(summaryView) == "本次：测试轴 · 1 倍速 · 训练模式 · 结算页",
                "run_bar_subtitle_follows_battle_speed");
            viewType.GetMethod("RenameConfig", BindingFlags.Instance | BindingFlags.NonPublic)!
                .Invoke(summaryView, new object?[] { "改名轴" });
            Check(SummaryOf(summaryView) == "本次：改名轴 · 1 倍速 · 训练模式 · 结算页",
                "run_bar_subtitle_follows_config_rename");
            PcrAxisLibrarySession.Load(summaryConfig).SetStartSettings(
                PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneUnset);
            reloadHook.Invoke(summaryView, null);
            Check(SummaryOf(summaryView) == "本次：改名轴 · 2 倍速 · 未选场景 · 结算页",
                "run_bar_subtitle_shows_unset_scene_and_reverts_unsaved_speed");
            var emptyConfig = Path.Combine(summaryRoot, "empty-config");
            var emptyView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(emptyConfig), emptyConfig });
            Check(SummaryOf(emptyView) == "本次：尚无轴配置" && SummaryOf(emptyView).Length < 20,
                "run_bar_subtitle_without_config_stays_short");
            // The idle title is now a run status, never the same text as the subtitle.
            var items = new ObservableCollection<DragItemViewModel>();
            typeof(TaskQueueViewModel).GetField("_taskItemViewModels", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(hookModel, items);
            Check(hookModel.PcrRunStatus == "尚未开始" && hookModel.PcrRunStatus != hookModel.PcrSelectionSummary,
                "run_bar_title_starts_not_started");
            hookModel.IsRunning = true;
            Check(hookModel.PcrRunStatus == "准备中…", "run_bar_title_preparing");
            hookModel.IsRunning = false;
            var task = (DragItemViewModel)RuntimeHelpers.GetUninitializedObject(typeof(DragItemViewModel));
            typeof(DragItemViewModel).GetField("_interfaceItem", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(task, new MaaInterface.MaaInterfaceTask { Entry = "PCRAlphaEntry" });
            items.Add(task);
            task.RunState = TaskRunState.Running;
            Check(hookModel.PcrRunStatus == "进行中", "run_bar_title_running");
            task.RunState = TaskRunState.Succeeded;
            Check(hookModel.PcrRunStatus == "已完成", "run_bar_title_succeeded");
            task.RunState = TaskRunState.Failed;
            Check(hookModel.PcrRunStatus == "未完成", "run_bar_title_failed");
            task.RunState = TaskRunState.Stopped;
            Check(hookModel.PcrRunStatus == "已停止", "run_bar_title_stopped");
            task.RunState = TaskRunState.Skipped;
            Check(hookModel.PcrRunStatus == "已跳过", "run_bar_title_skipped");
            task.RunState = TaskRunState.None;
            Check(hookModel.PcrRunStatus == "尚未开始", "run_bar_title_idle_again");
            var hookView = constructor.Invoke(new object?[] { repository, PcrAxisRunner.StatePath(hookConfig), hookConfig });
            var hookBox = (TextBox)viewType
                .GetField("battleSecondsBox", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(hookView)!;
            var hookPreview = (TextBlock)viewType
                .GetField("battlePreviewNote", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(hookView)!;
            var hookNotified = 0;
            typeof(TaskQueueViewModel).GetProperty("PcrAxisRunEnded", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(hookModel, new Action(() =>
                {
                    hookNotified++;
                    refreshReturnAfterRun.Invoke(hookView, null);
                }));
            PcrAxisStartGuard HookGuard() => (PcrAxisStartGuard)(requireGuard.Invoke(hookView, null)
                ?? throw new InvalidOperationException("axis_view_hook_guard_missing"));
            var finishAxisRun = typeof(MFAAvalonia.Extensions.MaaFW.MaaProcessor).GetMethod("FinishAxisRun",
                BindingFlags.Static | BindingFlags.NonPublic)!;
            Check(finishAxisRun != null, "finish_axis_run_helper_available");
            Check(hookBox.Text == "110" && hookPreview.IsVisible
                && hookPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 1/1 步",
                "hook_view_starts_with_saved_return_value_and_preview");
            // A stop/idle assignment that was already false must not clear a filled value.
            hookModel.IsRunning = false;
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70,
                "idle_vm_false_does_not_clear_filled_return_value");
            // P0: the exact Owner startup sequence true -> false before the handoff.
            hookModel.IsRunning = true;
            hookModel.IsRunning = false;
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70 && hookNotified == 0,
                "startup_intermediate_false_keeps_battle_seconds_on_disk");
            Check(LibraryOf(hookView)!.BattleSeconds == 70 && hookBox.Text == "110"
                && hookPreview.IsVisible && hookPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 1/1 步",
                "startup_intermediate_false_keeps_page_value_and_preview");
            var startupGuard = HookGuard();
            Check((int?)startupGuard.Request["battle_seconds"] == 70
                && (string?)startupGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
                && (string?)startupGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation,
                "guard_still_passes_after_startup_intermediate_false");
            // The same sequence with explicit 130 (return mode at T=90) must also let Start proceed.
            PcrAxisLibrarySession.Load(hookConfig).SetBattleSeconds(90);
            reloadHook.Invoke(hookView, null);
            Check(hookBox.Text == "130" && hookPreview.IsVisible
                && hookPreview.Text == "返时 1:30 → 整体前移 0 秒，可执行 1/1 步",
                "explicit_130_return_mode_loaded_before_startup_check");
            hookModel.IsRunning = true;
            hookModel.IsRunning = false;
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 90 && hookNotified == 0
                && hookBox.Text == "130" && (int?)HookGuard().Request["battle_seconds"] == 90
                && (bool?)HookGuard().Request["return_mode"] == true,
                "explicit_130_return_mode_survives_startup_intermediate_false");
            // Training scene: an intermediate false keeps the stored page value too
            // (the request itself remains fixed to 90).
            PcrAxisLibrarySession.Load(hookConfig).SetStartSettings(
                PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneTraining);
            PcrAxisLibrarySession.Load(hookConfig).SetBattleSeconds(70);
            reloadHook.Invoke(hookView, null);
            Check(!hookBox.IsVisible && hookBox.Text == "" && !hookPreview.IsVisible,
                "training_loaded_before_startup_check");
            hookModel.IsRunning = true;
            hookModel.IsRunning = false;
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70 && hookNotified == 0
                && (int?)HookGuard().Request["battle_seconds"] == 90
                && (string?)HookGuard().Request["start_scene"] == PcrAxisRunner.StartSceneTraining,
                "training_startup_intermediate_false_keeps_stored_value");
            // Simulation uses the 返时栏 too: stored T=70 with formation shows the
            // preview and survives the same startup intermediate false; the guard
            // builds a request carrying battle_seconds=70.
            PcrAxisLibrarySession.Load(hookConfig).SetStartSettings(
                PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanSimulation);
            reloadHook.Invoke(hookView, null);
            Check(hookBox.IsVisible && hookBox.IsEnabled && hookBox.Text == "110"
                && hookPreview.IsVisible
                && hookPreview.Text == "返时 1:10 → 整体前移 20 秒，可执行 1/1 步",
                "simulation_loaded_return_preview_before_startup_check");
            hookModel.IsRunning = true;
            hookModel.IsRunning = false;
            var simulationStartupGuard = HookGuard();
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70 && hookNotified == 0
                && hookBox.Text == "110" && hookPreview.IsVisible
                && (int?)simulationStartupGuard.Request["battle_seconds"] == 70
                && (string?)simulationStartupGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanSimulation
                && (string?)simulationStartupGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation,
                "simulation_startup_intermediate_false_keeps_return_value_and_preview");
            // Back to formal for the real finalizer path.
            PcrAxisLibrarySession.Load(hookConfig).SetStartSettings(
                PcrAxisRunner.StartPageFormation, PcrAxisRunner.StartSceneClanFormal);
            reloadHook.Invoke(hookView, null);
            Check(hookBox.Text == "110" && hookPreview.IsVisible, "return_value_ready_for_real_finalizer");
            // P2 regression: an idle Stop (tray/monitor/dispose before any run
            // started) can still reach the finalizer with _isTaskRunActive == 0.
            // runActive=false must keep the 返时 the user readied for the next run
            // and must not refresh the input/preview away.
            finishAxisRun.Invoke(null, new object?[] { hookModel, PcrAxisRunner.ProfileId, false });
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70 && hookNotified == 0
                && hookBox.Text == "110" && hookPreview.IsVisible
                && LibraryOf(hookView)!.BattleSeconds == 70,
                "idle_finalize_without_active_run_keeps_battle_seconds_and_page");
            finishAxisRun.Invoke(null, new object?[] { null, PcrAxisRunner.ProfileId, false });
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70,
                "idle_finalize_without_view_model_keeps_battle_seconds");
            // Stop may already have set IsRunning false; the real finalizer must
            // still clear the field and notify the page exactly once.
            hookModel.IsRunning = false;
            Check(hookNotified == 0 && PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70,
                "isrunning_false_alone_keeps_value_until_real_finalizer");
            finishAxisRun.Invoke(null, new object?[] { hookModel, PcrAxisRunner.ProfileId, true });
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == null
                && !File.ReadAllText(PcrAxisLibrarySession.IndexPath(hookConfig))
                    .Contains("battle_seconds", StringComparison.Ordinal)
                && hookNotified == 1,
                "real_finalizer_clears_battle_seconds_and_notifies_even_when_isrunning_false");
            Check(hookBox.Text == "" && hookBox.IsVisible && hookBox.IsEnabled
                && !hookPreview.IsVisible && LibraryOf(hookView)!.BattleSeconds == null
                && PcrAxisLibrarySession.Load(hookConfig).StartScene == PcrAxisRunner.StartSceneClanFormal
                && PcrAxisLibrarySession.Load(hookConfig).ActiveId == hookEntry.Config.Id,
                "real_finalizer_refreshes_page_and_keeps_other_settings");
            // After the real finalizer cleared the field to null, the next run no
            // longer needs a filled 返时: the guard builds the default 90.
            var afterFinalizerGuard = HookGuard();
            Check((int?)afterFinalizerGuard.Request["battle_seconds"] == 90
                && (string?)afterFinalizerGuard.Request["start_scene"] == PcrAxisRunner.StartSceneClanFormal
                && (string?)afterFinalizerGuard.Request["start_page"] == PcrAxisRunner.StartPageFormation
                && hookBox.Text == "" && LibraryOf(hookView)!.BattleSeconds == null,
                "finalizer_cleared_return_next_start_defaults_to_90");
            // Another profile's finalizer (or a plain run end) never clears the axis
            // setting and never notifies the axis page.
            var otherProfileModel = HookModel("pcr-alpha-v1");
            var otherNotified = 0;
            typeof(TaskQueueViewModel).GetProperty("PcrAxisRunEnded", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(otherProfileModel, new Action(() => otherNotified++));
            PcrAxisLibrarySession.Load(hookConfig).SetBattleSeconds(70);
            otherProfileModel.IsRunning = true;
            otherProfileModel.IsRunning = false;
            finishAxisRun.Invoke(null, new object?[] { otherProfileModel, "pcr-alpha-v1", true });
            Dispatcher.UIThread.RunJobs();
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70 && otherNotified == 0,
                "other_profile_run_end_keeps_axis_battle_seconds");
            // Owner Release is resource cleanup only, not the run-end storage hook:
            // an early pre-handoff Release after a failed start must not consume the
            // value that a later accepted Start still needs.
            var ownerType = typeof(PcrAlphaOwner);
            var ownerCurrent = ownerType.GetField("current", BindingFlags.Static | BindingFlags.NonPublic)!;
            Check(ownerCurrent.GetValue(null) == null, "owner_idle_before_release_hook_check");
            var ownerSessionType = ownerType.GetNestedType("Session", BindingFlags.NonPublic)!;
            var ownerConfigType = ownerType.GetNestedType("ValidatedConfig", BindingFlags.NonPublic)!;
            var ownerProcessor = (MFAAvalonia.Extensions.MaaFW.MaaProcessor)RuntimeHelpers.GetUninitializedObject(
                typeof(MFAAvalonia.Extensions.MaaFW.MaaProcessor));
            object? ownerSession = null;
            try
            {
                var ownerSelection = new JObject { ["kind"] = PcrAxisRunner.Kind };
                var ownerConfiguration = Activator.CreateInstance(ownerConfigType,
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic, null, new object?[] { "{}" }, null)!;
                var ownerConsent = new PcrStartConsent("", "", Array.Empty<string>(), false);
                ownerSession = Activator.CreateInstance(ownerSessionType,
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic, null,
                    new object?[] { ownerProcessor, ownerSelection, ownerConfiguration, ownerConsent,
                        PcrAxisRunner.RawGzipBackend }, null)!;
                ownerCurrent.SetValue(null, ownerSession);
                PcrAlphaOwner.Release(ownerProcessor);
                Check(ownerCurrent.GetValue(null) == null
                    && PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70,
                    "owner_release_does_not_clear_battle_seconds");
            }
            finally
            {
                ownerCurrent.SetValue(null, null);
                if (ownerSession != null)
                    ((System.Threading.CancellationTokenSource)ownerSessionType.GetField("Cancel")!
                        .GetValue(ownerSession)!).Dispose();
            }
            // Releasing another profile's session must never clear the axis 返时.
            PcrAxisLibrarySession.Load(hookConfig).SetBattleSeconds(70);
            object? otherOwnerSession = null;
            try
            {
                var otherOwnerSelection = new JObject { ["selected_modules"] = new JArray("rewards") };
                var otherOwnerConfiguration = Activator.CreateInstance(ownerConfigType,
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic, null, new object?[] { "{}" }, null)!;
                var otherOwnerConsent = new PcrStartConsent("", "", Array.Empty<string>(), false);
                otherOwnerSession = Activator.CreateInstance(ownerSessionType,
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic, null,
                    new object?[] { ownerProcessor, otherOwnerSelection, otherOwnerConfiguration, otherOwnerConsent,
                        PcrAxisRunner.RawGzipBackend }, null)!;
                ownerCurrent.SetValue(null, otherOwnerSession);
                PcrAlphaOwner.Release(ownerProcessor);
                Check(ownerCurrent.GetValue(null) == null
                    && PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == 70,
                    "owner_release_of_other_profile_keeps_axis_battle_seconds");
            }
            finally
            {
                ownerCurrent.SetValue(null, null);
                if (otherOwnerSession != null)
                    ((System.Threading.CancellationTokenSource)ownerSessionType.GetField("Cancel")!
                        .GetValue(otherOwnerSession)!).Dispose();
            }
            // The finalizer clears on disk even when no view model/page can be
            // notified (hidden/not-created page still ends with the field removed).
            finishAxisRun.Invoke(null, new object?[] { null, PcrAxisRunner.ProfileId, true });
            Check(PcrAxisLibrarySession.Load(hookConfig).BattleSeconds == null
                && !File.ReadAllText(PcrAxisLibrarySession.IndexPath(hookConfig))
                    .Contains("battle_seconds", StringComparison.Ordinal),
                "finalizer_without_view_still_clears_battle_seconds_on_disk");
        }
        finally { configDirField.SetValue(null, previousConfigDirectory); }

        // The task-queue Start entry calls the view guard: no page guard blocks Start,
        // the page's own rejection reaches the caller, and a present guard passes on.
        var guardVm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        var guardProperty = typeof(TaskQueueViewModel).GetProperty("PcrAxisStartGuard",
            BindingFlags.Instance | BindingFlags.NonPublic)!;
        var vmGuardMethod = typeof(TaskQueueViewModel).GetMethod("PcrAxisStartGuardForStart",
            BindingFlags.Instance | BindingFlags.NonPublic)!;
        void RejectVmGuard(string expected, string name)
        {
            try { vmGuardMethod.Invoke(guardVm, null); }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message.Contains(expected, StringComparison.Ordinal))
            { count++; return; }
            throw new InvalidOperationException("axis_view_vm_guard_expected_" + name);
        }
        RejectVmGuard("尚未载入", "start_without_axis_page");
        guardProperty.SetValue(guardVm, new Func<PcrAxisStartGuard?>(() => null));
        RejectVmGuard("尚未载入", "start_without_page_guard");
        guardProperty.SetValue(guardVm, new Func<PcrAxisStartGuard?>(() =>
            throw new InvalidOperationException("打轴器页面有未保存的修改，拒绝开始。")));
        RejectVmGuard("未保存的修改", "start_propagates_page_rejection");
        guardProperty.SetValue(guardVm, new Func<PcrAxisStartGuard?>(() => reviewed));
        var passedGuard = (PcrAxisStartGuard?)vmGuardMethod.Invoke(guardVm, null);
        Check(ReferenceEquals(passedGuard, reviewed),
            "start_uses_the_page_guard_result");

        // P2: the emulator manager read is bounded even when the child keeps its pipes
        // open. A 6 s command must be killed at the 5 s bound and reported as a timeout
        // instead of blocking the caller (which holds the Owner lock) until it exits.
        if (OperatingSystem.IsWindows())
        {
            var managerRead = typeof(PcrAlphaOwner).Assembly
                .GetType("MFAAvalonia.Pcr.PcrCaptureExtras", true)!
                .GetMethod("ReadManagerOutput", BindingFlags.Static | BindingFlags.NonPublic)!;
            var shell = Environment.GetEnvironmentVariable("ComSpec")
                ?? Path.Combine(Environment.SystemDirectory, "cmd.exe");
            var watch = System.Diagnostics.Stopwatch.StartNew();
            var timedOut = false;
            try
            {
                managerRead.Invoke(null, new object?[] { shell, new[] { "/c", "ping -n 7 127.0.0.1 >nul" },
                    Encoding.UTF8, "manager_start_failed", "manager_timeout", "manager_result_failed" });
            }
            catch (TargetInvocationException ex) when (ex.InnerException is InvalidOperationException inner
                && inner.Message == "manager_timeout")
            { timedOut = true; }
            watch.Stop();
            Check(timedOut && watch.Elapsed >= TimeSpan.FromSeconds(4)
                && watch.Elapsed < TimeSpan.FromSeconds(9), "manager_read_timeout_is_bounded");
        }

        Console.WriteLine($"Axis view checks passed: {count}; fixture={root}; controller/agent/grant/session starts=0");
    }
}
