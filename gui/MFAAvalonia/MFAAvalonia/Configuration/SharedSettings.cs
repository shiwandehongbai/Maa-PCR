using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Configuration;

/// <summary>
/// PCR 四个固定功能档案共用的设置。读取仍通过各档案自己的 InstanceConfiguration，
/// 写入时扇出到全部已加载档案；启动时把旧版本各档案里不一致的值收敛到「日常&amp;扫荡」。
/// </summary>
internal static class SharedSettings
{
    internal static readonly string[] ProfileIds =
    [
        "pcr-alpha-v1",
        "pcr-labyrinth-v1",
        MFAAvalonia.Pcr.PcrClanGuide.ProfileId,
        MFAAvalonia.Pcr.PcrAxisRunner.ProfileId
    ];

    internal static readonly HashSet<string> Keys = new(StringComparer.Ordinal)
    {
        ConfigurationKeys.BeforeTask,
        ConfigurationKeys.AfterTask,
        ConfigurationKeys.SoftwarePath,
        ConfigurationKeys.WaitSoftwareTime,
        ConfigurationKeys.EmulatorConfig,
        ConfigurationKeys.RememberAdb,
        ConfigurationKeys.UseFingerprintMatching,
        ConfigurationKeys.AdbControlScreenCapType,
        ConfigurationKeys.AdbControlInputType,
        ConfigurationKeys.Win32ControlScreenCapType,
        ConfigurationKeys.Win32ControlMouseType,
        ConfigurationKeys.Win32ControlKeyboardType,
        ConfigurationKeys.MacOSControlScreenCapType,
        ConfigurationKeys.MacOSControlInputType,
        ConfigurationKeys.GamepadControlScreenCapType,
        ConfigurationKeys.GamepadType,
        ConfigurationKeys.EnableLiveView,
        ConfigurationKeys.LiveViewRefreshRate,
        ConfigurationKeys.AdbDevice
    };

    internal static bool IsShared(string key) => Keys.Contains(key);

    private static List<InstanceConfiguration> Targets()
    {
        var targets = new List<InstanceConfiguration>();
        try
        {
            var manager = MaaProcessorManager.Instance;
            foreach (var id in ProfileIds)
                if (manager.TryGetInstance(id, out var processor) && processor.InstanceConfiguration != null)
                    Add(targets, processor.InstanceConfiguration);
        }
        catch (Exception ex)
        {
            LoggerHelper.Warning("读取共享设置的档案列表失败：" + ex.Message);
        }
        try { Add(targets, ConfigurationManager.CurrentInstance); } catch { }
        return targets;
    }

    private static void Add(List<InstanceConfiguration> targets, InstanceConfiguration configuration)
    {
        if (!targets.Any(existing => ReferenceEquals(existing, configuration)))
            targets.Add(configuration);
    }

    internal static void SetValue(string key, object? value)
    {
        if (!IsShared(key)) throw new ArgumentException("not a shared setting: " + key, nameof(key));
        foreach (var target in Targets()) target.SetValue(key, value);
    }

    internal static void SetValueAndPersist(string key, object value)
    {
        if (!IsShared(key)) throw new ArgumentException("not a shared setting: " + key, nameof(key));
        foreach (var target in Targets()) target.SetValueAndPersist(key, value);
    }

    /// <summary>
    /// 一次性把旧版本分散在四个档案里的共享设置统一成一份（以日常&amp;扫荡为准）。
    /// 保留未知字段；文件内容没有差异时不写盘。
    /// </summary>
    internal static void MigrateLegacyProfiles(string instancesDirectory)
    {
        try
        {
            var documents = new List<(string Id, string Path, JObject Document)>();
            foreach (var id in ProfileIds)
            {
                var path = Path.Combine(instancesDirectory, id + ".json");
                if (!File.Exists(path)) continue;
                using var access = new JsonHelper.FileAccessScope(path);
                using var stream = JsonHelper.OpenReadSnapshot(path);
                using var reader = new StreamReader(stream);
                using var json = new JsonTextReader(reader) { DateParseHandling = DateParseHandling.None };
                var document = JObject.Load(json);
                while (json.Read())
                    if (json.TokenType != JsonToken.Comment) throw new JsonReaderException("实例配置包含多余内容。");
                documents.Add((id, path, document));
            }
            if (documents.Count == 0) return;

            var sharedValues = new Dictionary<string, JToken>();
            foreach (var key in Keys)
            {
                var token = documents.Select(entry => entry.Document[key]).FirstOrDefault(value => value != null);
                if (token != null) sharedValues[key] = token.DeepClone();
            }
            if (sharedValues.Count == 0) return;

            foreach (var (_, path, document) in documents)
            {
                var changed = false;
                foreach (var (key, token) in sharedValues)
                {
                    if (document.TryGetValue(key, out var current) && JToken.DeepEquals(current, token)) continue;
                    document[key] = token.DeepClone();
                    changed = true;
                }
                if (!changed) continue;
                using var access = new JsonHelper.FileAccessScope(path);
                JsonHelper.SaveJsonTextAtomicallyOrThrow(path, document.ToString(Formatting.Indented));
            }
        }
        catch (Exception ex)
        {
            LoggerHelper.Error("PCR 共享设置迁移失败：" + ex.Message, ex);
        }
    }
}
