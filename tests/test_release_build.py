"""Synthetic release trust-boundary checks; never run GUI or game tasks."""
import importlib.util
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build_release as builder
import build_pcr_player_patch as patcher
from build_pcr_player_candidate import startup_launcher
from assemble_release import require_acceptance, seal, owned_payload_sha256
import release_ci
from test_player_patch_builder import case, save_manifest


def test_capture_worker_is_optional_and_built_from_a_fresh_snapshot(tmp_path, monkeypatch):
    workspace = tmp_path / 'source'
    player = tmp_path / 'player'
    monkeypatch.setattr(builder, 'vc_installation', lambda *args: None)
    assert builder.build_capture_worker(workspace, player, tmp_path) == []
    assert not player.exists()

    def compile_fixture(command, *, cwd, log):
        assert cwd == workspace and Path(command[1]) == workspace / builder.CAPTURE_INPUTS[1]
        assert log == tmp_path / 'capture-build.log'
        binary = tmp_path / 'capture/bin/PcrMuMuFrame.exe'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'test')

    monkeypatch.setattr(builder, 'vc_installation', lambda *args: tmp_path)
    monkeypatch.setattr(builder, 'run', compile_fixture)
    rows = builder.build_capture_worker(workspace, player, tmp_path)
    assert (player / builder.CAPTURE_WORKER).read_bytes() == b'test'
    assert {row['path']: row['sha256'] for row in rows} == {
        name: builder.digest(ROOT / name) for name in builder.CAPTURE_INPUTS}

    def changed(command, *, cwd, log):
        (cwd / builder.CAPTURE_INPUTS[0]).write_bytes(b'changed')

    monkeypatch.setattr(builder, 'run', changed)
    with pytest.raises(ValueError, match='capture_source_changed_during_build'):
        builder.build_capture_worker(workspace, player, tmp_path)


@pytest.mark.parametrize(('installed', 'expected'), [
    (('17',), 'v143'),
    (('18',), 'v145'),
    (('17', '18'), 'v143'),
])
def test_capture_worker_selects_toolset_matching_the_installed_vs(tmp_path, monkeypatch, installed, expected):
    def locate(flag, versions):
        assert flag == '-version'
        major = {'[17.0,18.0)': '17', '[18.0,19.0)': '18'}[versions]
        return tmp_path / major if major in installed else None

    def compile_worker(command, *, cwd, log):
        major = '17' if expected == 'v143' else '18'
        assert Path(command[0]).is_relative_to(tmp_path / major)
        assert [arg for arg in command if arg.startswith('-p:PlatformToolset=')] == [
            '-p:PlatformToolset=' + expected]
        binary = tmp_path / 'capture/bin' / Path(builder.CAPTURE_WORKER).name
        binary.parent.mkdir(parents=True)
        binary.write_bytes(expected.encode())

    monkeypatch.setattr(builder, 'vc_installation', locate)
    monkeypatch.setattr(builder, 'run', compile_worker)
    player = tmp_path / 'player'
    rows = builder.build_capture_worker(tmp_path / 'source', player, tmp_path, required=True)
    assert [r['path'] for r in rows] == list(builder.CAPTURE_INPUTS)
    assert (player / builder.CAPTURE_WORKER).read_bytes() == expected.encode()


def test_required_capture_worker_fails_closed_without_msbuild(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, 'vc_installation', lambda *args: None)
    with pytest.raises(ValueError, match='capture_worker_toolchain_required'):
        builder.build_capture_worker(tmp_path / 'source', tmp_path / 'player', tmp_path, required=True)
    assert not (tmp_path / 'player').exists()


def test_packaged_player_guide_links_resolve_from_the_package_root():
    guide = (ROOT / 'docs/PLAYER_GUIDE.md').read_bytes()
    packaged = builder.player_guide_at_root(guide)
    links = re.findall(rb'\]\(([^)]+)\)', packaged)
    assert b'docs/CLAN_ACCEPTANCE.md' in links
    assert b'licenses/local-services/SOURCES.json' in links
    assert b'https://github.com/shiwandehongbai/Maa-PCR/releases' in links
    assert all((ROOT / link.decode()).is_file() for link in links if not link.startswith(b'https://'))


def test_startup_launcher_preserves_r38_entry_with_local_runtime():
    content = startup_launcher()
    assert '"%~dp0MFAAvalonia.exe" %*\r\n' in content
    assert 'set "DOTNET_ROOT=%~dp0runtime\\dotnet"\r\n' in content
    assert 'set "DOTNET_ROOT_X64=%~dp0runtime\\dotnet"\r\n' in content
    assert 'cd /d "%~dp0"\r\n' in content
    assert 'exit /b %errorlevel%\r\n' in content


