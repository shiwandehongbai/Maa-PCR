"""Write a release receipt only after checking the exact main candidate and both upgrades."""
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

root = Path(__file__).resolve().parent
ci = root / 'ci'
[source, pull_request] = sys.argv[1:]
worktree = Path(source).resolve()
assert all(part.isdecimal() and int(part) > 0 for part in pull_request.split(","))
sys.path.insert(0, str(worktree / 'src'))
from pcr_maa.player_maintenance import _rows

run = json.loads((root / 'run.json').read_bytes())
artifact = json.loads((root / 'artifact.json').read_bytes())
build = json.loads((ci / 'build/BUILD_RECEIPT.json').read_bytes())
repo = 'shiwandehongbai/Maa-PCR'
assert run['event'] == 'push' and run['head_branch'] == 'main' and run['conclusion'] == 'success'
assert run['status'] == 'completed' and run['path'] == '.github/workflows/ci.yml'
assert run['repository']['full_name'] == run['head_repository']['full_name'] == repo
assert artifact['name'] == 'windows-candidate-and-tests' and not artifact['expired']
assert artifact['workflow_run']['id'] == run['id'] and artifact['workflow_run']['head_sha'] == run['head_sha']
assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=worktree, text=True).strip() == run['head_sha']
assert not subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'],
                                   cwd=worktree, text=True).strip(), 'The main candidate has tracked local edits.'
assert run['id']==51500035840 and artifact['id']==17734833793 and run['head_sha']=='7f79b6cbdf312dfec2b72a12e86189febe00f554'
assert build['revision'] == 3004 and build['version'] == 'v0.3.4' and build['status'] == 'release_staging'
assert build['patches'][0]['base_revision']==3003 and build['patches'][0]['base_manifest_sha256']=='c45387335a107e1ab7219eb4d2eee5731ba70d35a6a5a9bc161530ffdbe28165'
assert not build['distribution_ready'] and build['personal_files_included'] == 0


def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def test_counts(path):
    report = ElementTree.parse(path).getroot()
    suites = report.findall('testsuite') if report.tag == 'testsuites' else [report]
    counts = {name: sum(int(suite.get(name, '0')) for suite in suites)
              for name in ('tests', 'skipped', 'failures', 'errors')}
    assert counts['tests'] > counts['skipped'] and not counts['failures'] and not counts['errors']
    return dict(passed=counts['tests'] - counts['skipped'], skipped=counts['skipped'], failed=0, errors=0)


full = ci / 'build' / build['full']['name']
assert full.stat().st_size == build['full']['size'] and sha(full) == build['full']['sha256']
with ZipFile(full) as package:
    assert package.testzip() is None and len(set(n.casefold() for n in package.namelist()))==len(package.namelist())
    manifest_bytes = package.read('package-manifest.json')
    names = set(package.namelist())
    assert len(names)==len(package.namelist())
    assert not any(n.startswith(('assets/labyrinth/character-pack/', 'assets/character-pack/')) for n in names)
    assert 'runtime/python/Lib/site-packages/pcr_data/__init__.py' in names
    for item in json.loads(manifest_bytes)['files']:
        raw = package.read(item['path'])
        assert len(raw) == item['size'] and sha256(raw).hexdigest() == item['sha256'], item['path']
    for filename in ('src/pcr_maa/database/__init__.py', 'src/pcr_maa/labyrinth/decision_component.py', 'src/pcr_maa/character/dataset.py'):
        assert package.read(filename)==(worktree/filename).read_bytes(), filename
    guide = package.read('使用说明.md').decode('utf-8')
    links = [link for link in re.findall(r'\]\(([^)]+)\)', guide) if not link.startswith('https://')]
    assert all(link.split('#')[0] in names for link in links if not link.startswith('#')), links
patch, = build['patches']
patch_file = ci / 'build' / patch['name']
assert patch_file.stat().st_size == patch['size'] and sha(patch_file) == patch['sha256']
with ZipFile(patch_file) as package:
    assert package.testzip() is None and len(set(n.casefold() for n in package.namelist()))==len(package.namelist())
    assert package.read('package-manifest.json') == manifest_bytes
    for name in ('src/pcr_maa/database/__init__.py', 'src/pcr_maa/labyrinth/decision_component.py', 'src/pcr_maa/character/dataset.py'):
        assert package.read(name)==(worktree/name).read_bytes()
