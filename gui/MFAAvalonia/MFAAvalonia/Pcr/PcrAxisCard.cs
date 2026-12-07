using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace MFAAvalonia.Pcr;

// Read-only Markdown axis card for sharing/review: 角色 + 开局 + 轴表. It is strictly
// display-only and never parsed back — import uses the JSON axis file or share code,
// so the card can optimize for human reading without becoming a second data format.
internal static class PcrAxisCard
{
    internal static string Markdown(PcrAxisDocument document, PcrAxisCatalog catalog, string name,
        bool confirmed, DateTimeOffset exportedAt)
    {
        var units = document.Units ?? new List<int>();
        if (units.Count != 5) throw new InvalidOperationException("请先选满五人再导出轴卡。");
        var stars = document.Stars ?? new List<int>();
        var opening = document.SetByUnit ?? new Dictionary<string, bool>(StringComparer.Ordinal);
        var steps = document.Axis ?? new List<PcrAxisStep>();
        var builder = new StringBuilder();
        builder.Append("# 打轴器轴卡 · 配置「").Append(name).Append("」\n\n");
        builder.Append("导出时间：")
            .Append(exportedAt.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture)).Append('\n');
        builder.Append("状态：").Append(confirmed ? "已核对保存" : "未核对").Append('\n');
        builder.Append("五人（游戏内从左到右 ⑤→①）：\n");
        for (var station = 5; station >= 1; station--)
        {
            var unitId = units[station - 1];
            builder.Append("- ").Append(Circled(station)).Append(' ').Append(catalog.NameOf(unitId))
                .Append('（').Append(unitId.ToString(CultureInfo.InvariantCulture)).Append("）★")
                .Append((station <= stars.Count ? stars[station - 1] : 5).ToString(CultureInfo.InvariantCulture))
                .Append('\n');
        }
        builder.Append('\n').Append("开局：倍速 ").Append(document.BattleSpeed.ToString(CultureInfo.InvariantCulture))
            .Append(" · AUTO ").Append(OnOff(document.Auto)).Append(" · SET ");
        for (var station = 5; station >= 1; station--)
        {
            builder.Append(Circled(station)).Append(Flag(Sets(station, units, opening)));
            if (station > 1) builder.Append(' ');
        }
        builder.Append("\n\n");
        builder.Append("| 游戏时间 | 剩余 | 触发 | ⑤ | ④ | ③ | ② | ① | AUTO |\n");
        builder.Append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n");
        // The saved step keeps only the change from the previous row; the card shows the
        // absolute state after each step, exactly like the editor table.
        var running = new Dictionary<string, bool>(StringComparer.Ordinal);
        foreach (var unitId in units)
        {
            var key = unitId.ToString(CultureInfo.InvariantCulture);
            running[key] = opening.TryGetValue(key, out var flag) && flag;
        }
        var auto = document.Auto;
        var overWindow = 0;
        foreach (var step in steps)
        {
            foreach (var (key, flag) in step.SetByUnit ?? new Dictionary<string, bool>(StringComparer.Ordinal))
                running[key] = flag;
            if (step.Auto is { } stepAuto) auto = stepAuto;
            if (step.RemainingSeconds > PcrAxisRunner.MaxExecutableSeconds) overWindow++;
            builder.Append("| ").Append(Clock(step.RemainingSeconds)).Append(" | ")
                .Append(step.RemainingSeconds.ToString(CultureInfo.InvariantCulture)).Append(" | ")
                .Append(Trigger(step, catalog)).Append(" |");
            for (var station = 5; station >= 1; station--)
            {
                var key = units[station - 1].ToString(CultureInfo.InvariantCulture);
                builder.Append(' ').Append(Flag(running.TryGetValue(key, out var on) && on)).Append(" |");
            }
            builder.Append(' ').Append(OnOff(auto)).Append(" |\n");
        }
        builder.Append("\n## 说明\n");
        builder.Append("- SET／AUTO 均为该行执行后的绝对状态（○=SET 开，×=SET 关）；同一游戏时间有多行时按表中从上到下依次执行，请勿重排或去重。\n");
        builder.Append("- 跳秒行不核对 UB：到记录秒后等待所填毫秒数，再套用该行状态。\n");
        builder.Append("- “剩余”是游戏倒计时秒数；游戏画面显示为“游戏时间”列。\n");
        if (overWindow > 0)
            builder.Append("- 本轴有 ").Append(overWindow.ToString(CultureInfo.InvariantCulture))
                .Append(" 步剩余秒数超过 ").Append(PcrAxisRunner.MaxExecutableSeconds.ToString(CultureInfo.InvariantCulture))
                .Append("，实际无法执行（开局暂停约消耗 1 秒）；开始前会被拒绝，请改到 ")
                .Append(PcrAxisRunner.MaxExecutableSeconds.ToString(CultureInfo.InvariantCulture))
                .Append(" 或以内。\n");
        if (steps.Count == 0) builder.Append("- 本轴没有步骤，只包含开局设置。\n");
        builder.Append("- 本卡仅供查看；导入请使用打轴器“导出 → 复制分享码”。\n");
        return builder.ToString();
    }

    private static string Trigger(PcrAxisStep step, PcrAxisCatalog catalog)
    {
        if (step.UnitId == PcrAxisRunner.DelayUnitId)
            return step.DelayMs is { } delay
                ? "跳秒 " + delay.ToString(CultureInfo.InvariantCulture) + "ms"
                : "跳秒";
        return catalog.NameOf(step.UnitId) + "（" + step.UnitId.ToString(CultureInfo.InvariantCulture) + "）UB";
    }

    private static bool Sets(int station, List<int> units, Dictionary<string, bool> opening)
        => opening.TryGetValue(units[station - 1].ToString(CultureInfo.InvariantCulture), out var flag) && flag;

    private static string Clock(int remainingSeconds)
        => (remainingSeconds / 60).ToString(CultureInfo.InvariantCulture) + ":"
            + (remainingSeconds % 60).ToString("00", CultureInfo.InvariantCulture);

    private static string OnOff(bool value) => value ? "开" : "关";
    private static string Flag(bool value) => value ? "○" : "×";

    private static string Circled(int value) => value switch
    {
        1 => "①", 2 => "②", 3 => "③", 4 => "④", 5 => "⑤",
        _ => value.ToString(CultureInfo.InvariantCulture)
    };
}