@pytest.fixture
def complete_player_stub(tmp_path, monkeypatch):
    player = tmp_path / 'player'
    player.mkdir()
    metadata = {'python': {'version': '3.13.16'}, 'dotnet': {'version': '10.0.1'}}
    monkeypatch.setattr(builder, 'ROOT', tmp_path / 'source')
    with pytest.raises(ValueError, match='release_payload_missing: ') as missing:
        builder.require_payload(player, metadata)
    for name in str(missing.value).removeprefix('release_payload_missing: ').split(', '):
        path = player / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'synthetic payload; never executed')
    return player, metadata


@pytest.mark.parametrize('name', ['read-guide-snapshot.py', 'prepare-clan-guide.py',
                                  'read-clan-trial-proofs.py', 'install_labyrinth_decision.py'])
def test_player_script_is_copied_and_required(complete_player_stub, name):
    player, metadata = complete_player_stub
    assert name in builder.PAYLOAD_SCRIPTS
    assert (player / 'scripts' / name).is_file()
    builder.require_payload(player, metadata)


@pytest.mark.parametrize('name', ['read-guide-snapshot.py', 'prepare-clan-guide.py',
                                  'read-clan-trial-proofs.py', 'install_labyrinth_decision.py'])
def test_player_payload_rejects_missing_script(complete_player_stub, name):
    player, metadata = complete_player_stub
    (player / 'scripts' / name).unlink()
    with pytest.raises(ValueError) as missing:
        builder.require_payload(player, metadata)
    assert str(missing.value) == 'release_payload_missing: scripts/' + name


def test_relic_payload_is_required(tmp_path, monkeypatch):
    player = tmp_path / 'player'
    player.mkdir()
    monkeypatch.setattr(builder, 'ROOT', tmp_path / 'source')
    metadata = {'python': {'version': '3.13.16'}, 'dotnet': {'version': '10.0.1'}}
    with pytest.raises(ValueError, match='release_payload_missing: ') as missing:
        builder.require_payload(player, metadata)
    text = str(missing.value)
    assert 'assets/labyrinth/labyrinth-relics.json' in text
    assert 'assets/labyrinth/relic-pack/PROVENANCE.json' in text


def test_relic_payload_must_match_catalog_and_provenance(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    assets = source / 'assets/labyrinth'
    shutil.copytree(ROOT / 'assets/labyrinth/relic-pack', assets / 'relic-pack')
    shutil.copyfile(ROOT / 'assets/labyrinth/labyrinth-relics.json', assets / 'labyrinth-relics.json')
    player = tmp_path / 'player'
    shutil.copytree(assets / 'relic-pack', player / 'assets/labyrinth/relic-pack')
    monkeypatch.setattr(builder, 'ROOT', source)
    builder.require_relic_payload(player)
    icon = player / 'assets/labyrinth/relic-pack/icons/35004.png'
    pristine = icon.read_bytes()
    icon.write_bytes(pristine + b'\0')
    with pytest.raises(ValueError, match='labyrinth_relic_icon_missing_or_changed'):
        builder.require_relic_payload(player)
    icon.write_bytes(pristine)
    catalog = json.loads((assets / 'labyrinth-relics.json').read_text(encoding='utf-8'))
    catalog['relics'] = catalog['relics'][:-1]
    (assets / 'labyrinth-relics.json').write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(ValueError, match='labyrinth_relic_icon_inventory_mismatch'):
        builder.require_relic_payload(player)


def test_runtime_copy_excludes_only_the_local_guide_handoff(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    docs = source / 'docs'
    (docs / 'archive').mkdir(parents=True)
    private = docs / 'GUIDE_CHECK.md'
    private.write_bytes(b'local work handoff; preserve the original')
    original = private.read_bytes()
    (docs / 'public.md').write_bytes(b'public guide')
    (docs / 'archive/GUIDE_CHECK.md').write_bytes(b'ordinary nested document')
    monkeypatch.setattr(builder, 'ROOT', source)
    target = tmp_path / 'player/docs'
    copied = builder.copy_tree(docs, target)
    assert set(copied) == {'public.md', 'archive/GUIDE_CHECK.md'}
    assert not (target / 'GUIDE_CHECK.md').exists()
    assert (target / 'public.md').read_bytes() == b'public guide'
    assert private.read_bytes() == original


def test_release_copy_ignores_character_pack_scratch(tmp_path):
    assets = tmp_path / 'assets'
    (assets / 'character-pack.old-123').mkdir(parents=True)
    (assets / 'character-pack.old-123' / 'old').write_bytes(b'old')
    (assets / '.character-pack-crash').mkdir()
    (assets / '.character-pack-crash' / 'partial').write_bytes(b'partial')
    (assets / 'keep.txt').write_bytes(b'keep')
    copied = builder.copy_tree(assets, tmp_path / 'target')
    assert set(copied) == {'keep.txt'}


@pytest.mark.parametrize('name', ['../outside', '/outside', 'A\\B', 'CON.txt', '.runtime/secret'])
def test_dependency_zip_rejects_unsafe_paths(tmp_path, name):
    archive = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive, 'w') as source:
        info = zipfile.ZipInfo('payload')
        info.filename = name
        source.writestr(info, b'not executed')
    with pytest.raises(ValueError):
        builder.extract(archive, tmp_path / 'unpacked')
    assert not (tmp_path / 'unpacked').exists()


def test_dependency_zip_case_collision_rejected_before_extraction(tmp_path):
    archive = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive, 'w') as source:
        source.writestr('a.dll', b'one')
        source.writestr('A.dll', b'two')
    with pytest.raises(ValueError, match='unsafe_dependency_archive'):
        builder.extract(archive, tmp_path / 'unpacked')
    assert not (tmp_path / 'unpacked').exists()


