"""The daily flow may stop on an observed 6002. It never clicks through it."""
import json
from types import SimpleNamespace

import pytest
from pcr_maa import native, ocr_texts, schedule
from pcr_maa.labyrinth.session import reconnect_pipeline


def test_disconnect_is_shared_but_the_daily_route_cannot_return_to_title():
    rules = json.loads((native.RESOURCE / 'pipeline/disconnect.json').read_bytes())
    for name, fields in ocr_texts.expand_pipeline_nodes(rules, source='disconnect.json').items():
        rules[name].update(fields)
        rules[name].pop('ocrKey', None)
        rules[name].pop('ocrParams', None)
    terminal = rules.pop('HomeDisconnect6002Stop')
    session = reconnect_pipeline()
    names = session['LabyDisconnect6002Observed']['all_of']
    assert list(rules) == names == [
        'LabyDisconnectTitle', 'LabyDisconnectCode6002', 'LabyDisconnectMessage',
        'LabyDisconnectReturnMessage', 'LabyDisconnectReturnLabel']
    assert rules['LabyDisconnectCode6002']['expected'] == r'^错误代码[:：]\s*6002$'
    assert terminal == dict(recognition='And', all_of=names, action='StopTask', pre_delay=0, post_delay=0, next=[])
    for name in names:
        assert rules[name] == session[name] and rules[name]['action'] == 'DoNothing'
    assert session['LabyDisconnectReturnTitleOnce']['action'] == 'Click'
    assert session['LabyDisconnectReturnTitleOnce']['max_hit'] == 1
    assert set(session['LabyDisconnectReturnTitleOnce']['all_of']) == set(names)


@pytest.mark.parametrize('start', ['home', 'schedule'])
def test_disconnect_receipt_is_not_a_successful_daily_inspection(monkeypatch, start):
    from contextlib import nullcontext
    scope = SimpleNamespace(register_custom_recognition=lambda *args: None, register_custom_action=lambda *args: None)
    monkeypatch.setattr(native, 'callback_scope', lambda *_: nullcontext(scope))
    monkeypatch.setattr(schedule, 'run', lambda *args: dict(
        native_ok=False, nodes=[], native_evidence={'stop_action': 'HomeDisconnect6002Stop'}))
    result = schedule.inspect_schedule(None, start=start)
    assert result['incomplete_reason'] == 'game_disconnected_6002'
    assert not any(result[k] for k in ('inspection_complete', 'daily_complete', 'schedule_executed'))
    assert result['notifications']['status'] == result['delegated']['status'] == 'unknown'
