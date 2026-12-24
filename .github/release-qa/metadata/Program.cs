using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;

if (args.Length != 1 || args[0] is not ("delta" or "full")) throw new ArgumentException("Expected isolated upgrade route");
var root = Path.GetFullPath(Path.Combine(".runtime", "v034qa", "release", args[0], "p"));
var package = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(root, "package-manifest.json"))).RootElement;
if (package.GetProperty("update").GetProperty("version").GetString() != "v0.3.4") throw new InvalidDataException("Wrong package");
var files = package.GetProperty("files").EnumerateArray().ToDictionary(row => row.GetProperty("path").GetString()!);
string Owned(string name) {
    var path = Path.GetFullPath(Path.Combine(root, name));
    using var stream = File.OpenRead(path);
    if (Convert.ToHexStringLower(SHA256.HashData(stream)) != files[name].GetProperty("sha256").GetString())
        throw new InvalidDataException(name);
    return path;
}
const string site = "runtime/python/Lib/site-packages/";
var core = Owned("libs/MFAAvalonia.Core.dll");
var assembly = Assembly.LoadFrom(core);
if (assembly.Location != core) throw new InvalidOperationException("Incorrect settings assembly");
var paths = assembly.GetType("MFAAvalonia.Pcr.PcrRuntimePaths", true)!;
var agent = paths.GetMethod("ResolveMaaAgentBinaryDirectory", new[] {typeof(string)})!;
if ((string?)agent.Invoke(null,new object[]{root}) != Path.GetFullPath(Path.Combine(root,site,"MaaAgentBinary")))
    throw new InvalidOperationException("Incorrect Agent directory");
Owned(site + "MaaAgentBinary/maatouch/universal/maatouch");
var cleanup = paths.GetMethod("RemoveEmptyLegacyMaaMetadata", new[] { typeof(string), typeof(string) })!;
for (int pass=0; pass<2; pass++) {
    cleanup.Invoke(null,new object[]{root,root});
    if (Path.Exists(Path.Combine(root,site,"pcr_data-0.2.0.dist-info"))) throw new InvalidDataException("Legacy metadata remains");
    Owned(site+"pcr_data-0.4.0.dist-info/METADATA");
}
Console.WriteLine($"{args[0]} verified the upgraded runtime metadata and Agent path.");