def accepted():
    return {'schema_version': 1, 'revision': 39, 'expected_version': 'v0.1.0', 'status': 'passed',
            'live_valid_game_days': 0, 'candidate_to_baseline_ratio': None,
            'accepted_owned_payload_sha256': 'a' * 64,
            'offline_tests_passed': True, 'isolated_update_passed': True, 'gui_verified': True,
            'clean_build_verified': True, 'meaningful_speedup_reviewed': False}


@pytest.mark.parametrize('key,value', [('status', 'pending'), ('revision', 38),
    ('offline_tests_passed', 1), ('isolated_update_passed', False), ('gui_verified', False),
    ('clean_build_verified', False),
    ('expected_version', None), ('expected_version', True), ('expected_version', 'v0.1.1')])
def test_acceptance_cannot_be_inferred_from_build(key, value):
    receipt = accepted()
    receipt[key] = value
    with pytest.raises(ValueError, match='release_acceptance_incomplete'):
        require_acceptance(receipt, 39, version='v0.1.0')


def test_release_acceptance_keeps_unmeasured_performance_unclaimed():
    receipt = accepted()
    before = receipt.copy()
    require_acceptance(receipt, 39, 'a' * 64, version='v0.1.0')
    assert receipt == before
    assert receipt['live_valid_game_days'] == 0
    assert receipt['candidate_to_baseline_ratio'] is None
    assert receipt['meaningful_speedup_reviewed'] is False


def test_sealing_rejects_program_bytes_changed_since_live_acceptance():
    with pytest.raises(ValueError, match='release_acceptance_incomplete'):
        require_acceptance(accepted(), 39, 'b' * 64, version='v0.1.0')
    require_acceptance(accepted(), 39, 'a' * 64, version='v0.1.0')


def test_acceptance_rejects_wrong_release_tag():
    with pytest.raises(ValueError, match='release_acceptance_incomplete'):
        require_acceptance(accepted(), 39, version='v0.1.9')


@pytest.mark.parametrize('manifest_version,tag', [('v0.1.9', 'v0.1.0'), ('v0.1.0', 'v0.1.9')])
def test_seal_rejects_wrong_manifest_version_or_tag_without_modifying_player(case, manifest_version, tag):
    _, target, _, _, _ = case
    metadata = builder.maintenance._read_json(target / builder.maintenance.MANIFEST)
    metadata['status'] = 'release_staging'
    metadata['update']['version'] = manifest_version
    save_manifest(target, metadata)
    receipt = dict(accepted(), revision=metadata['update']['revision'],
                   accepted_owned_payload_sha256=owned_payload_sha256(metadata))
    check = target.parent / 'reviewed-acceptance.json'
    builder.save(check, receipt)
    before = (target / builder.maintenance.MANIFEST).read_bytes()
    with pytest.raises(ValueError, match='release_acceptance_incomplete'):
        seal(target, [check], tag=tag)
    assert (target / builder.maintenance.MANIFEST).read_bytes() == before
    assert not (target / (builder.maintenance.MANIFEST + '.sealed')).exists()


