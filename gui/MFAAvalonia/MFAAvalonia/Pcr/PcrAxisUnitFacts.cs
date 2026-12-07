using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

// Read-only access to the same locally validated CN master database the
// labyrinth feature downloads. Only unit_data.search_area_width is used: the
// axis page sorts the five picks by it so the ①号位 (front) is the smallest
// normal-attack distance. Any failure is presentation-only; saving never blocks.
internal sealed class PcrAxisUnitFacts
{
    internal const int MaxDatabaseBytes = 512 * 1024 * 1024;
    private const int MinDatabaseBytes = 512;
    private const int MaxUnits = 10_001;
    private const string MetadataName = "master_cn.metadata.json";
    private static readonly object CacheGate = new();
    private static readonly Dictionary<string, PcrAxisUnitFacts> Cache = new(StringComparer.Ordinal);

    internal IReadOnlyDictionary<int, int> SearchAreaWidths { get; }
    // Unit ids that appear in chara_identity (the game's playable characters).
    // Null means the table was unavailable, so callers must not filter on it.
    internal IReadOnlySet<int>? PlayableUnitIds { get; }

    private PcrAxisUnitFacts(IReadOnlyDictionary<int, int> searchAreaWidths, IReadOnlySet<int>? playableUnitIds)
    {
        SearchAreaWidths = searchAreaWidths;
        PlayableUnitIds = playableUnitIds;
    }

    internal static PcrAxisUnitFacts LoadInstalled(string repositoryRoot)
    {
        var data = Path.Combine(repositoryRoot, "data");
        var current = Path.Combine(data, "master-cn");
        var legacy = Path.Combine(data, "labyrinth", "master-cn");
        if (!File.Exists(Path.Combine(current, MetadataName))) return Load(legacy);
        try { return Load(current); }
        catch (Exception ex) when ((ex is IOException or InvalidDataException or UnauthorizedAccessException)
            && File.Exists(Path.Combine(legacy, MetadataName)))
        {
            return Load(legacy);
        }
    }

