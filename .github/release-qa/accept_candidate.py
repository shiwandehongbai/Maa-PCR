"""Write a release receipt only after checking the exact main candidate and both upgrades."""
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

from pcr_maa.player_maintenance import _rows


root = Path(__file__).resolve().parent
ci = root / 'ci'
worktree = root.parent / 'worktree'
run = json.loads((root / 'run.json').read_bytes())
artifact = json.loads((root / 'artifact.json').read_bytes())
build = json.loads((ci / 'build/BUILD_RECEIPT.json').read_bytes())
repo = 'shiwandehongbai/Maa-PCR'
assert run['event'] == 'push' and run['head_branch'] == 'main' and run['conclusion'] == 'success'
assert run['repository']['full_name'] == run['head_repository']['full_name'] == repo
assert artifact['name'] == 'windows-candidate-and-tests' and not artifact['expired']
assert artifact['workflow_run']['id'] == run['id'] and artifact['workflow_run']['head_sha'] == run['head_sha']
assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=worktree, text=True).strip() == run['head_sha']
assert build['revision'] == 104 and build['version'] == 'v0.2.16' and build['status'] == 'release_staging'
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
    manifest_bytes = package.read('package-manifest.json')
    assert b"sys.stdin.reconfigure(encoding='utf-8', errors='strict')" in package.read('scripts/start-alpha-owned-agent.py')
manifest = json.loads(manifest_bytes)
new_manifest = sha256(manifest_bytes).hexdigest()
owned_payload = sha256(json.dumps(_rows(manifest), sort_keys=True, separators=(',', ':'),
                                  ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()
base_manifest = sha(worktree / 'delivery/baselines/r103-package-manifest.json')
evidence = [root / 'run.json', root / 'artifact.json', ci / 'build/BUILD_RECEIPT.json',
            ci / 'public-tests.xml', ci / 'bundled-runtime.xml']
for route in ('delta', 'full'):
    case = root / route
    upgrade = json.loads((case / 'upgrade.json').read_bytes())
    gui = json.loads((case / 'gui.json').read_bytes())
    assert upgrade['route'] == gui['route'] == route
    assert upgrade['old_manifest_sha256'] == base_manifest and upgrade['new_manifest_sha256'] == new_manifest
    assert upgrade['private_files_preserved'] == 5 and upgrade['owned_files'] == build['owned_files']
    assert upgrade['rollback_verified'] and upgrade['restart_command_verified']
    assert gui['version'] == 'v0.2.16' and gui['settings_only'] and gui['clean_exit']
    assert not gui['game_tasks_started'] and not upgrade['game_tasks_started']
    evidence += [case / 'private-before.json', case / 'rollback.json', case / 'upgrade.json', case / 'gui.json']

receipt = dict(schema_version=1, status='passed', revision=104, expected_version='v0.2.16',
               verified_at_utc=datetime.now(timezone.utc).isoformat(), base_release_manifest_sha256=base_manifest,
               accepted_owned_payload_sha256=owned_payload, accepted_staging_manifest_sha256=new_manifest,
               accepted_ci_artifact=dict(repository=repo, run_id=run['id'], run_attempt=run['run_attempt'],
                                         artifact_id=artifact['id'], source_commit=run['head_sha'], runtime_archive=build['full']),
               offline_tests_passed=True, isolated_update_passed=True, isolated_rollback_verified=True,
               gui_verified=True, clean_build_verified=True, public_tests=test_counts(ci / 'public-tests.xml'),
               bundled_runtime_tests=test_counts(ci / 'bundled-runtime.xml'),
               release_scope=dict(pull_requests=[99], base_upgrade='v0.2.15', upgrade_routes=['delta', 'full'],
                                  fixture_files_preserved_per_route=5),
               limits=['Both upgrade routes and rollbacks used synthetic state on isolated Windows copies.',
                       'GUI validation used the settings-only diagnostic. No live game was run.'],
               receipts_sha256={str(path.relative_to(root).as_posix()): sha(path) for path in evidence})
(worktree / 'delivery/acceptance.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
print(json.dumps(dict(revision=104, accepted_candidate=run['head_sha'], public_tests=receipt['public_tests'],
                      bundled_runtime_tests=receipt['bundled_runtime_tests'])))