@pytest.mark.parametrize('manifest_version,tag', [('v0.1.9', 'v0.1.0'), ('v0.1.0', 'v0.1.9')])
def test_release_preflight_rejects_version_mismatch_before_output(case, monkeypatch, manifest_version, tag):
    _, target, _, _, _ = case
    metadata = builder.maintenance._read_json(target / builder.maintenance.MANIFEST)
    metadata['update']['version'] = manifest_version
    save_manifest(target, metadata)
    check = target.parent / 'reviewed-acceptance.json'
    builder.save(check, dict(accepted(), revision=metadata['update']['revision'],
                            accepted_owned_payload_sha256=owned_payload_sha256(metadata)))
    output = target.parent / 'release-output'
    monkeypatch.setattr(sys, 'argv', ['release_ci.py', '--player', str(target),
                                    '--acceptance', str(check), '--tag', tag, '--output', str(output)])
    with pytest.raises(ValueError, match='release_acceptance_incomplete'):
        release_ci.main()
    assert not output.exists()


@pytest.mark.parametrize('tag,include_patch', [('v0.2.9', False), ('v0.3.0', True),
                                              ('v0.2.9', True)])
def test_release_checks_offline_bridge_before_sealing(case, monkeypatch, tag, include_patch):
    _, player, patch, _, _ = case
    manifest = builder.maintenance._read_json(player / builder.maintenance.MANIFEST)
    manifest['update']['version'] = tag
    if tag == 'v0.3.0':
        manifest['update']['revision'] = builder.maintenance.compatibility_revision(tag)
    save_manifest(player, manifest)
    check = player.parent / 'acceptance.json'
    builder.save(check, dict(accepted(), revision=manifest['update']['revision'],
                             expected_version=tag, accepted_owned_payload_sha256=owned_payload_sha256(manifest)))
    output = player.parent / 'release-output'
    argv = ['release_ci.py', '--player', str(player), '--acceptance', str(check),
            '--tag', tag, '--output', str(output)]
    if tag == 'v0.3.0':
        # Use the exact supported base so this case reaches the historical bridge check.
        argv.extend(['--base-manifest', str(ROOT / 'delivery/baselines/r111-package-manifest.json')])
    if include_patch:
        patch.write_bytes(b'wrong historical patch')
        argv.extend(['--v027-bridge-patch', str(patch)])
    monkeypatch.setattr(sys, 'argv', argv)
    if tag == 'v0.2.9' and include_patch:
        with pytest.raises(ValueError, match='SHA-256'):
            release_ci.main()
        assert not list(output.iterdir())
    else:
        with pytest.raises(SystemExit) as error:
            release_ci.main()
        assert error.value.code == 2 and not output.exists()
    assert not (player / (builder.maintenance.MANIFEST + '.sealed')).exists()


def test_update_index_uses_business_revision_and_exact_runtime_asset(tmp_path):
    manifest = {'update': {'schema_version': 1, 'product': builder.maintenance.PRODUCT,
                          'revision': 39, 'version': 'v0.1.0'}}
    builder.save(tmp_path / 'package-manifest.json', manifest)
    full = tmp_path / 'runtime.zip'
    full.write_bytes(b'synthetic full payload')
    patch = {'base_revision': 38, 'base_manifest_sha256': '1' * 64,
             'name': 'patch.zip', 'size': 5, 'sha256': '2' * 64}
    index = builder.update_index(tmp_path, full, [patch])
    assert index['revision'] == 39 and index['tag'] == 'v0.1.0'
    assert index['target_manifest_sha256'] == builder.digest(tmp_path / 'package-manifest.json')
    assert index['full'] == builder.asset_record(full) and index['patches'] == [patch]


def test_package_receipt_contains_exact_bootstrap_asset_hash(case, monkeypatch):
    base, target, _, _, _ = case
    for player, revision in ((base, 38), (target, 39)):
        metadata = builder.maintenance._read_json(player / builder.maintenance.MANIFEST)
        metadata['update'].update(revision=revision, version='v0.1.0' if revision == 39 else 'r38-synthetic')
        save_manifest(player, metadata)
    baseline = base / builder.maintenance.MANIFEST
    monkeypatch.setitem(builder.BASELINE_HASHES, 38, builder.digest(baseline))
    output = target.parent / 'artifacts'
    output.mkdir()
    result = builder.package_outputs(target, output, base_manifest=baseline)
    assert result['bootstrap'] == builder.asset_record(output / 'Maa-PCR-R38-to-R39-bootstrap.zip')


