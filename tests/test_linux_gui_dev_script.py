"""Linux-only checks for scripts/linux-gui-dev.sh path handling."""
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "linux-gui-dev.sh"

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux",
                       reason="the Linux GUI preview script is Linux-only"),
    pytest.mark.skipif(platform.machine() != "x86_64",
                       reason="the Linux GUI preview script supports x86_64 only"),
]


def _fake_commands(directory, *, running, root=False):
    """Fake pgrep/readlink so the test never starts or inspects a real preview."""
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    pgrep = bin_dir / "pgrep"
    pgrep.write_text("#!/bin/sh\n" + ("printf '4242\\n'\n" if running else "exit 1\n"))
    readlink = bin_dir / "readlink"
    readlink.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-f" ] && [ "$2" = "/proc/4242/exe" ]; then\n'
        '    printf "%s\\n" "$FAKE_APP"\n'
        "    exit 0\n"
        "fi\n"
        'exec "$REAL_READLINK" "$@"\n'
    )
    if root:
        fake_id = bin_dir / "id"
        fake_id.write_text("#!/bin/sh\nprintf '0\\n'\n")
        fake_id.chmod(0o755)
    for command in (pgrep, readlink):
        command.chmod(0o755)
    return bin_dir


def _check(tmp_path, script, *, running, command="check-running", root=False):
    bin_dir = _fake_commands(tmp_path, running=running, root=root)
    app = ROOT / ".runtime" / "linux-gui" / "MFAAvalonia"
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
    env["FAKE_APP"] = str(app)
    env["REAL_READLINK"] = shutil.which("readlink") or "/usr/bin/readlink"
    return subprocess.run(
        ["bash", str(script), command],
        cwd=str(script.parent), env=env, text=True, capture_output=True,
    )


def _aliased_script(tmp_path, link_kind):
    if link_kind == "checkout":
        alias = tmp_path / "checkout"
        alias.symlink_to(ROOT)
        return alias / "scripts" / "linux-gui-dev.sh"
    script = tmp_path / "linux-gui-dev.sh"
    script.symlink_to(SCRIPT)
    return script


@pytest.mark.parametrize("link_kind", ["checkout", "script"])
def test_alias_forms_detect_the_running_preview(tmp_path, link_kind):
    result = _check(tmp_path, _aliased_script(tmp_path, link_kind), running=True)
    assert result.returncode == 1, result.stderr
    assert result.stdout.strip() == "running 4242"


@pytest.mark.parametrize("link_kind", ["checkout", "script"])
def test_alias_forms_report_idle_without_a_matching_preview(tmp_path, link_kind):
    result = _check(tmp_path, _aliased_script(tmp_path, link_kind), running=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "idle"
    assert "以 root 运行" not in result.stderr


def test_root_invocation_warns_before_building(tmp_path):
    # Keep the fake preview "running" so build stops at the guard instead of the SDK.
    result = _check(tmp_path, _aliased_script(tmp_path, "script"),
                    running=True, command="build", root=True)
    assert result.returncode == 1
    assert "以 root 运行" in result.stderr
    assert "仍在运行" in result.stderr
