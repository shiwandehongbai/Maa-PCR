"""Owned Alpha entry: axis request parsing, authorization and dispatch without a device."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import time
import pytest
from types import SimpleNamespace as NS
from uuid import uuid4

from test_axis_contract import UNITS, request, request_for_axis, saved_step
from pcr_maa import agent_entry as entry, axis_contract, gui_contract, player_log, supported_daily


def axis_report(result, outcome='complete'):
    complete = outcome == 'complete'
    return dict(kind='axis_runner', run_id='run-' + 'a' * 32, outcome=outcome,
        supported_chain_complete=complete,
        steps=[dict(name='axis_runner', status='complete' if complete else 'stopped',
                    result=result)])


@pytest.fixture
def env(tmp_path, monkeypatch):
    adb = tmp_path / 'synthetic' / 'adb.exe'
    adb.parent.mkdir()
    adb.write_bytes(b'SYNTHETIC; NEVER EXECUTE')
    controller = dict(kind='adb', app_package='com.bilibili.priconne')
    config = dict(version=4, start='home', count_context=None,
        connection=dict(adb_path=str(adb), serial='emulator-5556'), controller=controller,
        presets=[dict(kind=kind, slot=None, label='', target_per_stage=0)
                 for kind in ('deep', 'very_hard', 'hard', 'normal')])
    path = tmp_path / 'daily-config.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setattr(entry, 'CONFIG_PATH', path)
    monkeypatch.setattr(entry, 'LOG_ROOT', tmp_path / 'entries')
    monkeypatch.setattr(supported_daily, 'CONTROL_ROOT', tmp_path / 'reports')
    from pcr_maa import axis_runner as owned_axis
    monkeypatch.setattr(owned_axis, 'RUN_ROOT', tmp_path / 'axis-reports')
    owner = NS(inited=True, stopping=False, controller=NS(uuid='synthetic-controller'))
    context = NS(tasker=owner, get_task_job=lambda: NS(job_id=1),
                 override_pipeline=lambda payload: True)

    def grant(selection, **changes):
        value = dict(invocation_id=uuid4().hex, root_task_id=1,
            controller_uuid='synthetic-controller', serial='emulator-5556',
            combination=deepcopy(selection), execute=True, game_day='',
            count_context='gui-current-state', deadline=time.monotonic() + 30,
            controller=deepcopy(controller))
        value.update(changes)
        return entry.ExecutionContext(**value)

    return NS(tmp_path=tmp_path, path=path, config=config, controller=controller,
              owner=owner, context=context, grant=grant)


# ---- parse_selection -------------------------------------------------------

def test_parse_selection_returns_the_validated_axis_request():
    value = request()
    parsed = entry.parse_selection(json.dumps(value))
    assert parsed == axis_contract.validate_request(value)
    assert parsed['kind'] == axis_contract.KIND
    assert parsed['confirmed_for'] == value['confirmed_for']


def test_parse_selection_requires_no_pi_context_for_an_axis_request():
    assert entry.parse_selection(json.dumps(request()), context=None)['kind'] == 'axis_runner'


@pytest.mark.parametrize('change,error', [
    ({'confirmed_for': '0' * 64}, 'axis_request_confirmation_mismatch'),
    ({'blocked_reason': '[axis_runner_execution_unavailable]'}, 'axis_request_fields_invalid'),
    ({'execution_available': False}, 'axis_request_execution_unavailable'),
    ({'axis': 'not-a-list'}, 'axis_request_axis_invalid')])
def test_parse_selection_rejects_malformed_axis_requests(change, error):
    with pytest.raises(ValueError, match=error):
        entry.parse_selection(json.dumps(request(**change)))


def test_unknown_kind_never_reaches_axis_validation():
    value = request()
    value['kind'] = 'daily'
    with pytest.raises(ValueError, match='invalid_combination'):
        entry.parse_selection(json.dumps(value))


def test_axis_request_may_exceed_the_daily_selection_bound():
    value = request_for_axis([saved_step(remaining_seconds=89 - index,
                                         unit_id=UNITS[index % 5]) for index in range(60)])
    raw = json.dumps(value, ensure_ascii=False)
    assert len(raw) > entry.SELECTION_LIMIT
    assert entry.parse_selection(raw) == axis_contract.validate_request(value)
    oversized_daily = json.dumps(dict(version=1, selected_modules=['hard'], rewards_final=False,
                                      padding='x' * entry.SELECTION_LIMIT))
    with pytest.raises(ValueError, match='invalid_selection_json'):
        entry.parse_selection(oversized_daily)
    with pytest.raises(ValueError, match='invalid_selection_json'):
        entry.parse_selection('x' * (entry.AXIS_SELECTION_LIMIT + 1))


# ---- _authorize ------------------------------------------------------------

def action(env, provider):
    return entry.AlphaEntry(NS(scope=lambda *args, **kwargs: pytest.fail('no business scope')),
                            execution_context=provider)


def test_authorize_axis_skips_daily_validation_but_keeps_owner_binding(env, monkeypatch):
    selection = axis_contract.validate_request(request())

    def forbidden(*args, **kwargs):
        pytest.fail('axis authorization must not run the daily plan validation')
    monkeypatch.setattr(entry.supported_daily, 'validate', forbidden)
    calls = []

    def provider(context, selected):
        calls.append((context, selected))
        return env.grant(selected)
    authorized, config = action(env, provider)._authorize(env.context, 1, selection)
    assert config['version'] == 4 and authorized.controller == env.controller
    assert calls == [(env.context, selection)]


def test_authorize_daily_selection_still_requires_daily_validation(env, monkeypatch):
    selection = gui_contract.make_combination(['hard'])
    calls = []

    def validate(config, *, execute, game_day, context, schedule_authorizations,
                 schedule_attest_current_plan, selected_modules, rewards_final):
        calls.append((execute, game_day, context, selected_modules, rewards_final))
    monkeypatch.setattr(entry.supported_daily, 'validate', validate)
    authorized, _ = action(env, lambda context, selected: env.grant(selection))._authorize(
        env.context, 1, selection)
    assert authorized.execute is True
    assert calls == [(True, '', 'gui-current-state', ['hard'], False)]


@pytest.mark.parametrize('changes,error', [
    ({'root_task_id': 2}, 'owner_authority_does_not_match_invocation'),
    ({'execute': False}, 'owner_authority_does_not_match_invocation'),
    ({'invocation_id': 'not-a-hex-id'}, 'invalid_or_consumed_owner_invocation'),
    ({'deadline': 0}, 'finite_future_monotonic_deadline_required'),
    ({'controller_uuid': 'other-controller'}, 'owner_controller_binding_mismatch'),
    ({'serial': 'emulator-9999'}, 'local_config_owner_binding_mismatch'),
    ({'schedule_authorizations': []}, 'invalid_owner_binding_or_permissions'),
    ({'schedule_attest_current_plan': 1}, 'invalid_owner_binding_or_permissions')])
def test_authorize_axis_keeps_every_owner_binding(env, changes, error):
    selection = axis_contract.validate_request(request())
    with pytest.raises(ValueError, match=error):
        action(env, lambda context, selected: env.grant(selected, **changes))._authorize(
            env.context, 1, selection)


@pytest.mark.parametrize('combination_kind', ['empty-axis', 'daily', 'changed-speed'])
def test_authorize_axis_rejects_a_different_echoed_request(env, combination_kind):
    selection = axis_contract.validate_request(request())
    if combination_kind == 'empty-axis':
        combination = dict(selection, axis=[])
    elif combination_kind == 'daily':
        combination = gui_contract.make_combination(['hard'])
    else:
        combination = dict(selection, battle_speed=1)
    with pytest.raises(ValueError, match='owner_authority_does_not_match_invocation'):
        action(env, lambda context, selected: env.grant(
            selected, combination=combination))._authorize(env.context, 1, selection)


def test_authorize_axis_consumes_the_one_shot_invocation(env):
    selection = axis_contract.validate_request(request())
    consumed = uuid4().hex
    # One-shot invocations belong to this entry instance, not to the task JSON.
    grants = iter([env.grant(selection, invocation_id=consumed, serial='emulator-9999'),
                   env.grant(selection, invocation_id=consumed)])
    act = entry.AlphaEntry(NS(scope=lambda *args, **kwargs: pytest.fail('no business scope')),
                           execution_context=lambda context, selected: next(grants))
    with pytest.raises(ValueError, match='local_config_owner_binding_mismatch'):
        act._authorize(env.context, 1, selection)
    with pytest.raises(ValueError, match='invalid_or_consumed_owner_invocation'):
        act._authorize(env.context, 1, selection)


def test_authorize_axis_rejects_a_non_grant_and_a_stopped_owner(env):
    selection = axis_contract.validate_request(request())
    with pytest.raises(ValueError, match='invalid_owner_execution_context'):
        action(env, lambda context, selected: dict(selected))._authorize(env.context, 1, selection)
    env.owner.stopping = True
    with pytest.raises(RuntimeError, match='owner_stopped'):
        action(env, lambda context, selected: env.grant(selected))._authorize(
            env.context, 1, selection)


# ---- run -------------------------------------------------------------------

@pytest.fixture
def dispatch(env, monkeypatch):
    events = []
    published = []
    facade = NS()
    monkeypatch.setattr(player_log, 'write_protocol',
                        lambda output, line: published.append(line))
    monkeypatch.setattr(player_log, 'flush', lambda *args, **kwargs: None)
    monkeypatch.setattr(player_log, 'capture',
                        lambda tasker, outcome: events.append(('capture', outcome)))

    @contextmanager
    def scope(context, *, deadline, owner_source):
        assert context is env.context and deadline > time.monotonic() and owner_source is None
        events.append('scope_enter')
        try:
            yield facade
        finally:
            events.append('scope_exit')

    selection = axis_contract.validate_request(request())

    def provider(context, selected):
        events.append('authorize')
        assert context is env.context and selected == selection
        return env.grant(selected)

    return NS(env=env, events=events, published=published, facade=facade, selection=selection,
              action=entry.AlphaEntry(NS(scope=scope), execution_context=provider))


def fake_axis_runner(dispatch, report):
    calls = []

    def run_owned(tasker, selected, directory):
        calls.append((tasker, selected, Path(directory)))
        Path(directory).mkdir(parents=True, exist_ok=True)
        (Path(directory) / 'report.json').write_text(
            json.dumps(report, ensure_ascii=False), encoding='utf-8')
        dispatch.events.append('business')
        return report
    return calls, run_owned


def argv(selection):
    return NS(custom_action_name=entry.ACTION, task_detail=NS(task_id=1),
              custom_action_param=json.dumps(selection))


def test_run_dispatches_axis_runner_and_publishes_an_ok_result(dispatch, monkeypatch):
    from pcr_maa import axis_runner
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None,
                              axis=dict(total=2, executed=[dict(index=0), dict(index=1)]),
                              result_page=dict(page='result', title='RESULT', victory=None,
                                  damage=100, score=200, ratio='1.00%', unconfirmed=[]),
                              returned_to_list=True))
    calls, run_owned = fake_axis_runner(dispatch, report)
    monkeypatch.setattr(axis_runner, 'run_owned', run_owned)
    monkeypatch.setattr(entry.gui_contract, 'build_plan',
                        lambda *args: pytest.fail('axis dispatch must not build a daily plan'))
    assert dispatch.action.run(dispatch.env.context, argv(dispatch.selection)) is True
    result = dispatch.action.last_result
    assert result['outcome'] == 'complete' and result['action_success'] is True
    assert result['supported_chain_complete'] is True and result['daily_complete'] is False
    assert '打轴器：五人编队' not in result['summary']
    assert '打轴器：战斗内已按轴执行 2/2 步' in result['summary']
    assert len(calls) == 1 and calls[0][0] is dispatch.facade
    assert calls[0][1] == dispatch.selection and calls[0][2].name.startswith('run-')
    assert Path(result['report_path']).is_file()
    # The axis runner owns its run root; the daily chain root stays untouched.
    assert Path(result['report_path']).parent.parent == dispatch.env.tmp_path / 'axis-reports'
    assert not (dispatch.env.tmp_path / 'reports').exists()
    saved = json.loads(Path(result['report_path']).read_text(encoding='utf-8'))
    assert saved['kind'] == 'axis_runner' and 'daily_complete' not in saved
    assert 'selected_modules' not in saved
    assert dispatch.events == ['authorize', 'scope_enter', 'business',
                               ('capture', 'complete'), 'scope_exit']
    published = json.loads(dispatch.published[-1].split('info: PCR Alpha ', 1)[1])
    assert published == result
    assert json.loads(Path(result['entry_receipt']).read_text(encoding='utf-8')) == result


def test_run_axis_stopped_report_is_never_success(dispatch, monkeypatch):
    from pcr_maa import axis_runner
    report = axis_report(dict(outcome='stopped', supported_chain_complete=False,
        error='axis_runner_start_page_invalid:AXPage_home', battle_start='not_sent',
        cleanup=None), outcome='stopped')
    calls, run_owned = fake_axis_runner(dispatch, report)
    monkeypatch.setattr(axis_runner, 'run_owned', run_owned)
    assert dispatch.action.run(dispatch.env.context, argv(dispatch.selection)) is False
    result = dispatch.action.last_result
    assert result['outcome'] == 'stopped' and result['action_success'] is False
    assert result['supported_chain_complete'] is False and result['daily_complete'] is False
    assert '打轴器：已停止。' in result['summary'] and '魔物详情页' in result['summary']
    assert dispatch.events == ['authorize', 'scope_enter', 'business',
                               ('capture', 'stopped'), 'scope_exit']


def test_run_rejects_a_malformed_axis_request_before_authority_or_scope(env, monkeypatch):
    events = []
    monkeypatch.setattr(player_log, 'write_protocol', lambda output, line: None)
    monkeypatch.setattr(player_log, 'flush', lambda *args, **kwargs: None)
    action = entry.AlphaEntry(NS(scope=lambda *args, **kwargs: events.append('scope')),
                              execution_context=lambda *args: events.append('authorize'))
    tampered = request(confirmed_for='0' * 64)
    assert action.run(env.context, argv(tampered)) is False
    result = action.last_result
    assert events == [] and result['error'] == 'axis_request_confirmation_mismatch'
    assert result['action_success'] is False and result['supported_chain_complete'] is False


def test_run_axis_scope_failure_keeps_the_unknown_outcome(env, monkeypatch):
    from pcr_maa import axis_runner
    selection = axis_contract.validate_request(request())
    events = []
    monkeypatch.setattr(player_log, 'write_protocol', lambda output, line: None)
    monkeypatch.setattr(player_log, 'flush', lambda *args, **kwargs: None)
    monkeypatch.setattr(player_log, 'capture', lambda tasker, outcome: None)
    report = axis_report(dict(outcome='stopped', supported_chain_complete=False,
        error='axis_runner_disconnected_6002', battle_start='sent',
        cleanup=dict(attempted=True, page='AXPage_battle')), outcome='stopped')

    @contextmanager
    def scope(context, *, deadline, owner_source):
        yield NS()
        raise RuntimeError('scope exit failed')
    monkeypatch.setattr(axis_runner, 'run_owned',
                        lambda tasker, selected, directory: report)
    action = entry.AlphaEntry(NS(scope=scope), execution_context=lambda context, selected: env.grant(selected))
    assert action.run(env.context, argv(selection)) is False
    result = action.last_result
    assert result['outcome'] == 'unknown' and result['action_success'] is False
    assert '打轴器：已停止。' in result['summary'] and '断线' in result['summary']
    assert '执行边界异常' in result['summary']


# ---- player-facing summary -------------------------------------------------

@pytest.mark.parametrize('reason,fragment', [
    ('axis_calibration_missing', '校准缺失或损坏'),
    ('axis_calibration_file_changed', '校准缺失或损坏'),
    ('axis_runner_speed_unsupported:4', '1 倍速或 2 倍速'),
    ('axis_runner_step_seconds_unsupported:86', '85'),
    ('axis_runner_start_page_invalid:AXPage_home', '按打轴器页的“开始设置”'),
    ('axis_runner_start_scene_mismatch:training:clan', '起始页与打轴器页“开始设置”里的场景不一致'),
    ('axis_runner_start_scene_mismatch:clan_formal:training',
        '起始页与打轴器页“开始设置”里的场景不一致'),
    ('axis_runner_formal_start_unverified', '未能识别公会战正式战的开始按钮'),
    ('axis_runner_clan_battle_not_simulation', '未能确认公会战模拟战编队'),
    ('axis_runner_training_formation_unverified', '未读到训练编队的“战斗开始”按钮'),
    ('axis_runner_team_mismatch:formation', '编队无法核对'),
    ('axis_runner_character_not_found:100101', '编队无法核对'),
    ('axis_runner_formation_ambiguous', '编队无法核对'),
    ('axis_runner_edit_readback_unknown', '编队修改后人数读回不符'),
    ('axis_runner_add_readback_unknown', '加入角色后站位读回不符'),
    ('axis_runner_team_not_cleared', '未能清空原有编队'),
    ('axis_runner_list_unchanged_no_retry', '角色列表滚动后没有位移'),
    ('axis_runner_list_position_unknown', '读不到角色列表的滚动位置'),
    ('axis_runner_list_top_not_verified', '无法确认角色列表已回到顶部'),
    ('axis_runner_frame_unknown', '读取不到编队画面'),
    ('axis_runner_candidate_ambiguous', '角色头像识别异常'),
    ('axis_runner_candidate_clipped', '角色头像被列表边缘截断'),
    ('axis_runner_page_unknown', '页面识别不明'),
    ('axis_runner_team_recognition_failed:axis_runner_formation_ambiguous', '编队选人时无法识别角色'),
    ('axis_runner_opening_window_missed:95', '错过了开局暂停窗口'),
    ('axis_runner_pause_unverified', '页面识别超时'),
    ('axis_runner_page_timeout:AXPage_battle', '页面识别超时'),
    ('axis_runner_switch_readback_unknown', '开局设置读回不一致'),
    ('axis_runner_opening_readback_mismatch', '暂停菜单读回不一致'),
    ('axis_runner_opening_readback_mismatch:auto', '暂停菜单读回不一致'),
    ('axis_runner_battle_speed_unsupported:4', '4 倍速'),
    ('axis_runner_resume_unverified', '恢复战斗后读回不一致'),
    ('axis_runner_miss:ub_release:71:180601', '记录秒没有确认到该角色的 UB 发动'),
    ('axis_runner_state_apply_failed:3:axis_runner_switch_readback_unverified',
        '暂停菜单里没能确认应用该步的 SET／AUTO'),
    ('axis_runner_miss:passed_second:44:43', '错过了目标秒'),
    ('axis_runner_battle_finished_early:step=2:remaining=40', '战斗在轴走完前结束'),
    ('axis_runner_axis_stalled:33:34:61.4', '读秒长时间没有变化'),
    ('axis_runner_axis_timeout', '战斗内执行超时'),
    ('axis_runner_tick_page_unknown', '未确认当前为战斗 HUD 页面'),
    ('axis_runner_tick_clock_auto_unknown', '剩余秒数和 AUTO 状态都读不到'),
    ('axis_runner_tick_clock_unknown', '剩余秒数读不到'),
    ('axis_runner_tick_auto_unknown', 'AUTO 状态读不到'),
    ('axis_runner_tick_other', '战斗 HUD 读取不明'),
    ('axis_runner_result_unverified', '未能确认战斗结果页'),
    ('axis_runner_result_reward_unverified', '获得挑战报酬'),
    ('axis_runner_return_unverified', '未能确认“下一步”后的返回页面'),
    ('axis_runner_disconnected_6002', '断线')])
def test_axis_failure_summary_maps_player_reason(reason, fragment):
    report = axis_report(dict(outcome='stopped', error=reason, battle_start='sent',
                              cleanup=None), outcome='stopped')
    text = gui_contract.result_text(report)
    assert text.startswith('打轴器：已停止。') and fragment in text
    assert '失败' not in text


@pytest.mark.parametrize('reason', [
    'axis_runner_miss:ub_release:71:180601',
    'axis_runner_miss:passed_second:44:43',
    'axis_runner_state_apply_failed:3:axis_runner_switch_readback_unverified'])
def test_axis_failure_summary_does_not_claim_a_pause_that_was_not_read_back(reason):
    """The pause claim comes from result.paused_for_user, not from the error code.

    A failed run whose pause could not be confirmed must not tell the player the
    battle is paused: it is reported as possibly still running instead.
    """
    report = axis_report(dict(outcome='stopped', error=reason, battle_start='sent',
                              cleanup=None, paused_for_user=False), outcome='stopped')
    text = gui_contract.result_text(report)
    assert '需要暂停战斗等待手动处理' in text or '需要暂停战斗，等待手动处理' in text
    assert '已暂停战斗' not in text
    assert '战斗可能仍在运行' in text


def test_axis_failure_summary_reports_a_read_back_pause():
    report = axis_report(dict(outcome='stopped',
        error='axis_runner_miss:ub_release:71:180601', battle_start='sent',
        cleanup=None, paused_for_user=True), outcome='stopped')
    text = gui_contract.result_text(report)
    assert '已暂停战斗并发送弹窗通知' in text
    assert '战斗可能仍在运行' not in text


def test_axis_readback_summary_names_the_differing_control():
    report = axis_report(dict(outcome='stopped',
        error='axis_runner_opening_readback_mismatch:battle_speed', battle_start='sent',
        cleanup=None, readback=dict(fields=dict(battle_speed=dict(expected=2, actual=1)))),
        outcome='stopped')
    text = gui_contract.result_text(report)
    assert text.startswith('打轴器：已停止。')
    assert '暂停菜单读回不一致（倍速（期望 2，实际 1））' in text


def test_axis_success_summary_is_two_console_lines():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None,
                              axis=dict(total=3, executed=[dict(index=0), dict(index=1)],
                                  ticks=12),
                              result_page=dict(page='result', title='RESULT', victory=None,
                                  damage=100, score=200, ratio='1.00%', unconfirmed=[]),
                              returned_to_list=True))
    text = gui_contract.result_text(report)
    lines = text.split('\n')
    assert len(lines) == 2
    assert lines[0].startswith('打轴器：战斗内已按轴执行 2/3 步')
    assert '已按结束设置“全流程”结束' in lines[1]
    assert 'RESULT' not in text and '战斗结束' in text
    assert '已点击“下一步”并确认返回训练场列表。' in text
    assert '五人编队' not in text and '已停止' not in text


def test_axis_training_mode_popup_is_reported_as_a_confirmed_full_flow_end():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None,
                              axis=dict(total=8, executed=[dict(index=i) for i in range(8)]),
                              result_page=dict(page='result', title='RESULT', victory=None,
                                  damage=339782529, score=1698912645, ratio='19.99%',
                                  unconfirmed=[]),
                              return_page='AXPage_training_mode', returned_to_list=False),
                         outcome='complete')
    text = gui_contract.result_text(report)
    lines = text.split('\n')
    assert len(lines) == 2
    assert '已按结束设置“全流程”结束' in lines[1]
    assert '已点击“下一步”并确认返回训练模式弹窗（本场景的全流程终点）。' in lines[1]
    assert '未能确认' not in text and '本次已停止' not in text


def test_axis_early_end_with_cleanup_counts_as_success():
    module = __import__('pcr_maa.agent_entry', fromlist=['_axis_early_end_clean'])
    report = axis_report(dict(outcome='complete', supported_chain_complete=False,
        error=None, battle_start='sent', cleanup=None,
        early_end=dict(reason='axis_runner_battle_finished_early:step=11:remaining=None',
            executed=11, total=19),
        axis=dict(total=19, executed=[dict(index=i) for i in range(11)]),
        result_page=dict(page='result', title='RESULT', victory=None,
            damage=100, score=200, ratio='1.00%', unconfirmed=[]),
        return_page='AXPage_clan_lobby', returned_to_list=False), outcome='complete')
    report['steps'][0]['result']['cleanup'] = dict(attempted=True,
        page='AXPage_clan_lobby', battle_ended=True)
    assert module._axis_early_end_clean(report) is True
    text = gui_contract.result_text(report)
    assert '战斗在轴走完前结束' in text and '无需人工处理' in text
    assert '已停止' not in text
    # A failed result read keeps the run a stop, not a success.
    report['steps'][0]['result']['cleanup'] = None
    assert module._axis_early_end_clean(report) is False


def test_axis_success_summary_keeps_step_details_out_of_the_console():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None,
                              axis=dict(total=3, executed=[dict(index=0), dict(index=1), dict(index=2)],
                                  ticks=20,
                                  late_releases=[dict(index=1, remaining_seconds=10,
                                      observed_seconds=9)],
                                  unconfirmed_steps=[dict(index=2, remaining_seconds=6,
                                      observed_seconds=4)],
                                  hud_artifacts=304,
                                  state_skips=[dict(index=2, remaining_seconds=6)],
                                  dim_releases=[dict(remaining_seconds=10)]),
                              result_page=dict(page='result', title='RESULT', victory=None,
                                  damage=100, score=200, ratio='1.00%', unconfirmed=[]),
                              returned_to_list=True))
    text = gui_contract.result_text(report)
    # Details stay in the run report/evidence; the console prompt is only the two lines.
    lines = text.split('\n')
    assert len(lines) == 2
    assert '打轴器：战斗内已按轴执行 3/3 步' in lines[0]
    assert '已按结束设置“全流程”结束' in lines[1]
    for detail in ('比记录秒晚确认到 UB 发动', '未在记录秒确认到 UB 发动', 'TP 条读数',
                   '画面压暗', 'SET／AUTO 调整未能完成'):
        assert detail not in text
    assert '已停止' not in text


def test_axis_success_summary_confirms_the_guild_simulation_return():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None, start_variant='clan_simulation',
                              axis=dict(total=2, executed=[dict(index=0), dict(index=1)],
                                  ticks=8),
                              result_page=dict(page='result', title='WIN!', victory=True,
                                  damage=100, score=200, ratio='1.00%', unconfirmed=[]),
                              return_page='AXPage_clan_lobby', returned_to_list=False))
    text = gui_contract.result_text(report)
    assert '已点击“下一步”并确认返回会战页面。' in text
    assert '本次从公会战模拟战开始' not in text
    assert '训练场列表' not in text and '已停止' not in text


def test_axis_success_summary_degrades_unconfirmed_result_fields():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
                              battle_start='sent', cleanup=None,
                              axis=dict(total=1, executed=[]),
                              result_page=dict(page='result', title=None, victory=None,
                                  damage=None, score=None, ratio=None,
                                  unconfirmed=['title', 'damage', 'score', 'ratio']),
                              returned_to_list=False))
    text = gui_contract.result_text(report)
    assert '胜负未确认' in text and '未确认：' in text
    assert '未能确认收到“下一步”的返回列表画面' in text


def test_axis_pause_01_summary_reports_the_damage_and_the_paused_end():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
        battle_start='sent', cleanup=None, end_mode='pause_01',
        pause=dict(remaining_seconds=1, damage=1234567, paused=True),
        axis=dict(total=2, executed=[dict(index=0), dict(index=1)], ticks=6)))
    text = gui_contract.result_text(report)
    assert '已按结束设置“01暂停”结束' in text
    assert '倒计时 1 秒' in text and '伤害合计 1234567' in text
    assert '已点击“菜单”暂停战斗' in text and '战斗仍停在暂停菜单' in text
    assert '未点击“下一步”' not in text
    assert '结果页' not in text and '已停止' not in text


def test_axis_pause_01_summary_keeps_unreadable_damage_explicit():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
        battle_start='sent', cleanup=None, end_mode='pause_01',
        pause=dict(remaining_seconds=1, damage=None, paused=True),
        axis=dict(total=1, executed=[dict(index=0)])))
    text = gui_contract.result_text(report)
    assert '已按结束设置“01暂停”结束' in text and '伤害合计读不到' in text
    assert '已点击“菜单”暂停战斗' in text and '已停止' not in text


def test_axis_result_mode_summary_stops_on_the_result_page():
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
        battle_start='sent', cleanup=None, end_mode='result',
        axis=dict(total=2, executed=[dict(index=0), dict(index=1)], ticks=8),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=False))
    text = gui_contract.result_text(report)
    assert '战斗结束' in text and '结果页：' not in text
    assert '已按结束设置“结算页”结束' in text
    assert '未点击“下一步”' in text and '任务停留在结果页' in text
    assert '训练场列表' not in text and '返回列表' not in text
    assert '已停止' not in text


def test_axis_result_mode_early_end_summary_stays_on_the_result_page():
    module = __import__('pcr_maa.agent_entry', fromlist=['_axis_early_end_clean'])
    report = axis_report(dict(outcome='complete', supported_chain_complete=False,
        error=None, battle_start='sent', end_mode='result',
        early_end=dict(reason='axis_runner_battle_finished_early:step=11:remaining=None',
            executed=11, total=19),
        cleanup=dict(attempted=True, page='AXPage_result', battle_ended=True),
        axis=dict(total=19, executed=[dict(index=i) for i in range(11)]),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=False), outcome='complete')
    assert module._axis_early_end_clean(report) is True
    text = gui_contract.result_text(report)
    assert '战斗在轴走完前结束' in text and '停留在结果页' in text
    assert '未点击“下一步”' in text and '无需人工处理' in text
    assert ('已读取结果页：战斗结束（未显示胜利），伤害合计 100，获得分数 200，'
            '伤害比例 1.00%') in text
    assert '返回列表' not in text and '训练场列表' not in text and '已停止' not in text


def test_axis_pause_01_early_end_summary_reports_the_result_page_damage():
    module = __import__('pcr_maa.agent_entry', fromlist=['_axis_early_end_clean'])
    report = axis_report(dict(outcome='complete', supported_chain_complete=False,
        error=None, battle_start='sent', end_mode='pause_01',
        early_end=dict(reason='axis_runner_battle_finished_early:step=11:remaining=None',
            executed=11, total=19),
        cleanup=dict(attempted=True, page='AXPage_result', battle_ended=True),
        axis=dict(total=19, executed=[dict(index=i) for i in range(11)]),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=False), outcome='complete')
    assert module._axis_early_end_clean(report) is True
    text = gui_contract.result_text(report)
    assert '战斗在轴走完前结束' in text and '未等到 01 秒' in text
    assert '停留在结果页' in text and '无需人工处理' in text
    assert ('已读取结果页：战斗结束（未显示胜利），伤害合计 100，获得分数 200，'
            '伤害比例 1.00%') in text
    assert '未能读到 01 秒的伤害合计' not in text
    assert '返回列表' not in text and '训练场列表' not in text


@pytest.mark.parametrize('mode', ['pause_01', 'result'])
def test_axis_early_end_uses_result_page_fields_like_result_mode(mode):
    """Real 2026-12-27 16/18-step run: show RESULT damage instead of missing 01 damage."""
    result = dict(outcome='complete', supported_chain_complete=False, error=None,
        battle_start='player_observed', end_mode=mode,
        early_end=dict(reason='axis_runner_battle_finished_early:step=16:remaining=None',
            step=16, executed=16, total=18),
        cleanup=dict(attempted=True, page='AXPage_result', battle_ended=True),
        axis=dict(total=18, executed=[dict(index=index) for index in range(16)]),
        result_page=dict(page='result', title='WIN!', victory=True, damage=353894147,
            score=None, ratio=None, unconfirmed=['score', 'ratio']),
        returned_to_list=False)
    text = gui_contract.result_text(axis_report(result))
    assert '战斗在轴走完前结束' in text
    assert ('已读取结果页：胜利，伤害合计 353894147，未确认：获得分数、伤害比例') in text
    assert '未点击“下一步”' in text and '停留在结果页' in text and '无需人工处理' in text
    assert '未能读到 01 秒的伤害合计' not in text


def test_axis_pause_01_fallback_summary_reports_the_result_page():
    """The battle ended during the 01-second wait: the result page is the fallback end."""
    report = axis_report(dict(outcome='complete', supported_chain_complete=True, error=None,
        battle_start='sent', cleanup=None, end_mode='pause_01',
        axis=dict(total=2, executed=[dict(index=0), dict(index=1)], ticks=8),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=False))
    text = gui_contract.result_text(report)
    assert '已按结束设置“01暂停”结束' in text
    assert '战斗没有等到 01 秒' in text and '未点击“下一步”' in text
    assert ('已读取结果页：战斗结束（未显示胜利），伤害合计 100，获得分数 200，'
            '伤害比例 1.00%') in text
    assert '返回列表' not in text and '已停止' not in text


@pytest.mark.parametrize('battle_start,fragment', [
    ('sent', '战斗可能仍在运行'),
    ('unknown', '开战是否发出无法确认'),
    ('not_sent', '本次未发出开战')])
def test_axis_failure_summary_reports_battle_start_state(battle_start, fragment):
    report = axis_report(dict(outcome='stopped', error='axis_runner_resume_unverified',
                              battle_start=battle_start, cleanup=None), outcome='stopped')
    assert fragment in gui_contract.result_text(report)


@pytest.mark.parametrize('cleanup,fragment,forbidden', [
    (dict(attempted=True, page='AXPage_training_list'), '已确认游戏返回训练场列表。', '未能返回'),
    (dict(attempted=True, page='AXPage_battle'), '未能返回训练场列表，游戏仍停留在战斗页', '已确认游戏返回'),
    (dict(attempted=True, page=None), '未能确认游戏是否已返回训练场列表', '已确认游戏返回')])
def test_axis_failure_summary_describes_cleanup_page(cleanup, fragment, forbidden):
    report = axis_report(dict(outcome='stopped', error='axis_runner_resume_unverified',
                              battle_start='sent', cleanup=cleanup), outcome='stopped')
    text = gui_contract.result_text(report)
    assert fragment in text and forbidden not in text


def test_axis_failure_summary_never_invents_cleanup_evidence():
    report = axis_report(dict(outcome='stopped', error='axis_runner_page_timeout',
                              battle_start='not_sent', cleanup=None), outcome='stopped')
    text = gui_contract.result_text(report)
    assert '训练场列表' not in text and '已停止' in text


def test_axis_unknown_failure_keeps_raw_diagnostic_and_no_success_claim():
    report = axis_report(dict(outcome='stopped', error='axis_runner_new_unmapped_failure',
                              battle_start='sent', cleanup=None), outcome='stopped')
    text = gui_contract.result_text(report)
    assert '已停止' in text and 'axis_runner_new_unmapped_failure' in text
    assert '不要直接重跑' in text and '完成' not in text


def test_axis_character_error_is_used_when_no_business_error_is_set():
    report = axis_report(dict(outcome='stopped', error=None,
                              character_error='axis_runner_formation_ambiguous',
                              battle_start='not_sent', cleanup=None), outcome='stopped')
    assert '编队无法核对' in gui_contract.result_text(report)


# ---- player log ------------------------------------------------------------

def test_player_log_accepts_the_axis_function(tmp_path, monkeypatch):
    rows = []
    monkeypatch.setattr(player_log, '_state', None)
    try:
        player_log.configure(tmp_path, 'a' * 32, 'axis', rows.append)
        player_log.text('打轴器开始')
        player_log.flush()
    finally:
        player_log.close()
    assert rows and rows[0]['function'] == 'axis'
    with pytest.raises(ValueError, match='identity'):
        player_log.configure(tmp_path, 'a' * 32, 'other')


# ---- 返时刀 summary ---------------------------------------------------------

def return_axis_result(**changes):
    result = dict(outcome='complete', supported_chain_complete=True, error=None,
        battle_start='player_observed', cleanup=None, start_scene='clan_formal',
        start_page='AXPage_formation', battle_seconds=70, offset=20, source_total=5,
        skipped_steps=2,
        axis=dict(battle_seconds=70, offset=20, source_total=5, skipped_steps=2, total=3,
            executed=[dict(index=0), dict(index=1), dict(index=2)], ticks=12,
            skipped=[dict(index=3), dict(index=4)]),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        return_page='AXPage_clan_lobby', returned_to_list=False)
    result.update(changes)
    return axis_report(result)


def test_axis_return_mode_success_summary_shows_original_and_actual_counts():
    report = return_axis_result()
    text = gui_contract.result_text(report)
    lines = text.split('\n')
    assert len(lines) == 2
    assert lines[0] == ('打轴器：返时刀本次战斗 70 秒（整体前移 20 秒）：战斗内已按轴执行 3/3 步'
        '（原轴 5 步，本场跳过 2 步；含 UB 释放确认、AUTO／SET 切换与跳秒行）。')
    assert lines[1].startswith('打轴器：已按结束设置“全流程”结束：')
    assert '已点击“下一步”并确认返回会战页面。' in lines[1]
    assert '已停止' not in text
    # The standard run keeps the old wording exactly.
    standard = axis_report(dict(outcome='complete', supported_chain_complete=True,
        error=None, battle_start='sent', cleanup=None,
        axis=dict(battle_seconds=90, offset=0, source_total=3, skipped_steps=0, total=3,
            executed=[dict(index=0), dict(index=1)], ticks=12),
        result_page=dict(page='result', title='RESULT', victory=None, damage=100, score=200,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=True))
    assert gui_contract.result_text(standard).split('\n')[0] == (
        '打轴器：战斗内已按轴执行 2/3 步（含 UB 释放确认、AUTO／SET 切换与跳秒行）。')


def test_explicit_130_return_mode_summary_uses_return_wording():
    report = return_axis_result(battle_seconds=90, offset=0, source_total=3,
        skipped_steps=0, return_mode=True,
        axis=dict(battle_seconds=90, offset=0, source_total=3, skipped_steps=0,
            return_mode=True, total=3,
            executed=[dict(index=0), dict(index=1), dict(index=2)], ticks=12,
            skipped=[]))
    text = gui_contract.result_text(report)
    lines = text.split('\n')
    assert len(lines) == 2
    assert lines[0] == ('打轴器：返时刀本次战斗 90 秒（整体前移 0 秒）：战斗内已按轴执行 3/3 步'
        '（原轴 3 步，本场跳过 0 步；含 UB 释放确认、AUTO／SET 切换与跳秒行）。')
    assert '已停止' not in text


@pytest.mark.parametrize('reason,fragment', [
    ('axis_runner_battle_seconds_start_page_invalid:boss_detail', '必须从队伍编组页开始'),
    ('axis_runner_battle_seconds_invalid:70', '只有公会战正式战与模拟战可以填写'),
    ('axis_runner_battle_seconds_invalid:91', '训练模式固定 90 秒'),
    ('axis_runner_no_executable_steps:70', '没有任何可执行的步骤'),
    ('axis_runner_no_executable_steps:6', '没有任何可执行的步骤')])
def test_axis_return_time_failures_map_to_actionable_player_words(reason, fragment):
    report = axis_report(dict(outcome='stopped', supported_chain_complete=False,
        error=reason, battle_start='not_sent', cleanup=None), outcome='stopped')
    text = gui_contract.result_text(report)
    assert text.startswith('打轴器：已停止。')
    assert fragment in text and '本次未发出开战' in text
    assert reason not in text
    if reason.startswith('axis_runner_battle_seconds_invalid'):
        assert '只有公会战正式战可以填写' not in text
        assert '只有公会战正式战与模拟战可以填写' in text


def test_axis_simulation_return_mode_summary_uses_return_wording():
    report = return_axis_result(start_scene='clan_simulation')
    text = gui_contract.result_text(report)
    lines = text.split('\n')
    assert len(lines) == 2
    assert lines[0] == ('打轴器：返时刀本次战斗 70 秒（整体前移 20 秒）：战斗内已按轴执行 3/3 步'
        '（原轴 5 步，本场跳过 2 步；含 UB 释放确认、AUTO／SET 切换与跳秒行）。')
    assert '已停止' not in text


def test_axis_return_mode_stopped_summary_names_the_executed_shares_and_skips():
    report = return_axis_result(outcome='stopped', supported_chain_complete=False,
        error='axis_runner_resume_unverified', battle_start='player_observed',
        axis=dict(battle_seconds=70, offset=20, source_total=5, skipped_steps=2, total=3,
            executed=[dict(index=0), dict(index=1)], ticks=9),
        returned_to_list=False)
    text = gui_contract.result_text(report)
    assert text.startswith('打轴器：已停止。')
    assert '本次未发出开战' not in text
    assert ('战斗内已按轴执行 2/3 步后停止。（返时刀本次战斗 70 秒，整体前移 20 秒；'
        '原轴 5 步，本场跳过 2 步。）') in text