@pytest.mark.parametrize('trusted', [True, False])
@pytest.mark.parametrize('base_revision,target_revision,base_version,target_version', [
    (39, 41, 'v0.1.0', 'v0.1.2'), (41, 45, 'v0.1.2', 'v0.1.3'),
    (45, 46, 'v0.1.3', 'v0.1.4'), (46, 49, 'v0.1.4', 'v0.1.5'), (49, 50, 'v0.1.5', 'v0.1.6'), (50, 51, 'v0.1.6', 'v0.1.7'), (51, 52, 'v0.1.7', 'v0.1.8'), (52, 53, 'v0.1.8', 'v0.1.9'),
    (53, 55, 'v0.1.9', 'v0.1.10'), (55, 56, 'v0.1.10', 'v0.1.11'),
    (56, 57, 'v0.1.11', 'v0.1.12'),
    (57, 58, 'v0.1.12', 'v0.1.13'),
    (58, 59, 'v0.1.13', 'v0.1.14'),
    (59, 60, 'v0.1.14', 'v0.1.15'),
    (60, 61, 'v0.1.15', 'v0.1.16'),
    (61, 64, 'v0.1.16', 'v0.1.17'),
    (64, 65, 'v0.1.17', 'v0.1.18'),
    (65, 66, 'v0.1.18', 'v0.1.19'),
    (66, 67, 'v0.1.19', 'v0.1.20'),
    (67, 68, 'v0.1.20', 'v0.1.21'),
    (68, 69, 'v0.1.21', 'v0.1.22'),
    (69, 70, 'v0.1.22', 'v0.1.23'),
    (70, 71, 'v0.1.23', 'v0.1.24'),
    (71, 72, 'v0.1.24', 'v0.1.25'),
    (72, 73, 'v0.1.25', 'v0.1.26'),
    (73, 74, 'v0.1.26', 'v0.1.27'),
    (74, 75, 'v0.1.27', 'v0.1.28'),
    (75, 76, 'v0.1.28', 'v0.1.29'),
    (76, 77, 'v0.1.29', 'v0.1.30'),
    (77, 78, 'v0.1.30', 'v0.1.31'),
    (78, 79, 'v0.1.31', 'v0.1.32'),
    (79, 80, 'v0.1.32', 'v0.1.33'),
    (80, 81, 'v0.1.33', 'v0.1.34'),
    (81, 82, 'v0.1.34', 'v0.1.35'),
    (82, 83, 'v0.1.35', 'v0.1.36'),
    (83, 84, 'v0.1.36', 'v0.1.37'),
    (84, 85, 'v0.1.37', 'v0.1.38'),
    (85, 86, 'v0.1.38', 'v0.1.39'),
    (87, 88, 'v0.1.40', 'v0.2.0'),
    (88, 89, 'v0.2.0', 'v0.2.1'),
    (89, 90, 'v0.2.1', 'v0.2.2'),
    (90, 91, 'v0.2.2', 'v0.2.3'),
    (91, 92, 'v0.2.3', 'v0.2.4'),
    (92, 93, 'v0.2.4', 'v0.2.5'),
    (93, 94, 'v0.2.5', 'v0.2.6'),
    (94, 95, 'v0.2.6', 'v0.2.7'),
    (95, 96, 'v0.2.7', 'v0.2.8'),
    (96, 97, 'v0.2.8', 'v0.2.9'),
])
def test_patch_requires_pinned_baseline(case, monkeypatch, trusted, base_revision, target_revision, base_version, target_version):
    base, target, _, _, _ = case
    for player, revision, version in ((base, base_revision, base_version), (target, target_revision, target_version)):
        metadata = builder.maintenance._read_json(player / builder.maintenance.MANIFEST)
        metadata['update'].update(revision=revision, version=version)
        save_manifest(player, metadata)
    baseline = base / builder.maintenance.MANIFEST
    monkeypatch.setitem(builder.BASELINE_HASHES, base_revision, builder.digest(baseline) if trusted else '0' * 64)
    patch_name = (f'Maa-PCR-{base_version}-to-{target_version}.patch.zip' if target_revision >= 88
                  else f'Maa-PCR-R{base_revision}-to-R{target_revision}.patch.zip')
    output = target.parent / 'artifacts'
    output.mkdir()
    if not trusted:
        before = {player: (player / builder.maintenance.MANIFEST).read_bytes() for player in (base, target)}
        with pytest.raises(ValueError, match='baseline_manifest_hash_mismatch'):
            builder.package_outputs(target, output, base_manifest=baseline)
        assert not (output / patch_name).exists()
        assert all((player / builder.maintenance.MANIFEST).read_bytes() == raw for player, raw in before.items())
        return
    result = builder.package_outputs(target, output, base_manifest=baseline)
    assert 'bootstrap' not in result
    assert result['patches'][0]['base_manifest_sha256'] == builder.digest(baseline)
    assert result['patches'][0]['name'] == patch_name
    builder.maintenance.apply_update(base, output / result['patches'][0]['name'], process_probe=lambda _: [])
    assert (base / builder.maintenance.MANIFEST).read_bytes() == (target / builder.maintenance.MANIFEST).read_bytes()


