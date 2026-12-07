import json
from pathlib import Path
from xml.etree import ElementTree


GUI = Path(__file__).resolve().parents[1] / "gui" / "MFAAvalonia"


def test_gui_maa_runtime_pin_matches_the_python_lock_and_vendored_material():
    """The GUI client native runtime must match the Agent's MaaFramework version.

    A mismatch makes the Agent and client speak different protocols: the Agent
    starts but every task fails at the callback context. The release package
    assembles the same version from third_party/materials, so all three pins --
    NuGet runtime, Python lock and vendored material -- must agree.
    """
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements-runtime.lock").read_text(encoding="utf-8")
    maafw = next(line.split("==", 1)[1].split()[0] for line in requirements.splitlines()
                 if line.startswith("maafw=="))
    csproj = ElementTree.parse(GUI / "MFAAvalonia" / "MFAAvalonia.csproj")
    references = {item.attrib["Include"]: item.attrib.get("Version")
                  for item in csproj.iter("PackageReference") if "Include" in item.attrib}
    assert references["Maa.Framework.Runtimes"] == maafw
    material = json.loads((root / "third_party" / "materials" / f"MaaFramework-{maafw}.json")
                          .read_text(encoding="utf-8"))
    assert material["maaframework"] == maafw
    for project in ("MFAAvalonia", "MFAAvalonia.Desktop", "PcrUpdate.Tests"):
        graph = json.loads((GUI / project / "packages.lock.json")
                           .read_text(encoding="utf-8"))["dependencies"]["net10.0"]
        assert graph["Maa.Framework.Runtimes"]["resolved"] == maafw
        for name, entry in graph.items():
            if name.startswith("Maa.Framework.Runtime."):
                assert entry["resolved"] == maafw, name


def test_affected_dependencies_are_pinned_to_patched_compatible_versions():
    core = ElementTree.parse(GUI / "MFAAvalonia" / "MFAAvalonia.csproj")
    desktop = ElementTree.parse(GUI / "MFAAvalonia.Desktop" / "MFAAvalonia.Desktop.csproj")
    references = {item.attrib["Include"]: item.attrib.get("Version")
                  for project in (core, desktop)
                  for item in project.iter("PackageReference") if "Include" in item.attrib}
    assert references["MailKit"] == "4.16.0"
    assert references["SharpCompress"] == "0.48.0"
    assert references["Tmds.DBus.Protocol"] == "0.21.3"
    for project in ("MFAAvalonia", "MFAAvalonia.Desktop", "PcrUpdate.Tests"):
        graphs = json.loads((GUI / project / "packages.lock.json").read_text(encoding="utf-8"))["dependencies"]
        graph = graphs["net10.0"]
        for package, version in {"MailKit": "4.16.0", "MimeKit": "4.16.0", "SharpCompress": "0.48.0"}.items():
            assert graph[package]["resolved"] == version
            assert graph[package]["contentHash"]
        if project == "MFAAvalonia.Desktop":
            assert graph["Tmds.DBus.Protocol"]["resolved"] == "0.21.3"
            assert graph["Tmds.DBus.Protocol"]["type"] == "Direct"
