"""Build a Windows x64 Release candidate using verified dependencies and locked restore.

Committed NuGet locks target Release. Debug has additional diagnostics dependencies;
use a separate Debug lock file, never overwrite the release locks in place.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'src'))
from pcr_maa import player_maintenance as maintenance

if __package__:
    from .release_baselines import BASELINE_HASHES, RELEASE_VERSION, check_release_baseline
    from .source_delivery import CAPTURE_INPUTS, CAPTURE_WORKER, LOCAL_ONLY_FILES, LABYRINTH_REPLAY_ONLY
    from .sync_clan_calibration_index import CALIBRATION_DIR, check_packaged_index, sync as check_clan_calibration_pins
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from release_baselines import BASELINE_HASHES, RELEASE_VERSION, check_release_baseline
    from source_delivery import CAPTURE_INPUTS, CAPTURE_WORKER, LOCAL_ONLY_FILES, LABYRINTH_REPLAY_ONLY
    from sync_clan_calibration_index import CALIBRATION_DIR, check_packaged_index, sync as check_clan_calibration_pins

SDK_VERSION = '10.0.101'
GUI_PROJECT = 'gui/MFAAvalonia/MFAAvalonia.Desktop/MFAAvalonia.Desktop.csproj'
# MFAAvalonia.csproj embeds this reviewed account/channel policy file from src/.
# The portable build stages it beside the copied gui/ tree so MSBuild can read it.
GUI_SHARED_SOURCE_FILES = ('src/pcr_maa/device_token/channels.json',)
PAYLOAD_DIRS = ('src', 'vendor', 'assets', 'third_party', 'licenses', 'docs')
PAYLOAD_SCRIPTS = ('pcr.py', 'validate-alpha-config.py', 'start-alpha-agent.py',
                   'start-alpha-owned-agent.py', 'start-labyrinth-owned-agent.py',
                   'player-maintenance.py', 'player-update.py', 'recover-player-update.ps1',
                   'ocr_benchmark.py', 'ocr_inventory.py',
                   'read-guide-snapshot.py', 'prepare-clan-guide.py', 'read-clan-trial-proofs.py',
                   'check-labyrinth-network.py',
                   'init-character-data.py', 'prepare_labyrinth_model.py')
IGNORED = {'__pycache__', '.git', '.runtime', '.venv', 'bin', 'obj', 'tests', 'character-pack'}


def load_player_crt_order():
    """Read the shared ordered CRT manifest embedded by the GUI as well."""
    order = []
    manifest = ROOT / 'gui/MFAAvalonia/MFAAvalonia/Helper/player-crt-order.txt'
    for line in manifest.read_text(encoding='utf-8').splitlines():
        name = line.strip()
        if not name or name.startswith('#'):
            continue
        name = name.lower()
        if not name.endswith('.dll') or name in order:
            raise ValueError('invalid_player_crt_manifest: ' + name)
        order.append(name)
    if not order:
        raise ValueError('invalid_player_crt_manifest: empty')
    return tuple(order)


CRT_FILES = load_player_crt_order()


def digest(path, algorithm='sha256'):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def player_guide_at_root(content):
    # The canonical guide lives in docs/, but the generated copy sits one level up.
    return re.sub(rb'(?<=\]\()(?!(?:[a-zA-Z][a-zA-Z0-9+.-]*:|[#/]))[^)\s]+(?=\))',
                  lambda match: posixpath.normpath(b'docs/' + match[0]), content)


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def download(record, cache):
    algorithm = 'sha256' if 'sha256' in record else 'sha512'
    expected = record[algorithm]
    if re.fullmatch('[0-9a-f]{' + str(hashlib.new(algorithm).digest_size * 2) + '}', expected) is None:
        raise ValueError('invalid_download_digest')
    if not record['url'].startswith('https://'):
        raise ValueError('download_requires_https')
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (expected + '.zip')
    if target.exists():
        if digest(target, algorithm) != expected:
            raise ValueError('download_cache_hash_mismatch')
        return target
    partial = None
    try:
        with urllib.request.urlopen(record['url'], timeout=60) as source, tempfile.NamedTemporaryFile(
                dir=cache, prefix=expected + '.', suffix='.partial', delete=False) as output:
            partial = Path(output.name)
            if not source.url.startswith('https://'):
                raise ValueError('download_redirect_requires_https')
            copied = 0
            while chunk := source.read(1024 * 1024):
                copied += len(chunk)
                if copied > 1024 * 1024 * 1024:
                    raise ValueError('download_too_large')
                output.write(chunk)
        if digest(partial, algorithm) != expected:
            raise ValueError('download_hash_mismatch')
        try:
            partial.rename(target)
        except FileExistsError:
            if digest(target, algorithm) != expected:
                raise ValueError('download_cache_hash_mismatch')
        return target
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)


def extract(archive, target, *, wheel=False, allow_manifest=False):
    """Never trust ZIP paths, symlinks or case collisions, including upstream wheels."""
    entries, folded = [], set()
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            if info.is_dir():
                continue
            name = info.orig_filename
            if name != info.filename:
                raise ValueError('unsafe_dependency_archive')
            if wheel and '.data/' in name:
                parts = name.split('/')
                if len(parts) < 3 or parts[1] not in ('purelib', 'platlib'):
                    continue
                name = '/'.join(parts[2:])
            if not (allow_manifest and name == maintenance.MANIFEST):
                maintenance._name(name)
            if any(ord(character) < 32 for character in name):
                raise ValueError('unsafe_dependency_archive')
            if name.casefold() in folded or stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError('unsafe_dependency_archive')
            folded.add(name.casefold())
            entries.append((name, info))
        if sum(info.file_size for _, info in entries) > maintenance.MAX_PAYLOAD:
            raise ValueError('dependency_archive_too_large')
        for name, info in entries:
            output = target / name
            if output.exists():
                if output.read_bytes() != source.read(info):
                    raise ValueError('dependency_file_collision: ' + name)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            with source.open(info) as reader, output.open('xb') as writer:
                shutil.copyfileobj(reader, writer)


def copy_tree(source, target, *, ignore=IGNORED, clan_files=None):
    source = Path(source)
    snapshot = {}
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        if path.is_relative_to(ROOT) and path.relative_to(ROOT).as_posix() in (LOCAL_ONLY_FILES | LABYRINTH_REPLAY_ONLY):
            continue
        if (any(part in ignore or part.startswith('.character-pack-')
                or part.startswith('character-pack.old-') for part in relative.parts)
                or path.suffix in ('.pyc', '.pdb')):
            continue
        if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('nonregular_build_input')
        if path.is_file():
            # Old seasons remain available in the source for replay. Shared samples
            # are selected by verified references, even across season directories.
            if clan_files is not None and path.is_relative_to(ROOT / CALIBRATION_DIR) and path not in clan_files:
                continue
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise ValueError('build_file_collision: ' + relative.as_posix())
            expected = digest(path)
            shutil.copyfile(path, destination)
            if digest(destination) != expected or digest(path) != expected:
                raise ValueError('source_changed_during_copy')
            snapshot[relative.as_posix()] = expected
    return snapshot


def stage_gui_source(workspace):
    """Copy the GUI tree plus the reviewed shared files embedded by its project.

    Return separate snapshots: only ``gui/`` inputs belong to the GUI source
    manifest checked by source_gate; shared ``src/`` files are verified as
    normal owned program source and must not be added to that GUI-only scope.
    """
    snapshot = {'gui/' + name: sha for name, sha in
                copy_tree(ROOT / 'gui', workspace / 'gui').items()}
    shared_snapshot = {}
    for name in GUI_SHARED_SOURCE_FILES:
        source = ROOT / name
        destination = workspace / name
        if destination.exists():
            raise ValueError('build_file_collision: ' + name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        expected = digest(source)
        shutil.copyfile(source, destination)
        if digest(destination) != expected or digest(source) != expected:
            raise ValueError('source_changed_during_copy')
        shared_snapshot[name] = expected
    return snapshot, shared_snapshot


def build_environment(**overrides):
    """Build check environments must not register .NET tools in the persistent user PATH."""
    return dict(os.environ, DOTNET_ADD_GLOBAL_TOOLS_TO_PATH='false', **overrides)


def run(command, *, cwd, log, extra_env=None):
    env = build_environment(DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1',
                            DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1', MSBUILDDISABLENODEREUSE='1',
                            PYTHONDONTWRITEBYTECODE='1')
    env.update(extra_env or {})
    with log.open('x', encoding='utf-8') as stream:
        completed = subprocess.run(command, cwd=cwd, env=env, stdout=stream,
                                   stderr=subprocess.STDOUT, timeout=1800)
    if completed.returncode:
        raise ValueError('build_command_failed: ' + str(log))


def vc_installation(*filters):
    vswhere = Path(os.environ.get('ProgramFiles(x86)', '')) / 'Microsoft Visual Studio/Installer/vswhere.exe'
    if vswhere.is_file():
        home = subprocess.check_output([str(vswhere), '-latest', '-products', '*', '-utf8', *filters,
            '-requires', 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property',
            'installationPath'], text=True, encoding='utf-8-sig', timeout=30).strip()
        if home and Path(home).is_absolute():
            return Path(home)
    return None


def find_crt(explicit=None):
    if explicit:
        return Path(explicit).resolve(strict=True)
    home = vc_installation()
    if home:
        candidates = sorted((home / 'VC/Redist/MSVC').glob('*/x64/Microsoft.VC*.CRT'))
        for candidate in reversed(candidates):
            if all((candidate / name).is_file() for name in CRT_FILES):
                return candidate
    raise ValueError('vc_redist_required: pass --vc-redist with the official x64 CRT directory')


def build_capture_worker(workspace, player, output, *, required=False):
    """Build from a fresh snapshot using the selected Visual Studio installation."""
    for versions, toolset in (('[17.0,18.0)', 'v143'), ('[18.0,19.0)', 'v145')):
        home = vc_installation('-version', versions)
        if home:
            break
    else:
        if required:
            raise ValueError('capture_worker_toolchain_required: install Visual Studio 2022 or 2026 with C++ x64 tools')
        return []
    msbuild = home / 'MSBuild/Current/Bin/amd64/MSBuild.exe'
    work = output / 'capture'
    inputs = []
    for name in CAPTURE_INPUTS:
        copy = workspace / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, copy)
        inputs.append({'path': name, 'size': copy.stat().st_size, 'sha256': digest(copy)})
    run([str(msbuild), str(workspace / 'scripts/PcrMuMuFrame.vcxproj'), '-nologo', '-nr:false',
         '-p:Configuration=Release', '-p:Platform=x64', f'-p:PlatformToolset={toolset}',
         f'-p:IntDir={work / "obj"}/',
         f'-p:OutDir={work / "bin"}/'], cwd=workspace, log=output / 'capture-build.log')
    for row in inputs:
        if any(digest(root / row['path']) != row['sha256'] for root in (workspace, ROOT)):
            raise ValueError('capture_source_changed_during_build')
    target = player / CAPTURE_WORKER
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(work / 'bin' / target.name, target)
    return inputs


def copy_locked_wheels(wheelhouse, lock, output):
    hashes = set()
    for line in lock.read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if line.strip() in ('--index-url https://pypi.org/simple', '--only-binary=:all:', '--require-hashes'):
            continue
        match = re.fullmatch(
            r'(?:[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+|.+?\s*@\s*\S+)\s+--hash=sha256:([0-9a-f]{64})',
            line.strip())
        if match is None or match[1] in hashes:
            raise ValueError('invalid_runtime_wheel_lock')
        hashes.add(match[1])
    selected = {}
    for wheel in Path(wheelhouse).glob('*.whl'):
        maintenance._plain(wheel)
        actual = digest(wheel)
        if actual in hashes:
            if actual in selected:
                raise ValueError('duplicate_locked_wheel')
            selected[actual] = wheel
    if not hashes or set(selected) != hashes:
        raise ValueError('locked_wheel_missing_or_mismatched')
    output.mkdir()
    for wheel in selected.values():
        shutil.copyfile(wheel, output / wheel.name)


def rows(player):
    result = []
    for path in sorted(player.rglob('*')):
        if path.is_file():
            name = path.relative_to(player).as_posix()
            maintenance._name(name)
            maintenance._plain(path)
            result.append({'path': name, 'size': path.stat().st_size, 'sha256': digest(path)})
    return result


def require_payload(player, metadata):
    digits = ''.join(metadata['python']['version'].split('.')[:2])
    runtime = metadata['dotnet']['version']
    required = {'MFAAvalonia.exe', 'MFAAvalonia.dll', 'libs/MFAAvalonia.Core.dll',
        'MFAAvalonia.deps.json', 'MFAAvalonia.runtimeconfig.json', 'interface.json',
        'pcr-repository.txt', '启动 Maa PCR.bat', 'runtime/python/python.exe', 'runtime/python/python' + digits + '.dll',
        'runtime/python/python' + digits + '.zip', 'runtime/python/python' + digits + '._pth',
        'runtime/dotnet/dotnet.exe', 'runtime/dotnet/host/fxr/' + runtime + '/hostfxr.dll',
        'src/pcr_maa/agent_entry.py', 'src/pcr_maa/labyrinth/owned_runtime.py',
        *(('src/pcr_maa/labyrinth/' + name + '.py') for name in (
            'battle_boss', 'battle_catalog', 'battle_difficulty', 'battle_enemy', 'battle_estimator',
            'battle_inference', 'battle_inventory', 'battle_relics', 'battle_runtime', 'battle_search',
            'battle_selection', 'battle_update', 'equipment_state', 'route_planning', 'run_statistics', 'score_assets',
            'score_budget', 'score_economy', 'score_history', 'score_planning', 'score_returns',
            'score_run', 'score_screening', 'shop_planning', 'battle_work', 'calculator', 'calculator_inputs',
            'calculator_setup', 'decision', 'goal_statistics', 'home_readback', 'inventory_view',
            'legacy_checkpoint', 'recruitment', 'shop_budget')),
        *(('runtime/python/Lib/site-packages/' + name) for name in (
            'onnxruntime/__init__.py', 'onnxruntime/capi/onnxruntime_pybind11_state.pyd',
            'onnxruntime/capi/onnxruntime.dll', 'onnxruntime/LICENSE', 'onnxruntime/ThirdPartyNotices.txt',
            'flatbuffers/__init__.py', 'google/protobuf/__init__.py', 'packaging/__init__.py',
            'packaging-26.3.dist-info/licenses/LICENSE.APACHE', 'protobuf-6.33.6.dist-info/LICENSE')),
        'vendor/autopcr_sync/autopcr_sync/__init__.py',
        'assets/labyrinth/protocol-version.json', 'assets/labyrinth/event-recognition.json',
        'assets/labyrinth/labyrinth-event-ocr.json', 'assets/labyrinth/labyrinth-role-decision.json',
        'assets/ocr-texts/ocr-texts.json',
        'assets/labyrinth/scoring-defaults.json', 'assets/labyrinth/labyrinth-bosses.json',
        'assets/labyrinth/boss-pack/PROVENANCE.json',
        'assets/labyrinth/labyrinth-relics.json', 'assets/labyrinth/relic-pack/PROVENANCE.json',
        'src/pcr_maa/character/dataset.py', 'src/pcr_maa/character/overrides.json',
        'licenses/labyrinth/GPL-3.0.txt',
        'runtime/python/Lib/site-packages/pcr_data/__init__.py',
        'runtime/python/Lib/site-packages/pcr_data-0.7.1.dist-info/METADATA',
        'runtime/python/Lib/site-packages/pcr_data-0.7.1.dist-info/licenses/LICENSE',
        'runtime/python/Lib/site-packages/pcr_data-0.7.1.dist-info/licenses/NOTICE',
        'docs/RELEASE_STATUS.md', 'docs/SOURCE_AND_LICENSES.md', 'docs/LABYRINTH_INTEGRATION.md',
        'docs/LABYRINTH_SOURCES.json', 'docs/LABYRINTH_SCORE.md',
        'assets/resource/pipeline/alpha_entry.json', 'assets/resource/model/ocr/det.onnx',
        'assets/resource/model/ocr/rec.onnx', 'assets/resource/model/ocr/keys.txt',
        *(('scripts/' + name) for name in PAYLOAD_SCRIPTS),
        *(('runtime/python/Lib/site-packages/maa/bin/' + name) for name in ('MaaFramework.dll', 'MaaToolkit.dll',
            'MaaAgentClient.dll', 'MaaAgentServer.dll', 'MaaAdbControlUnit.dll', 'MaaUtils.dll',
            'onnxruntime_maa.dll', 'fastdeploy_ppocr_maa.dll', 'opencv_world4_maa.dll')),
        'runtime/python/Lib/site-packages/MaaAgentBinary/maatouch/universal/maatouch',
        'runtime/python/Lib/site-packages/MaaAgentBinary/minicap/arm64-v8a/bin/minicap',
        *CRT_FILES,
        *(('runtime/python/' + name) for name in CRT_FILES)}
    missing = sorted(name for name in required if not (player / name).is_file())
    if missing:
        raise ValueError('release_payload_missing: ' + ', '.join(missing))


# The packaging interpreter has no NumPy or ONNX dependencies. Authenticate
# the upstream manifest before using its two weight hashes.
BATTLE_MODEL = Path('assets/labyrinth/model/r3_v3_a128_b128_dist4_s45')
BATTLE_ORIGIN = 'https://github.com/Flysky701/LimingjieNN'
BATTLE_REVISION = '2fd05e149e3619721eaf29cc2920f5f55e08cb13'
BATTLE_JSON = {
    'feature_pack.json': 'b8c6d76ae0278cd37daa24fd69bbf2ee7b987625af269642f6dda8b362c4b7de',
    'golden_io.json': '89f9a04e25dc772d22018e726aa0c068cae12c74c747a82248446f9522d2fb48',
    'manifest.json': '903851c7e99c86c22613bc1b2145665f09adefb3683710de5ed0ad4285257a93',
}


def require_battle_model(root):
    """Ship precisely the credited upstream R3 files, never a private catalog."""
    bundle = root / BATTLE_MODEL
    names = set(BATTLE_JSON) | {'tower_a.onnx', 'tower_b.onnx'}
    if (not bundle.is_dir() or bundle.resolve() != root.resolve() / BATTLE_MODEL
            or set(bundle.parent.iterdir()) != {bundle}
            or {f.name for f in bundle.iterdir()} != names):
        raise ValueError('battle_model_inventory_mismatch')
    for name in sorted(names):
        path = bundle / name
        if not path.is_file() or path.resolve() != bundle.resolve() / name:
            raise ValueError('battle_model_not_regular: ' + name)
    for name, expected in BATTLE_JSON.items():
        if digest(bundle / name) != expected:
            raise ValueError('battle_model_digest_mismatch: ' + name)
    weights = json.loads((bundle / 'manifest.json').read_bytes())['files']
    for name in ('tower_a.onnx', 'tower_b.onnx'):
        if digest(bundle / name) != weights[name]:
            raise ValueError('battle_model_digest_mismatch: ' + name)
    notice = (root / 'THIRD_PARTY_NOTICES.md').read_text(encoding='utf-8')
    if (f'{BATTLE_ORIGIN}/tree/{BATTLE_REVISION}/models/{bundle.name}' not in notice
            or 'https://creativecommons.org/licenses/by-nc-sa/4.0/' not in notice
            or 'CITATION.cff' not in notice or '五个模型文件均未修改' not in notice):
        raise ValueError('battle_model_attribution_missing')


def require_boss_payload(player):
    """The Boss catalog and its icons must ship byte-identical to the reviewed source.
    Kept separate from require_payload so offline fixtures can stub the payload list
    without also having to synthesise the source asset pack."""
    boss_pack = ROOT / 'assets/labyrinth/boss-pack'
    boss_provenance = json.loads((boss_pack / 'PROVENANCE.json').read_text(encoding='utf-8'))
    boss_catalog = json.loads((ROOT / 'assets/labyrinth/labyrinth-bosses.json').read_text(encoding='utf-8'))
    boss_icons = {row['path']: row for row in boss_provenance['icons']}
    if {row['icon'] for row in boss_catalog['bosses']} != {'boss-pack/' + name for name in boss_icons}:
        raise ValueError('labyrinth_boss_icon_inventory_mismatch')
    for name, record in boss_icons.items():
        source = boss_pack / name
        copied = player / 'assets/labyrinth/boss-pack' / name
        if (not source.is_file() or digest(source) != record['sha256']
                or not copied.is_file() or digest(copied) != record['sha256']):
            raise ValueError('labyrinth_boss_icon_missing_or_changed')


def require_relic_payload(player):
    """The relic catalog and its icons must ship byte-identical to the reviewed source.
    Kept separate from require_payload for the same offline-fixture reason as the Boss pack."""
    relic_pack = ROOT / 'assets/labyrinth/relic-pack'
    relic_provenance = json.loads((relic_pack / 'PROVENANCE.json').read_text(encoding='utf-8'))
    relic_catalog = json.loads((ROOT / 'assets/labyrinth/labyrinth-relics.json').read_text(encoding='utf-8'))
    relic_icons = {row['path']: row for row in relic_provenance['icons']}
    if {row['icon'] for row in relic_catalog['relics']} != {'relic-pack/' + name for name in relic_icons}:
        raise ValueError('labyrinth_relic_icon_inventory_mismatch')
    for name, record in relic_icons.items():
        source = relic_pack / name
        copied = player / 'assets/labyrinth/relic-pack' / name
        if (not source.is_file() or digest(source) != record['sha256']
                or not copied.is_file() or digest(copied) != record['sha256']):
            raise ValueError('labyrinth_relic_icon_missing_or_changed')


def archive_player(player, output):
    player = maintenance._root(player)
    raw = (player / maintenance.MANIFEST).read_bytes()
    manifest = maintenance._json(raw)
    owned = maintenance._rows(manifest)
    maintenance._verify(player, owned)
    if output.exists():
        raise ValueError('output_exists')
    with zipfile.ZipFile(output, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for name in sorted(owned):
            package.write(maintenance._path(player, name), name)
        package.writestr(maintenance.MANIFEST, raw)
    with zipfile.ZipFile(output) as package:
        if set(package.namelist()) != set(owned) | {maintenance.MANIFEST} or package.testzip():
            raise ValueError('archive_inventory_mismatch')
        for name, row in owned.items():
            with package.open(name) as stream:
                sha = hashlib.file_digest(stream, 'sha256').hexdigest()
            if package.getinfo(name).file_size != row['size'] or sha != row['sha256']:
                raise ValueError('archive_payload_mismatch')
    maintenance._verify(player, owned)
    if (player / maintenance.MANIFEST).read_bytes() != raw:
        raise ValueError('archive_manifest_changed')
    return asset_record(output)


def asset_record(path):
    return {'name': Path(path).name, 'size': Path(path).stat().st_size, 'sha256': digest(path)}


def update_index(player, full, patches=()):
    raw = (player / maintenance.MANIFEST).read_bytes()
    version = maintenance._version(maintenance._json(raw))
    if re.fullmatch(r'v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?', version['version']) is None:
        raise ValueError('release_version_requires_semver_tag')
    return {'schema_version': 1, 'product': maintenance.PRODUCT, 'platform': 'win-x64',
            'tag': version['version'], 'version': version['version'],
            'revision': version['revision'], 'target_manifest_sha256': hashlib.sha256(raw).hexdigest(),
            'full': asset_record(full), 'patches': list(patches)}


def package_outputs(player, output, base=None, base_manifest=None):
    manifest = maintenance._read_json(player / maintenance.MANIFEST)
    version = maintenance._version(manifest)
    full = output / ('Maa-PCR-' + version['version'] + '-win-x64.zip')
    archive_player(player, full)
    patches = []
    bootstrap = None
    if base or base_manifest:
        spec = importlib.util.spec_from_file_location('patch_builder', ROOT / 'scripts/build_pcr_player_patch.py')
        patcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(patcher)
        base_path = Path(base) / maintenance.MANIFEST if base else Path(base_manifest)
        base_version = maintenance._version(maintenance._read_json(base_path))
        if version['revision'] >= 88:
            patch = output / f"Maa-PCR-{base_version['version']}-to-{version['version']}.patch.zip"
        else:
            # Published 0.1.x indexes pin the original file names.
            patch = output / f"Maa-PCR-R{base_version['revision']}-to-R{version['revision']}.patch.zip"
        if base:
            result = patcher.build_patch(base, player, patch)
        else:
            expected = BASELINE_HASHES.get(base_version['revision'])
            if expected is None:
                raise ValueError('unsupported_patch_baseline')
            result = patcher.build_patch_from_manifest(base_path, player, patch, expected)
        patches.append(dict(asset_record(patch), base_revision=result['base_revision'],
                            base_manifest_sha256=result['base_manifest_sha256']))
        if base_version['revision'] == 38 and version['revision'] == 39:
            bootstrap = build_bootstrap_patch(base_path, player, patch,
                                              output / 'Maa-PCR-R38-to-R39-bootstrap.zip')
    save(output / 'update-index.json', update_index(player, full, patches))
    result = {'full': asset_record(full), 'patches': patches}
    if bootstrap is not None:
        result['bootstrap'] = bootstrap
    return result


def build_bootstrap_patch(base_manifest, player, patch, output):
    """R38's embedded interpreter must leave the install before changing itself."""
    old = maintenance._read_json(base_manifest)
    target = maintenance._read_json(player / maintenance.MANIFEST)
    if maintenance._version(old)['revision'] != 38 or maintenance._version(target)['revision'] != 39:
        raise ValueError('bootstrap_requires_R38_to_R39')
    if digest(base_manifest) != BASELINE_HASHES[38]:
        raise ValueError('bootstrap_requires_frozen_R38_manifest')
    helper = ROOT / 'scripts/bootstrap-r38-update.py'
    if not helper.is_file():
        raise ValueError('bootstrap_helper_missing')
    metadata = {'schema_version': 1, 'product': maintenance.PRODUCT,
        'base_revision': 38, 'base_manifest_sha256': digest(base_manifest),
        'target_revision': 39, 'target_manifest_sha256': digest(player / maintenance.MANIFEST),
        'archive': asset_record(patch)}
    launcher = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0first-update.ps1"\r\n'
        'set "RESULT=%errorlevel%"\r\npause\r\nexit /b %RESULT%\r\n')
    powershell = ("$ErrorActionPreference='Stop'\n"
        "$player=Read-Host 'Maa-PCR folder'\n"
        "$python=Join-Path $player 'runtime/python/python.exe'\n"
        "if(-not(Test-Path -LiteralPath $python -PathType Leaf)){throw 'Invalid player folder'}\n"
        "& $python -X utf8 -B (Join-Path $PSScriptRoot 'bootstrap-r38-update.py') --player $player "
        "--archive (Join-Path $PSScriptRoot '" + patch.name + "') "
        "--metadata (Join-Path $PSScriptRoot 'bootstrap-manifest.json')\nexit $LASTEXITCODE\n")
    with zipfile.ZipFile(output, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(patch, patch.name)
        archive.write(helper, helper.name)
        archive.writestr('bootstrap-manifest.json', json.dumps(metadata, ensure_ascii=False, indent=2) + '\n')
        archive.writestr('first-update.bat', launcher.encode('ascii'))
        archive.writestr('first-update.ps1', powershell.encode('ascii'))
    return asset_record(output)


def build(args):
    if os.name != 'nt':
        raise ValueError('build_requires_windows_x64')
    if not maintenance.valid_version_pair(args.version, args.revision):
        raise ValueError('invalid_revision')
    if re.fullmatch(r'v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?', args.version) is None:
        raise ValueError('release_version_requires_semver_tag')
    output = Path(args.output).resolve()
    if output.exists() or not output.is_relative_to(ROOT / '.runtime'):
        raise ValueError('new_output_must_be_inside_checkout_runtime')
    clan_files = set()
    clan_index_digest = check_clan_calibration_pins(ROOT, files=clan_files)
    dotnet = args.dotnet or shutil.which('dotnet')
    if not dotnet or subprocess.check_output([str(dotnet), '--version'], cwd=ROOT, text=True,
                                              env=build_environment()).strip() != SDK_VERSION:
        raise ValueError('dotnet_sdk_requires_' + SDK_VERSION)
    require_battle_model(ROOT)
    crt = find_crt(args.vc_redist)
    spec = importlib.util.spec_from_file_location('candidate_builder', ROOT / 'scripts/build_pcr_player_candidate.py')
    candidate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(candidate)
    crt_paths = candidate.vc_redist_files(crt)
    metadata = json.loads((ROOT / 'delivery/runtime-downloads.json').read_text(encoding='utf-8'))
    output.mkdir(parents=True)
    app, player = output / 'app', output / 'player'
    workspace = output / 'build-source'
    gui_snapshot, shared_snapshot = stage_gui_source(workspace)
    command = [str(dotnet), 'publish', str(workspace / GUI_PROJECT), '-c', 'Release', '-r', 'win-x64',
         '-p:Platform=x64',
         '--self-contained', 'false', '-o', str(app), '-p:AppHostDotNetSearch="AppRelative;Global"',
         '-p:AppHostRelativeDotNet=runtime/dotnet', '-p:RestorePackagesWithLockFile=true',
         '-p:RestoreLockedMode=true',
         '-p:UsedAvaloniaProducts=']
    if args.nuget_source:
        command += ['-p:RestoreSources=' + str(args.nuget_source.resolve()), '-p:NuGetAudit=false']
    extra_env = {'NUGET_PACKAGES': str(args.nuget_cache.resolve())} if args.nuget_cache else {}
    run(command, cwd=ROOT, log=output / 'gui-build.log', extra_env=extra_env)
    copy_tree(app, player, ignore={'config', 'logs', 'resource', 'debug', 'temp', '__pycache__'})
    # The Python wheel's maa/bin is the single Maa native distribution and its
    # MaaAgentBinary the single Android agent-binary copy for both processes.
    # Drop the GUI NuGet runtime copy and both GUI agent-binary copies.
    for legacy in ('runtimes', 'MaaAgentBinary', 'libs/MaaAgentBinary'):
        staged = player / legacy
        if staged.exists():
            shutil.rmtree(staged)
    capture_inputs = build_capture_worker(workspace, player, output, required=args.require_capture_worker)
    cache = ROOT / '.runtime/downloads'
    extract(download(metadata['python'], cache), player / 'runtime/python')
    extract(download(metadata['dotnet'], cache), player / 'runtime/dotnet')
    wheels = output / 'wheels'
    command = [sys.executable, '-m', 'pip', 'download', '--require-hashes', '--no-deps', '--only-binary=:all:',
         '--platform', 'win_amd64', '--python-version', '313', '--implementation', 'cp', '--abi', 'cp313',
         '-r', str(ROOT / 'requirements-runtime.lock'), '-d', str(wheels)]
    if args.wheelhouse:
        copy_locked_wheels(args.wheelhouse.resolve(), ROOT / 'requirements-runtime.lock', wheels)
        save(output / 'python-dependencies.json', {'status': 'hash_locked_offline_copy',
                                                  'wheels': len(list(wheels.glob('*.whl')))})
    else:
        run(command, cwd=ROOT, log=output / 'python-dependencies.log')
    site = player / 'runtime/python/Lib/site-packages'
    for wheel in sorted(wheels.glob('*.whl')):
        extract(wheel, site, wheel=True)
    version_digits = ''.join(metadata['python']['version'].split('.')[:2])
    (player / ('runtime/python/python' + version_digits + '._pth')).write_text(
        'python' + version_digits + '.zip\n.\nLib/site-packages\n', encoding='utf-8')
    # The GUI explicitly loads its CRT beside the executable before loading Maa.
    # Keep Python's separate CRT unchanged for in-place updates.
    for path in crt_paths:
        shutil.copyfile(path, player / path.name)
        shutil.copyfile(path, player / 'runtime/python' / path.name)
    source_snapshot = {}
    for name in PAYLOAD_DIRS:
        source_snapshot.update({name + '/' + relative: sha for relative, sha
                                in copy_tree(ROOT / name, player / name, clan_files=clan_files).items()})
    for name in PAYLOAD_SCRIPTS:
        source = ROOT / 'scripts' / name
        if not source.is_file():
            raise ValueError('release_script_missing: ' + name)
        destination = player / 'scripts' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        source_snapshot['scripts/' + name] = digest(source)
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'README.md', 'CONTRIBUTING.md', 'interface.json'):
        shutil.copyfile(ROOT / name, player / name)
        source_snapshot[name] = digest(ROOT / name)
    # The player guide ships at the package root under its player-facing name.
    # Single source of truth stays in docs/ so the two copies cannot drift.
    guide = 'docs/PLAYER_GUIDE.md'
    (player / '使用说明.md').write_bytes(player_guide_at_root((ROOT / guide).read_bytes()))
    source_snapshot[guide] = digest(ROOT / guide)
    (player / 'pcr-repository.txt').write_text('.', encoding='utf-8')
    (player / '启动 Maa PCR.bat').write_bytes(candidate.startup_launcher().encode('utf-8'))
    for name, content in candidate.maintenance_launchers().items():
        (player / name).write_bytes(content.encode('utf-8'))
    if any(not (ROOT / name).is_file() or digest(ROOT / name) != expected
           for name, expected in gui_snapshot.items()):
        raise ValueError('gui_source_changed_during_build')
    if any(not (ROOT / name).is_file() or digest(ROOT / name) != expected
           or not (workspace / name).is_file() or digest(workspace / name) != expected
           for name, expected in shared_snapshot.items()):
        raise ValueError('gui_shared_source_changed_during_build')
    if any(not (ROOT / name).is_file() or digest(ROOT / name) != expected
           or digest(player / name) != expected for name, expected in source_snapshot.items()):
        raise ValueError('payload_source_changed_during_build')
    require_payload(player, metadata)
    require_boss_payload(player)
    require_relic_payload(player)
    require_battle_model(player)
    check_packaged_index(player, workspace, clan_index_digest)
    save(player / 'build-source-manifest.json', {
        'schema_version': 1, 'purpose': 'GUI and capture build input source binding',
        'capture_inputs': capture_inputs,
        'bit_for_bit_rebuild_claimed': False,
        'files': [{'path': name, 'size': (ROOT / name).stat().st_size, 'sha256': sha}
                  for name, sha in sorted(gui_snapshot.items())],
    })
    manifest = {'status': 'release_staging', 'distribution_ready': False,
        'layout': 'portable-offline-validation', 'personal_settings_or_ledgers_included': False,
        'update': {'schema_version': 1, 'product': maintenance.PRODUCT,
                   'revision': args.revision, 'version': args.version},
        'python_version': metadata['python']['version'], 'dotnet_runtime': metadata['dotnet']['version'],
        'native_entry': {'dotnet_search': 'app-relative-then-global', 'relative_runtime': 'runtime/dotnet'},
        'build_dependencies': metadata, 'vc_redist_files': [asset_record(path) for path in crt_paths],
        'blockers': ['offline_and_live_acceptance_pending'], 'files': rows(player)}
    if args.version in maintenance.SHOP_PREVIEW_VERSIONS:
        manifest.update(preview_channel=maintenance.SHOP_PREVIEW,
                        preview_base_sha256=maintenance.SHOP_PREVIEW_BASE)
    save(player / maintenance.MANIFEST, manifest)
    maintenance._verify(player, maintenance._rows(manifest))
    from source_delivery import prepare, pack
    from source_gate import gate
    prepared = output / 'matching-source'
    prepare(ROOT, prepared, revision=args.revision, player_manifest=player / maintenance.MANIFEST)
    inventory_sha = digest(prepared / 'SOURCE_INVENTORY.json')
    source_alignment = gate(prepared, inventory_sha, player)
    save(output / 'SOURCE_ALIGNMENT.json', source_alignment)
    source_archive = output / ('Maa-PCR-' + args.version + '-source.zip')
    pack(prepared, source_archive, inventory_sha)
    outputs = package_outputs(player, output, args.base, args.base_manifest)
    result = {'status': 'release_staging', 'distribution_ready': False,
              'revision': args.revision, 'version': args.version, 'owned_files': len(manifest['files']),
              'personal_files_included': 0, 'matching_source': asset_record(source_archive),
              'source_inventory_sha256': inventory_sha, **outputs}
    save(output / 'BUILD_RECEIPT.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--revision', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--version', default=RELEASE_VERSION)
    parser.add_argument('--dotnet', type=Path)
    parser.add_argument('--vc-redist', type=Path)
    parser.add_argument('--require-capture-worker', action='store_true',
                        help='fail instead of omitting the native MuMu frame helper without MSVC')
    parser.add_argument('--nuget-source', type=Path, help='optional official package cache/feed for offline builds')
    parser.add_argument('--nuget-cache', type=Path, help='optional isolated NuGet global package directory')
    parser.add_argument('--wheelhouse', type=Path,
                        help='optional directory of hash-locked official wheels')
    baseline = parser.add_mutually_exclusive_group()
    baseline.add_argument('--base', type=Path, help='immutable exact manifest-bound patch baseline')
    baseline.add_argument('--base-manifest', type=Path, help='exact pinned public baseline manifest')
    baseline.add_argument('--release-baseline', action='store_true', help='use the verified current release baseline')
    args = parser.parse_args(argv)
    try:
        if args.revision is None:
            args.revision = maintenance.compatibility_revision(args.version)
        elif not maintenance.valid_version_pair(args.version, args.revision):
            raise ValueError('release_identity_mismatch')
        if args.release_baseline:
            args.base_manifest = check_release_baseline(revision=args.revision, version=args.version)
        print(json.dumps(build(args), ensure_ascii=False))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(json.dumps({'status': 'failed', 'error': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