@pytest.mark.parametrize('provide_wrong_baseline', [False, True])
@pytest.mark.parametrize('revision,version,base_revision', [(41, 'v0.1.2', 39), (45, 'v0.1.3', 41), (46, 'v0.1.4', 45), (49, 'v0.1.5', 46), (50, 'v0.1.6', 49), (51, 'v0.1.7', 50), (52, 'v0.1.8', 51), (53, 'v0.1.9', 52), (55, 'v0.1.10', 53), (56, 'v0.1.11', 55), (57, 'v0.1.12', 56), (58, 'v0.1.13', 57), (59, 'v0.1.14', 58), (60, 'v0.1.15', 59), (61, 'v0.1.16', 60), (64, 'v0.1.17', 61), (65, 'v0.1.18', 64), (66, 'v0.1.19', 65), (67, 'v0.1.20', 66), (68, 'v0.1.21', 67), (69, 'v0.1.22', 68), (70, 'v0.1.23', 69), (71, 'v0.1.24', 70), (72, 'v0.1.25', 71), (73, 'v0.1.26', 72), (74, 'v0.1.27', 73), (75, 'v0.1.28', 74), (76, 'v0.1.29', 75), (77, 'v0.1.30', 76), (78, 'v0.1.31', 77), (79, 'v0.1.32', 78), (80, 'v0.1.33', 79), (81, 'v0.1.34', 80), (82, 'v0.1.35', 81), (83, 'v0.1.36', 82), (84, 'v0.1.37', 83), (85, 'v0.1.38', 84), (86, 'v0.1.39', 85), (88, 'v0.2.0', 87), (89, 'v0.2.1', 88), (90, 'v0.2.2', 89), (91, 'v0.2.3', 90), (92, 'v0.2.4', 91), (93, 'v0.2.5', 92), (94, 'v0.2.6', 93), (95, 'v0.2.7', 94), (96, 'v0.2.8', 95), (97, 'v0.2.9', 96)])
def test_release_requires_baseline_before_sealing(case, monkeypatch, revision, version, base_revision, provide_wrong_baseline):
    base, target, _, _, _ = case
    metadata = builder.maintenance._read_json(target / builder.maintenance.MANIFEST)
    metadata['update'].update(revision=revision, version=version)
    save_manifest(target, metadata)
    check = target.parent / 'reviewed-acceptance.json'
    builder.save(check, dict(accepted(), revision=revision, expected_version=version,
                            accepted_owned_payload_sha256=owned_payload_sha256(metadata)))
    output = target.parent / 'release-output'
    argv = ['release_ci.py', '--player', str(target), '--acceptance', str(check),
            '--tag', version, '--output', str(output)]
    if provide_wrong_baseline:
        argv += ['--base-manifest', str(base / builder.maintenance.MANIFEST)]
    monkeypatch.setattr(sys, 'argv', argv)
    before = (target / builder.maintenance.MANIFEST).read_bytes()
    with pytest.raises(ValueError, match=f'R{revision}_requires_exact_R{base_revision}_patch_base'):
        release_ci.main()
    assert not output.exists()
    assert (target / builder.maintenance.MANIFEST).read_bytes() == before


def test_download_metadata_hash_shape_is_checked_before_network(tmp_path):
    with pytest.raises(ValueError, match='invalid_download_digest'):
        builder.download({'url': 'https://example.invalid/runtime.zip', 'sha256': 'invented'}, tmp_path)


@pytest.mark.parametrize('failure', ['read_interrupted', 'wrong_hash'])
def test_failed_dependency_download_can_retry_without_clearing_cache(tmp_path, monkeypatch, failure):
    payload = b'verified dependency payload'
    record = {'url': 'https://example.invalid/runtime.zip',
              'sha256': hashlib.sha256(payload).hexdigest()}

    class Response(io.BytesIO):
        url = record['url']

        def read(self, size=-1):
            if failure == 'read_interrupted' and self.tell():
                raise OSError('synthetic interrupted response')
            return super().read(size)

    monkeypatch.setattr(builder.urllib.request, 'urlopen', lambda *args, **kwargs: Response(b'incomplete'))
    expected_error = OSError if failure == 'read_interrupted' else ValueError
    with pytest.raises(expected_error, match='synthetic interrupted response|download_hash_mismatch'):
        builder.download(record, tmp_path)
    assert list(tmp_path.iterdir()) == []

    response = io.BytesIO(payload)
    response.url = record['url']
    monkeypatch.setattr(builder.urllib.request, 'urlopen', lambda *args, **kwargs: response)
    target = builder.download(record, tmp_path)
    assert target.read_bytes() == payload
    assert list(tmp_path.iterdir()) == [target]


