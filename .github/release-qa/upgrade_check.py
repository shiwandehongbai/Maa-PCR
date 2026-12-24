"""Exercise the downloaded CI candidates against clean, isolated v0.3.3 installs."""
from hashlib import file_digest
from pathlib import Path
import json
import subprocess
import sys
from zipfile import ZipFile


root = Path(__file__).resolve().parent
route = sys.argv[1]
assert route in ('delta', 'full')
case = root / route
player = case / 'p'
assert player.is_relative_to(root) and player.is_dir()
artifacts = root / 'ci' / 'build'
receipt = json.loads((artifacts / 'BUILD_RECEIPT.json').read_bytes())
assert receipt['version'] == 'v0.3.4' and receipt['revision'] == 3004
assert receipt['status'] == 'release_staging' and receipt['personal_files_included'] == 0
asset = receipt['patches'][0] if route == 'delta' else receipt['full']
archive = artifacts / asset['name']


def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


assert archive.stat().st_size == asset['size'] and sha(archive) == asset['sha256']
fixtures = json.loads((case / 'private-before.json').read_text(encoding='utf-8-sig'))


def check_private_state():
    assert all(sha(player / filename) == digest for filename, digest in fixtures.items())


sys.path.insert(0, str(player / 'src'))
from pcr_maa import player_maintenance as maintenance, player_update as update

base = 'c45387335a107e1ab7219eb4d2eee5731ba70d35a6a5a9bc161530ffdbe28165'
manifest = player / 'package-manifest.json'
assert sha(manifest) == base
check_private_state()
old_files = set(maintenance._rows(maintenance._read_json(manifest)))
retired = {n for n in old_files if n.startswith(('runtimes/', 'MaaAgentBinary/', 'libs/MaaAgentBinary/'))}
assert len(retired) == 188
inspection = update.validate_archive(player, archive)
replace = maintenance._replace
interrupted = False


def fail_before_manifest(source, destination):
    global interrupted
    if not interrupted and destination == manifest:
        interrupted = True
        raise OSError('Synthetic failure immediately before manifest commit')
    replace(source, destination)


maintenance._replace = fail_before_manifest
try:
    try:
        maintenance.apply_update(player, archive)
    except RuntimeError as error:
        assert str(error) == 'update_failed_rolled_back' and interrupted
    else:
        raise AssertionError('Rollback fixture did not fire')
finally:
    maintenance._replace = replace

assert sha(manifest) == base
maintenance._verify(player, maintenance._rows(maintenance._read_json(manifest)))
check_private_state()
rollback = [json.loads(path.read_bytes()) for path in
            (player / '.runtime' / 'player-maintenance').glob('update-*/failure.json')]
assert len(rollback) == 1 and rollback[0]['status'] == 'rolled_back'
assert not rollback[0]['rollback_conflicts'] and rollback[0]['written_program_files']
(case / 'rollback.json').write_text(json.dumps(rollback[0], indent=2), encoding='utf-8')

external = case / 'external'
external.mkdir()
worker = update.prepare_worker(player, archive, temp_root=external, archive_sha256=asset['sha256'])
workspace = Path(worker['workspace'])
assert workspace.is_relative_to(external) and not workspace.is_relative_to(player)
code = '''
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'src'))
from pcr_maa.player_update import run_worker
restart = []
def capture(args, **kwargs):
    restart.append((args, kwargs['cwd']))
result = run_worker(Path(sys.argv[1]), Path(sys.argv[2]), archive_sha256=sys.argv[3], popen=capture)
assert restart == [([str(Path(sys.argv[1]) / 'MFAAvalonia.exe')], sys.argv[1])]
print(json.dumps(result, ensure_ascii=True))
'''
completed = subprocess.run([worker['python'], '-X', 'utf8', '-B', '-c', code, str(player),
                            worker['archive'], worker['archive_sha256']], cwd=workspace,
                           capture_output=True, timeout=1200)
if completed.returncode:
    raise RuntimeError(completed.stderr.decode('utf-8', 'replace'))
result = json.loads(completed.stdout)
assert result['status'] == 'updated' and result['revision'] == 3004 and result['archive_kind'] == route
assert result['private_state_preserved'] and not result['game_tasks_started']
with ZipFile(archive) as package:
    assert package.testzip() is None
    for name in ('src/pcr_maa/database/__init__.py', 'src/pcr_maa/labyrinth/decision_component.py', 'src/pcr_maa/character/dataset.py'):
        assert package.read(name) == (player/name).read_bytes(), name
    assert package.read('package-manifest.json') == manifest.read_bytes()
