"""Command-line and JSON-line entry points for runtime character data."""
import importlib.util
import json
from pathlib import Path

from pcr_maa import cli
from pcr_maa.character import dataset


ROOT = Path(__file__).resolve().parents[1]


def _initializer_script():
    spec = importlib.util.spec_from_file_location(
        'init_character_data_script', ROOT / 'scripts/init-character-data.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_character_data_status_reports_missing_pack(tmp_path, capsys):
    assert cli.main(['character-data', 'status', '--root', str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        'initialized': False, 'path': str(tmp_path / 'assets/character-pack')}


def test_character_data_init_runs_the_runtime_initializer(tmp_path, monkeypatch, capsys):
    calls = {}

    def fake(root, *, data_dir=None, update=False, force=False, progress=None):
        calls.update(root=root, data_dir=data_dir, update=update, force=force)
        progress('icons', 1, 2)
        return {'status': 'updated', 'path': str(tmp_path), 'databaseVersion': '1'}

    monkeypatch.setattr(dataset, 'initialize_pack_sync', fake)
    code = cli.main(['character-data', 'init', '--root', str(tmp_path),
                     '--data-dir', str(tmp_path / 'cache'), '--update', '--force'])
    output = capsys.readouterr().out
    assert code == 0 and '[icons] 1/2' in output
    assert json.loads(output[output.index('{'):])['status'] == 'updated'
    assert calls == {'root': str(tmp_path), 'data_dir': str(tmp_path / 'cache'),
                     'update': True, 'force': True}


def test_character_data_init_prints_stable_error(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise dataset.CharacterDataError('character_data_download_failed', 'offline')

    monkeypatch.setattr(dataset, 'initialize_pack_sync', fail)
    code = cli.main(['character-data', 'init', '--root', str(tmp_path)])
    assert code == 1
    error = json.loads(capsys.readouterr().err)
    assert error == {
        'outcome': 'failed', 'reason': 'character_data_download_failed', 'detail': 'offline'}


def test_json_line_protocol_reports_progress_and_local_ready_on_error(tmp_path, monkeypatch, capsys):
    module = _initializer_script()

    def fail(*args, **kwargs):
        raise dataset.CharacterDataError('character_data_download_failed', 'offline')

    monkeypatch.setattr(module, 'initialize_pack_sync', fail)
    assert module.main(['--root', str(tmp_path), '--json']) == 1
    error = json.loads(capsys.readouterr().out.strip())
    assert error['kind'] == 'error' and error['localReady'] is False

    def updated(root, **kwargs):
        kwargs['progress']('icons', 1, 2)
        return {'status': 'updated', 'path': str(tmp_path), 'databaseVersion': '1'}

    monkeypatch.setattr(module, 'initialize_pack_sync', updated)
    assert module.main(['--root', str(tmp_path), '--json']) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0] == {'kind': 'progress', 'stage': 'icons', 'done': 1, 'total': 2}
    assert rows[-1]['kind'] == 'result' and rows[-1]['status'] == 'updated'
