"""The local GUI companion inventory must match the GUI product tree and Agent.

``docs/gui-source-files.json`` is the exact path list that
``scripts/build_source_candidate.py`` copies into the local source-only GUI
companion.  Nothing compared it with the tree, so it silently fell behind: the
four ``PcrCaptcha*`` files and every product source added since r24 were absent,
and a companion built from the list could not compile (2026-11-04 review).

The same list gates the Python Agent runtime: a companion that copies only the
listed ``pcr_maa`` modules fails at import time with
``ModuleNotFoundError: pcr_maa.control_io`` when a module the Agent imports is
absent.  The tests below therefore also walk the static ``pcr_maa`` import
closure of the Agent entrypoints, so a new runtime module must be reviewed into
the inventory instead of disappearing from the companion (2026-12-02 review).

Policy: the private C# acceptance harness projects (directories ending in
``.Tests``) are deliberately excluded and are recorded as such in the inventory
notes; every other GUI product source with a text/binary suffix must be listed.
No device, network or build is used here.
"""
import ast
from functools import lru_cache
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / 'docs/gui-source-files.json'
HARNESS_SUFFIX = '.tests'
# The two launcher scripts (scripts/start-alpha-agent.py and
# scripts/start-alpha-owned-agent.py) import exactly these pcr_maa modules.
AGENT_RUNTIME_ENTRYPOINTS = (
    'src/pcr_maa/agent_entry.py',
    'src/pcr_maa/alpha_owner.py',
    'src/pcr_maa/player_log.py',
)


def _builder():
    spec = importlib.util.spec_from_file_location(
        'build_source_candidate', ROOT / 'scripts' / 'build_source_candidate.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope='module')
def inventory():
    return json.loads(INVENTORY.read_text(encoding='utf-8'))


@pytest.fixture(scope='module')
def listed(inventory):
    return {name: 'text' for name in inventory['text_files']} | {
        name: 'binary' for name in inventory['binary_files']}


@pytest.fixture(scope='module')
def tree():
    """Every GUI product source outside the excluded build and harness directories."""
    builder = _builder()
    gui = ROOT / 'gui'
    found = {}
    for path in gui.rglob('*'):
        if not path.is_file():
            continue
        parts = [part.lower() for part in path.relative_to(gui).parts]
        if set(parts) & builder.GUI_EXCLUDED_PARTS:
            continue
        if any(part.endswith(HARNESS_SUFFIX) for part in parts):
            continue
        suffix = path.suffix.lower()
        if suffix in builder.GUI_TEXT_SUFFIXES:
            found[path.relative_to(ROOT).as_posix()] = 'text'
        elif suffix in builder.GUI_BINARY_SUFFIXES:
            found[path.relative_to(ROOT).as_posix()] = 'binary'
    return found


def test_inventory_selects_every_gui_product_source(listed, tree):
    assert sorted(set(tree) - set(listed)) == [], (
        'GUI product sources are missing from docs/gui-source-files.json')


def test_inventory_selects_only_existing_files_with_the_declared_kind(listed, tree):
    absent = sorted(name for name in listed
                    if name.startswith('gui/') and not (ROOT / name).is_file())
    miscategorised = sorted(name for name, kind in listed.items()
                            if name in tree and kind != tree[name])
    assert absent == [], 'docs/gui-source-files.json lists absent GUI files'
    assert miscategorised == [], 'docs/gui-source-files.json miscategorises GUI files'


def project_references():
    """Files the GUI product projects consume by explicit (non-wildcard) path."""
    pattern = re.compile(r'<(?:EmbeddedResource|AvaloniaResource|None|Content|Compile)\s+Include="([^"]+)"')
    found = set()
    for project in (ROOT / 'gui').rglob('*.csproj'):
        if any(part.lower().endswith(HARNESS_SUFFIX) for part in project.parts):
            continue
        text = project.read_text(encoding='utf-8', errors='replace')
        for include in pattern.findall(text):
            if '*' in include:
                continue
            target = (project.parent / include.replace('\\', '/')).resolve()
            if target.is_file():
                found.add(os.path.relpath(target, ROOT).replace(os.sep, '/'))
    return found


def test_inventory_selects_every_file_a_gui_project_references(listed):
    assert sorted(project_references() - set(listed)) == [], (
        'files consumed by the GUI projects are missing from docs/gui-source-files.json')


def test_inventory_includes_the_clan_and_screen_mode_adapters(listed):
    paths = {
        path.relative_to(ROOT).as_posix()
        for pattern in (
            'src/pcr_maa/clan_calculator*.py', 'src/pcr_maa/clan*trial*.py',
            'src/pcr_maa/labyrinth/screen_*.py', 'src/pcr_maa/labyrinth/decision_*.py',
        )
        for path in ROOT.glob(pattern)
    }
    index = ROOT / "assets/resource/clan-battle-calibrations/index.json"
    paths.update(row["profile_path"] for row in json.loads(index.read_bytes())["entries"])
    assert paths <= listed.keys()


def _python_module_name(name):
    """``src/pcr_maa/a/b.py`` -> ``pcr_maa.a.b`` (package ``__init__`` included)."""
    parts = name.split('/')[1:]
    if parts[-1] == '__init__.py':
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1][:-3]
    return '.'.join(parts)