    internal static PcrAxisUnitFacts Load(string masterDirectory)
    {
        var directory = Path.GetFullPath(masterDirectory);
        var metadataPath = Path.Combine(directory, MetadataName);
        if (!File.Exists(metadataPath)) throw new InvalidDataException("本地游戏数据库尚未下载（缺少 master_cn.metadata.json）。");
        JObject metadata;
        try
        {
            using var reader = new StreamReader(new MemoryStream(File.ReadAllBytes(metadataPath)), new UTF8Encoding(false, true));
            using var json = new Newtonsoft.Json.JsonTextReader(reader) { DateParseHandling = Newtonsoft.Json.DateParseHandling.None, MaxDepth = 8 };
            metadata = JObject.Load(json);
        }
        catch (Exception ex) when (ex is Newtonsoft.Json.JsonException or DecoderFallbackException)
        {
            throw new InvalidDataException("本地游戏数据库元数据格式无效。", ex);
        }
        var version = metadata["version"]?.Type == JTokenType.String ? (string?)metadata["version"] ?? "" : "";
        var digest = metadata["sha256"]?.Type == JTokenType.String ? (string?)metadata["sha256"] ?? "" : "";
        if (version.Length != 12 || version.Any(character => character is < '0' or > '9')
            || digest.Length != 64 || digest.Any(character => character is not (>= '0' and <= '9' or >= 'a' and <= 'f')))
            throw new InvalidDataException("本地游戏数据库元数据无效。");
        var dbPath = Path.Combine(directory, "master_cn." + digest + ".db");
        if (!File.Exists(dbPath)) throw new InvalidDataException("本地游戏数据库文件缺失（" + Path.GetFileName(dbPath) + "）。");
        var info = new FileInfo(dbPath);
        if (info.Length is < MinDatabaseBytes or > MaxDatabaseBytes)
            throw new InvalidDataException("本地游戏数据库大小异常。");
        var cacheKey = dbPath + "|" + info.Length.ToString(CultureInfo.InvariantCulture) + "|"
            + info.LastWriteTimeUtc.Ticks.ToString(CultureInfo.InvariantCulture);
        lock (CacheGate)
            if (Cache.TryGetValue(cacheKey, out var cached)) return cached;
        using (var stream = new FileStream(dbPath, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            var actual = Convert.ToHexString(SHA256.HashData(stream)).ToLowerInvariant();
            if (actual != digest) throw new InvalidDataException("本地游戏数据库校验失败，请等待后台重新下载。");
        }
        var widths = ReadWidths(dbPath);
        if (widths.Count == 0) throw new InvalidDataException("本地游戏数据库缺少普攻距离数据。");
        var facts = new PcrAxisUnitFacts(widths, ReadPlayableUnitIds(dbPath));
        lock (CacheGate) Cache[cacheKey] = facts;
        return facts;
    }

    private static Dictionary<int, int> ReadWidths(string path)
    {
        var widths = new Dictionary<int, int>();
        var count = 0;
        SqliteRead.Query(path, "select unit_id, search_area_width from unit_data where unit_id % 100 = 1",
            row =>
            {
                if (++count > MaxUnits) throw new InvalidDataException("本地游戏数据库普攻距离条目过多。");
                var unitId = row[0];
                var width = row[1];
                if (unitId is < 100_000 or > 100_000_000 || unitId % 100 != 1) return;
                if (width is <= 0 or > 5000) return;
                widths[unitId] = width;
            });
        return widths;
    }

    // chara_identity is the game's playable-character list; NPC/story/enemy units
    // have no row there. Older or foreign databases may lack the table entirely.
    private static IReadOnlySet<int>? ReadPlayableUnitIds(string path)
    {
        var ids = new HashSet<int>();
        try
        {
            var count = 0;
            SqliteRead.Query(path, "select unit_id, 0 from chara_identity", row =>
            {
                if (++count > MaxUnits) return;
                if (row[0] is >= 100_000 and <= 100_000_000) ids.Add(row[0]);
            });
        }
        catch (InvalidDataException)
        {
            return null;
        }
        return ids.Count == 0 ? null : ids;
    }

    // The system ships winsqlite3.dll (Windows 10+). It is opened read-only and
    // only this fixed query is executed; all native errors stay presentation-only.
    private static class SqliteRead
    {
        private const int Ok = 0;
        private const int Row = 100;
        private const int Done = 101;
        private const int OpenReadOnly = 1;

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_open_v2(byte[] filename, out IntPtr database, int flags, IntPtr vfs);

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_prepare_v2(IntPtr database, byte[] sql, int bytes, out IntPtr statement, IntPtr tail);

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_step(IntPtr statement);

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_column_int(IntPtr statement, int column);

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_finalize(IntPtr statement);

        [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl, ExactSpelling = true)]
        private static extern int sqlite3_close_v2(IntPtr database);

        internal static void Query(string path, string sql, Action<int[]> onRow)
        {
            IntPtr database = IntPtr.Zero;
            IntPtr statement = IntPtr.Zero;
            try
            {
                var name = Encoding.UTF8.GetBytes(path + "\0");
                if (sqlite3_open_v2(name, out database, OpenReadOnly, IntPtr.Zero) != Ok)
                    throw new InvalidDataException("本地游戏数据库无法打开。");
                var query = Encoding.UTF8.GetBytes(sql + "\0");
                if (sqlite3_prepare_v2(database, query, query.Length, out statement, IntPtr.Zero) != Ok)
                    throw new InvalidDataException("本地游戏数据库查询准备失败。");
                while (true)
                {
                    var step = sqlite3_step(statement);
                    if (step == Done) return;
                    if (step != Row) throw new InvalidDataException("本地游戏数据库查询失败。");
                    onRow(new[] { sqlite3_column_int(statement, 0), sqlite3_column_int(statement, 1) });
                }
            }
            catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException)
            {
                throw new InvalidOperationException("系统 SQLite 组件不可用，无法读取本地游戏数据库。", ex);
            }
            catch (Exception ex) when (ex is BadImageFormatException)
            {
                throw new InvalidOperationException("系统 SQLite 组件不可用，无法读取本地游戏数据库。", ex);
            }
            finally
            {
                if (statement != IntPtr.Zero) sqlite3_finalize(statement);
                if (database != IntPtr.Zero) sqlite3_close_v2(database);
            }
        }
    }
}