owned = maintenance._rows(maintenance._read_json(manifest))
maintenance._verify(player, owned)
check_private_state()
bundled = player / 'runtime/python/python.exe'
assert not (player / 'assets/character-pack').exists()
assert not (player / 'assets/labyrinth/character-pack/icons.json').exists()
assert not (player/'src/pcr_maa/database/common_cn.py').exists()
assert not any((player/n).is_file() for n in retired)
site = player/'runtime/python/Lib/site-packages'
assert not (site/'pcr_data-0.2.0.dist-info/METADATA').exists()
assert (site/'pcr_data-0.4.0.dist-info/METADATA').is_file()
assert (site/'MaaAgentBinary/maatouch/universal/maatouch').is_file()
crt = ['vcruntime140.dll', 'vcruntime140_1.dll', 'vcruntime140_threads.dll', 'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'msvcp140_atomic_wait.dll', 'msvcp140_codecvt_ids.dll', 'concrt140.dll', 'vccorlib140.dll']
for lib in crt:
    assert sha(player/lib) == sha(player/'runtime/python'/lib)
assert root == (Path.cwd()/'.runtime/v034qa/release').resolve()
subprocess.run(['dotnet',str(root.parent/'metadata/Probe.dll'),route],check=True,timeout=90)
maintenance._verify(player, owned)
check_private_state()
api_check = '''
import pcr_data, importlib.metadata as meta
from pathlib import Path
from pcr_data import read_unit_facts, read_labyrinth_ex_quest_enemies, read_clan_battle_boss
site = Path.cwd()/'runtime/python/Lib/site-packages'
assert Path(pcr_data.__file__).resolve() == site/'pcr_data/__init__.py'
assert meta.Distribution.at(site/'pcr_data-0.4.0.dist-info').version == '0.4.0'
assert pcr_data.__version__ == '0.4.0'
'''
subprocess.run([str(bundled), '-X', 'utf8', '-B', '-c', api_check], cwd=player, timeout=60, check=True)
script = player / 'scripts/init-character-data.py'
cache = root / 'isolated-cn-cache'
cmd = [str(bundled), '-X', 'utf8', '-B', str(script), '--json']
def inspect_pack(*options):
    proc = subprocess.run(cmd + list(options), cwd=player, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=660, encoding='utf8', errors='replace')
    if proc.returncode:
        raise RuntimeError(proc.stdout[-900:])
    return json.loads(proc.stdout.strip().splitlines()[-1])
assert not inspect_pack('--status')['initialized']
if route == 'delta':
    assert not cache.exists()
first = inspect_pack('--update', '--data-dir', str(cache))
status = inspect_pack('--status')
assert first['kind'] == 'result' and status['initialized'] and status['characters'] > 0 and status['icons'] > 0
second = inspect_pack('--update', '--data-dir', str(cache))
assert second['kind'] == 'result' and second['status'] == 'up_to_date'
assert inspect_pack('--status') == status
status.pop('path')
status.update(reused=True, cold_cache=route == 'delta', new_pack=True)
(case / 'character-init.json').write_text(json.dumps(status, indent=2), encoding='utf-8')
print(status)
maintenance._verify(player, owned)
check_private_state()
# Verify the installed package's daily target and changed cap with no controller.
probe = """
from pathlib import Path
import sys
sys.path.insert(0,str(Path.cwd()/'src'))
from pcr_maa.preset_execution import identity_ok, assess
for kind,difficulty in [('hard','困难'),('very_hard','高难')]:
    for limit in (3,5,6,7):
        row=dict(title='fixture',category='主线关卡',difficulty=difficulty,limit=limit)
        assert identity_ok([row],kind)==(limit in (3,6))
        row['category']='外传'
        assert identity_ok([row],kind)==(limit==5)
    for cap,left,expected in [(3,3,3),(6,6,3),(6,5,2),(6,3,0)]:
        row=dict(title='fixture',category='主线关卡',difficulty=difficulty,checked=True,remaining=left,limit=cap)
        reading=dict(native_ok=True,list_complete=True,requested_slot=2,selected_slot=2,view='checked',
                     observation=dict(page='presets',selected_slot=2),ocr_receipt=dict(native_ok=True),rows=[row])
        outcome,goal=assess(reading,dict(slot=2,kind=kind,target_per_stage=3),'gui-current-state')
        assert outcome==('needs_execution' if expected else 'skipped_goal_met')
        assert goal['rows'][0]['needed']==expected
"""
subprocess.run([str(bundled), '-X', 'utf8', '-B', '-c', probe], cwd=player, timeout=60, check=True)
legacy = subprocess.run([str(bundled), '-X', 'utf8', '-B', str(root / 'legacy_attempts.py'), str(player)],
                        cwd=player, capture_output=True, timeout=60, check=True)
legacy_readback = json.loads(legacy.stdout)
assert legacy_readback == dict(mode='attempts', target=3, completed=2, failed=1, ready_restored=True)
(case / 'legacy-restore.json').write_text(json.dumps(legacy_readback, indent=2), encoding='utf-8')
record = dict(route=route, old_manifest_sha256=base, new_manifest_sha256=sha(manifest),
              archive_sha256=asset['sha256'], archive=asset['name'], owned_files=len(owned),
              private_files_preserved=len(fixtures), rollback_verified=True,
              restart_command_verified=True, legacy_ready_restored=True,
              game_tasks_started=False, preset_limits_checked=True, pcr_data="0.4.0", retired_duplicates=len(retired), inspection=inspection)
(case / 'upgrade.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
print(json.dumps({k: v for k, v in record.items() if k != 'inspection'}))