def _python_imports(name, text):
    """The ``pcr_maa`` modules one module names through absolute/relative imports."""
    module = _python_module_name(name)
    package = name.endswith('/__init__.py')
    found = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names
                         if alias.name.startswith('pcr_maa'))
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        parts = module.split('.')
        if not package:
            parts = parts[:-1]
        if node.level:
            parts = parts[:len(parts) - (node.level - 1)]
        if node.module:
            parts = parts + node.module.split('.')
        base = '.'.join(parts)
        if not base.startswith('pcr_maa'):
            continue
        found.add(base)
        found.update(base + '.' + alias.name for alias in node.names)
    return found


@lru_cache(maxsize=1)
def _python_module_graph():
    """``(module -> path, module -> imported modules)`` for every ``pcr_maa`` file."""
    sources = {}
    for path in (ROOT / 'src/pcr_maa').rglob('*.py'):
        name = path.relative_to(ROOT).as_posix()
        sources[_python_module_name(name)] = name
    edges = {module: _python_imports(name, (ROOT / name).read_text(encoding='utf-8'))
             for module, name in sources.items()}
    return sources, edges


def python_import_closure(seeds):
    """The static ``pcr_maa`` import closure of the given module paths.

    The companion copies an exact file list, so a module that is statically
    imported but omitted makes the shipped Python package raise
    ``ModuleNotFoundError`` (2026-12-02 review: ``pcr_maa.control_io``).
    Imports are collected from every scope (module level and function body)
    because the Agent imports the axis runner and some daily branches lazily;
    that over-approximates, which is the safe direction for a companion that
    must stay importable and runnable.  Dynamic calls such as
    ``importlib.import_module('.screen_' + name, ...)`` are not statically
    resolvable and stay covered by the screen-module adapter check above.
    """
    sources, edges = _python_module_graph()
    closure = set()
    pending = [sources[_python_module_name(name)] for name in seeds]
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        for target in edges[_python_module_name(name)]:
            while target and target not in sources:
                target = target.rsplit('.', 1)[0] if '.' in target else ''
            if target:
                pending.append(sources[target])
    return closure


def test_inventory_covers_the_agent_runtime_import_closure(listed):
    closure = python_import_closure(AGENT_RUNTIME_ENTRYPOINTS)
    runtime_critical = {
        'src/pcr_maa/agent_entry.py', 'src/pcr_maa/alpha_owner.py',
        'src/pcr_maa/player_log.py', 'src/pcr_maa/control_io.py',
        'src/pcr_maa/axis_contract.py', 'src/pcr_maa/axis_runner.py',
        'src/pcr_maa/axis_runner_native.py',
    }
    assert runtime_critical <= closure, (
        'the Agent import walker no longer reaches a documented runtime module')
    missing = sorted(closure - set(listed))
    assert missing == [], (
        'pcr_maa modules imported by the Agent runtime are missing from '
        'docs/gui-source-files.json; a companion built from the list would fail '
        'at import time')


def test_inventory_python_modules_are_import_closed(listed):
    # Every module the companion already ships must keep its own imports
    # shipped too; e.g. clan_calculator runs from the GUI's Python bootstrap.
    sources = sorted(name for name in listed if name.startswith('src/pcr_maa/'))
    closure = python_import_closure(sources)
    missing = sorted(closure - set(listed))
    assert missing == [], (
        'pcr_maa modules imported by an already-listed companion module are '
        'missing from docs/gui-source-files.json')


def test_inventory_includes_the_documented_axis_capture_backend(listed):
    # docs/PCR_AXIS_RUNNER.md points at this module for the capture backend
    # names and MaaFramework masks; scripts/axis-capture-backends.py imports it.
    # It is also part of the axis-runner source review, so keep it in the
    # companion inventory even though the Agent entrypoints do not import it.
    assert 'src/pcr_maa/capture_backend.py' in listed


def test_home_icon_source_notice_and_personal_paths():
    check = _builder()._findings
    name = "docs/SOURCE_AND_LICENSES.md"
    assert check(name, b"See assets/resource/image/anchors/home/icons/SOURCE_NOTICE.json") == []
    for path in ("/" + "/".join(("home", "private-user", "source")), "/".join(("C:", "Users", "private-user"))):
        assert any(result["category"] == "personal_path" for result in check(name, path.encode()))


def test_the_companion_builder_accepts_every_listed_path(inventory):
    builder = _builder()
    rejected = []
    for name in inventory['text_files']:
        try:
            builder._gui_source_path(name)
        except Exception:
            rejected.append(name)
    for name in inventory['binary_files']:
        try:
            builder._gui_source_path(name, binary=True)
        except Exception:
            rejected.append(name)
    names = inventory['text_files'] + inventory['binary_files']
    assert rejected == [], 'the GUI companion builder rejects these reviewed paths'
    assert len(names) == len(set(names))
    assert builder.GUI_REQUIRED_FILES <= set(names)


def test_acceptance_harness_projects_stay_excluded(inventory, listed):
    assert [name for name in listed if '/PcrProfileSwitch.Tests/' in name] == []
    assert any('*.Tests' in note for note in inventory['notes']), (
        'the *.Tests exclusion must stay documented in the inventory notes')