source_package = build['matching_source']
source_archive = ci / 'build' / source_package['name']
assert source_archive.stat().st_size == source_package['size'] and sha(source_archive) == source_package['sha256']
with ZipFile(source_archive) as package:
    assert package.testzip() is None and len(set(n.casefold() for n in package.namelist()))==len(package.namelist())
    assert package.read('delivery/runtime-package-manifest.json') == manifest_bytes
    assert not any(n.startswith(('assets/labyrinth/character-pack/', 'assets/character-pack/')) for n in package.namelist())
    for item in json.loads(package.read('SOURCE_INVENTORY.json'))['files']:
        raw = package.read(item['path'])
        assert len(raw) == item['size'] and sha256(raw).hexdigest() == item['sha256'], item['path']
    for name in ('src/pcr_maa/database/__init__.py', 'src/pcr_maa/labyrinth/decision_component.py', 'src/pcr_maa/character/dataset.py'):
        assert package.read(name) == (worktree/name).read_bytes(), name
    assert package.read('gui/MFAAvalonia/MFAAvalonia/Pcr/PcrCharacterDataOwner.cs')==(worktree/'gui/MFAAvalonia/MFAAvalonia/Pcr/PcrCharacterDataOwner.cs').read_bytes()
    for name in ['gui/MFAAvalonia/MFAAvalonia/Helper/player-crt-order.txt',
                 'gui/MFAAvalonia/MFAAvalonia/Pcr/labyrinth-guilds.json',
                 'gui/MFAAvalonia/MFAAvalonia/Pcr/PcrSharedAccountView.axaml']:
        assert package.read(name)==(worktree/name).read_bytes(), name
    assert sha256(package.read('SOURCE_INVENTORY.json')).hexdigest() == build['source_inventory_sha256']
manifest = json.loads(manifest_bytes)
assert not manifest['distribution_ready'] and manifest['status'] == 'release_staging'
assert manifest['update']['version'] == build['version'] and manifest['update']['revision'] == build['revision']
new_manifest = sha256(manifest_bytes).hexdigest()
owned_payload = sha256(json.dumps(_rows(manifest), sort_keys=True, separators=(',', ':'),
                                  ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()
base_manifest = sha(worktree / 'delivery/baselines/v0.3.3-package-manifest.json')
evidence = [root / 'run.json', root / 'artifact.json', ci / 'build/BUILD_RECEIPT.json', ci / 'build/SOURCE_ALIGNMENT.json',
            ci / 'public-tests.xml', ci / 'bundled-runtime.xml']
for route in ('delta', 'full'):
    case = root / route
    upgrade = json.loads((case / 'upgrade.json').read_bytes())
    gui = json.loads((case / 'gui.json').read_bytes())
    assert upgrade['route'] == gui['route'] == route
    assert upgrade['old_manifest_sha256'] == base_manifest and upgrade['new_manifest_sha256'] == new_manifest
    for key,value in json.loads((case/'private-before.json').read_bytes()).items():
        assert sha(case/'p'/key)==value
    assert upgrade['private_files_preserved'] == 8 and upgrade['owned_files'] == build['owned_files']
    assert upgrade['preset_limits_checked']
    assert len(gui['loaded_modules']) == 12 and upgrade['pcr_data'] == '0.4.0'
    assert upgrade['retired_duplicates'] == 188
    assert upgrade['rollback_verified'] and upgrade['restart_command_verified']
    legacy = json.loads((case / 'legacy-restore.json').read_bytes())
    assert upgrade['legacy_ready_restored'] and legacy == dict(
        mode='attempts', target=3, completed=2, failed=1, ready_restored=True)
    assert gui['version'] == 'v0.3.4' and gui['settings_only'] and gui['clean_exit']
    assert not gui['game_tasks_started'] and not upgrade['game_tasks_started']
    role = json.loads((case / 'character-init.json').read_bytes())
    assert role['initialized'] and role['reused'] and role['new_pack'] and role['cold_cache'] == (route == 'delta')
    evidence += [case / name for name in ('character-init.json', 'private-before.json', 'rollback.json', 'upgrade.json', 'gui.json', 'legacy-restore.json')]

receipt = dict(schema_version=1, status='passed', expected_version='v0.3.4',
               verified_at_utc=datetime.now(timezone.utc).isoformat(), base_release_manifest_sha256=base_manifest,
               accepted_owned_payload_sha256=owned_payload, accepted_staging_manifest_sha256=new_manifest,
               accepted_ci_artifact=dict(repository=repo, run_id=run['id'], run_attempt=run['run_attempt'],
                                         artifact_id=artifact['id'], source_commit=run['head_sha'], runtime_archive=build['full']),
               offline_tests_passed=True, isolated_update_passed=True, isolated_rollback_verified=True,
               gui_verified=True, clean_build_verified=True, public_tests=test_counts(ci / 'public-tests.xml'),
               bundled_runtime_tests=test_counts(ci / 'bundled-runtime.xml'),
               release_scope=dict(pull_requests=[int(part) for part in pull_request.split(",")], base_upgrade='v0.3.3', upgrade_routes=['delta', 'full'],
                                  fixture_files_preserved_per_route=8, legacy_ready_restored=True),
               limits=['Both upgrade routes and rollbacks used synthetic state on isolated Windows copies.',
                       'GUI validation used the settings-only diagnostic. The legacy READY batch was read without starting it.'],
               receipts_sha256={str(path.relative_to(root).as_posix()): sha(path) for path in evidence})
(root / 'acceptance.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
print(json.dumps(dict(version='v0.3.4', accepted_candidate=run['head_sha'], public_tests=receipt['public_tests'],
                      bundled_runtime_tests=receipt['bundled_runtime_tests'])))