def test_dependency_download_preserves_unrelated_partial_and_concurrent_valid_cache(tmp_path, monkeypatch):
    payload = b'verified dependency payload'
    record = {'url': 'https://example.invalid/runtime.zip',
              'sha256': hashlib.sha256(payload).hexdigest()}
    legacy_partial = tmp_path / (record['sha256'] + '.partial')
    legacy_partial.write_bytes(b'prior interrupted download')
    calls = []

    class Response(io.BytesIO):
        url = record['url']

        def read(self, size=-1):
            if len(calls) == 1:
                calls.append(builder.download(record, tmp_path))
            return super().read(size)

    def open_response(*args, **kwargs):
        calls.append('opened')
        return Response(payload)

    monkeypatch.setattr(builder.urllib.request, 'urlopen', open_response)
    target = builder.download(record, tmp_path)
    assert calls == ['opened', 'opened', target]
    assert target.read_bytes() == payload
    assert legacy_partial.read_bytes() == b'prior interrupted download'
    assert set(tmp_path.iterdir()) == {legacy_partial, target}


def test_offline_wheelhouse_needs_every_exact_hash(tmp_path):
    wheel = tmp_path / 'package-1.0-py3-none-any.whl'
    wheel.write_bytes(b'not executed fixture')
    lock = tmp_path / 'requirements.lock'
    lock.write_text('package==1.0 --hash=sha256:' + builder.digest(wheel), encoding='utf-8')
    builder.copy_locked_wheels(tmp_path, lock, tmp_path / 'wheels')
    assert (tmp_path / 'wheels' / wheel.name).read_bytes() == wheel.read_bytes()
    wheel.write_bytes(b'changed')
    with pytest.raises(ValueError, match='locked_wheel_missing_or_mismatched'):
        builder.copy_locked_wheels(tmp_path, lock, tmp_path / 'bad-wheels')


def test_frozen_manifest_delta_needs_no_historical_binaries(case):
    base, target, output, old, _ = case
    metadata = base / builder.maintenance.MANIFEST
    expected = builder.digest(metadata)
    for name in old:
        (base / name).unlink()
    result = patcher.build_patch_from_manifest(metadata, target, output, expected)
    assert result['historical_binary_files_read'] == 0
    assert result['base_manifest_sha256'] == expected
    assert result['changed_payload_count'] == 2 and result['removed_program_files'] == 1


def test_frozen_manifest_delta_still_installs_via_original_transaction(case):
    base, target, output, _, new = case
    metadata = base / builder.maintenance.MANIFEST
    patcher.build_patch_from_manifest(metadata, target, output, builder.digest(metadata))
    result = builder.maintenance.apply_update(base, output, process_probe=lambda _: [])
    assert result['status'] == 'updated' and result['revision'] == 23
    assert all((base / name).read_bytes() == data for name, data in new.items())


def test_frozen_manifest_delta_rejects_changed_trusted_baseline(case):
    base, target, output, _, _ = case
    with pytest.raises(ValueError, match='baseline_manifest_hash_mismatch'):
        patcher.build_patch_from_manifest(base / builder.maintenance.MANIFEST, target, output, '0' * 64)
    assert not output.exists()


