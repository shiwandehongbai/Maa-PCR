"""Daily Agent session evidence manifest. Synthetic Owner records, no device input."""
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from pcr_maa import agent_entry, ocr_diagnostics, ocr_texts, supported_daily
from pcr_maa.device import SERIAL
from test_agent_callbacks import FakeContext, registry
from test_r39_navigation import config, result_for


def test_daily_session_writes_and_refreshes_evidence_manifest(tmp_path, monkeypatch, registry):
    manifest = tmp_path / 'gui' / 'ocr-evidence' / 'daily.json'
    monkeypatch.setenv(ocr_diagnostics.EVIDENCE_MANIFEST_ENV, str(manifest))
    monkeypatch.setattr(agent_entry, 'load_config', lambda path: config())
    monkeypatch.setattr(agent_entry, 'LOG_ROOT', tmp_path / 'agent')
    monkeypatch.setattr(supported_daily, 'CONTROL_ROOT', tmp_path / 'work')
    monkeypatch.setattr('pcr_maa.player_log.capture', lambda tasker, outcome: None)
    context = FakeContext()
    context.tasker.controller = SimpleNamespace(uuid='bound')
    context.run_task = lambda entry: SimpleNamespace(status=SimpleNamespace(succeeded=True))
    invocation = uuid4().hex

    def authorize(context, selection):
        return agent_entry.ExecutionContext(invocation_id=invocation,
            root_task_id=context.get_task_job().job_id,
            controller_uuid='bound', serial=SERIAL, combination=selection, execute=True,
            game_day=supported_daily.current_game_day(), count_context='user-reported-unreset',
            deadline=time.monotonic() + 30, input_display=2, screenshot_display='123')

    def step(tasker, name, cfg, *args, exit_page='home'):
        # A Python factory node registers evidence during the run, after the
        # session-start manifest from the pipeline expansion.
        ocr_texts.remember_evidence('FactoryEvidenceProbe', 'common.confirm', language='zh-Hans')
        return result_for(name, cfg, exit_page)

    monkeypatch.setattr(supported_daily, '_run_step', step)
    action = agent_entry.AlphaEntry(registry, execution_context=authorize)
    selection = dict(version=1, selected_modules=['deep'], rewards_final=False)
    args = SimpleNamespace(custom_action_name=agent_entry.ACTION,
                           task_detail=SimpleNamespace(task_id=1),
                           custom_action_param=json.dumps(selection))
    ocr_texts.clear_evidence()
    try:
        assert action.run(context, args), action.last_result
        session = json.loads(manifest.read_text(encoding='utf-8'))
        assert session['schema'] == 'pcr-ocr-evidence-v1' and session['owner'] == 'daily'
        assert session['language'] == 'zh-Hans'
        assert session['nodes']['HomeAdventureText'] == {
            'ocrKey': 'home.tab.adventure', 'language': 'zh-Hans',
            'expected': ocr_texts.evidence('home.tab.adventure', language='zh-Hans')['expected']}
        multi = session['nodes']['ScheduleGuard']
        assert multi['ocrKeys'] == ['common.close', 'schedule.list_setting']
        assert multi['languages'] == ['zh-Hans', 'zh-Hans']
        assert multi['expectedList'] == [ocr_texts.evidence(key, language='zh-Hans')['expected']
                                         for key in multi['ocrKeys']]
        assert session['nodes']['FactoryEvidenceProbe'] == {
            'ocrKey': 'common.confirm', 'language': 'zh-Hans',
            'expected': ocr_texts.evidence('common.confirm', language='zh-Hans')['expected']}
        assert not list(manifest.parent.glob('*.tmp'))
        # The next session starts from an empty registry: no stale factory nodes.
        context.task_id = 2
        args.task_detail = SimpleNamespace(task_id=2)
        invocation = uuid4().hex
        second = agent_entry.AlphaEntry(registry, execution_context=authorize)
        monkeypatch.setattr(supported_daily, '_run_step',
                            lambda tasker, name, cfg, *args, exit_page='home': result_for(name, cfg, exit_page))
        assert second.run(context, args), second.last_result
        refreshed = json.loads(manifest.read_text(encoding='utf-8'))
        assert 'HomeAdventureText' in refreshed['nodes'] and 'FactoryEvidenceProbe' not in refreshed['nodes']
        assert set(refreshed) == {'schema', 'owner', 'nodes', 'language'}
    finally:
        ocr_texts.clear_evidence()
