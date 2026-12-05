"""Run local public/GUI checks without installing dependencies or touching a player."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

ROOT = Path(__file__).resolve().parents[1]
PROFILE_CHECK_MODES = ("clan-daily-only", "clan-workflow-only", "clan-formal-only",
                       "clan-postsave-only", "profile-registration-only", "runbar-only",
                       "axis-only")


def check_python() -> None:
    if platform.python_implementation() != "CPython" or sys.version_info[:2] != (3, 13):
        raise RuntimeError("Use complete CPython 3.13 (CI uses 3.13.16).")
    try:
        import venv  # noqa: F401
        import pytest  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Use complete CPython with requirements-dev.txt installed; embedded player Python is unsupported.") from exc
    if sys.flags.isolated:
        raise RuntimeError("Use non-isolated development Python; subprocess tests require PYTHONPATH.")


def public_command(output: Path, *, paths=(), basetemp: Path | None = None,
                   junit: Path | None = None) -> list[str]:
    """Run the full public selection, or the listed files of one parallel shard."""
    return [sys.executable, "-X", "utf8", "-B", "-u", "-m", "pytest",
            "-p", "scripts.public_test_policy", "-m", "not private_replay",
            "--basetemp", str(basetemp or output / "test-temp"),
            "--junitxml", str(junit or output / "public-tests.xml"), *paths]


def public_test_files(root: Path) -> list[Path]:
    """Every file pytest's default `test_*.py` / `*_test.py` patterns collect."""
    tests = root / "tests"
    files = {path for pattern in ("test_*.py", "*_test.py")
             for path in tests.rglob(pattern) if path.is_file()}
    return sorted(files)