def test_build_defaults_to_current_release_identity_without_running_build(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(builder, 'build', lambda args: captured.append(args) or {'status': 'not_executed'})
    assert builder.main(['--output', str(tmp_path / 'unused-output')]) == 0
    from scripts import release_baselines as baselines
    assert captured[0].version == baselines.RELEASE_VERSION
    assert captured[0].revision == builder.maintenance.compatibility_revision(captured[0].version)
    assert not (tmp_path / 'unused-output').exists()


def test_release_notes_extract_current_section_including_upgrade_steps(tmp_path):
    from scripts import release_baselines as baselines

    (tmp_path / 'README.md').write_text('# Maa-PCR\n\n## v0.2.16 / R104\n', encoding='utf-8')
    notes = '- 修复示例问题。\n\n### 更新方式\n\n导入完整包。\n'
    (tmp_path / 'CHANGELOG.md').write_text(
        f'# 更新记录\n\n## v0.2.16 / R104\n\n{notes}\n## v0.2.15 / R103\n\n旧版说明。\n',
        encoding='utf-8',
    )
    assert baselines.read_release_notes(root=tmp_path, version='v0.2.16', revision=104) == notes


@pytest.mark.parametrize('readme, changelog, invalid_file', [
    ('## v0.2.15 / R103', '## v0.2.16 / R104\n\n新版说明。', 'README.md'),
    ('## v0.2.16 / R104', '# 更新记录\n', 'CHANGELOG.md'),
    ('## v0.2.16 / R104', '## v0.2.15 / R103\n\n旧版说明。', 'CHANGELOG.md'),
    ('## v0.2.16 / R104', '## v0.2.16 / R103\n\n修订号过期。', 'CHANGELOG.md'),
    ('## v0.2.16 / R104', '## v0.2.16 / R104\n\n## v0.2.15 / R103\n\n旧版说明。', 'CHANGELOG.md'),
])
def test_release_notes_reject_stale_or_empty_release_docs(tmp_path, readme, changelog, invalid_file):
    from scripts import release_baselines as baselines

    (tmp_path / 'README.md').write_text(readme + '\n', encoding='utf-8')
    (tmp_path / 'CHANGELOG.md').write_text(changelog, encoding='utf-8')
    with pytest.raises(ValueError, match=invalid_file):
        baselines.read_release_notes(root=tmp_path, version='v0.2.16', revision=104)


def test_current_release_preflight_rejects_drift_before_build(tmp_path):
    from scripts import release_baselines as baselines

    source = baselines.check_release_baseline()
    manifest = tmp_path / source.relative_to(ROOT)
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(source.read_bytes())
    project = tmp_path / 'pyproject.toml'
    project.write_text(f'[project]\nversion = "{baselines.RELEASE_VERSION[1:]}"\n', encoding='utf-8')
    assert baselines.check_release_baseline(root=tmp_path) == manifest
    with pytest.raises(ValueError, match='release_identity_mismatch'):
        baselines.check_release_baseline(root=tmp_path, version='v9.9.9')
    manifest.write_bytes(manifest.read_bytes() + b' ')
    with pytest.raises(ValueError, match='requires_exact'):
        baselines.check_release_baseline(root=tmp_path)
    project.write_text('[project]\nversion = "9.9.9"\n', encoding='utf-8')
    with pytest.raises(ValueError, match='release_project_version_mismatch'):
        baselines.check_release_baseline(root=tmp_path)


@pytest.mark.parametrize('revision,version', [(51, 'v0.1.7'), (52, 'v0.1.8'), (53, 'v0.1.9'), (55, 'v0.1.10'), (56, 'v0.1.11'), (57, 'v0.1.12'), (58, 'v0.1.13'), (59, 'v0.1.14'), (60, 'v0.1.15'), (61, 'v0.1.16'), (64, 'v0.1.17'), (65, 'v0.1.18'), (66, 'v0.1.19'), (67, 'v0.1.20'), (68, 'v0.1.21'), (69, 'v0.1.22'), (70, 'v0.1.23'), (71, 'v0.1.24'), (72, 'v0.1.25'), (73, 'v0.1.26'), (74, 'v0.1.27'), (75, 'v0.1.28'), (76, 'v0.1.29'), (77, 'v0.1.30'), (78, 'v0.1.31'), (79, 'v0.1.32'), (80, 'v0.1.33'), (81, 'v0.1.34'), (87, 'v0.1.40'), (88, 'v0.2.0'), (96, 'v0.2.8')])
def test_public_manifest_is_exact_pinned_release_baseline(revision, version):
    path = ROOT / f'delivery/baselines/r{revision}-package-manifest.json'
    assert builder.digest(path) == builder.BASELINE_HASHES[revision]
    manifest = builder.maintenance._read_json(path)
    assert manifest['update']['revision'] == revision
    assert manifest['update']['version'] == version
    assert manifest['distribution_ready'] is True


def test_offline_wheelhouse_accepts_direct_url_wheel_lock(tmp_path):
    wheel = tmp_path / 'pcr_data-0.2.0-py3-none-any.whl'
    wheel.write_bytes(b'wheel fixture')
    lock = tmp_path / 'requirements.lock'
    lock.write_text(
        'pcr-data @ https://example.invalid/pcr_data-0.2.0-py3-none-any.whl --hash=sha256:'
        + hashlib.sha256(wheel.read_bytes()).hexdigest() + '\n', encoding='utf-8')
    output = tmp_path / 'output'
    builder.copy_locked_wheels(tmp_path, lock, output)
    assert (output / wheel.name).read_bytes() == wheel.read_bytes()


def test_runtime_lock_pins_pcr_data_release_wheel():
    lock = (ROOT / 'requirements-runtime.lock').read_text(encoding='utf-8')
    assert (
        'pcr-data @ https://github.com/cofedream/pcr-data/releases/download/v0.2.0/'
        'pcr_data-0.2.0-py3-none-any.whl --hash=sha256:'
        'fa940c563a72d044262ad7127f0dd9a91ee35cb23141a4644c186ca36f622945'
    ) in lock
