using System;
using System.Collections.Generic;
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
        // contract's labels/order, defaulting to 魔物详情页面 + 自动识别.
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
                .SequenceEqual(new[] { "自动识别", "训练模式", "公会战模拟战", "公会战正式战", "大家的训练场" }),
            "start_scene_selector_order_and_labels");
        Check(startPageSelector.SelectedIndex == 1 && startPageSelector.SelectedItem?.ToString() == "魔物详情页面"
            && startSceneSelector.SelectedIndex == 0 && startSceneSelector.SelectedItem?.ToString() == "自动识别"
            && library!.StartPage == PcrAxisRunner.DefaultStartPage
            && library.StartScene == PcrAxisRunner.DefaultStartScene,
            "start_settings_default_to_boss_detail_and_auto");
        Check(startNote.Text == PcrAxisRunner.StartDescription(
                PcrAxisRunner.DefaultStartPage, PcrAxisRunner.DefaultStartScene),
            "start_note_explains_the_default_selection");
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
        // 战斗倍速 defaults to 1x and sits between the 轴顺序编辑器 heading and the table.
        var speedBox = (ComboBox)viewType
            .GetField("battleSpeed", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        Check(speedBox.SelectedIndex == 0, "battle_speed_defaults_to_one");
        Check(((PcrAxisDocument)capture.Invoke(view, null)!).BattleSpeed == 1, "capture_default_battle_speed");
        var speedParent = speedBox.GetLogicalParent() as Control;
        var rootPanel = speedParent?.GetLogicalParent() as StackPanel;
        var axisFrame = (Control)viewType
            .GetField("axisFrame", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(view)!;
        var heading = rootPanel?.Children.OfType<TextBlock>().FirstOrDefault(text => text.Text == "轴顺序编辑器");
        Check(speedParent != null && rootPanel != null && heading != null
            && heading.GetLogicalParent() == rootPanel
            && rootPanel.Children.IndexOf(speedParent) < rootPanel.Children.IndexOf(axisFrame)
            && rootPanel.Children.IndexOf(heading) < rootPanel.Children.IndexOf(speedParent),
            "battle_speed_sits_between_heading_and_axis_table");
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
        Check(secondRowType.GetProperty("DelayMs")!.GetValue(secondRow) is int delay && delay == 200,
            "delay_step_loads_its_delay");
        Check(secondRowType.GetProperty("UnitId")!.GetValue(secondRow) == null, "delay_step_has_no_character");
        var triggerTexts = ((Control)secondRowType.GetProperty("Trigger")!.GetValue(secondRow)!)
            .GetLogicalDescendants().OfType<TextBlock>().Select(text => text.Text ?? "").ToArray();
        Check(triggerTexts.Contains("跳秒 200ms"), "delay_trigger_shows_delay");
        selectStepTrigger.Invoke(view, new object?[] { secondRow, null, 350 });
        Check(secondRowType.GetProperty("DelayMs")!.GetValue(secondRow) is int changed && changed == 350,
            "delay_trigger_can_be_edited");
        var bossCaptured = (PcrAxisDocument)capture.Invoke(view, null)!;
        Check(bossCaptured.Axis[1].UnitId == PcrAxisRunner.DelayUnitId
            && bossCaptured.Axis[1].DelayMs == 350, "capture_delay_step");
        PcrAxisRunner.Validate(bossCaptured, catalog);
        selectStepTrigger.Invoke(view, new object?[] { secondRow, null, 200 });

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
                && (string?)startRequest["start_scene"] == PcrAxisRunner.DefaultStartScene,
                "saved_view_start_request_defaults_to_boss_detail_and_auto");
            // 开始设置 saves immediately too; only the index changes, so the confirmed
            // document still allows Start and the request keeps the same axis.
            startPageSelector.SelectedIndex = 0;
            Dispatcher.UIThread.RunJobs();
            Check(startPageSelector.SelectedItem?.ToString() == "队伍编组页面"
                && PcrAxisLibrarySession.Load(configDirectory).StartPage == PcrAxisRunner.StartPageFormation
                && PcrAxisLibrarySession.Load(configDirectory).StartScene == PcrAxisRunner.DefaultStartScene,
                "start_page_switch_saves_immediately");
            Check(((string)viewType.GetProperty("StatusText", BindingFlags.Instance | BindingFlags.Public)!
                    .GetValue(view)!).Contains("开始设置已保存", StringComparison.Ordinal),
                "start_settings_switch_reports_status");
            Check(startNote.Text == PcrAxisRunner.StartDescription(
                    PcrAxisRunner.StartPageFormation, PcrAxisRunner.DefaultStartScene),
                "start_note_follows_the_selection");
            startSceneSelector.SelectedIndex = 2;
            Dispatcher.UIThread.RunJobs();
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
                && PcrAxisLibrarySession.Load(configDirectory).StartScene == PcrAxisRunner.DefaultStartScene,
                "start_settings_switch_back_to_defaults");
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
            && multiStartScene.SelectedItem?.ToString() == "自动识别", "multi_start_settings_start_at_defaults");
        multiStartPage.SelectedIndex = 0;
        Dispatcher.UIThread.RunJobs();
        multiStartScene.SelectedIndex = 4;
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

        // 剩余秒数：固定两字符框、无加减箭头；输入超出 0～89 立即压回边界，非法文本回退。
        var secondsBox = (TextBox)firstRowType.GetProperty("Seconds")!.GetValue(firstRow)!;
        Check(secondsBox.Width == 72 && secondsBox.Height == 32
            && secondsBox.TextAlignment == Avalonia.Media.TextAlignment.Center,
            "seconds_fixed_width_two_digit_box");
        secondsBox.Text = "130";
        Dispatcher.UIThread.RunJobs();
        Check(secondsBox.Text == "89", "seconds_typing_beyond_max_clamps_to_89");
        secondsBox.Text = "abc";
        normalizeSeconds.Invoke(view, new object?[] { firstRow });
        Check(secondsBox.Text == "89", "seconds_invalid_text_falls_back_to_valid_value");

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
        Check(Guard().ConfigId == guardId && Guard().ConfigName == LibraryOf(guardView)!.ActiveName,
            "guard_allows_the_clean_confirmed_config");
        // A dirty page would make Start run the previous save: refuse, then 还原 passes.
        toggleOpeningAuto.Invoke(guardView, null);
        RejectGuard("未保存的修改", "dirty_axis_page");
        reload.Invoke(guardView, null);
        Check(Guard().ConfigId == guardId, "guard_allows_after_revert");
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
        guardProperty.SetValue(guardVm, new Func<PcrAxisStartGuard?>(() => new PcrAxisStartGuard(guardId, "页内配置")));
        var passedGuard = (PcrAxisStartGuard?)vmGuardMethod.Invoke(guardVm, null);
        Check(passedGuard != null && passedGuard.ConfigId == guardId && passedGuard.ConfigName == "页内配置",
            "start_uses_the_page_guard_result");

        // P2: the emulator manager read is bounded even when the child keeps its pipes
        // open. A 6 s command must be killed at the 5 s bound and reported as a timeout
        // instead of blocking the caller (which holds the Owner lock) until it exits.
        if (OperatingSystem.IsWindows())
        {
            var managerRead = typeof(PcrAlphaOwner).Assembly
                .GetType("MFAAvalonia.Pcr.PcrMuMuDisplay", true)!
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