def recorded_test_seconds(root: Path) -> dict[str, float]:
    """Per test module seconds from the newest local public JUnit record."""
    candidates = sorted((root / ".runtime/verification").glob("*/public-tests.xml"),
                        key=lambda path: path.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            tree = ET.parse(path)
        except (OSError, ET.ParseError):
            continue
        seconds = {}
        for case in tree.iter("testcase"):
            parts = (case.get("classname") or "").split(".")
            if len(parts) < 2 or parts[0] != "tests":
                continue
            try:
                duration = float(case.get("time") or 0)
            except ValueError:
                continue
            seconds[parts[1]] = seconds.get(parts[1], 0.0) + duration
        if seconds:
            return seconds
    return {}


def public_shards(root: Path, output: Path, jobs: int) -> list[tuple[str, list[str], Path]]:
    """Pack public test files into `jobs` shards; a file is never split.

    The shards run the same selection and policy as the serial command, so the
    merged record covers every collected test file exactly once. Greedy packing
    keeps the shards roughly level. The newest local JUnit record provides the
    per-module durations; files it does not cover (new or fully filtered
    modules) are estimated from its seconds-per-byte rate, and file size is the
    fallback when there is no record at all. One large module remains the lower
    bound of the wall time and is deliberately not split across processes.
    """
    files = public_test_files(root)
    if not files:
        raise RuntimeError("no public test files found under tests/")
    jobs = min(jobs, len(files))
    seconds = recorded_test_seconds(root)
    if seconds:
        # Files without a record (new or fully filtered modules) are estimated
        # from the recorded seconds-per-byte rate instead of a fixed weight.
        recorded = [path for path in files if path.stem in seconds]
        recorded_bytes = sum(path.stat().st_size for path in recorded)
        recorded_seconds = sum(seconds[path.stem] for path in recorded)
        rate = recorded_seconds / recorded_bytes if recorded_bytes else 1.0
        weighted = sorted(((max(seconds[path.stem], 1.0) if path.stem in seconds
                            else max(path.stat().st_size * rate, 1.0), path)
                           for path in files), reverse=True)
    else:
        weighted = sorted(((max(path.stat().st_size, 1), path) for path in files), reverse=True)
    bins = [[] for _ in range(jobs)]
    loads = [0.0] * jobs
    for weight, path in weighted:
        index = loads.index(min(loads))
        bins[index].append(path)
        loads[index] += weight
    commands = []
    for index, paths in enumerate(bins):
        base = output / f"public-tests-{index}"
        base.mkdir(parents=True, exist_ok=True)
        commands.append((f"public-tests-{index}", public_command(output,
            paths=[str(path.relative_to(root)) for path in paths],
            basetemp=base / "test-temp", junit=base / "public-tests.xml"), root))
    return commands


def merge_public_results(output: Path, jobs: int) -> None:
    """Merge the shard logs and JUnit files into the serial record's names."""
    suites = ET.Element("testsuites")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    elapsed = 0.0
    logs = []
    for index in range(jobs):
        log = output / f"public-tests-{index}.log"
        if log.is_file():
            logs.append((index, log.read_text(encoding="utf-8", errors="replace")))
        xml = output / f"public-tests-{index}" / "public-tests.xml"
        if not xml.is_file():
            continue
        for suite in ET.parse(xml).getroot().findall("testsuite"):
            suites.append(suite)
            for key in totals:
                totals[key] += int(float(suite.get(key) or 0))
            elapsed += float(suite.get("time") or 0)
    for key, value in totals.items():
        suites.set(key, str(value))
    suites.set("time", f"{elapsed:.3f}")
    ET.ElementTree(suites).write(output / "public-tests.xml", encoding="utf-8",
                                 xml_declaration=True)
    (output / "public-tests.log").write_text(
        "".join(f"===== public-tests-{index} =====\n{text}\n" for index, text in logs),
        encoding="utf-8")


def gui_commands(dotnet: str, gui: Path, output: Path) -> list[tuple[str, list[str], Path]]:
    commands = []
    common = ["-p:Platform=x64", "-p:Configuration=Release", "-p:UsedAvaloniaProducts="]
    for name in ("MFAAvalonia.Desktop", "PcrUpdate.Tests", "PcrProfileSwitch.Tests", "PcrLabyrinthCredentials.Tests",
                 "PcrLabyrinthAccounts.Tests", "PcrLabyrinthRatings.Tests"):
        project = gui / name / (name + ".csproj")
        runtime = ["-r", "win-x64"] if name in ("MFAAvalonia.Desktop", "PcrUpdate.Tests") else []
        properties = common + ([f"-p:PcrCoreDirectory={gui / 'bin/x64/Release'}",
                               f"-p:PcrNativeDirectory={gui / 'bin/x64/Release/runtimes/win-x64/native'}"]
                              if not runtime else [])
        commands.append((name + "-restore", [dotnet, "restore", str(project), "--locked-mode",
                         "--configfile", str(output / "NuGet.Offline.Config"), "-p:NuGetAudit=false",
                         *runtime, *properties], gui))
        commands.append((name + "-build", [dotnet, "build", str(project), "-c", "Release",
                         "--no-restore", *runtime, *properties], gui))
        if name == "MFAAvalonia.Desktop":
            continue
        binary = gui / name / "bin/x64/Release/net10.0"
        if runtime:
            binary /= "win-x64"
        command = [dotnet, str(binary / (name + ".dll"))]
        if name == "PcrUpdate.Tests" or name.startswith("PcrLabyrinth"):
            command.append(str(output / "fixtures" / name))
        if name.startswith("PcrLabyrinth"):
            command.append(str(ROOT))
        if name == "PcrProfileSwitch.Tests":
            command.extend([str(ROOT), str(output / "fixtures" / name), sys.executable])
        commands.append((name + "-run", command, binary))
        if name == "PcrUpdate.Tests":
            # The startup-actions fixture also drives the labyrinth settings page, whose
            # catalogs live in the checkout; pass the source root exactly like the
            # PcrLabyrinth test projects receive it.
            commands.append((name + "-startup-actions-run",
                [dotnet, str(binary / (name + ".dll")), str(output / "fixtures" / "startup-actions"),
                 "--startup-actions-only", str(ROOT)], binary))
        if name == "PcrProfileSwitch.Tests":
            for mode in PROFILE_CHECK_MODES:
                commands.append((name + "-" + mode + "-run",
                    [dotnet, str(binary / (name + ".dll")), str(ROOT),
                     str(output / "fixtures" / (name + "-" + mode)), sys.executable, "--" + mode], binary))
    return commands


def run_step(name: str, command: list[str], cwd: Path, output: Path,
             env: dict[str, str], receipt: dict, *, timeout: int) -> None:
    log = output / (name + ".log")
    record = {"name": name, "command": command, "cwd": str(cwd), "log": str(log)}
    receipt["steps"].append(record)
    if name.endswith("-run"):
        core = ROOT / "gui/MFAAvalonia/bin/x64/Release/MFAAvalonia.Core.dll"
        record["core_sha256"] = hashlib.sha256(core.read_bytes()).hexdigest()
        if hashlib.sha256((cwd / core.name).read_bytes()).hexdigest() != record["core_sha256"]:
            raise RuntimeError(f"{name} does not reference the current Desktop Core build.")
    print(f"{name}: {log}", flush=True)
    with log.open("w", encoding="utf-8") as stream:
        try:
            result = subprocess.run(command, cwd=cwd, env=env, stdout=stream,
                                    stderr=subprocess.STDOUT, timeout=timeout,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            record["exit_code"] = result.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            record["error"] = str(exc)
            raise RuntimeError(f"{name} could not finish; see {log}") from exc
    if result.returncode:
        raise RuntimeError(f"{name} exited {result.returncode}; see {log}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=("public", "gui", "all"), nargs="?", default="public")
    parser.add_argument("--jobs", type=int, default=1,
                        help="public test files run in N concurrent processes; default 1 (serial)")
    parser.add_argument("--dotnet", default="dotnet", help="SDK executable; defaults to PATH")
    parser.add_argument("--nuget-cache", type=Path, default=Path(os.environ.get("NUGET_PACKAGES", Path.home() / ".nuget/packages")),
                        help="Existing offline NuGet package cache; never downloads packages")
    args = parser.parse_args(argv)
    output = ROOT / ".runtime/verification" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    output.mkdir(parents=True)
    receipt = {"scope": args.scope, "root": str(ROOT), "python": sys.version,
               "executable": sys.executable, "status": "running", "steps": []}
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PCR_STARTUP_TEST_PYTHON=sys.executable)
    env.pop("PYTEST_ADDOPTS", None)  # A local filter/collect-only must not narrow public verification.
    for variable, folder in (("TEMP", "temp"), ("TMP", "temp"), ("LOCALAPPDATA", "local-appdata"),
                             ("DOTNET_CLI_HOME", "dotnet-home"), ("NUGET_HTTP_CACHE_PATH", "nuget-http")):
        (output / folder).mkdir(exist_ok=True)
        env[variable] = str(output / folder)
    try:
        check_python()
        if args.jobs < 1:
            raise RuntimeError("--jobs must be a positive integer")
        if args.scope != "public" and args.jobs != 1:
            raise RuntimeError("--jobs is only supported with the public scope")
        commands = []
        if args.scope in ("public", "all"):
            if args.jobs > 1:
                commands.extend(public_shards(ROOT, output, args.jobs))
            else:
                commands.append(("public-tests", public_command(output), ROOT))
        if args.scope in ("gui", "all"):
            if os.name != "nt":
                raise RuntimeError("GUI checks require Windows (including current-user DPAPI).")
            dotnet = shutil.which(args.dotnet)
            if not dotnet:
                raise RuntimeError(".NET SDK not found; pass --dotnet with its executable path.")
            try:
                expected = json.loads((ROOT / "global.json").read_text(encoding="utf-8"))["sdk"]["version"]
                if not isinstance(expected, str) or not expected:
                    raise ValueError("missing SDK version")
            except (ValueError, KeyError, TypeError) as exc:
                raise RuntimeError("global.json must contain sdk.version.") from exc
            env.update(DOTNET_ROOT=str(Path(dotnet).parent), DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
                       DOTNET_CLI_TELEMETRY_OPTOUT="1", MSBUILDDISABLENODEREUSE="1")
            run_step("dotnet-version", [dotnet, "--version"], ROOT, output, env, receipt, timeout=60)
            actual = (output / "dotnet-version.log").read_text(encoding="utf-8-sig").strip()
            if actual != expected:
                raise RuntimeError(f"global.json requires SDK {expected}; got {actual!r}.")
            cache = args.nuget_cache.resolve()
            if not cache.is_dir():
                raise RuntimeError(f"NuGet cache missing: {cache}. Prepare locked dependencies separately.")
            env["NUGET_PACKAGES"] = str(cache)
            (output / "NuGet.Offline.Config").write_text(
                '<?xml version="1.0" encoding="utf-8"?><configuration><packageSources><clear />'
                f'<add key="local-cache" value={quoteattr(str(cache))} />'
                '</packageSources></configuration>', encoding="utf-8")
            gui = ROOT / "gui/MFAAvalonia"
            commands.extend(gui_commands(dotnet, gui, output))
        if args.jobs > 1:
            shard_count = len(commands)
            with ThreadPoolExecutor(max_workers=shard_count) as pool:
                futures = [pool.submit(run_step, name, command, cwd, output, env,
                                       receipt, timeout=3600)
                           for name, command, cwd in commands]
                for future in futures:
                    future.result()
            merge_public_results(output, shard_count)
            receipt["steps"] = sorted(receipt["steps"],
                                      key=lambda step: int(step["name"].rsplit("-", 1)[1]))
            receipt["public_jobs"] = shard_count
        else:
            for name, command, cwd in commands:
                run_step(name, command, cwd, output, env, receipt,
                         timeout=3600 if name == "public-tests" else 600)
        receipt["status"] = "passed"
        return 0
    except (OSError, RuntimeError, KeyboardInterrupt) as exc:
        receipt["status"] = "failed"
        receipt["error"] = str(exc) or "interrupted"
        print(receipt["error"], file=sys.stderr)
        return 1
    finally:
        (output / "result.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"{receipt['status']}: {output / 'result.json'}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
