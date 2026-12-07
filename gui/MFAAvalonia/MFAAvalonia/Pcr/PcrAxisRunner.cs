using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

// The axis runner is a fourth fixed profile. This file owns its saved data and the
// canonical execution request built from it; the request is data only and grants
// nothing. IconPath, SearchAreaWidth, Attribute and Playable are presentation/ordering
// facts: icons come from the packed roster, the normal-attack distance and the
// playable-character list from the locally validated CN master database, and the
// element from the packed roster. Validation and saving stay keyed on
// UnitId and the roster hash.
public sealed record PcrAxisUnit(int UnitId, string Name, string DisplayName, string SearchText, string? IconPath,
    int SearchAreaWidth, int Attribute, bool Playable)
{
    public override string ToString() => DisplayName;
}

public sealed class PcrAxisCatalog
{
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private readonly Dictionary<int, PcrAxisUnit> byId;
    private PcrAxisCatalog(IReadOnlyList<PcrAxisUnit> units, string sourceSha256, string? unitFactsError,
        IReadOnlyDictionary<int, string> attributeNames)
    {
        Units = units; SourceSha256 = sourceSha256; UnitFactsError = unitFactsError;
        AttributeNames = attributeNames;
        byId = units.ToDictionary(unit => unit.UnitId);
    }
    public IReadOnlyList<PcrAxisUnit> Units { get; }
    public string SourceSha256 { get; }
    // Normal-attack distances are only needed to sort the team; a missing or
    // damaged local game database must never block the axis configuration.
    public string? UnitFactsError { get; }
    public bool HasUnitFacts => Units.Any(unit => unit.SearchAreaWidth > 0);
    // 1=火 2=水 3=风 4=光 5=暗.
    public IReadOnlyDictionary<int, string> AttributeNames { get; }
    public bool HasAttributes => AttributeNames.Count > 0;
    public PcrAxisUnit? Find(int unitId) => byId.TryGetValue(unitId, out var unit) ? unit : null;
    public string NameOf(int unitId) => byId.TryGetValue(unitId, out var unit)
        ? unit.DisplayName : unitId.ToString(CultureInfo.InvariantCulture);
    public static PcrAxisCatalog Load(string repository) => LoadFrom(Path.GetFullPath(repository));

