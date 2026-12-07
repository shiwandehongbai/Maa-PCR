using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Pcr;

// Share-code carrier: the exported 角色 + 轴 document wrapped with the exporter's digest,
// gzipped and base64url-encoded so it survives chat clients that mangle JSON quotes and
// newlines. The wrapper JSON never reaches disk (there is no .json export yet); the
// Markdown card is display-only. A digest mismatch refuses the import, so a modified
// share code cannot silently change the axis.
internal sealed record PcrAxisPackage(string Name, string ExportedAt, string Sha256, PcrAxisDocument Document);

internal static class PcrAxisFile
{
    internal const string Format = "maa-pcr-axis";
    internal const int Version = 1;
    internal const string CodePrefix = "MaaPCR-AXIS-1.";
    internal const int MaxBytes = 1024 * 1024;
    private const int MaxNameLength = 100;
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static readonly HashSet<string> Keys = new(StringComparer.Ordinal)
        { "format", "version", "name", "exported_at", "sha256", "document" };

    internal static PcrAxisPackage Create(PcrAxisDocument document, string? name, DateTimeOffset exportedAt)
    {
        var value = NormalizeName(name) ?? "未命名打轴器配置";
        return new PcrAxisPackage(value,
            exportedAt.ToString("yyyy-MM-dd'T'HH:mm:sszzz", CultureInfo.InvariantCulture),
            PcrAxisRunner.Fingerprint(document), document);
    }

    internal static string ToCode(PcrAxisPackage file)
    {
        var compact = BuildWrapper(file).ToString(Formatting.None);
        return CodePrefix + ToBase64Url(Gzip(Encoding.UTF8.GetBytes(compact)));
    }

    private static JObject BuildWrapper(PcrAxisPackage file) => new()
    {
        ["format"] = Format,
        ["version"] = Version,
        ["name"] = file.Name,
        ["exported_at"] = file.ExportedAt,
        ["sha256"] = file.Sha256,
        ["document"] = JObject.FromObject(file.Document)
    };

    internal static PcrAxisPackage ParseCode(string text, PcrAxisCatalog catalog)
    {
        if (string.IsNullOrWhiteSpace(text)) throw new InvalidDataException("分享码为空。");
        var compact = new string(text.Where(character => !char.IsWhiteSpace(character)).ToArray());
        if (compact.Length > MaxBytes * 2) throw new InvalidDataException("分享码过长。");
        if (!compact.StartsWith(CodePrefix, StringComparison.Ordinal))
            throw new InvalidDataException("不是打轴器分享码（缺少 " + CodePrefix + " 前缀）。");
        var bytes = Gunzip(FromBase64Url(compact[CodePrefix.Length..]));
        if (bytes.Length is <= 0 or > MaxBytes) throw new InvalidDataException("分享码为空或超过 1 MiB。");
        return ParseWrapper(PcrAxisRunner.ParseJsonObject(bytes, "分享码"), catalog, "分享码");
    }

    private static PcrAxisPackage ParseWrapper(JObject root, PcrAxisCatalog catalog, string source)
    {
        if (root.Properties().Any(property => !Keys.Contains(property.Name)))
            throw new InvalidDataException(source + "包含未知字段，请让作者重新导出。");
        if (root["format"]?.Type != JTokenType.String || (string?)root["format"] != Format)
            throw new InvalidDataException(source + "不是打轴器分享码。");
        if (root["version"]?.Type != JTokenType.Integer || (int)root["version"]! != Version)
            throw new InvalidDataException(source + "版本不受支持，请使用当前版本的打轴器重新复制。");
        var name = Text(root["name"], source + "名称");
        var exportedAt = Text(root["exported_at"], source + "导出时间");
        var digest = Text(root["sha256"], source + "摘要");
        if (digest.Length != 64 || digest.Any(character => character is not (>= '0' and <= '9' or >= 'a' and <= 'f')))
            throw new InvalidDataException(source + "摘要无效。");
        if (root["document"] is not JObject documentToken) throw new InvalidDataException(source + "缺少轴文档。");
        var document = PcrAxisRunner.ParseDocument(documentToken);
        if (PcrAxisRunner.Fingerprint(document) != digest)
            throw new InvalidDataException(source + "内容与复制时的摘要不一致（可能已被修改或损坏），请让作者重新复制。");
        PcrAxisRunner.Validate(document, catalog);
        // 导入的是别人导出的内容，核对摘要一律作废：必须在本机重新“核对保存”。
        document.ConfirmedFor = null;
        return new PcrAxisPackage(name, exportedAt, digest, document);
    }

    private static string Text(JToken? token, string label)
    {
        if (token?.Type != JTokenType.String || string.IsNullOrWhiteSpace((string?)token)
            || ((string)token!).Length > MaxNameLength)
            throw new InvalidDataException(label + "无效。");
        return ((string)token!).Trim();
    }

    private static string? NormalizeName(string? name)
    {
        if (name == null) return null;
        var cleaned = new string(name.Where(character => !char.IsControl(character)).ToArray()).Trim();
        if (cleaned.Length == 0) return null;
        return cleaned.Length > MaxNameLength ? cleaned[..MaxNameLength].TrimEnd() : cleaned;
    }

    // Existing files are never overwritten: the save dialog must produce a new name.
    internal static void WriteNew(string path, string text)
    {
        if (!Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") || path.StartsWith("//"))
            throw new InvalidDataException("请选择本机文件。");
        using var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        using var writer = new StreamWriter(stream, new UTF8Encoding(false));
        writer.Write(text);
    }

    private static byte[] Gzip(byte[] data)
    {
        using var output = new MemoryStream();
        using (var gzip = new GZipStream(output, CompressionLevel.Optimal, leaveOpen: true))
            gzip.Write(data, 0, data.Length);
        return output.ToArray();
    }

    private static byte[] Gunzip(byte[] data)
    {
        var tooLarge = false;
        try
        {
            using var input = new MemoryStream(data);
            using var gzip = new GZipStream(input, CompressionMode.Decompress);
            using var output = new MemoryStream();
            var buffer = new byte[8192];
            var total = 0;
            int read;
            while ((read = gzip.Read(buffer, 0, buffer.Length)) > 0)
            {
                total += read;
                if (total > MaxBytes)
                {
                    tooLarge = true;
                    break;
                }
                output.Write(buffer, 0, read);
            }
            if (tooLarge) throw new InvalidDataException("分享码内容超过 1 MiB。");
            if (total == 0) throw new InvalidDataException("分享码内容为空。");
            return output.ToArray();
        }
        catch (InvalidDataException ex) when (!tooLarge)
        { throw new InvalidDataException("分享码解压失败（内容可能被截断或修改）。", ex); }
    }

    private static string ToBase64Url(byte[] data)
        => Convert.ToBase64String(data).TrimEnd('=').Replace('+', '-').Replace('/', '_');

    private static byte[] FromBase64Url(string body)
    {
        if (body.Length == 0) throw new InvalidDataException("分享码内容为空。");
        var builder = new StringBuilder(body.Length + 3);
        foreach (var character in body)
        {
            if (character is >= 'A' and <= 'Z' or >= 'a' and <= 'z' or >= '0' and <= '9') builder.Append(character);
            else if (character == '-') builder.Append('+');
            else if (character == '_') builder.Append('/');
            else throw new InvalidDataException("分享码包含无效字符。");
        }
        while (builder.Length % 4 != 0) builder.Append('=');
        try { return Convert.FromBase64String(builder.ToString()); }
        catch (FormatException ex) { throw new InvalidDataException("分享码不是有效的 base64url。", ex); }
    }
}