    public static PcrAxisCatalog LoadFrom(string repositoryRoot)
    {
        if (string.IsNullOrWhiteSpace(repositoryRoot) || !Path.IsPathFullyQualified(repositoryRoot))
            throw new InvalidDataException("角色目录需要 checkout 或安装目录的绝对路径。");
        var pack = Path.Combine(repositoryRoot, "assets", "labyrinth", "character-pack");
        var bytes = ReadFile(Path.Combine(pack, "characters.landosolroster.json"), "原角色目录");
        JObject root;
        try
        {
            using var stream = new MemoryStream(bytes);
            using var text = new StreamReader(stream, StrictUtf8);
            using var reader = new JsonTextReader(text) { DateParseHandling = DateParseHandling.None, MaxDepth = 24 };
            root = JObject.Load(reader, new JsonLoadSettings { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            if (reader.Read()) throw new InvalidDataException("原角色目录后有多余内容。");
        }
        catch (Exception ex) when (ex is JsonException or DecoderFallbackException)
        { throw new InvalidDataException("原角色目录格式无效或字段重复。", ex); }
        if (root["schemaVersion"]?.Type != JTokenType.Integer || (int)root["schemaVersion"]! != 1
            || root["characters"] is not JArray rows || rows.Count is < 1 or > 2000)
            throw new InvalidDataException("原角色目录版本或角色列表无效。");
        var icons = ReadIconPaths(pack);
        var widths = new Dictionary<int, int>();
        IReadOnlySet<int>? playableUnits = null;
        string? unitFactsError = null;
        try
        {
            var facts = PcrAxisUnitFacts.LoadInstalled(repositoryRoot);
            widths = new Dictionary<int, int>(facts.SearchAreaWidths);
            playableUnits = facts.PlayableUnitIds;
        }
        catch (Exception ex)
        {
            unitFactsError = ex.Message;
        }
        Dictionary<int, string> attributeNames;
        Dictionary<int, int>? legacyAttributes = null;
        // Current packed rosters carry the element themselves (FIRE/WATER/... strings or
        // the legacy 1-5 index); older checkouts without any element keep reading the
        // packed guide snapshot so its filter tabs stay available.
        if (rows.OfType<JObject>().Any(entry => RosterAttribute(entry["attribute"]) is not null))
            attributeNames = new() { [1] = "火", [2] = "水", [3] = "风", [4] = "光", [5] = "暗" };
        else
            legacyAttributes = ReadUnitAttributes(repositoryRoot, out attributeNames);
        var units = new List<PcrAxisUnit>();
        foreach (var row in rows)
        {
            if (row is not JObject entry) throw new InvalidDataException("原角色目录包含未知行。");
            if ((string?)entry["id"] is not { Length: > 0 and <= 8 } rawId
                || rawId.Any(c => c is < '0' or > '9') || rawId[0] == '0')
                throw new InvalidDataException("原角色目录编号无效。");
            var shortId = int.Parse(rawId, NumberStyles.None, CultureInfo.InvariantCulture);
            if (entry["name"] is not JValue nameToken || nameToken.Type != JTokenType.String
                || (string?)nameToken is not { Length: > 0 and <= 100 } name)
                throw new InvalidDataException("原角色目录名称无效。");
            if (entry["available"] is JValue available && available.Type == JTokenType.Boolean && !(bool)available)
                continue;
            // The pack keeps the four digit character id; battle plans use id * 100 + 1.
            var unitId = shortId * 100 + 1;
            if (shortId is <= 0 or > 1_000_000 || unitId is < 1 or > 100_000_000)
                throw new InvalidDataException("原角色目录编号超出范围。");
            if (shortId == 1000 || name == "未知角色") continue;
            var official = entry["officialName"] is JValue officialToken && officialToken.Type == JTokenType.String
                ? (string?)officialToken ?? "" : "";
            var aliases = entry["aliases"] is JArray aliasRows
                ? string.Join(" ", aliasRows.Values<string>().Where(alias => !string.IsNullOrWhiteSpace(alias)))
                : "";
            var display = official.Length > 0 ? official : name;
            var search = string.Join(" ", new[] { name, official, aliases }.Where(value => value.Length > 0));
            var attribute = legacyAttributes?.GetValueOrDefault(unitId)
                ?? RosterAttribute(entry["attribute"]) ?? 0;
            units.Add(new PcrAxisUnit(unitId, name, display, search, icons.GetValueOrDefault(rawId),
                widths.GetValueOrDefault(unitId), attribute,
                playableUnits is null || playableUnits.Contains(unitId)));
        }
        if (units.Count is < 1 or > 2000 || units.Select(unit => unit.UnitId).Distinct().Count() != units.Count)
            throw new InvalidDataException("原角色目录编号重复或数量异常。");
        units.Sort((left, right) => left.UnitId.CompareTo(right.UnitId));
        return new PcrAxisCatalog(units, Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant(),
            unitFactsError, attributeNames);
    }

    private static byte[] ReadFile(string path, string label)
    {
        if (!File.Exists(path)) throw new InvalidDataException(label + "缺失，请检查安装或 checkout 是否完整。");
        using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (file.Length is <= 0 or > 16 * 1024 * 1024) throw new InvalidDataException(label + "为空或超过 16 MiB。");
        var data = new byte[(int)file.Length];
        file.ReadExactly(data);
        if (file.ReadByte() != -1) throw new IOException(label + "读取时发生变化，请重试。");
        return data;
    }

    // Icons only decorate the picker, so a missing or malformed icons.json must
    // never block saving. Prefer PNG, then the 6/3/1 star variants.
    private static Dictionary<string, string> ReadIconPaths(string pack)
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        try
        {
            var indexPath = Path.Combine(pack, "icons.json");
            if (!File.Exists(indexPath)) return result;
            var index = JObject.Parse(File.ReadAllText(indexPath, Encoding.UTF8));
            if (index["characterIcons"] is not JArray rows) return result;
            var grouped = rows.OfType<JObject>()
                .Select(row => new
                {
                    Owner = (string?)row["ownerId"],
                    Variant = (string?)row["variant"] ?? "",
                    File = ((string?)row["file"])?.Replace('\\', '/'),
                    Png = (string?)row["format"] == "png"
                })
                .Where(row => !string.IsNullOrEmpty(row.Owner) && !string.IsNullOrEmpty(row.File))
                .GroupBy(row => row.Owner!);
            foreach (var group in grouped)
            {
                var file = group
                    .OrderBy(row => row.Png ? 0 : 1)
                    .ThenBy(row => row.Variant switch { "61" => 0, "31" => 1, "11" => 2, _ => 3 })
                    .Select(row => row.File!)
                    .First();
                result[group.Key] = Path.Combine(pack, file.Replace('/', Path.DirectorySeparatorChar));
            }
        }
        catch
        {
            result.Clear();
        }
        return result;
    }

    // The packed roster records the element either as the CN element key used by the
    // guide snapshot (FIRE/WATER/WIND/LIGHT/DARK) or as the legacy 1-5 index. A null,
    // missing or unknown value means the unit keeps no element (0) and is not filtered.
    private static int? RosterAttribute(JToken? token)
    {
        if (token is not JValue value) return null;
        if (value.Type == JTokenType.Integer && value.Value is long index && index is >= 1 and <= 5)
            return (int)index;
        if (value.Type != JTokenType.String || value.Value is not string name) return null;
        return name switch
        {
            "FIRE" => 1,
            "WATER" => 2,
            "WIND" => 3,
            "LIGHT" => 4,
            "DARK" => 5,
            _ => null
        };
    }

    // Element attributes (火/水/风/光/暗) come from the packed guide snapshot,
    // not from the master database. A missing snapshot only hides the filter tabs.
    private static Dictionary<int, int> ReadUnitAttributes(string repositoryRoot,
        out Dictionary<int, string> attributeNames)
    {
        var result = new Dictionary<int, int>();
        attributeNames = new Dictionary<int, string>();
        try
        {
            var guide = Path.Combine(repositoryRoot, "assets", "guide");
            if (!Directory.Exists(guide)) return result;
            var file = Directory.GetFiles(guide, "account-progress-*.json")
                .OrderBy(path => path, StringComparer.Ordinal)
                .LastOrDefault();
            if (file == null) return result;
            var bytes = ReadFile(file, "角色属性资料");
            JObject root;
            using (var stream = new MemoryStream(bytes))
            using (var text = new StreamReader(stream, StrictUtf8))
            using (var reader = new JsonTextReader(text) { DateParseHandling = DateParseHandling.None, MaxDepth = 12 })
            {
                root = JObject.Load(reader, new JsonLoadSettings
                    { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
                if (reader.Read()) return result;
            }
            if (root["unit_attributes"] is not JObject rows) return result;
            var names = new Dictionary<int, string>();
            if (root["attribute_names"] is JObject nameRows)
            {
                foreach (var property in nameRows.Properties())
                {
                    if (!int.TryParse(property.Name, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
                        || id is < 1 or > 5 || property.Value.Type != JTokenType.String
                        || (string?)property.Value is not { Length: > 0 and <= 8 } name) continue;
                    names[id] = name;
                }
            }
            foreach (var property in rows.Properties())
            {
                if (!int.TryParse(property.Name, NumberStyles.None, CultureInfo.InvariantCulture, out var unitId)
                    || unitId is < 1 or > 100_000_000 || property.Value.Type != JTokenType.Integer) continue;
                var attribute = (int)property.Value!;
                if (attribute is >= 1 and <= 5) result[unitId] = attribute;
            }
            if (result.Count == 0 || names.Count == 0)
            {
                result.Clear();
                names.Clear();
            }
            attributeNames = names;
        }
        catch
        {
            result.Clear();
            attributeNames.Clear();
        }
        return result;
    }

    public int Resolve(string text)
    {
        text = text.Trim();
        if (text.Length == 0) throw new InvalidDataException("角色尚未选择。");
        var tail = text.Split('·').Last().Trim();
        if (int.TryParse(tail, NumberStyles.None, CultureInfo.InvariantCulture, out var id) && byId.ContainsKey(id)) return id;
        var exact = Units.Where(unit => unit.DisplayName == text || unit.Name == text).ToArray();
        if (exact.Length == 1) return exact[0].UnitId;
        var loose = Units.Where(unit => unit.SearchText.Contains(text, StringComparison.OrdinalIgnoreCase)
            || unit.DisplayName.Contains(text, StringComparison.OrdinalIgnoreCase)).ToArray();
        if (exact.Length > 1 || loose.Length > 1) throw new InvalidDataException("角色名称对应多个形态，请选择带编号的一项。");
        if (loose.Length == 1) return loose[0].UnitId;
        throw new InvalidDataException("角色未对应原角色目录：" + text);
    }
}

public sealed class PcrAxisStep
{
    [JsonProperty("remaining_seconds")] public int RemainingSeconds { get; set; }
    [JsonProperty("unit_id")] public int UnitId { get; set; }
    // 跳秒 row delay in milliseconds; character rows save and send null.
    [JsonProperty("delay_ms")] public int? DelayMs { get; set; }
    [JsonProperty("action")] public string Action { get; set; } = PcrAxisRunner.UbAction;
    [JsonProperty("auto")] public bool? Auto { get; set; }
    [JsonProperty("set_by_unit")] public Dictionary<string, bool> SetByUnit { get; set; } = new(StringComparer.Ordinal);
}

public sealed class PcrAxisDocument
{
    // v1 documents migrate to explicit delay_ms; the screenshot scheme lives in the
    // MAA settings card, not in the axis document.
    public const int CurrentVersion = 2;
    [JsonProperty("version")] public int Version { get; set; } = CurrentVersion;
    [JsonProperty("units")] public List<int> Units { get; set; } = new();
    [JsonProperty("stars")] public List<int> Stars { get; set; } = new();
    [JsonProperty("battle_speed")] public int BattleSpeed { get; set; } = 1;
    [JsonProperty("auto")] public bool Auto { get; set; } = true;
    [JsonProperty("set_by_unit")] public Dictionary<string, bool> SetByUnit { get; set; } = new(StringComparer.Ordinal);
    [JsonProperty("axis")] public List<PcrAxisStep> Axis { get; set; } = new();
    [JsonProperty("confirmed_for")] public string? ConfirmedFor { get; set; }
}

public sealed record PcrAxisConfig(string Id, string Name);

// Read state of the local axis configuration library: the index names the active
// config, and each config is one document file. Legacy is true only while an old
// config/axis-runner.json is being read before the library is first written.
// EndMode/StartPage/StartScene are the page-level settings kept in the index; an
// old index without those fields reads as "full"/"boss_detail"/"auto", and none of
// the values is ever part of a document or its confirmation.
public sealed record PcrAxisLibraryState(
    IReadOnlyList<PcrAxisConfig> Configs,
    string? ActiveId,
    string? IndexStamp,
    string? LegacyDocumentPath,
    string? LegacyDocumentStamp,
    string EndMode = PcrAxisRunner.EndModeFull,
    string StartPage = PcrAxisRunner.DefaultStartPage,
    string StartScene = PcrAxisRunner.DefaultStartScene)
{
    public bool IsLegacy => LegacyDocumentPath != null;
    public PcrAxisConfig? Find(string id) => Configs.FirstOrDefault(config => config.Id == id);
    public PcrAxisConfig? Active => ActiveId == null ? null : Find(ActiveId);
}

// Multi-config library for the axis runner. The previous build stored exactly one
// config/axis-runner.json; this library keeps that file as an import source and
// moves to:
//   config/axis-runner/library.json          (index: active id + id/name list + page-level settings)
//   config/axis-runner/<16 hex id>.json      (the existing document format)
// Loading alone never writes. The first mutation imports a legacy document as
// "默认配置" and leaves the old file untouched as a rollback copy. All transitions
// reuse the document save path (expected file hash, atomic write, read-back) and
// reject a stale index stamp, so a changed library is never silently overwritten.
public sealed class PcrAxisLibrarySession
{
    public const int MaxConfigs = 50;
    public const int MaxNameLength = 40;
    public const string LegacyConfigId = "0000000000000000";
    public const string LegacyConfigName = "默认配置";
    private const int MaxIndexBytes = 1024 * 1024;
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static readonly HashSet<string> IndexKeys = new(StringComparer.Ordinal)
        { "version", "active", "configs", "start_page", "start_scene", "end_mode" };
    private static readonly HashSet<string> ConfigKeys = new(StringComparer.Ordinal) { "id", "name" };

    private readonly string configDirectory;
    private readonly string legacyPath;
    private PcrAxisLibraryState state;

    private PcrAxisLibrarySession(string configDirectory, string legacyPath, PcrAxisLibraryState state)
    {
        this.configDirectory = configDirectory;
        this.legacyPath = legacyPath;
        this.state = state;
    }

    public IReadOnlyList<PcrAxisConfig> Configs => state.Configs;
    public string? ActiveId => state.ActiveId;
    public string? ActiveName => state.Active?.Name;
    public string? IndexStamp => state.IndexStamp;
    public bool IsLegacy => state.IsLegacy;
    public string EndMode => state.EndMode;
    public string StartPage => state.StartPage;
    public string StartScene => state.StartScene;

    public static PcrAxisLibrarySession Load(string configDirectory)
        => Load(configDirectory, PcrAxisRunner.StatePath(configDirectory));

    public static PcrAxisLibrarySession Load(string configDirectory, string legacyPath)
    {
        if (string.IsNullOrWhiteSpace(configDirectory) || !Path.IsPathFullyQualified(configDirectory))
            throw new InvalidDataException("打轴器配置目录需要绝对路径。");
        var directory = Path.GetFullPath(configDirectory);
        var legacy = Path.GetFullPath(string.IsNullOrWhiteSpace(legacyPath)
            ? PcrAxisRunner.StatePath(directory) : legacyPath);
        return new PcrAxisLibrarySession(directory, legacy, ReadState(directory, legacy));
    }

    public static string DirectoryPath(string configDirectory)
        => Path.Combine(Path.GetFullPath(configDirectory), "axis-runner");

    public static string IndexPath(string configDirectory)
        => Path.Combine(DirectoryPath(configDirectory), "library.json");

    public static string ConfigPath(string configDirectory, string id)
    {
        if (!IsConfigId(id)) throw new InvalidDataException("打轴器配置编号无效。");
        return Path.Combine(DirectoryPath(configDirectory), id + ".json");
    }

    private static PcrAxisLibraryState ReadState(string configDirectory, string legacyPath)
    {
        var indexPath = IndexPath(configDirectory);
        if (File.Exists(indexPath))
        {
            var bytes = ReadFile(indexPath, "打轴器配置列表");
            if (bytes.Length > MaxIndexBytes) throw new InvalidDataException("打轴器配置列表超过 1 MiB。");
            var (configs, active, endMode, startPage, startScene) = ParseIndex(bytes);
            return new PcrAxisLibraryState(configs, active, PcrClanGuide.Hash(bytes), null, null, endMode,
                startPage, startScene);
        }
        if (File.Exists(legacyPath))
        {
            _ = PcrAxisRunner.Read(legacyPath, out var stamp);
            return new PcrAxisLibraryState(
                new[] { new PcrAxisConfig(LegacyConfigId, LegacyConfigName) },
                LegacyConfigId, null, legacyPath, stamp);
        }
        return new PcrAxisLibraryState(Array.Empty<PcrAxisConfig>(), null, null, null, null);
    }

    private static (List<PcrAxisConfig> Configs, string? ActiveId, string EndMode, string StartPage, string StartScene)
        ParseIndex(byte[] bytes)
    {
        JObject root;
        try
        {
            using var stream = new MemoryStream(bytes);
            using var text = new StreamReader(stream, StrictUtf8);
            using var reader = new JsonTextReader(text)
                { DateParseHandling = DateParseHandling.None, MaxDepth = 8 };
            root = JObject.Load(reader, new JsonLoadSettings
                { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            if (reader.Read()) throw new InvalidDataException("打轴器配置列表后有多余内容。");
        }
        catch (Exception ex) when (ex is JsonException or DecoderFallbackException)
        { throw new InvalidDataException("打轴器配置列表格式无效或字段重复，请保留原文件。", ex); }
        if (root.Properties().Any(property => !IndexKeys.Contains(property.Name)))
            throw new InvalidDataException("打轴器配置列表包含未知字段，请保留原文件。");
        if (root["version"]?.Type != JTokenType.Integer || (int)root["version"]! != 1)
            throw new InvalidDataException("不支持此打轴器配置列表版本。");
        // The ending is optional in the index: an old library without the field means
        // "full", while a present field must be one of the three known values.
        var endMode = PcrAxisRunner.EndModeFull;
        var endModeToken = root["end_mode"];
        if (endModeToken != null)
        {
            if (endModeToken.Type != JTokenType.String)
                throw new InvalidDataException("打轴器配置列表的结束设置无效，请保留原文件。");
            endMode = PcrAxisRunner.RequireEndMode((string?)endModeToken, "打轴器配置列表的结束设置");
        }
        // The starting page/scene are optional in the index too: an old library without
        // them reads as 魔物详情页面 + 自动识别 (the old behavior), while a present field
        // must be one of the known values.
        var startPage = PcrAxisRunner.DefaultStartPage;
        var startPageToken = root["start_page"];
        if (startPageToken != null)
        {
            if (startPageToken.Type != JTokenType.String)
                throw new InvalidDataException("打轴器配置列表的开始页面无效。");
            startPage = PcrAxisRunner.RequireStartPage((string?)startPageToken, "打轴器配置列表的开始页面");
        }
        var startScene = PcrAxisRunner.DefaultStartScene;
        var startSceneToken = root["start_scene"];
        if (startSceneToken != null)
        {
            if (startSceneToken.Type != JTokenType.String)
                throw new InvalidDataException("打轴器配置列表的开始场景无效。");
            startScene = PcrAxisRunner.RequireStartScene((string?)startSceneToken, "打轴器配置列表的开始场景");
        }
        if (root["configs"] is not JArray rows || rows.Count > MaxConfigs)
            throw new InvalidDataException("打轴器配置列表无效。");
        var configs = new List<PcrAxisConfig>();
        var ids = new HashSet<string>(StringComparer.Ordinal);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var token in rows)
        {
            if (token is not JObject row || row.Properties().Any(property => !ConfigKeys.Contains(property.Name))
                || row["id"]?.Type != JTokenType.String || row["name"]?.Type != JTokenType.String)
                throw new InvalidDataException("打轴器配置列表条目无效，请保留原文件。");
            var id = (string)row["id"]!;
            var name = (string)row["name"]!;
            if (!IsConfigId(id) || !IsConfigName(name))
                throw new InvalidDataException("打轴器配置列表条目无效，请保留原文件。");
            if (!ids.Add(id)) throw new InvalidDataException("打轴器配置列表编号重复，请保留原文件。");
            if (!names.Add(name)) throw new InvalidDataException("打轴器配置列表名称重复，请保留原文件。");
            configs.Add(new PcrAxisConfig(id, name));
        }
        string? active;
        var activeToken = root["active"];
        if (activeToken == null || activeToken.Type is JTokenType.Null) active = null;
        else if (activeToken.Type == JTokenType.String) active = (string)activeToken!;
        else throw new InvalidDataException("打轴器当前配置无效，请保留原文件。");
        if (configs.Count == 0)
        {
            if (active != null) throw new InvalidDataException("打轴器当前配置无效，请保留原文件。");
        }
        else if (active == null || !ids.Contains(active))
            throw new InvalidDataException("打轴器当前配置缺失，请保留原文件。");
        return (configs, active, endMode, startPage, startScene);
    }

    private static bool IsConfigId(string value)
        => value.Length == 16 && value.All(character => character is >= '0' and <= '9' or >= 'a' and <= 'f');

    private static bool IsConfigName(string value)
        => value.Length is >= 1 and <= MaxNameLength && value.Trim() == value
            && !value.Any(char.IsControl);

    private static string NormalizeName(string? value)
    {
        var name = (value ?? "").Trim();
        if (name.Length is 0 or > MaxNameLength)
            throw new InvalidDataException("打轴器配置名称需为 1～" + MaxNameLength + " 个字符。");
        if (name.Any(char.IsControl))
            throw new InvalidDataException("打轴器配置名称含有不可用字符。");
        return name;
    }

    private static byte[] ReadFile(string path, string label)
    {
        if (!File.Exists(path)) throw new InvalidDataException(label + "缺失，请检查是否完整。");
        using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (file.Length is <= 0 or > 16 * 1024 * 1024)
            throw new InvalidDataException(label + "为空或超过 16 MiB。");
        var data = new byte[(int)file.Length];
        file.ReadExactly(data);
        if (file.ReadByte() != -1) throw new IOException(label + "读取时发生变化，请重试。");
        return data;
    }

    private FileStream AcquireLock()
    {
        var directory = DirectoryPath(configDirectory);
        Directory.CreateDirectory(directory);
        return new FileStream(Path.Combine(directory, ".library.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    }

    // Reads the index again while holding the lock; a changed index or legacy
    // document means another window/copy already wrote, so this transition aborts.
    private PcrAxisLibraryState ReloadUnderLock()
    {
        var latest = ReadState(configDirectory, legacyPath);
        if (latest.IndexStamp != state.IndexStamp
            || latest.LegacyDocumentStamp != state.LegacyDocumentStamp
            || latest.IsLegacy != state.IsLegacy)
            throw new IOException("打轴器配置已被其他窗口修改；请在打轴器页点“还原”后重试，原文件未覆盖。");
        return latest;
    }

    // Imports the old single document into the library exactly once. The legacy
    // file itself is left in place; the index makes the library authoritative.
    private PcrAxisLibraryState Materialize(PcrAxisLibraryState latest)
    {
        if (!latest.IsLegacy) return latest;
        var path = latest.LegacyDocumentPath!;
        var bytes = ReadFile(path, "打轴器旧配置");
        var legacyHash = PcrClanGuide.Hash(bytes);
        if (legacyHash != latest.LegacyDocumentStamp)
            throw new IOException("打轴器配置已被其他窗口修改；请在打轴器页点“还原”后重试，原文件未覆盖。");
        var configPath = ConfigPath(configDirectory, LegacyConfigId);
        JsonHelper.SaveJsonTextAtomicallyOrThrow(configPath, StrictUtf8.GetString(bytes));
        if (PcrClanGuide.Stamp(configPath) != legacyHash)
            throw new IOException("打轴器配置迁移写后核对失败，请重试。");
        var configs = new List<PcrAxisConfig> { new(LegacyConfigId, LegacyConfigName) };
        var indexStamp = WriteIndex(configs, LegacyConfigId, latest.EndMode, latest.StartPage, latest.StartScene);
        return new PcrAxisLibraryState(configs, LegacyConfigId, indexStamp, null, null, latest.EndMode,
            latest.StartPage, latest.StartScene);
    }

    private string WriteIndex(IReadOnlyList<PcrAxisConfig> configs, string? activeId, string endMode,
        string startPage, string startScene)
    {
        var root = new JObject
        {
            ["version"] = 1,
            ["active"] = activeId == null ? JValue.CreateNull() : new JValue(activeId),
            ["configs"] = new JArray(configs.Select(config => new JObject
                { ["id"] = config.Id, ["name"] = config.Name })),
            ["end_mode"] = PcrAxisRunner.RequireEndMode(endMode),
            ["start_page"] = PcrAxisRunner.RequireStartPage(startPage),
            ["start_scene"] = PcrAxisRunner.RequireStartScene(startScene)
        };
        var json = JsonConvert.SerializeObject(root, Formatting.Indented);
        var path = IndexPath(configDirectory);
        JsonHelper.SaveJsonTextAtomicallyOrThrow(path, json);
        var expected = PcrClanGuide.Hash(Encoding.UTF8.GetBytes(json));
        if (PcrClanGuide.Stamp(path) != expected)
            throw new IOException("打轴器配置列表写后核对失败，请点“还原”后重试。");
        return expected;
    }

    private static string NewId(PcrAxisLibraryState latest)
    {
        for (var attempt = 0; attempt < 100; attempt++)
        {
            var id = Guid.NewGuid().ToString("N")[..16];
            if (id != LegacyConfigId && latest.Configs.All(config => config.Id != id)) return id;
        }
        throw new InvalidOperationException("无法生成打轴器配置编号，请重试。");
    }

    public (PcrAxisDocument Document, string Stamp) Read(string id)
    {
        var config = state.Find(id)
            ?? throw new InvalidDataException("打轴器配置不存在，请点“还原”。");
        var path = state.IsLegacy && id == LegacyConfigId
            ? state.LegacyDocumentPath!
            : ConfigPath(configDirectory, id);
        if (!File.Exists(path))
            throw new InvalidDataException("打轴器配置“" + config.Name + "”的文件缺失，请点“还原”或新建。");
        var document = PcrAxisRunner.Read(path, out var stamp);
        return (document, stamp!);
    }

    public (PcrAxisDocument Document, string Stamp) ReadActive()
    {
        if (state.ActiveId is not { } id)
            throw new InvalidOperationException("打轴器还没有保存的配置，请先在打轴器页新建配置并核对保存。"
                + PcrAxisRunner.ConfigRequired);
        return Read(id);
    }

    public string SaveActive(PcrAxisDocument document, string? expectedDocumentStamp,
        bool confirm, PcrAxisCatalog? catalog)
    {
        if (state.ActiveId is not { } id)
            throw new InvalidOperationException("打轴器还没有保存的配置，请先在打轴器页新建配置并核对保存。"
                + PcrAxisRunner.ConfigRequired);
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        if (latest.Find(id) == null)
            throw new IOException("打轴器配置已被其他窗口修改；请在打轴器页点“还原”后重试，原文件未覆盖。");
        var path = ConfigPath(configDirectory, id);
        return PcrAxisRunner.Save(document, path, expectedDocumentStamp, confirm, catalog);
    }

    public (PcrAxisConfig Config, string Stamp) Create(string name, PcrAxisDocument draft,
        PcrAxisCatalog? catalog)
    {
        var normalized = NormalizeName(name);
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        if (latest.Configs.Count >= MaxConfigs)
            throw new InvalidDataException("打轴器最多只能保存 " + MaxConfigs + " 个配置。");
        if (latest.Configs.Any(config => string.Equals(config.Name, normalized, StringComparison.OrdinalIgnoreCase)))
            throw new InvalidDataException("已有同名打轴器配置，请换一个名称。");
        var id = NewId(latest);
        var stamp = PcrAxisRunner.Save(draft, ConfigPath(configDirectory, id), null, false, catalog);
        var configs = latest.Configs.ToList();
        configs.Add(new PcrAxisConfig(id, normalized));
        var indexStamp = WriteIndex(configs, id, latest.EndMode, latest.StartPage, latest.StartScene);
        state = new PcrAxisLibraryState(configs, id, indexStamp, null, null, latest.EndMode,
            latest.StartPage, latest.StartScene);
        return (new PcrAxisConfig(id, normalized), stamp);
    }

    public string Rename(string id, string? name)
    {
        var normalized = NormalizeName(name);
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        var config = latest.Find(id)
            ?? throw new InvalidDataException("打轴器配置不存在，请点“还原”。");
        if (latest.Configs.Any(other => other.Id != id
            && string.Equals(other.Name, normalized, StringComparison.OrdinalIgnoreCase)))
            throw new InvalidDataException("已有同名打轴器配置，请换一个名称。");
        if (config.Name == normalized) return normalized;
        var configs = latest.Configs
            .Select(other => other.Id == id ? new PcrAxisConfig(other.Id, normalized) : other)
            .ToList();
        var indexStamp = WriteIndex(configs, latest.ActiveId, latest.EndMode, latest.StartPage, latest.StartScene);
        state = latest with { Configs = configs, IndexStamp = indexStamp };
        return normalized;
    }

    public void Delete(string id)
    {
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        var index = latest.Configs.ToList().FindIndex(config => config.Id == id);
        if (index < 0) throw new InvalidDataException("打轴器配置不存在，请点“还原”。");
        var configs = latest.Configs.ToList();
        configs.RemoveAt(index);
        var active = latest.ActiveId;
        if (active == id) active = configs.Count == 0 ? null : configs[Math.Min(index, configs.Count - 1)].Id;
        var indexStamp = WriteIndex(configs, active, latest.EndMode, latest.StartPage, latest.StartScene);
        // The index is already durable; a leftover file (or its lock) is ignored by
        // future loads, so a failed cleanup must not report the delete as failed.
        try
        {
            var path = ConfigPath(configDirectory, id);
            if (File.Exists(path)) File.Delete(path);
            if (File.Exists(path + ".lock")) File.Delete(path + ".lock");
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        state = new PcrAxisLibraryState(configs, active, indexStamp, null, null, latest.EndMode,
            latest.StartPage, latest.StartScene);
    }

    public void Select(string id)
    {
        using var gate = AcquireLock();
        var latest = ReloadUnderLock();
        state = latest;
        if (latest.IsLegacy)
        {
            if (id != LegacyConfigId)
                throw new InvalidDataException("打轴器配置不存在，请点“还原”。");
            return;
        }
        if (latest.Find(id) == null)
            throw new InvalidDataException("打轴器配置不存在，请点“还原”。");
        if (latest.ActiveId == id) return;
        var indexStamp = WriteIndex(latest.Configs, id, latest.EndMode, latest.StartPage, latest.StartScene);
        state = latest with { ActiveId = id, IndexStamp = indexStamp };
    }

    // The ending is a page-level setting, not part of a document: changing it
    // rewrites only the index, so confirmations and document hashes stay intact.
    // An unknown value is rejected before anything is written, and a stale session
    // reports that another window changed the library.
    public void SetEndMode(string? mode)
    {
        var normalized = PcrAxisRunner.RequireEndMode(mode);
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        if (latest.EndMode == normalized) return;
        var indexStamp = WriteIndex(latest.Configs, latest.ActiveId, normalized, latest.StartPage, latest.StartScene);
        state = latest with { EndMode = normalized, IndexStamp = indexStamp };
    }

    // The starting page/scene are page-level settings stored next to the ending: both
    // are validated before anything is written, a stale session reports that another
    // window changed the library, and a selection that matches the stored values does
    // not rewrite the index at all.
    public void SetStartSettings(string? page, string? scene)
    {
        var pageValue = PcrAxisRunner.RequireStartPage(page);
        var sceneValue = PcrAxisRunner.RequireStartScene(scene);
        using var gate = AcquireLock();
        var latest = Materialize(ReloadUnderLock());
        state = latest;
        if (latest.StartPage == pageValue && latest.StartScene == sceneValue) return;
        var indexStamp = WriteIndex(latest.Configs, latest.ActiveId, latest.EndMode, pageValue, sceneValue);
        state = latest with { StartPage = pageValue, StartScene = sceneValue, IndexStamp = indexStamp };
    }

    public string DefaultNewName()
    {
        for (var number = 1; number <= MaxConfigs; number++)
        {
            var name = "配置 " + number.ToString(CultureInfo.InvariantCulture);
            if (state.Configs.All(config => !string.Equals(config.Name, name, StringComparison.OrdinalIgnoreCase)))
                return name;
        }
        throw new InvalidOperationException("打轴器配置数量已满，请先删除不需要的配置。");
    }
}

// Saved axis data plus the canonical request. Nothing here creates a device,
// session or Agent; RequireStartAllowed only revalidates the saved document and
// RequireRequest rebuilds the exact request this file would create.
public static class PcrAxisRunner
{
    public const string ProfileId = "pcr-axis-v1";
    public const string ProfileName = "打轴器";
    public const string Kind = "axis_runner";
    public const string Adapter = "axis_runner_v1";
    // Page-level ending setting, stored in the library index and sent in the request;
    // it is never part of an axis document or its confirmation fingerprint.
    // pause_01 = wait for the 01s battle clock, click 菜单 to pause and log the damage;
    // result = stop on the battle result page without clicking 下一步;
    // full = read the result, click 下一步 and confirm the return to the list.
    public const string EndModePause01 = "pause_01";
    public const string EndModeResult = "result";
    public const string EndModeFull = "full";
    // Page-level starting settings: the page the game is on when Start begins and the
    // scene variant it expects. Like the ending they live in the library index and are
    // sent explicitly in the request; they never enter a document or its fingerprint.
    public const string StartPageBossDetail = "boss_detail";
    public const string StartPageFormation = "formation";
    public const string StartSceneAuto = "auto";
    public const string StartSceneTraining = "training";
    public const string StartSceneClanSimulation = "clan_simulation";
    public const string StartSceneClanFormal = "clan_formal";
    public const string StartSceneTrainingGround = "training_ground";
    public const string DefaultStartPage = StartPageBossDetail;
    public const string DefaultStartScene = StartSceneAuto;
    public const string UbAction = "ub";
    // 0 is not a player unit id: it marks a 跳秒 row whose trigger is the per-row
    // delay_ms instead of a character UB confirmation.
    public const int DelayUnitId = 0;
    public const string DelayName = "跳秒";
    // The names/UI order/mask mapping live in PcrCaptureBackends; these aliases
    // keep the existing callers/tests stable.
    public const string RawGzipBackend = PcrCaptureBackends.RawGzip;
    public const string EncodeBackend = PcrCaptureBackends.Encode;
    public const string RawNetcatBackend = PcrCaptureBackends.RawNetcat;
    public const string MinicapStreamBackend = PcrCaptureBackends.MinicapStream;
    public const string EmulatorExtrasBackend = PcrCaptureBackends.EmulatorExtras;
    public const int MinDelayMs = 200;
    public const int MaxDelayMs = 1000;
    // Save format v1 stored 跳秒 rows as BOSS time points with a fixed 100 ms delay.
    // Reading migrates them to explicit delay_ms = 200 and version 2.
    public const int LegacyVersion = 1;
    public const int LegacyDelayMs = 200;
    public const string ConfigRequired = "[axis_runner_config_required]";
    public const string CatalogUnavailable = "[axis_runner_catalog_unavailable]";
    public const string SpeedUnsupported = "[axis_runner_speed_unsupported]";
    public const string StepSecondsUnsupported = "[axis_runner_step_seconds_unsupported]";
    public const int MaxSteps = 90;
    // The opening pause/resume leaves about 85 seconds before the battle ends, so
    // a confirmed step above this can never be reached. The saved range stays 0..89.
    public const int MaxExecutableSeconds = 85;
    private static readonly HashSet<string> DocumentKeys = new(StringComparer.Ordinal)
        { "version", "units", "stars", "battle_speed", "auto", "set_by_unit", "axis", "confirmed_for" };
    private static readonly HashSet<string> StepKeys = new(StringComparer.Ordinal)
        { "remaining_seconds", "unit_id", "action", "auto", "set_by_unit", "delay_ms" };
    private static readonly HashSet<string> LegacyStepKeys = new(StringComparer.Ordinal)
        { "remaining_seconds", "unit_id", "action", "auto", "set_by_unit" };
    private static readonly HashSet<string> RequestKeys = new(StringComparer.Ordinal)
        { "version", "kind", "units", "stars", "battle_speed", "auto", "set_by_unit", "axis", "confirmed_for", "adapter", "execution_available", "end_mode", "start_page", "start_scene" };
    private static readonly HashSet<string> RequestUnitKeys = new(StringComparer.Ordinal) { "unit_id", "name" };
    private static readonly HashSet<string> RequestStepKeys = new(StringComparer.Ordinal)
        { "remaining_seconds", "unit_id", "name", "action", "auto", "set_by_unit", "delay_ms" };
    private static readonly HashSet<int> Speeds = new() { 1, 2, 4 };
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    // The dropdown order is the execution order: 01暂停、结算页、全流程.
    private static readonly string[] EndModeOrder = { EndModePause01, EndModeResult, EndModeFull };
    private static readonly HashSet<string> EndModeValues = new(StringComparer.Ordinal)
        { EndModePause01, EndModeResult, EndModeFull };
    // Page dropdown order: 队伍编组页面 first, then 魔物详情页面 (the default, so the
    // selector defaults to the second entry, matching the old behavior).
    private static readonly string[] StartPageOrder = { StartPageFormation, StartPageBossDetail };
    private static readonly HashSet<string> StartPageValues = new(StringComparer.Ordinal)
        { StartPageFormation, StartPageBossDetail };
    private static readonly string[] StartSceneOrder =
        { StartSceneAuto, StartSceneTraining, StartSceneClanSimulation, StartSceneClanFormal, StartSceneTrainingGround };
    private static readonly HashSet<string> StartSceneValues = new(StringComparer.Ordinal)
        { StartSceneAuto, StartSceneTraining, StartSceneClanSimulation, StartSceneClanFormal, StartSceneTrainingGround };

    public static IReadOnlyList<string> EndModes => EndModeOrder;
    public static IReadOnlyList<string> StartPages => StartPageOrder;
    public static IReadOnlyList<string> StartScenes => StartSceneOrder;
    public static bool IsEndMode(string? mode) => mode != null && EndModeValues.Contains(mode);
    public static bool IsStartPage(string? page) => page != null && StartPageValues.Contains(page);
    public static bool IsStartScene(string? scene) => scene != null && StartSceneValues.Contains(scene);
    public static string EndModeLabel(string mode) => mode switch
    {
        EndModePause01 => "01暂停",
        EndModeResult => "结算页",
        EndModeFull => "全流程",
        _ => throw new InvalidDataException("打轴器结束设置无效。")
    };
    public static string EndModeDescription(string mode) => mode switch
    {
        EndModePause01 => "轴结束后等到战斗倒计时为 01 秒时点“菜单”暂停，记录当时的伤害合计后结束（战斗保持暂停）。",
        EndModeResult => "读取战斗结算页后停在结算页，不点“下一步”。",
        EndModeFull => "读取结算结果后点“下一步”，确认回到训练场列表。",
        _ => throw new InvalidDataException("打轴器结束设置无效。")
    };
    public static string RequireEndMode(string? mode, string label)
    {
        if (mode != null && EndModeValues.Contains(mode)) return mode;
        throw new InvalidDataException(label + "无效，只能为 01暂停、结算页或全流程。");
    }
    public static string RequireEndMode(string? mode) => RequireEndMode(mode, "打轴器结束设置");

    public static string StartPageLabel(string page) => page switch
    {
        StartPageFormation => "队伍编组页面",
        StartPageBossDetail => "魔物详情页面",
        _ => throw new InvalidDataException("打轴器开始页面无效，只能为队伍编组页面或魔物详情页面。")
    };
    public static string StartSceneLabel(string scene) => scene switch
    {
        StartSceneAuto => "自动识别",
        StartSceneTraining => "训练模式",
        StartSceneClanSimulation => "公会战模拟战",
        StartSceneClanFormal => "公会战正式战",
        StartSceneTrainingGround => "大家的训练场",
        _ => throw new InvalidDataException("打轴器开始场景无效，只能为自动识别、训练模式、公会战模拟战、公会战正式战或大家的训练场。")
    };
    // The explanation always explains the current page+scene combination only; the
    // formal battle carries the unverified/real-challenge-ticket warning.
    public static string StartDescription(string page, string scene)
    {
        var pageValue = RequireStartPage(page);
        var sceneValue = RequireStartScene(scene);
        var opening = pageValue == StartPageFormation
            ? "从队伍编组页面开始（不点“挑战”，直接核对编队）。"
            : "从魔物详情页面开始（点“挑战”进入编队）。";
        var sceneText = sceneValue switch
        {
            StartSceneAuto => "场景自动识别：训练模式或公会战模拟战。",
            StartSceneTraining => "场景为团队战训练模式，页面不应有“行会模式”。",
            StartSceneClanSimulation => "场景为公会战模拟战，页面应有“行会模式”，编队页需为模拟战。",
            StartSceneClanFormal => "场景为公会战正式战（未实机验证，可能消耗真实挑战次数）。",
            StartSceneTrainingGround => "场景为“大家的训练场”。",
            _ => throw new InvalidDataException(
                "打轴器开始场景无效，只能为自动识别、训练模式、公会战模拟战、公会战正式战或大家的训练场。")
        };
        return opening + sceneText;
    }
    public static string RequireStartPage(string? page, string label)
    {
        if (page != null && StartPageValues.Contains(page)) return page;
        throw new InvalidDataException(label + "无效，只能为队伍编组页面或魔物详情页面。");
    }
    public static string RequireStartPage(string? page) => RequireStartPage(page, "打轴器开始页面");
    public static string RequireStartScene(string? scene, string label)
    {
        if (scene != null && StartSceneValues.Contains(scene)) return scene;
        throw new InvalidDataException(label + "无效，只能为自动识别、训练模式、公会战模拟战、公会战正式战或大家的训练场。");
    }
    public static string RequireStartScene(string? scene) => RequireStartScene(scene, "打轴器开始场景");

    public static string StatePath(string configDirectory) => Path.Combine(configDirectory, "axis-runner.json");
    public static string DefaultStatePath => StatePath(AppPaths.ConfigDirectory);

    public static string Fingerprint(PcrAxisDocument document)
    {
        var copy = JObject.FromObject(document);
        copy.Remove("confirmed_for");
        return PcrClanGuide.Hash(Encoding.UTF8.GetBytes(PcrClanGuide.Canonical(copy).ToString(Formatting.None)));
    }

    public static PcrAxisDocument Read(string path, out string? stamp) => Read(path, out stamp, PcrClanGuide.Stamp);
    internal static PcrAxisDocument Read(string path, out string? stamp, Func<string, string?> readSavedStamp)
    {
        stamp = null;
        if (!File.Exists(path)) return new();
        var bytes = PcrGuideData.ReadLocal(Path.GetFullPath(path));
        var document = ParseDocument(ParseJsonObject(bytes, "打轴器配置"));
        stamp = PcrClanGuide.Hash(bytes);
        return document;
    }

    // Strict JSON object reader shared by the saved document and the exported axis
    // file: invalid UTF-8, duplicate keys and trailing content are all rejected.
    internal static JObject ParseJsonObject(byte[] bytes, string label)
    {
        JObject root;
        try
        {
            using var stream = new MemoryStream(bytes);
            using var text = new StreamReader(stream, StrictUtf8);
            using var reader = new JsonTextReader(text) { DateParseHandling = DateParseHandling.None, MaxDepth = 32 };
            root = JObject.Load(reader, new JsonLoadSettings { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            if (reader.Read()) throw new InvalidDataException(label + "后有多余内容。");
        }
        catch (Exception ex) when (ex is JsonException or DecoderFallbackException)
        { throw new InvalidDataException(label + "格式无效或字段重复，请保留原文件。", ex); }
        return root;
    }

    // Parses one document object that was already read as strict JSON. The axis-file
    // import reuses this so a saved config and an exported/shared axis are shaped,
    // version-migrated and validated by exactly the same code.
    internal static PcrAxisDocument ParseDocument(JObject root)
    {
        // Interim: a development build stored a per-axis capture_backend (version 3);
        // the scheme now lives in the MAA settings card. Downgrade those documents and
        // drop their stale confirmation.
        if (root["version"]?.Type == JTokenType.Integer && (int)root["version"]! == 3)
        {
            root["version"] = PcrAxisDocument.CurrentVersion;
            root.Remove("capture_backend");
            root["confirmed_for"] = JValue.CreateNull();
        }
        Shape(root);
        PcrAxisDocument document;
        try { document = root.ToObject<PcrAxisDocument>() ?? throw new InvalidDataException("打轴器配置为空。"); }
        catch (Exception ex) when (ex is JsonException or InvalidCastException or FormatException or OverflowException)
        { throw new InvalidDataException("打轴器配置字段类型无效，请保留原文件。", ex); }
        document.Units ??= new(); document.Stars ??= new(); document.Axis ??= new();
        document.SetByUnit ??= new(StringComparer.Ordinal);
        if (document.Axis.Any(step => step == null)) throw new InvalidDataException("打轴器轴步骤为空。");
        foreach (var step in document.Axis)
        {
            step.SetByUnit ??= new(StringComparer.Ordinal);
            step.Action ??= "";
        }
        if (document.Version < PcrAxisDocument.CurrentVersion) Migrate(document);
        return document;
    }

    // v1 documents described 跳秒 rows as BOSS time points (unit_id 0) with a fixed
    // delay; v2 documents predate the selectable capture backend. Reading migrates
    // both and drops the stale confirmation, so the axis must be re-confirmed.
    private static void Migrate(PcrAxisDocument document)
    {
        if (document.Version == LegacyVersion)
            foreach (var step in document.Axis ?? new List<PcrAxisStep>())
                step.DelayMs = step.UnitId == DelayUnitId ? LegacyDelayMs : null;
        document.Version = PcrAxisDocument.CurrentVersion;
        document.ConfirmedFor = null;
    }

    private static void CheckStepDelay(JObject step, int unitId)
    {
        if (unitId == DelayUnitId)
        {
            _ = Int(step["delay_ms"], "跳秒延迟", MinDelayMs, MaxDelayMs);
            return;
        }
        if (!step.ContainsKey("delay_ms") || step["delay_ms"]!.Type != JTokenType.Null)
            throw new InvalidDataException("打轴器轴步骤的跳秒延迟只能用于跳秒行。");
    }

    private static void Shape(JObject root)
    {
        if (root.Properties().Any(p => !DocumentKeys.Contains(p.Name)))
            throw new InvalidDataException("打轴器配置包含未知字段，请保留原文件。");
        var version = Int(root["version"], "版本", LegacyVersion, PcrAxisDocument.CurrentVersion);
        var legacy = version == LegacyVersion;
        if (root["units"] is not JArray units || units.Count > 5)
            throw new InvalidDataException("打轴器五人数目无效。");
        foreach (var unit in units) _ = Int(unit, "角色编号", 1, 100_000_000);
        if (root["stars"] is not JArray stars || stars.Count > 5)
            throw new InvalidDataException("打轴器星级数目无效。");
        foreach (var star in stars) _ = Int(star, "战斗星级", 1, 6);
        _ = Int(root["battle_speed"], "战斗倍速", 1, 4);
        if (root["auto"]?.Type != JTokenType.Boolean) throw new InvalidDataException("打轴器开场 AUTO 无效。");
        Object(root["set_by_unit"], "开场 SET");
        if (root["axis"] is not JArray axis || axis.Count > MaxSteps)
            throw new InvalidDataException("打轴器轴步骤过多。");
        foreach (var token in axis)
        {
            if (token is not JObject step
                || step.Properties().Any(p => !(legacy ? LegacyStepKeys : StepKeys).Contains(p.Name)))
                throw new InvalidDataException("打轴器轴步骤格式无效。");
            _ = Int(step["remaining_seconds"], "剩余秒数", 0, 89);
            var unitId = Int(step["unit_id"], "角色编号", 0, 100_000_000);
            if (!legacy) CheckStepDelay(step, unitId);
            if (step["action"]?.Type != JTokenType.String || (string)step["action"]! != UbAction)
                throw new InvalidDataException("打轴器轴动作只支持 UB。");
            if (step["auto"]?.Type is not (JTokenType.Null or JTokenType.Boolean))
                throw new InvalidDataException("打轴器轴 AUTO 只能为开启、关闭或不变。");
            Object(step["set_by_unit"], "轴 SET");
        }
        if (root["confirmed_for"]?.Type is not (JTokenType.Null or JTokenType.String))
            throw new InvalidDataException("打轴器确认摘要无效。");
        if (root["confirmed_for"]?.Type == JTokenType.String)
        {
            var digest = (string)root["confirmed_for"]!;
            if (digest.Length != 64 || digest.Any(c => !(c is >= '0' and <= '9' or >= 'a' and <= 'f')))
                throw new InvalidDataException("打轴器确认摘要无效。");
        }
    }

    private static int Int(JToken? token, string label, int min, int max)
    {
        if (token?.Type != JTokenType.Integer || !long.TryParse(token.ToString(), out var value) || value < min || value > max)
            throw new InvalidDataException("打轴器" + label + "无效。");
        return (int)value;
    }

    private static void Object(JToken? token, string label)
    {
        if (token is not JObject map) throw new InvalidDataException("打轴器" + label + "格式无效。");
        foreach (var property in map.Properties())
        {
            if (!int.TryParse(property.Name, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
                || id is < 1 or > 100_000_000 || property.Value.Type != JTokenType.Boolean)
                throw new InvalidDataException("打轴器" + label + "只能对应本队角色。");
        }
    }

    public static void Validate(PcrAxisDocument document, PcrAxisCatalog catalog)
    {
        if (document.Version != PcrAxisDocument.CurrentVersion)
            throw new InvalidDataException("不支持此打轴器配置版本。");
        var units = document.Units ?? new();
        if (units.Count != 5 || units.Distinct().Count() != 5)
            throw new InvalidDataException("请核对完整五人队伍，角色不得重复。");
        if (units.Any(id => catalog.Find(id) == null))
            throw new InvalidDataException("五人队伍包含原角色目录之外的角色。");
        var stars = document.Stars ?? new();
        if (stars.Count != 5 || stars.Any(star => star is < 1 or > 6))
            throw new InvalidDataException("请核对五人的战斗星级（1～6）。");
        if (!Speeds.Contains(document.BattleSpeed))
            throw new InvalidDataException("战斗倍速只能为 1、2 或 4 倍。");
        var sets = document.SetByUnit ?? new();
        var keys = units.Select(id => id.ToString(CultureInfo.InvariantCulture)).ToArray();
        if (sets.Count != 5 || !sets.Keys.ToHashSet(StringComparer.Ordinal).SetEquals(keys))
            throw new InvalidDataException("开场 SET 必须对应本队五人的角色编号。");
        var axis = document.Axis ?? new();
        if (axis.Count > MaxSteps) throw new InvalidDataException("轴步骤不能超过 " + MaxSteps + " 条。");
        var previous = 90;
        foreach (var step in axis)
        {
            if (step == null) throw new InvalidDataException("轴步骤为空。");
            // Real axes can run several ordered actions on the same remaining second
            // (UB -> SET change -> next UB). Rows must not go backwards in time, but
            // equal seconds are allowed and execute in row order.
            if (step.RemainingSeconds is < 0 or > 89 || step.RemainingSeconds > previous)
                throw new InvalidDataException("轴须按剩余秒数从大到小排列；同一秒可有多行，按行的先后顺序执行。");
            previous = step.RemainingSeconds;
            if (step.UnitId == DelayUnitId)
            {
                if (step.DelayMs is not (>= MinDelayMs and <= MaxDelayMs))
                    throw new InvalidDataException("轴步骤的跳秒延迟必须为 " + MinDelayMs + "～" + MaxDelayMs + " 毫秒。");
            }
            else
            {
                if (step.DelayMs != null)
                    throw new InvalidDataException("轴步骤的跳秒延迟只能用于跳秒行。");
                if (!units.Contains(step.UnitId))
                    throw new InvalidDataException("轴步骤的角色不在本队五人中。");
            }
            if (step.Action != UbAction) throw new InvalidDataException("轴动作只支持 UB。");
            var stepSets = step.SetByUnit ?? new();
            if (!stepSets.Keys.ToHashSet(StringComparer.Ordinal).IsSubsetOf(keys))
                throw new InvalidDataException("轴步骤的 SET 只对应本队角色。");
        }
    }

    public static string Save(PcrAxisDocument document, string path, string? expectedHash, bool confirm, PcrAxisCatalog? catalog)
        => Save(document, path, expectedHash, confirm, catalog, PcrClanGuide.Stamp);
    internal static string Save(PcrAxisDocument document, string path, string? expectedHash, bool confirm,
        PcrAxisCatalog? catalog, Func<string, string?> readSavedStamp)
    {
        // A draft save does not need the character catalog; only a confirmation
        // validates the five units and the axis against it.
        if (confirm) Validate(document, catalog
            ?? throw new InvalidOperationException("角色目录不可用，不能核对保存。"));
        document.ConfirmedFor = confirm ? Fingerprint(document) : null;
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(path))!);
        using var gate = new FileStream(path + ".lock", FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        if (PcrClanGuide.Stamp(path) != expectedHash)
            throw new IOException("打轴器配置已被其他窗口修改，请重新打开；原文件未覆盖。");
        var json = JsonConvert.SerializeObject(document, Formatting.Indented);
        JsonHelper.SaveJsonTextAtomicallyOrThrow(path, json);
        var expected = PcrClanGuide.Hash(Encoding.UTF8.GetBytes(json));
        if (readSavedStamp(path) != expected) throw new IOException("打轴器配置写后核对失败，请重新打开。");
        return expected;
    }

    // The ending is an explicit request field with a default: the Start path passes
    // the mode stored in the library index, and every direct caller keeps "full".
    // The starting page/scene are explicit request fields with defaults: the Start path
    // passes the values stored in the library index, and every direct caller keeps the
    // old behavior (boss detail page, automatic scene recognition).
    public static JObject CreateRequest(PcrAxisDocument document, PcrAxisCatalog catalog,
        string endMode = EndModeFull, string startPage = DefaultStartPage, string startScene = DefaultStartScene)
    {
        Validate(document, catalog);
        var ending = RequireEndMode(endMode);
        var startingPage = RequireStartPage(startPage);
        var startingScene = RequireStartScene(startScene);
        if (document.ConfirmedFor == null || document.ConfirmedFor != Fingerprint(document))
            throw new InvalidOperationException("打轴器配置尚未核对保存。" + ConfigRequired);
        var units = new JArray(document.Units.Select(id => new JObject
            { ["unit_id"] = id, ["name"] = catalog.NameOf(id) }));
        var axis = new JArray(document.Axis.Select(step => new JObject
        {
            ["remaining_seconds"] = step.RemainingSeconds,
            ["unit_id"] = step.UnitId,
            ["name"] = step.UnitId == DelayUnitId ? DelayName : catalog.NameOf(step.UnitId),
            ["delay_ms"] = step.DelayMs is { } delay ? new JValue(delay) : JValue.CreateNull(),
            ["action"] = UbAction,
            ["auto"] = step.Auto.HasValue ? new JValue(step.Auto.Value) : JValue.CreateNull(),
            ["set_by_unit"] = JObject.FromObject(step.SetByUnit ?? new Dictionary<string, bool>())
        }));
        return new JObject
        {
            ["version"] = 1, ["kind"] = Kind, ["units"] = units, ["stars"] = new JArray(document.Stars),
            ["battle_speed"] = document.BattleSpeed, ["auto"] = document.Auto,
            ["set_by_unit"] = JObject.FromObject(document.SetByUnit ?? new Dictionary<string, bool>()),
            ["axis"] = axis, ["confirmed_for"] = document.ConfirmedFor,
            ["adapter"] = Adapter, ["execution_available"] = true, ["end_mode"] = ending,
            ["start_page"] = startingPage, ["start_scene"] = startingScene
        };
    }

    // Builds the request for an explicit Start from the confirmed document of the
    // active library config (or the legacy single file while the library does not
    // exist yet) together with the page-level ending and starting settings stored in
    // the index. Every failure stays fail-closed with the existing codes.
    public static JObject CreateStartRequest(string configDirectory)
    {
        var (document, catalog, endMode, startPage, startScene) =
            ConfirmedLibraryDocument(configDirectory, ResolveRepository());
        return CreateRequest(document, catalog, endMode, startPage, startScene);
    }

    // Validates a request that came back through the pipeline parameter. Only the
    // request this file would rebuild from the same data is accepted; anything else
    // is rejected as invalid data before it can reach the Agent binding.
    public static JObject RequireRequest(JObject value)
    {
        if (value is null) throw new InvalidDataException("打轴器执行请求为空。");
        if (!value.Properties().Select(property => property.Name).ToHashSet(StringComparer.Ordinal).SetEquals(RequestKeys))
            throw new InvalidDataException("打轴器执行请求字段无效。");
        _ = Int(value["version"], "执行请求版本", 1, 1);
        if (value["kind"]?.Type != JTokenType.String || (string)value["kind"]! != Kind)
            throw new InvalidDataException("打轴器执行请求类型无效。");
        if (value["adapter"]?.Type != JTokenType.String || (string)value["adapter"]! != Adapter)
            throw new InvalidDataException("打轴器执行请求适配器无效。");
        if (value["execution_available"]?.Type != JTokenType.Boolean || !(bool)value["execution_available"]!)
            throw new InvalidDataException("打轴器执行请求尚未开放执行。");
        if (value["end_mode"]?.Type != JTokenType.String)
            throw new InvalidDataException("打轴器执行请求结束设置无效。");
        var endMode = RequireEndMode((string)value["end_mode"]!, "打轴器执行请求结束设置");
        if (value["start_page"]?.Type != JTokenType.String)
            throw new InvalidDataException("打轴器执行请求开始页面无效。");
        var startPage = RequireStartPage((string)value["start_page"]!, "打轴器执行请求开始页面");
        if (value["start_scene"]?.Type != JTokenType.String)
            throw new InvalidDataException("打轴器执行请求开始场景无效。");
        var startScene = RequireStartScene((string)value["start_scene"]!, "打轴器执行请求开始场景");
        if (value["units"] is not JArray units || units.Count != 5)
            throw new InvalidDataException("打轴器执行请求五人数目无效。");
        var document = new PcrAxisDocument();
        foreach (var row in units)
        {
            if (row is not JObject unit
                || !unit.Properties().Select(property => property.Name).ToHashSet(StringComparer.Ordinal).SetEquals(RequestUnitKeys))
                throw new InvalidDataException("打轴器执行请求角色行无效。");
            document.Units.Add(Int(unit["unit_id"], "执行请求角色编号", 1, 100_000_000));
            _ = Text(unit["name"], "执行请求角色名称");
        }
        if (value["stars"] is not JArray stars || stars.Count != 5)
            throw new InvalidDataException("打轴器执行请求星级无效。");
        foreach (var star in stars) document.Stars.Add(Int(star, "执行请求战斗星级", 1, 6));
        document.BattleSpeed = Int(value["battle_speed"], "执行请求战斗倍速", 1, 4);
        if (value["auto"]?.Type != JTokenType.Boolean)
            throw new InvalidDataException("打轴器执行请求开场 AUTO 无效。");
        document.Auto = (bool)value["auto"]!;
        document.SetByUnit = BoolMap(value["set_by_unit"], "开场 SET");
        if (value["axis"] is not JArray axis || axis.Count > MaxSteps)
            throw new InvalidDataException("打轴器执行请求轴步骤无效。");
        foreach (var token in axis)
        {
            if (token is not JObject step
                || !step.Properties().Select(property => property.Name).ToHashSet(StringComparer.Ordinal).SetEquals(RequestStepKeys))
                throw new InvalidDataException("打轴器执行请求轴步骤格式无效。");
            if (step["action"]?.Type != JTokenType.String || (string)step["action"]! != UbAction)
                throw new InvalidDataException("打轴器执行请求轴动作只支持 UB。");
            if (step["auto"]?.Type is not (JTokenType.Null or JTokenType.Boolean))
                throw new InvalidDataException("打轴器执行请求轴 AUTO 只能为开启、关闭或不变。");
            var unitId = Int(step["unit_id"], "执行请求角色编号", 0, 100_000_000);
            var delayMs = ParseRequestDelay(step, unitId);
            document.Axis.Add(new PcrAxisStep
            {
                RemainingSeconds = Int(step["remaining_seconds"], "执行请求剩余秒数", 0, 89),
                UnitId = unitId,
                DelayMs = delayMs,
                Action = UbAction,
                Auto = step["auto"]!.Type == JTokenType.Null ? null : (bool)step["auto"]!,
                SetByUnit = BoolMap(step["set_by_unit"], "轴 SET")
            });
            _ = Text(step["name"], "执行请求轴名称");
        }
        var confirmed = Text(value["confirmed_for"], "执行请求确认摘要");
        if (confirmed.Length != 64 || confirmed.Any(c => !(c is >= '0' and <= '9' or >= 'a' and <= 'f')))
            throw new InvalidDataException("打轴器执行请求确认摘要无效。");
        document.ConfirmedFor = confirmed;
        var catalog = LoadCatalog();
        Validate(document, catalog);
        if (document.ConfirmedFor != Fingerprint(document))
            throw new InvalidDataException("打轴器执行请求确认摘要与内容不符。");
        var rebuilt = CreateRequest(document, catalog, endMode, startPage, startScene);
        if (!JToken.DeepEquals(rebuilt, value))
            throw new InvalidDataException("打轴器执行请求与已保存的轴不一致。");
        return rebuilt;
    }

    private static int? ParseRequestDelay(JObject step, int unitId)
    {
        var token = step["delay_ms"];
        if (unitId == DelayUnitId)
            return Int(token, "执行请求跳秒延迟", MinDelayMs, MaxDelayMs);
        if (token?.Type != JTokenType.Null)
            throw new InvalidDataException("打轴器执行请求的跳秒延迟只能用于跳秒行。");
        return null;
    }

    private static string ResolveRepository() => string.IsNullOrWhiteSpace(PcrAlphaOwner.Repository)
        ? PcrRuntimePaths.ResolveDataRepository(AppContext.BaseDirectory) : PcrAlphaOwner.Repository;

    private static PcrAxisCatalog LoadCatalog()
    {
        try { return PcrAxisCatalog.Load(ResolveRepository()); }
        catch (Exception ex)
        { throw new InvalidOperationException("打轴器角色目录不可用，本次不操作游戏。" + CatalogUnavailable, ex); }
    }

    // Reads the active library config (falling back to the legacy single file only
    // while no library index exists) together with the page-level ending and starting
    // settings, and requires the document to be confirmed.
    private static (PcrAxisDocument Document, PcrAxisCatalog Catalog, string EndMode, string StartPage, string StartScene)
        ConfirmedLibraryDocument(string configDirectory, string repository)
    {
        PcrAxisCatalog catalog;
        try { catalog = PcrAxisCatalog.Load(repository); }
        catch (Exception ex)
        { throw new InvalidOperationException("打轴器角色目录不可用，本次不操作游戏。" + CatalogUnavailable, ex); }
        PcrAxisDocument document;
        string endMode;
        string startPage;
        string startScene;
        try
        {
            var session = PcrAxisLibrarySession.Load(configDirectory);
            (document, _) = session.ReadActive();
            endMode = session.EndMode;
            startPage = session.StartPage;
            startScene = session.StartScene;
        }
        catch (Exception ex) when (ex is InvalidOperationException or InvalidDataException or IOException)
        { throw new InvalidOperationException("请先在打轴器页核对五人和轴并保存。" + ConfigRequired, ex); }
        RequireConfirmed(document, catalog);
        return (document, catalog, endMode, startPage, startScene);
    }

    private static void RequireConfirmed(PcrAxisDocument document, PcrAxisCatalog catalog)
    {
        try { Validate(document, catalog); }
        catch (Exception ex)
        { throw new InvalidOperationException("请先在打轴器页核对五人和轴并保存。" + ConfigRequired, ex); }
        if (document.ConfirmedFor == null || document.ConfirmedFor != Fingerprint(document))
            throw new InvalidOperationException("打轴器配置已修改或尚未核对保存。" + ConfigRequired);
    }

    // Direct document path: used by tests and by any caller that holds an exact
    // file rather than a config directory. Production Start uses the library.
    private static (PcrAxisDocument Document, PcrAxisCatalog Catalog) ConfirmedDocument(string statePath,
        string repository)
    {
        PcrAxisCatalog catalog;
        try { catalog = PcrAxisCatalog.Load(repository); }
        catch (Exception ex)
        { throw new InvalidOperationException("打轴器角色目录不可用，本次不操作游戏。" + CatalogUnavailable, ex); }
        var document = Read(statePath, out _);
        RequireConfirmed(document, catalog);
        return (document, catalog);
    }

    private static string Text(JToken? token, string label)
    {
        var text = token?.Type == JTokenType.String ? (string?)token : null;
        if (text is not { Length: > 0 and <= 100 })
            throw new InvalidDataException("打轴器" + label + "无效。");
        return text;
    }

    private static Dictionary<string, bool> BoolMap(JToken? token, string label)
    {
        if (token is not JObject map) throw new InvalidDataException("打轴器" + label + "格式无效。");
        var result = new Dictionary<string, bool>(StringComparer.Ordinal);
        foreach (var property in map.Properties())
        {
            if (property.Value.Type != JTokenType.Boolean)
                throw new InvalidDataException("打轴器" + label + "只能对应本队角色。");
            result[property.Name] = (bool)property.Value;
        }
        return result;
    }

    public static void RequireStartAllowed(string configDirectory)
        => RequireExecutable(ConfirmedLibraryDocument(configDirectory, ResolveRepository()).Document);

    public static void RequireStartAllowed(string statePath, string repository)
        => RequireExecutable(ConfirmedDocument(statePath, repository).Document);

    private static void RequireExecutable(PcrAxisDocument document)
    {
        // Saving and validation still accept 4x, but in-battle execution polls the HUD
        // per game second and 4x is only ~250 ms per game second: refuse before any
        // device input instead of starting an axis that cannot be read every second.
        if (document.BattleSpeed == 4)
            throw new InvalidOperationException(
                "战斗内打轴只支持 1 倍速或 2 倍速，4 倍速下无法保证逐秒读数，请在打轴器页把战斗倍速改为 1 或 2 并重新核对保存。"
                + SpeedUnsupported);
        if (document.Axis?.Any(step => step is { RemainingSeconds: > MaxExecutableSeconds }) == true)
            throw new InvalidOperationException(
                "轴步骤的剩余秒数最多只能到 85；开局暂停后无法保证执行这些步，请把超过的步改到 85 或以内并重新核对保存。"
                + StepSecondsUnsupported);
    }

    public static string Describe(PcrAxisDocument document, PcrAxisCatalog catalog)
    {
        if (document.Units is not { Count: 5 }) return "尚未选定五人。";
        return string.Join(" / ", document.Units.Select((id, index) =>
            (index + 1).ToString(CultureInfo.InvariantCulture) + "." + catalog.NameOf(id)))
            + " · " + document.BattleSpeed + " 倍速 · 轴 " + (document.Axis?.Count ?? 0) + " 步";
    }
}
