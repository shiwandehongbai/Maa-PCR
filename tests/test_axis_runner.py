"""Offline axis runner checks: bundled calibration, guarded pipeline, real frames.

These are synthetic/replay checks. They do not prove live training-ground input.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace as NS

import numpy as np
import pytest
import cv2

from pcr_maa import axis_calibration, axis_contract, axis_runner_native as module, native
from pcr_maa.replay import SavedImages

ROOT = Path(__file__).resolve().parents[1]
TEAM = [133101, 106701, 180601, 132001, 118101]
# Reviewed guild-battle simulation frames: the axis runner accepts their boss
# detail page as a start page and confirms the page 下一步 returned to.
CLAN_SAMPLES = ROOT / 'assets/resource/clan-battle-calibrations/cn-bilibili-202610141448/samples'


def document():
    units = TEAM
    return dict(version=2, units=list(units), stars=[5] * 5, battle_speed=2, auto=True,
        set_by_unit={str(units[0]): True, str(units[1]): False, str(units[2]): True,
                     str(units[3]): True, str(units[4]): False},
        axis=[dict(remaining_seconds=71, unit_id=units[2], action='ub', auto=None,
                   set_by_unit={}, delay_ms=None),
              dict(remaining_seconds=32, unit_id=0, action='ub', auto=None,
                   set_by_unit={str(units[0]): True}, delay_ms=200)])


def request_from_document(doc, *, end_mode='full', start_page='boss_detail', start_scene='auto'):
    names = {str(unit): '角色' + str(unit) for unit in doc['units']}
    request = dict(version=1, kind='axis_runner',
        units=[dict(unit_id=unit, name=names[str(unit)]) for unit in doc['units']],
        stars=list(doc['stars']), battle_speed=doc['battle_speed'], auto=doc['auto'],
        set_by_unit=dict(doc['set_by_unit']),
        axis=[dict(remaining_seconds=step['remaining_seconds'], unit_id=step['unit_id'],
                   name=axis_contract.DELAY_NAME if step['unit_id'] == axis_contract.DELAY_UNIT_ID
                   else names.get(str(step['unit_id']), '未知角色'),
                   action=step['action'], auto=step['auto'],
                   set_by_unit=dict(step['set_by_unit']), delay_ms=step['delay_ms'])
              for step in doc['axis']],
        confirmed_for=axis_contract.fingerprint(doc), adapter='axis_runner_v1',
        execution_available=True, end_mode=end_mode, start_page=start_page,
        start_scene=start_scene)
    return axis_contract.validate_request(request)


@pytest.fixture(scope='module')
def calibration():
    return axis_calibration.load_calibration()


@pytest.fixture
def axis_request():
    return request_from_document(document())


@pytest.fixture(scope='module')
def resource():
    return native.load_resource()


def sample(calibration, page, name):
    for entry in calibration['samples']:
        if entry['page'] == page and entry['path'].endswith('/' + name):
            return native.read_image(ROOT / entry['path'])
    raise AssertionError('sample missing: ' + page + '/' + name)


def tasker_for(resource, images):
    controller = SavedImages(images)
    tasker = native.bind(resource, controller)
    return tasker, controller


class FrameContext:
    def __init__(self, hits=(), boxes=None, words=None):
        self.tasker = NS(stopping=False)
        self.hits = set(hits)
        self.boxes = boxes or {}
        self.words = words or {}

    def run_recognition(self, name, image):
        if name in self.boxes:
            return NS(hit=True, box=self.boxes[name], raw_detail={})
        if name in self.hits:
            return NS(hit=True, box=[0, 0, 1, 1], raw_detail={})
        if name in self.words:
            word = dict(text=self.words[name], score=.99, box=[10, 10, 20, 20])
            return NS(hit=True, box=word['box'], raw_detail=dict(filtered=[word], best=word))
        return NS(hit=False, box=None, raw_detail={})

    def get_node_data(self, name):
        return None


def argv(params, image):
    return NS(custom_recognition_param=json.dumps(params), image=image)


# --------------------------------------------------------------------------
# contract and document helpers used by the request fixture
# --------------------------------------------------------------------------
def test_request_fixture_recomputes_confirmation():
    doc = document()
    req = request_from_document(doc)
    assert req['confirmed_for'] == axis_contract.fingerprint(doc)
    assert req['end_mode'] == 'full'
    assert req['start_page'] == 'boss_detail' and req['start_scene'] == 'auto'
    assert axis_contract.slots_of(req) == list(reversed(TEAM))
    assert axis_contract.units_of(req) == TEAM


def test_request_summary_carries_the_end_mode(axis_request):
    from pcr_maa.axis_runner import request_summary
    assert request_summary(axis_request)['end_mode'] == 'full'
    for mode in axis_contract.END_MODES:
        summary = request_summary(request_from_document(document(), end_mode=mode))
        assert summary['end_mode'] == mode
        assert summary['confirmed_for'] == axis_request['confirmed_for']


def test_request_summary_carries_the_start_settings(axis_request):
    from pcr_maa.axis_runner import request_summary
    summary = request_summary(axis_request)
    assert summary['start_page'] == 'boss_detail' and summary['start_scene'] == 'auto'
    for page in axis_contract.START_PAGES:
        for scene in axis_contract.START_SCENES:
            value = request_summary(request_from_document(document(), start_page=page,
                start_scene=scene))
            assert value['start_page'] == page and value['start_scene'] == scene
            assert value['confirmed_for'] == axis_request['confirmed_for']


def test_run_owned_announces_the_configured_start_page(tmp_path, calibration, monkeypatch):
    from pcr_maa import axis_runner as owned
    from pcr_maa import axis_runner_native
    messages = []
    monkeypatch.setattr(owned, 'load_calibration', lambda: calibration)
    monkeypatch.setattr(owned.player_log, 'text', lambda message: messages.append(message))

    class Runner:
        def __init__(self, tasker, directory, request, calibration):
            self.request = request

        def run_startup(self):
            return dict(outcome='stopped', supported_chain_complete=False,
                error='axis_runner_start_page_invalid:AXPage_home', battle_start='not_sent',
                cleanup=None)

    monkeypatch.setattr(axis_runner_native, 'NativeAxisRunner', Runner)
    for page, fragment in (('boss_detail', '正在核对魔物详情页'),
                           ('formation', '正在核对队伍编组页')):
        messages.clear()
        request = request_from_document(document(), start_page=page)
        report = owned.run_owned(object(), request, tmp_path / page)
        assert messages == ['打轴器：' + fragment + '。']
        assert report['outcome'] == 'stopped'
        assert report['request']['start_page'] == page
        assert report['request']['start_scene'] == 'auto'
    # A non-executable speed is still refused before the page check.
    four = document()
    four['battle_speed'] = 4
    messages.clear()
    owned.run_owned(object(), request_from_document(four, start_page='formation'),
        tmp_path / 'four')
    assert messages == ['打轴器：战斗内执行只支持 1 倍速或 2 倍速，本次未开始。']


def fake_startup_runner(monkeypatch, calibration, startup_result):
    """Replace the native runner behind run_owned with a scripted startup result."""
    from pcr_maa import axis_runner as owned
    from pcr_maa import axis_runner_native

    monkeypatch.setattr(owned, 'load_calibration', lambda: calibration)
    monkeypatch.setattr(owned.player_log, 'text', lambda message: None)

    class Runner:
        def __init__(self, tasker, directory, request, calibration):
            self.request = request

        def run_startup(self):
            return dict(startup_result)

    monkeypatch.setattr(axis_runner_native, 'NativeAxisRunner', Runner)


def test_run_owned_reports_the_end_mode_of_a_pause_01_run(tmp_path, calibration, monkeypatch):
    from pcr_maa import axis_runner as owned
    request = request_from_document(document(), end_mode='pause_01')
    fake_startup_runner(monkeypatch, calibration, dict(outcome='complete',
        supported_chain_complete=True, battle_start='sent', error=None, early_end=None,
        cleanup=None, result_page=None, returned_to_list=False,
        pause=dict(remaining_seconds=1, damage=9, paused=True), end_mode='pause_01'))
    report = owned.run_owned(object(), request, tmp_path)
    assert report['outcome'] == 'complete' and report['supported_chain_complete'] is True
    assert report['steps'][0]['result']['end_mode'] == 'pause_01'
    assert report['steps'][0]['result']['pause']['damage'] == 9
    # Axis-owned report skeleton: the run is identified by kind/run_id and does
    # not borrow the daily chain's selection/completion fields.
    assert report['kind'] == 'axis_runner' and report['run_id'] == tmp_path.name
    assert 'daily_complete' not in report and 'selected_modules' not in report
    assert 'rewards_final' not in report
    saved = json.loads((tmp_path / 'report.json').read_text(encoding='utf-8'))
    assert saved['request']['end_mode'] == 'pause_01'
    assert saved['kind'] == 'axis_runner' and saved['run_id'] == tmp_path.name


def test_run_owned_does_not_need_the_daily_chain_to_write_its_report(tmp_path, calibration,
        monkeypatch):
    from pcr_maa import axis_runner as owned, supported_daily
    request = request_from_document(document())
    fake_startup_runner(monkeypatch, calibration, dict(outcome='stopped',
        supported_chain_complete=False, battle_start='not_sent',
        error='axis_runner_start_page_invalid:AXPage_home', cleanup=None))
    monkeypatch.setattr(supported_daily, '_atomic_json',
                        lambda *args, **kwargs: pytest.fail('axis must not use the daily writer'))
    report = owned.run_owned(object(), request, tmp_path)
    assert report['outcome'] == 'stopped' and report['kind'] == 'axis_runner'
    assert json.loads((tmp_path / 'report.json').read_text(encoding='utf-8')) == report


def test_run_owned_counts_a_result_mode_early_end_as_a_clean_finish(tmp_path, calibration,
        monkeypatch):
    from pcr_maa import agent_entry
    from pcr_maa import axis_runner as owned
    request = request_from_document(document(), end_mode='result')
    fake_startup_runner(monkeypatch, calibration, dict(outcome='complete',
        supported_chain_complete=False, battle_start='sent', error=None,
        early_end=dict(reason='axis_runner_battle_finished_early:step=2:remaining=40',
            executed=2, total=9),
        cleanup=dict(attempted=True, page='AXPage_result', battle_ended=True),
        result_page=dict(page='result', title='RESULT', victory=None, damage=1, score=2,
            ratio='1.00%', unconfirmed=[]),
        returned_to_list=False, end_mode='result'))
    report = owned.run_owned(object(), request, tmp_path)
    assert report['outcome'] == 'complete' and report['supported_chain_complete'] is False
    assert report['steps'][0]['result']['early_end']['reason'].startswith(
        'axis_runner_battle_finished_early')
    # The Agent entry still treats this early end as a success with no manual work.
    assert agent_entry._axis_early_end_clean(report) is True


# --------------------------------------------------------------------------
# bundled calibration
# --------------------------------------------------------------------------
def test_bundled_calibration_loads_reviewed_frames(calibration):
    assert calibration['calibration_id'] == 'cn-bilibili-axis-training-20261121'
    assert calibration['frame_size'] == [1280, 720]
    pages = {entry['page'] for entry in calibration['samples']}
    assert {'boss_detail', 'formation', 'battle', 'paused', 'abandon', 'training_list',
            'character_detail', 'result'} <= pages
    # Stage 2: a widened clock ROI plus the TP-gauge UB indicator and result page.
    assert calibration['pages']['battle']['fields']['remaining_seconds'] == [1068, 14, 70, 40]
    assert len(calibration['pages']['battle']['ub']['tp_bars']) == 5
    assert len(calibration['pages']['battle']['ub']['targets']) == 5
    assert calibration['pages']['result']['next_step'] == [1077, 653, 1, 1]
    # The rightmost empty slot matches the shared empty template at ~0.83 on
    # the axis page, so the calibrated threshold is below that (2026-11-29 clear
    # readback stop) while occupied slots stay below ~0.17.
    assert calibration['formation']['empty']['threshold'] == 0.75


def test_character_swipes_use_a_gutter_column_and_a_fast_step(calibration):
    """2026-11-28/29 live stops: momentum skipped a row, a slow card press opened
    角色详情, and the first speed pass was too slow.

    The avatar template keeps only the central 59 px band of a 128 px box, so an
    avatar stays *recognizable* for (342 - 59) = 283 px of list travel. One scan
    step must stay inside that matchable window or a row could jump from below the
    scan area to above it between two frames and never be seen. The on-device
    probe (2026-11-29 01:12) measured the game scrolling ~1.19x the drag (225 px ->
    267, 230 px -> 273, 85 px nudge -> 101), so a 228 px slow drag steps ~273 px:
    almost two avatar rows and still inside the matchable window. The swipe column
    is the gutter between two avatar columns: a slow drag that starts on a card is
    taken as a long press (角色详情), and the blank strip left of the grid does not
    scroll at all. A clipped avatar is recovered with a 85 px nudge.
    """
    formation = calibration['formation']
    candidate = formation['candidates'][0]
    matchable = candidate[3] - (axis_calibration.CHARACTER_BAND[1] - axis_calibration.CHARACTER_BAND[0])
    assert matchable == 283
    assert max(module.CHARACTER_BOX_SIZES) == axis_calibration.MAX_CHARACTER_BOX
    cell = candidate[2] // 8
    assert cell == 140
    assert formation['row_height'] == 147 and formation['nudge'] == 85
    for name in ('characters_top', 'characters_next'):
        action = calibration['actions'][name]
        assert set(action) == {'page', 'begin', 'distance', 'duration', 'post_delay'}, name
        column = action['begin'][0]
        assert column == 214, name
        offset = (column - candidate[0]) % cell
        assert axis_calibration.MAX_CHARACTER_BOX <= offset < cell, name
        step = action['distance'] * axis_calibration.SCROLL_FACTOR[0] // axis_calibration.SCROLL_FACTOR[1]
        assert action['distance'] == 228 and 256 <= step <= matchable, name
        assert action['duration'] == 700 and action['post_delay'] == 250, name
        direction = 1 if name == 'characters_top' else -1
        for delta, limit in ((action['distance'], 720), (formation['nudge'], 720)):
            end_y = action['begin'][1] + direction * delta
            assert 0 <= end_y < limit, name


def test_calibration_schema_rejects_tampering(calibration, tmp_path):
    value = deepcopy(calibration)
    axis_calibration._validate(value, native.ROOT)  # baseline accepted
    mutations = {
        'profile_keys': lambda data: data.update(extra=True),
        'page_missing': lambda data: data['pages'].pop('battle'),
        'roi_outside': lambda data: data['pages']['boss_detail']['labels'][0].update(roi=[1200, 700, 200, 100]),
        'expected_unbounded': lambda data: data['pages']['formation']['labels'][0].update(expected='队伍编组'),
        'template_missing': lambda data: data['formation']['bottom'].update(template='missing.png'),
        'sample_digest': lambda data: data['samples'][0].update(sha256='0' * 64),
        'control_target': lambda data: data['pages']['paused']['controls'].update(auto=[0, 0, 0, 6]),
        'scroll_page': lambda data: data['actions']['characters_next'].update(page='battle'),
        'scroll_end': lambda data: data['actions']['characters_next'].update(end=[214, 320, 1, 1]),
        'scroll_column': lambda data: data['actions']['characters_next']['begin'].__setitem__(0, 1100),
        'scroll_column_outside': lambda data: data['actions']['characters_next']['begin'].__setitem__(0, 64),
        'scroll_distance': lambda data: data['actions']['characters_next'].update(distance=240),
        'nudge': lambda data: data['formation'].update(nudge=250),
        'scroll_duration': lambda data: data['actions']['characters_next'].update(duration=250),
        'row_height': lambda data: data['formation'].update(row_height=100),
        'row_height_float': lambda data: data['formation'].update(row_height=147.0),
        'team_slots': lambda data: data['pages']['paused']['team_slots'].pop(),
        'ub_bars': lambda data: data['pages']['battle']['ub']['tp_bars'].pop(),
        'ub_thresholds': lambda data: data['pages']['battle']['ub'].update(ready_fraction=.9, idle_fraction=.95),
        'ub_target_outside': lambda data: data['pages']['battle']['ub']['targets'].__setitem__(
            0, [1279, 719, 8, 8]),
        'battle_auto_control': lambda data: data['pages']['battle'].update(controls={}),
        'result_field_missing': lambda data: data['pages']['result']['fields'].pop('ratio'),
        'result_next_outside': lambda data: data['pages']['result'].update(next_step=[1279, 719, 8, 8]),
        'result_page_removed': lambda data: data['pages'].pop('result'),
    }
    for name, change in mutations.items():
        broken = deepcopy(value)
        change(broken)
        with pytest.raises(ValueError):
            axis_calibration._validate(broken, native.ROOT)


def test_calibration_loader_rejects_changed_index(tmp_path):
    root = tmp_path / 'root'
    index = root / axis_calibration.INDEX_PATH
    index.parent.mkdir(parents=True)
    index.write_text('{"version":1,"entries":[]}', encoding='utf-8')
    with pytest.raises(ValueError, match='axis_calibration_file_changed'):
        axis_calibration.load_calibration(root=root)
    index.unlink()
    with pytest.raises(RuntimeError, match='axis_calibration_missing'):
        axis_calibration.load_calibration(root=root)


def test_calibration_reading_a_template_verifies_digest(tmp_path):
    target = tmp_path / 'frame.png'
    target.write_bytes(b'not-a-png')
    with pytest.raises(ValueError, match='axis_calibration_file_changed'):
        axis_calibration._read(tmp_path, 'frame.png', '0' * 64, limit=1024)


# --------------------------------------------------------------------------
# guarded pipeline
# --------------------------------------------------------------------------
def test_pipeline_keeps_every_input_guarded(calibration):
    nodes = module.build_pipeline(calibration)
    inputs = {name: node for name, node in nodes.items() if node['action'] != 'DoNothing'}
    expected = {'AXChallenge', 'AXCancel', 'AXAbandon', 'AXAbandonConfirm', 'AXDetailConfirm',
        'AXStartBattle', 'AXEditTeam', 'AXOpenMenu', 'AXOpeningAuto', 'AXOpeningSet', 'AXOpeningSpeed',
        'AXOpeningResume', 'AXScrollTop', 'AXScrollNext', 'AXNudgeTopClip', 'AXNudgeBottomClip', 'AXResultNext',
        'AXExtensionSkip'}
    assert set(inputs) == expected
    for name, node in inputs.items():
        if node['action'] in ('Click',):
            assert node.get('max_hit') == 1, name
        if name == 'AXOpenMenu':
            assert node['recognition'] == 'And' and node['target'] == [1204, 31, 6, 6]
        elif name == 'AXResultNext':
            # Only the calibrated result page may press 下一步, at the calibrated point.
            assert node['recognition'] == 'And' and node['all_of'] == ['AXPage_result']
            assert node['target'] == calibration['pages']['result']['next_step']
        elif node['action'] == 'Swipe':
            # Short slow gutter swipes: one matchable step or the small recovery nudge.
            spec = {'AXScrollTop': ('characters_top', 'distance', 1),
                    'AXScrollNext': ('characters_next', 'distance', -1),
                    'AXNudgeTopClip': ('characters_top', 'nudge', 1),
                    'AXNudgeBottomClip': ('characters_next', 'nudge', -1)}[name]
            action_name, key, direction = spec
            expected = calibration['actions'][action_name]['distance'] if key == 'distance' \
                else calibration['formation']['nudge']
            assert node['recognition'] == 'Custom' and node['duration'] == 700
            assert node.get('end_hold', 0) == 0
            begin, end = node['begin'], node['end']
            assert begin[0] == end[0] and end[1] - begin[1] == direction * expected
            for point in (begin, end):
                module._roi(point)
        else:
            assert node['recognition'] == 'Custom' and node['custom_recognition'] == 'AxisCharacters', name
            assert node['target'] is True
    for name in ('AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused',
                 'AXPage_abandon', 'AXPage_training_list', 'AXPage_character_detail', 'AXPage_result'):
        if name == 'AXPage_result':
            # The plain training-ground result page has no 获得分数 line, so either
            # calibrated result label may identify the page.
            assert nodes[name]['recognition'] == 'Or' and nodes[name]['any_of']
        else:
            assert nodes[name]['recognition'] == 'And' and nodes[name]['all_of']
    assert all(node['action'] == 'DoNothing' for name, node in nodes.items() if name.startswith('AXLabel_'))
    # Battle reads never send input, and there is no UB tap node at all: the game
    # releases UBs from AUTO/SET, the executor only watches the gauge. The
    # 伤害合计 counter for the 01暂停 ending is read-only too.
    for name in ('AXBattleTick', 'AXResultRead', 'AXBattleDamage'):
        assert nodes[name]['action'] == 'DoNothing'
    assert not {'AXUbFire', 'AXBattleAuto', 'AXBattleWait'} & set(nodes)


def test_pipeline_reads_the_calibrated_damage_counter_read_only(calibration):
    nodes = module.build_pipeline(calibration)
    node = nodes['AXBattleDamage']
    assert node['recognition'] == 'OCR' and node['action'] == 'DoNothing'
    assert node['roi'] == calibration['pages']['battle']['fields']['damage'] == [10, 42, 220, 50]
    assert node['expected'] == module.DAMAGE_PATTERN == r'^\d{1,12}$'
    assert node['threshold'] == .9 and node['next'] == []


def test_pipeline_accepts_both_boss_detail_variants(calibration):
    import re
    nodes = module.build_pipeline(calibration)
    # Title + 挑战 button identifies the boss detail page on both variants.
    assert nodes['AXPage_boss_detail']['all_of'] == ['AXLabel_boss_detail_0',
        'AXActionLabel_challenge']
    start = nodes['AXActionLabel_start']['expected']
    assert re.fullmatch(start, '战斗开始') and re.fullmatch(start, '模拟战开始')
    assert re.fullmatch(start, '开始模拟战')
    # Only the simulation texts pass the clan-formation safety gate.
    simulation = nodes['AXSimulationStart']['expected']
    assert re.fullmatch(simulation, '模拟战开始') and re.fullmatch(simulation, '开始模拟战')
    assert re.fullmatch(simulation, '战斗开始') is None
    # The formation warning is drawn with a leading red mark; both reads pass.
    marker = nodes['AXSimulationMarker']
    assert re.fullmatch(marker['expected'], '！设定为模拟战。')
    assert re.fullmatch(marker['expected'], '设定为模拟战。')
    assert marker['roi'][0] <= 788 and marker['roi'][2] >= 155


def test_parse_clock_accepts_only_hud_seconds():
    assert module.parse_clock('1:30') == 90
    assert module.parse_clock('0:05') == 5
    assert module.parse_clock('1：28') == 88
    for text in ('90', '1:3', '2:00', '', None, 90, True):
        with pytest.raises(RuntimeError, match='clock_unknown'):
            module.parse_clock(text)


# --------------------------------------------------------------------------
# real saved frames
# --------------------------------------------------------------------------
def test_real_frames_match_their_pages(resource, calibration):
    tasker, _ = tasker_for(resource, [[sample(calibration, 'boss_detail', 'boss-detail.png')]])
    tasker.resource.override_pipeline(module.build_pipeline(calibration))
    try:
        assert native.run(tasker, 'AXPage_boss_detail')['native_ok'] is True
        assert native.run(tasker, 'AXPage_formation')['native_ok'] is False
    finally:
        tasker.post_stop().wait()


def test_formation_read_sees_known_and_unknown_slots(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'formation', 'formation.png')
    detail = characters.read_formation(FrameContext(hits={'AXPage_formation'}), image)
    # The sampled page holds one member outside the request team.
    assert detail['member_count'] == 1 and detail['unknown_count'] == 1
    assert detail['unit_ids'] == [None] * 5


def test_formation_read_counts_the_empty_rightmost_slot_as_empty(calibration, axis_request):
    """2026-11-29 01:22 live stop: a cleared team read back as one member.

    The rightmost empty slot matches the shared empty-slot template at 0.8306 on
    the axis page (the leftmost slots match at ~0.9337), below the old 0.85
    default, while an occupied slot stays below ~0.17. The false occupancy made the
    clear loop keep clicking an empty slot and then stop with "编队修改后人数读回
    不符（期望 0 人，读到 1 人）" although the team was visibly empty. The saved
    frame from that run is the regression fixture.
    """
    characters = module.AxisCharacters(axis_request, calibration)
    image = native.read_image(ROOT / 'tests/data/axis-empty-team-20261129.png')
    detail = characters.read_formation(FrameContext(hits={'AXPage_formation'}), image)
    assert detail['member_count'] == 0 and detail['unknown_count'] == 0
    assert detail['unit_ids'] == [None] * 5


def test_formation_read_verifies_five_unit_order(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'formation', 'formation-five.png')
    detail = characters.read_formation(FrameContext(hits={'AXPage_formation'}), image)
    assert detail['member_count'] == 5 and detail['unknown_count'] == 0
    assert detail['unit_ids'] == axis_contract.slots_of(axis_request)
    characters.require_slots(detail, page='formation')


def test_edit_click_allows_a_few_pixels_of_settle_clip(calibration, axis_request, monkeypatch):
    """2026-11-29 01:39 live stop: the ⑤ add was refused for a 3 px clip.

    The scan frame matched the avatar with its box top at y=154 (inside the
    153..495 candidate ROI); the click frame half a second later showed the same
    card at y=150 after the list settled 4 px. The old whole-box rule returned
    None, so the AXEditTeam node retried three times, failed without sending the
    click, and the run stopped with "Native input outcome unknown". Only the click
    centre has to be on the card.
    """
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'formation', 'formation.png')
    roi = calibration['formation']['candidates'][0]
    box = [roi[0] + 100, roi[1] - 3, 126, 126]
    monkeypatch.setattr(characters, 'match', lambda frame, uid, area: dict(
        unit_id=uid, score=.94, box=list(box))
        if uid == UNITS[0] and list(area) == list(roi) else None)
    hit = characters.analyze(FrameContext(hits={'AXPage_formation'}),
        argv(dict(mode='edit', action='add', unit_id=UNITS[0]), image))
    assert hit is not None
    assert hit.box == [box[0] + box[2] // 2, box[1] + box[3] // 2, 1, 1]


def test_edit_click_refuses_a_target_whose_centre_is_outside_the_scan_area(
        calibration, axis_request, monkeypatch):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'formation', 'formation.png')
    roi = calibration['formation']['candidates'][0]
    box = [roi[0] + 100, roi[1] - 90, 126, 126]
    monkeypatch.setattr(characters, 'match', lambda frame, uid, area: dict(
        unit_id=uid, score=.94, box=list(box))
        if uid == UNITS[0] and list(area) == list(roi) else None)
    assert characters.analyze(FrameContext(hits={'AXPage_formation'}),
        argv(dict(mode='edit', action='add', unit_id=UNITS[0]), image)) is None


def test_choose_returns_unknown_instead_of_raising(calibration, tmp_path):
    """Page classification is tolerated: a late/missed read is AXUnknown, not fatal."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)

    def run(node, *, click=False, record=True, tolerate_failure=False):
        raise RuntimeError('Borrowed Context stopped or blocked')

    runner.run = run
    assert runner.choose(['AXPage_paused']) == 'AXUnknown'


def test_paused_read_reports_exact_opening_state(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    context = FrameContext(hits={'AXPage_paused', 'AXPausedSpeed2'})
    before = characters.read_paused(context, sample(calibration, 'paused', 'paused-before.png'))
    assert before['unit_ids'] == axis_contract.slots_of(axis_request)
    assert before['sets'] == [False] * 5
    assert before['auto'] is True and before['battle_speed'] == 2
    after = characters.read_paused(FrameContext(hits={'AXPage_paused', 'AXPausedSpeed2'}),
        sample(calibration, 'paused', 'paused-after.png'))
    assert after['sets'] == [False, True, True, False, True]
    assert after['auto'] is True and after['battle_speed'] == 2


def test_battle_read_verifies_resumed_state(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    context = FrameContext(hits={'AXPage_battle'}, words={'AXBattleClock': '1:23'})
    state = characters.read_battle(context, sample(calibration, 'battle', 'battle-five.png'))
    assert state['unit_ids'] == axis_contract.slots_of(axis_request)
    assert state['sets'] == [False, True, True, False, True]
    assert state['auto'] is True and state['paused'] is False
    assert state['remaining_seconds'] == 83


def test_battle_read_reports_the_measured_order_for_a_swapped_formation(calibration,
        axis_request):
    """A formation whose slot order differs from the saved axis is not a mismatch.

    The saved slots only describe how the axis was recorded; the battle-time gauge
    mapping has to come from the measured HUD order, otherwise the run would fail
    after the battle has already started (review issue 5).
    """
    doc = document()
    units = list(doc['units'])
    units[0], units[4] = units[4], units[0]
    doc['units'] = units
    doc['set_by_unit'] = {str(unit): document()['set_by_unit'][str(unit)] for unit in units}
    swapped = request_from_document(doc)
    assert axis_contract.slots_of(swapped) != axis_contract.slots_of(axis_request)
    assert set(axis_contract.slots_of(swapped)) == set(axis_contract.slots_of(axis_request))
    characters = module.AxisCharacters(swapped, calibration)
    context = FrameContext(hits={'AXPage_battle'}, words={'AXBattleClock': '1:23'})
    state = characters.read_battle(context, sample(calibration, 'battle', 'battle-five.png'))
    assert state['unit_ids'] == axis_contract.slots_of(axis_request)
    assert state['unit_ids'] != axis_contract.slots_of(swapped)


def test_opening_control_requires_expected_state(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'paused', 'paused-before.png')
    context = FrameContext(hits={'AXPage_paused', 'AXPausedSpeed2'})
    mismatch = characters.analyze(context, argv(dict(mode='opening_read', auto=False), image))
    assert mismatch is None
    hit = characters.analyze(context, argv(dict(mode='opening_read'), image))
    assert hit is not None and hit.detail['auto'] is True
    # A SET toggle is only offered for a slot whose measured value is `previous`.
    toggle = characters.analyze(context, argv(dict(mode='opening_set', slot=1, previous=False,
        desired=True), image))
    assert toggle is not None and toggle.box[0] == 403 + 116 * 1
    wrong = characters.analyze(context, argv(dict(mode='opening_set', slot=1, previous=True,
        desired=False), image))
    assert wrong is None
    auto = characters.analyze(context, argv(dict(mode='opening_auto', previous=True, desired=False), image))
    assert auto is not None and auto.box[:2] == [634, 473]


def test_action_mode_clicks_the_calibrated_label(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'boss_detail', 'boss-detail.png')
    context = FrameContext(hits={'AXPage_boss_detail'},
        boxes={'AXActionLabel_challenge': [1080, 600, 60, 30]})
    hit = characters.analyze(context, argv(dict(mode='action', action_name='challenge'), image))
    assert hit is not None and hit.box == [1110, 615, 1, 1]
    wrong = characters.analyze(FrameContext(hits={'AXPage_boss_detail'}),
        argv(dict(mode='action', action_name='challenge'), image))
    assert wrong is None


def test_recognition_rejects_wrong_frame_size(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    assert characters.analyze(FrameContext(hits={'AXPage_formation'}),
        argv(dict(mode='read'), np.zeros((720, 720, 3), np.uint8))) is None
    assert characters.last_error is None or type(characters.last_error) is str


# --------------------------------------------------------------------------
# stage 2: battle tick and result page recognition on real saved frames
# --------------------------------------------------------------------------
@pytest.fixture(scope='module')
def maa_axis(resource, calibration):
    """The registered custom recognition on the real Maa saved-frame path."""
    characters = module.AxisCharacters(request_from_document(document()), calibration)
    assert resource.register_custom_recognition('AxisCharacters', characters)
    try:
        resource.override_pipeline(module.build_pipeline(calibration))
        yield resource
    finally:
        resource.unregister_custom_recognition('AxisCharacters')


def node_on(resource, image, node):
    tasker = native.bind(resource, SavedImages([[image]]))
    try:
        return native.run(tasker, node)
    finally:
        tasker.post_stop().wait()


def test_real_clan_simulation_detail_is_an_accepted_start_page(maa_axis, calibration):
    image = native.read_image(CLAN_SAMPLES / 'nav-20261026-boss1-simulation-detail.png')
    assert node_on(maa_axis, image, 'AXPage_boss_detail')['native_ok'] is True
    assert node_on(maa_axis, image, 'AXClanMode')['native_ok'] is True
    # The training-ground detail page is not the guild-battle variant.
    training = sample(calibration, 'boss_detail', 'boss-detail.png')
    assert node_on(maa_axis, training, 'AXPage_boss_detail')['native_ok'] is True
    assert node_on(maa_axis, training, 'AXClanMode')['native_ok'] is False


def test_real_clan_simulation_formation_shows_the_markers(maa_axis):
    image = native.read_image(CLAN_SAMPLES / 'formation.png')
    assert node_on(maa_axis, image, 'AXPage_formation')['native_ok'] is True
    assert node_on(maa_axis, image, 'AXSimulationMarker')['native_ok'] is True
    assert node_on(maa_axis, image, 'AXSimulationStart')['native_ok'] is True
    # The start label accepts the guild-battle 模拟战开始 text in the same ROI.
    assert node_on(maa_axis, image, 'AXActionLabel_start')['native_ok'] is True


def test_real_clan_simulation_result_page_matches_the_result_reader(maa_axis):
    image = native.read_image(CLAN_SAMPLES / 'result.png')
    assert node_on(maa_axis, image, 'AXPage_result')['native_ok'] is True
    detail = module._detail(node_on(maa_axis, image, 'AXResultRead'))
    assert detail['victory'] is True
    assert detail['score'] == 140000000 and detail['ratio'] == '100.00%'


def test_tick_reads_the_calibrated_battle_samples(maa_axis, calibration):
    expected = {
        'battle-start.png': dict(remaining_seconds=83, auto=False, ub_ready=[False] * 5),
        'battle-ub-ready.png': dict(remaining_seconds=62, auto=False,
            ub_ready=[True, True, True, True, False]),
        # The clock freezes and the gold badge hides during a cut-in; the TP
        # gauge stays readable, which is why readiness is calibrated on it.
        'battle-cutin.png': dict(remaining_seconds=59, auto=False, ub_ready=[True] * 5),
        'battle-ub-fired.png': dict(remaining_seconds=70, auto=False, ub_ready=[False] * 5),
        'battle-auto-on.png': dict(remaining_seconds=67, auto=True, ub_ready=[False] * 5),
    }
    for name, want in expected.items():
        detail = module._detail(node_on(maa_axis, sample(calibration, 'battle', name), 'AXBattleTick'))
        assert detail['page'] == 'battle' and detail['result'] is False, name
        assert {key: detail[key] for key in want} == want, name


def test_damage_counter_ocr_reads_the_bundled_battle_frames(maa_axis, calibration):
    """The 伤害合计 ROI reads the live digits on saved battle frames.

    The counter is only sampled once, on the 01-second frame of a 01暂停 run, so
    this pins that the calibrated ROI and OCR pattern read real HUD digits.
    """
    expected = {
        'battle-ub-ready.png': 15119754,
        'battle-cutin.png': 18639256,
        'battle-ub-fired.png': 8652873,
        'battle-auto-on.png': 16372773,
    }
    for name, want in expected.items():
        receipt = node_on(maa_axis, sample(calibration, 'battle', name), 'AXBattleDamage')
        assert receipt['native_ok'] is True, name
        word = module._raw_word(receipt)
        assert module.DAMAGE.fullmatch(word), name
        assert int(word) == want, name


def test_tick_reports_ub_gauge_lengths_for_release_monitoring(maa_axis, calibration):
    ready = module._detail(node_on(maa_axis, sample(calibration, 'battle', 'battle-ub-ready.png'),
        'AXBattleTick'))
    # A ready slot means the gauge is at/above the calibrated full fraction.
    ready_fraction = calibration['pages']['battle']['ub']['ready_fraction']
    # battle-ub-ready has four slots ready and one still filling.
    assert len([value for value in ready['ub_fractions']
        if value is not None and value >= ready_fraction]) == 4
    cutin = module._detail(node_on(maa_axis, sample(calibration, 'battle', 'battle-cutin.png'),
        'AXBattleTick'))
    fired = module._detail(node_on(maa_axis, sample(calibration, 'battle', 'battle-ub-fired.png'),
        'AXBattleTick'))
    # The released slot drops far below the full gauge, which is what the executor
    # compares against the previous reading (GAUGE_RELEASE_DROP).
    assert min(value for value in fired['ub_fractions'] if value is not None) <= .3
    assert max(value for value in cutin['ub_fractions'] if value is not None) >= ready_fraction


def test_tick_reports_the_result_page(maa_axis, calibration):
    detail = module._detail(node_on(maa_axis, sample(calibration, 'result', 'result.png'), 'AXBattleTick'))
    assert detail['page'] == 'result' and detail['result'] is True


def test_tick_reports_an_unknown_page_without_failing_the_node(maa_axis, calibration):
    # A failed nested node blocks the owner-bound facade for the whole run, so the
    # tick reports the unknown page as data and the executor decides.
    receipt = node_on(maa_axis, sample(calibration, 'training_list', 'training-list-return.png'),
        'AXBattleTick')
    assert receipt['native_ok'] is True
    assert module._detail(receipt)['page'] == 'unknown'


def test_local_battle_label_matches_the_calibrated_pages(calibration):
    # The hot tick loop matches the battle HUD label locally instead of one
    # nested native recognition; every calibrated page must agree with it.
    characters = module.AxisCharacters(request_from_document(document()), calibration)
    for entry in calibration['samples']:
        image = native.read_image(ROOT / entry['path'])
        assert characters._battle_page(image) is (entry['page'] == 'battle'), entry['path']


def test_tick_reuses_a_matching_clock_reading(calibration, axis_request):
    class CountingContext(FrameContext):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.recognitions = []

        def run_recognition(self, name, image):
            self.recognitions.append(name)
            return super().run_recognition(name, image)

    characters = module.AxisCharacters(axis_request, calibration)
    same_text = sample(calibration, 'battle', 'battle-start.png')
    # Same rendered countdown (1:23) over a different animated scene.
    same_text_other_scene = sample(calibration, 'battle', 'battle-five.png')
    other_text = sample(calibration, 'battle', 'battle-ub-ready.png')
    context = CountingContext(words={'AXBattleClock': '1:23'})
    first = characters.analyze(context, argv(dict(mode='tick'), same_text))
    assert first is not None and first.detail['remaining_seconds'] == 83
    assert context.recognitions.count('AXBattleClock') == 1
    assert characters.clock_misses == 1 and characters.clock_hits == 0
    # A correlated inner band means the same rendered countdown: no OCR repeat.
    second = characters.analyze(context, argv(dict(mode='tick'), same_text_other_scene))
    assert second is not None and second.detail['remaining_seconds'] == 83
    assert context.recognitions.count('AXBattleClock') == 1
    assert characters.clock_hits == 1
    # A different countdown correlates far below the threshold and is re-read.
    third = characters.analyze(context, argv(dict(mode='tick'), other_text))
    assert third is not None and third.detail['remaining_seconds'] == 83
    assert context.recognitions.count('AXBattleClock') == 2
    assert characters.clock_misses == 2


def test_tick_re_reads_the_clock_fresh_when_a_slot_releases(calibration, axis_request,
        monkeypatch):
    class CountingContext(FrameContext):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.recognitions = []

        def run_recognition(self, name, image):
            self.recognitions.append(name)
            return super().run_recognition(name, image)

    characters = module.AxisCharacters(axis_request, calibration)
    # The cut-in flash and the gauge reset arrive on the same frame; force the
    # cache to look like a hit so only the release path can explain a second OCR.
    monkeypatch.setattr(module, '_clock_correlation', lambda first, second: 1.0)
    context = CountingContext(words={'AXBattleClock': '1:23'})
    cutin = sample(calibration, 'battle', 'battle-cutin.png')
    fired = sample(calibration, 'battle', 'battle-ub-fired.png')
    first = characters.analyze(context, argv(dict(mode='tick'), cutin))
    assert first is not None and first.detail['clock_fresh'] is False
    assert context.recognitions.count('AXBattleClock') == 1
    second = characters.analyze(context, argv(dict(mode='tick'), fired))
    assert second is not None and second.detail['clock_fresh'] is True
    assert second.detail['drop_slot'] is not None
    assert context.recognitions.count('AXBattleClock') == 2
    assert characters.clock_fresh_reads == 1


def test_clock_correlation_separates_countdowns(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    x, y, width, height = characters.clock_read_roi

    def crop(name):
        frame = sample(calibration, 'battle', name)
        return cv2.cvtColor(frame[y:y + height, x:x + width], cv2.COLOR_BGR2GRAY)

    same = module._clock_correlation(crop('battle-start.png'), crop('battle-five.png'))
    other = module._clock_correlation(crop('battle-start.png'), crop('battle-ub-ready.png'))
    assert same >= module.CLOCK_MATCH_NCC
    assert other < module.CLOCK_MATCH_NCC


def test_tick_does_not_cache_an_unreadable_clock(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    frame = sample(calibration, 'battle', 'battle-start.png')
    unreadable = characters.analyze(FrameContext(), argv(dict(mode='tick'), frame))
    assert unreadable is not None and unreadable.detail['remaining_seconds'] is None
    readable = FrameContext(words={'AXBattleClock': '1:23'})
    recovered = characters.analyze(readable, argv(dict(mode='tick'), frame))
    assert recovered is not None and recovered.detail['remaining_seconds'] == 83


def test_result_read_decodes_both_calibrated_result_pages(maa_axis, calibration):
    lost = module._detail(node_on(maa_axis, sample(calibration, 'result', 'result.png'), 'AXResultRead'))
    assert lost['title'] == 'RESULT' and lost['victory'] is None
    assert lost['damage'] == 94985771 and lost['score'] == 427435969
    assert lost['ratio'] == '7.20%' and lost['unconfirmed'] == []
    win = module._detail(node_on(maa_axis, sample(calibration, 'result', 'result-win.png'), 'AXResultRead'))
    assert win['victory'] is True and win['title'].upper().startswith('WIN')
    assert win['damage'] == 70000000 and win['score'] == 210000000 and win['ratio'] == '100.00%'
    assert win['unconfirmed'] == []


def test_result_read_degrades_unconfirmed_fields(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    context = FrameContext(hits={'AXPage_result'}, words={'AXResultDamage': '123456'})
    detail = characters.read_result(context, sample(calibration, 'result', 'result.png'))
    assert detail['damage'] == 123456
    assert detail['title'] is None and detail['victory'] is None and detail['score'] is None
    assert set(detail['unconfirmed']) == {'title', 'score', 'ratio'}


def test_tick_node_only_reads_the_hud(calibration, axis_request):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'battle', 'battle-ub-ready.png')
    context = FrameContext(hits={'AXLabel_battle_0'}, words={'AXBattleClock': '1:02'})
    hit = characters.analyze(context, argv(dict(mode='tick'), image))
    assert hit is not None and hit.box == [0, 0, 1, 1]
    assert hit.detail['remaining_seconds'] == 62
    # A mode that used to tap a card is gone; the executor never requests it.
    assert characters.analyze(context, argv(dict(mode='ub_fire'), image)) is None
    assert characters.analyze(context, argv(dict(mode='battle_auto'), image)) is None


class RecordingFrameContext(FrameContext):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.recognitions = []

    def run_recognition(self, name, image):
        self.recognitions.append(name)
        return super().run_recognition(name, image)


def test_tick_reads_the_damage_counter_only_on_the_01_second(calibration, axis_request, monkeypatch):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'battle', 'battle-ub-ready.png')
    context = RecordingFrameContext(words={'AXBattleDamage': '15119754'})
    monkeypatch.setattr(characters, '_clock_seconds', lambda context, image: 1)
    tick = characters.read_tick(context, image)
    assert tick['page'] == 'battle' and tick['result'] is False
    assert tick['damage'] == 15119754
    assert context.recognitions == ['AXBattleDamage']
    # Above the last second the counter is not on the decision frame at all.
    above = RecordingFrameContext(words={'AXBattleDamage': '15119754'})
    monkeypatch.setattr(characters, '_clock_seconds', lambda context, image: 2)
    tick = characters.read_tick(above, image)
    assert tick['damage'] is None and above.recognitions == []
    # A tick without a readable clock also leaves the counter unread.
    unreadable = RecordingFrameContext(words={'AXBattleDamage': '15119754'})
    monkeypatch.setattr(characters, '_clock_seconds', lambda context, image: None)
    assert characters.read_tick(unreadable, image)['damage'] is None
    assert unreadable.recognitions == []


def test_tick_reports_an_unreadable_damage_counter_as_none(calibration, axis_request, monkeypatch):
    characters = module.AxisCharacters(axis_request, calibration)
    image = sample(calibration, 'battle', 'battle-ub-ready.png')
    monkeypatch.setattr(characters, '_clock_seconds', lambda context, image: 1)
    # A single OCR miss is data: the tick still reads, the damage stays unknown.
    miss = RecordingFrameContext()
    tick = characters.read_tick(miss, image)
    assert tick['page'] == 'battle' and tick['damage'] is None
    assert miss.recognitions == ['AXBattleDamage']
    # A word that is not a plain damage number is never guessed into an int.
    for word in ('1,234', '12万', '1234567890123', 'abc'):
        context = FrameContext(words={'AXBattleDamage': word})
        assert characters._damage_counter(context, image) is None, word


# --------------------------------------------------------------------------
# 结束设置 endings: 01-pause and result-page-only
# --------------------------------------------------------------------------
def test_pause_at_01_waits_for_the_last_second_then_pauses(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    ticks = iter([ready_tick(3), ready_tick(2), ready_tick(1, damage=1234567)])
    polls = []

    def poll():
        tick = next(ticks)
        polls.append(tick)
        return tick

    calls = []
    runner._poll_tick = poll
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: (
        calls.append(('run', node)) or dict(native_ok=True, nodes=[]))
    runner.wait = lambda names, *, seconds=30: calls.append(('wait', names[0])) or 'AXPage_paused'
    pause = runner.pause_at_01()
    assert pause == dict(remaining_seconds=1, damage=1234567, paused=True)
    assert [tick['remaining_seconds'] for tick in polls] == [3, 2, 1]
    # The menu is only clicked after the clock reached 01, then confirmed paused.
    assert calls == [('run', 'AXOpenMenu'), ('wait', 'AXPage_paused')]
    assert any('“01暂停”' in message and '1234567' in message for message in messages)


def test_pause_at_01_retries_one_damage_ocr_miss_read_only(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    ticks = iter([ready_tick(1, damage=None), ready_tick(1, damage=987654)])
    runner._poll_tick = lambda: next(ticks)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(
        native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    assert runner.pause_at_01() == dict(remaining_seconds=1, damage=987654, paused=True)


def test_pause_at_01_pauses_even_when_the_damage_stays_unreadable(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(1)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(
        native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    assert runner.pause_at_01() == dict(remaining_seconds=1, damage=None, paused=True)
    assert any('读不到' in message for message in messages)


def test_pause_at_01_falls_back_when_the_battle_ends_first(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    outcomes = iter([ready_tick(2), module.AxisBattleFinished(dict(result=True))])

    def poll():
        value = next(outcomes)
        if isinstance(value, BaseException):
            raise value
        return value

    runner._poll_tick = poll
    runner.run = lambda *args, **kwargs: pytest.fail('no menu click after the battle ended')
    assert runner.pause_at_01() is None


def test_pause_at_01_does_not_retry_a_menu_click_that_was_sent(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(1, damage=5)
    clicks = []
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: (
        clicks.append(node) or dict(native_ok=True, nodes=[]))
    runner.wait = lambda names, *, seconds=30: (_ for _ in ()).throw(
        RuntimeError('axis_runner_page_timeout:AXPage_paused'))
    with pytest.raises(RuntimeError, match='axis_runner_pause_unverified'):
        runner.pause_at_01()
    # Fail closed: a click whose outcome is unknown is never sent twice.
    assert clicks == ['AXOpenMenu']


def test_pause_at_01_retries_only_an_input_that_was_never_sent(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(1, damage=5)
    attempts = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        attempts.append(node)
        if len(attempts) == 1:
            raise module.native.NativeInputNotSent(dict(native_ok=False, nodes=[]))
        return dict(native_ok=True, nodes=[])

    runner.run = run
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    assert runner.pause_at_01() == dict(remaining_seconds=1, damage=5, paused=True)
    assert attempts == ['AXOpenMenu', 'AXOpenMenu']


def test_pause_at_01_keeps_the_axis_stall_rule(calibration, tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'BATTLE_STALL_SECONDS', -1.0)
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(2)
    runner.run = lambda *args, **kwargs: pytest.fail('a stalled clock must not pause')
    with pytest.raises(RuntimeError, match='axis_runner_axis_stalled:1:2'):
        runner.pause_at_01()


# --------------------------------------------------------------------------
# startup flow orchestration (no device)
# --------------------------------------------------------------------------
class FakeTasker:
    def __init__(self):
        self.resource = NS()
        self.controller = NS(cached_image=None)
        self.stopping = False
        self.inited = True


def runner_for(calibration, axis_request, tmp_path):
    return module.NativeAxisRunner(FakeTasker(), tmp_path, axis_request, calibration)


def startup_prelude_runner(calibration, request, tmp_path):
    """A runner whose startup prelude (through the opening) is stubbed out."""
    runner = runner_for(calibration, request, tmp_path)
    events = []
    runner.configure = lambda: events.append('configure')

    def run(node, *, click=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(request), sets=[True] * 5, auto=True,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening, sets=[False] * 5, auto=False, battle_speed=1)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)
    runner.run_axis = lambda resumed: dict(executed=[], total=0, ticks=0)
    return runner, events


def result_page_detail():
    return dict(page='result', title='RESULT', victory=None, damage=100, score=200,
        ratio='1.00%', unconfirmed=[])


def test_startup_full_mode_still_reads_the_result_and_returns(calibration, axis_request,
        tmp_path):
    """结束设置 defaults to 全流程; the existing flow is unchanged."""
    runner, events = startup_prelude_runner(calibration, axis_request, tmp_path)
    waits = []
    runner.wait_result = lambda **kwargs: waits.append(kwargs) or result_page_detail()
    runner.return_to_list = lambda **kwargs: events.append('return') or 'AXPage_training_list'
    result = runner.run_startup()
    assert result['end_mode'] == 'full'
    assert waits == [dict(next_step=True)]
    assert result['returned_to_list'] is True and result['result_page']['page'] == 'result'
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True


def test_startup_result_mode_stops_on_the_result_page(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), end_mode='result')
    runner, events = startup_prelude_runner(calibration, request, tmp_path)
    waits = []
    runner.wait_result = lambda **kwargs: waits.append(kwargs) or result_page_detail()
    runner.return_to_list = lambda **kwargs: pytest.fail('结算页 must not click 下一步')
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True
    assert result['end_mode'] == 'result' and result['result_page']['page'] == 'result'
    assert result['returned_to_list'] is False and result['return_page'] is None
    assert result['cleanup'] is None and 'AXResultNext' not in events
    assert waits == [dict(next_step=False)]
    assert any('结算页' in message for message in messages)


def test_startup_pause_01_mode_pauses_at_one_and_ends(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), end_mode='pause_01')
    runner, events = startup_prelude_runner(calibration, request, tmp_path)
    pause = dict(remaining_seconds=1, damage=7654321, paused=True)
    runner.pause_at_01 = lambda: pause
    runner.wait_result = lambda **kwargs: pytest.fail('a paused battle has no result page')
    runner.return_to_list = lambda **kwargs: pytest.fail('01暂停 must never click 下一步')
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True
    assert result['end_mode'] == 'pause_01' and result['pause'] == pause
    assert result['paused_for_user'] is False
    assert result['result_page'] is None and result['returned_to_list'] is False
    assert result['cleanup'] is None and 'AXResultNext' not in events
    assert any('等待倒计时到 01 秒' in message for message in messages)


def test_startup_pause_01_mode_falls_back_to_the_result_page(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), end_mode='pause_01')
    runner, events = startup_prelude_runner(calibration, request, tmp_path)
    runner.pause_at_01 = lambda: None
    waits = []
    runner.wait_result = lambda **kwargs: waits.append(kwargs) or result_page_detail()
    runner.return_to_list = lambda **kwargs: pytest.fail('01暂停 must never click 下一步')
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True
    assert result['pause'] is None and result['result_page']['page'] == 'result'
    assert result['returned_to_list'] is False and 'AXResultNext' not in events
    assert waits == [dict(next_step=False)]
    assert any('倒计时到 01 秒前结束' in message for message in messages)


def test_startup_result_mode_early_end_stays_on_the_result_page(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), end_mode='result')
    runner, events = startup_prelude_runner(calibration, request, tmp_path)

    def early(resumed):
        raise module.AxisBattleFinished(dict(result=True), step=dict(index=2, target=55))

    runner.run_axis = early
    waits = []
    runner.wait_result = lambda **kwargs: waits.append(kwargs) or result_page_detail()
    runner.return_to_list = lambda **kwargs: pytest.fail('early 结算页 must not click 下一步')
    runner.cleanup = lambda **kwargs: pytest.fail('no cleanup input after the battle ended')
    result = runner.run_startup()
    assert result['early_end']['reason'].startswith('axis_runner_battle_finished_early')
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is False
    assert result['result_page']['page'] == 'result'
    assert result['returned_to_list'] is False and result['return_page'] is None
    assert result['cleanup'] == dict(attempted=True, page='AXPage_result', battle_ended=True)
    assert 'AXResultNext' not in events
    assert len(waits) == 1 and waits[0]['next_step'] is False
    assert waits[0]['seconds'] == module.BATTLE_END_SECONDS
    assert any('已读取结果页并停留在结果页' in message for message in messages)


def test_startup_pause_01_mode_early_end_reports_the_missed_damage(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), end_mode='pause_01')
    runner, events = startup_prelude_runner(calibration, request, tmp_path)

    def early(resumed):
        raise module.AxisBattleFinished(dict(result=True), step=dict(index=2, target=55))

    runner.run_axis = early
    runner.wait_result = lambda **kwargs: result_page_detail()
    runner.return_to_list = lambda **kwargs: pytest.fail('early 01暂停 must not click 下一步')
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is False
    assert result['cleanup'] == dict(attempted=True, page='AXPage_result', battle_ended=True)
    assert result['returned_to_list'] is False and 'AXResultNext' not in events
    assert any('未能读到 01 秒的伤害合计' in message for message in messages)


def test_startup_happy_path_sequence(calibration, axis_request, tmp_path, monkeypatch):
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner.configure = lambda: events.append('configure')

    def run(node, *, click=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(axis_request), sets=[True] * 5, auto=True, battle_speed=2)
    runner._read_opening = lambda: dict(opening, sets=[False] * 5, auto=False, battle_speed=1)
    runner._apply_opening = lambda state: (opening, [dict(control='speed', previous=1, target=2)])
    runner.resume_battle = lambda final: dict(opening)
    executed = dict(executed=[dict(index=0, remaining_seconds=71)], total=1, ticks=3, early_end=False)
    runner.run_axis = lambda resumed: events.append('axis') or executed
    page = dict(page='result', title='RESULT', victory=None, damage=1, score=2, ratio='3.00%',
        unconfirmed=[])
    runner.wait_result = lambda **kwargs: page
    runner.return_to_list = lambda **kwargs: events.append('return') or 'AXPage_training_list'
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True
    assert result['pause_seconds'] == 89 and result['battle_start'] == 'sent'
    assert result['start_scene'] == 'auto' and result['start_page'] == 'AXPage_boss_detail'
    assert result['start_variant'] == 'training' and result['return_page'] == 'AXPage_training_list'
    assert events[:4] == ['configure', 'AXChallenge', 'AXStartBattle', 'AXOpenMenu']
    assert events[-2:] == ['axis', 'return']
    assert result['axis'] == executed and result['result_page'] == page
    assert result['returned_to_list'] is True and result['cleanup'] is None
    assert result['paused_for_user'] is False and result['pause'] is None
    # The player log names each startup stage at the moment it happens.
    for fragment in ('已确认起始页（训练场魔物详情页）', '正在点击“挑战”，进入队伍编组页',
            '已进入队伍编组页，正在核对编队', '已开战（剩余 89 秒），正在暂停并设置开局',
            '开局设置完成：倍速 1→2；读回 ⑤④③②① ○○○○○，AUTO 开。',
            '开局设置已生效，开始按轴执行', '轴已执行完，等待战斗结束'):
        assert any(fragment in message for message in messages), fragment


def test_startup_runs_from_the_guild_simulation_page(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []

    def choose(names, *, timeout=10000):
        if names == ['AXClanMode']:
            return 'AXClanMode'
        if 'AXSimulationMarker' in names:
            return 'AXSimulationMarker'
        return 'AXUnknown'

    runner.choose = choose
    runner.configure = lambda: events.append('configure')

    def run(node, *, click=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(axis_request), sets=[True] * 5, auto=True,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening, sets=[False] * 5, auto=False, battle_speed=1)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)
    runner.run_axis = lambda resumed: dict(executed=[], total=0, ticks=0)
    runner.wait_result = lambda **kwargs: dict(page='result', title='WIN!', victory=True,
        damage=50000000, score=140000000, ratio='100.00%', unconfirmed=[])
    returns = []
    runner.return_to_list = lambda **kwargs: returns.append(kwargs) or 'AXPage_clan_lobby'
    result = runner.run_startup()
    assert result['outcome'] == 'complete' and result['supported_chain_complete'] is True
    assert result['start_variant'] == 'clan_simulation'
    assert result['return_page'] == 'AXPage_clan_lobby' and result['returned_to_list'] is False
    assert returns == [dict(clan=True)]
    assert events[:4] == ['configure', 'AXChallenge', 'AXStartBattle', 'AXOpenMenu']


def test_startup_refuses_a_formal_clan_battle_formation(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []

    def choose(names, *, timeout=10000):
        return 'AXClanMode' if names == ['AXClanMode'] else 'AXUnknown'

    runner.choose = choose
    runner.configure = lambda: None
    runner.run = lambda node, *, click=False: events.append(node) or dict(
        native_ok=True, nodes=[dict(name=node, completed=True)])
    pages = iter(['AXPage_boss_detail', 'AXPage_formation'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_clan_battle_not_simulation'
    assert result['start_variant'] == 'clan_simulation'
    assert result['inputs'] == [] and result['battle_start'] == 'not_sent'
    assert events == ['AXChallenge']


# --------------------------------------------------------------------------
# 开始设置: start page and scene matrix (scripted, no device)
# --------------------------------------------------------------------------
BOSS_PAGES = ['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused']
FORMATION_PAGES = ['AXPage_formation', 'AXPage_battle', 'AXPage_paused']


def scene_choose(**hits):
    """A choose stub keyed by the first requested node name."""
    def choose(names, *, timeout=10000):
        return hits.get(names[0], 'AXUnknown')
    return choose


def start_script_runner(calibration, request, tmp_path, *, pages, choose=None):
    """A runner whose start scan and scene reads are scripted; no device."""
    runner = runner_for(calibration, request, tmp_path)
    events = []
    calls = []
    waits = []
    runner.script_waits = waits
    runner.configure = lambda: events.append('configure')
    queue = list(pages)

    def wait(names, *, seconds=30):
        waits.append(tuple(names))
        return queue.pop(0)
    runner.wait = wait

    def choose_(names, *, timeout=10000):
        calls.append(tuple(names))
        return choose(names) if choose is not None else 'AXUnknown'
    runner.choose = choose_

    def run(node, *, click=False, record=True, tolerate_failure=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])
    runner.run = run
    runner.form_team = lambda: dict(member_count=5,
        unit_ids=axis_contract.slots_of(request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(request), sets=[True] * 5, auto=True,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)
    runner.run_axis = lambda resumed: dict(executed=[], total=0, ticks=0)
    runner.wait_result = lambda **kwargs: result_page_detail()
    runner.return_to_list = lambda **kwargs: 'AXPage_training_list'
    return runner, events, calls


@pytest.mark.parametrize('scene,page_word', [
    ('training', '团队战训练模式魔物详情页'),
    ('training_ground', '大家的训练场魔物详情页')])
def test_startup_boss_detail_training_scenes_confirm_their_page(calibration, tmp_path,
        monkeypatch, scene, page_word):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene=scene)
    runner, events, calls = start_script_runner(calibration, request, tmp_path,
        pages=BOSS_PAGES, choose=scene_choose(AXClanMode='AXUnknown'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_page'] == 'AXPage_boss_detail'
    assert result['start_scene'] == scene and result['start_variant'] == 'training'
    assert runner.script_waits[0][0] == 'AXPage_boss_detail'
    assert events[:4] == ['configure', 'AXChallenge', 'AXStartBattle', 'AXOpenMenu']
    assert any('已确认起始页（' + page_word + '）。' in message for message in messages)
    assert not any('公会战模拟战编队' in message for message in messages)
    # Only the boss-detail scene read is used; no simulation gate is touched.
    assert all(names[0] == 'AXClanMode' for names in calls)


@pytest.mark.parametrize('scene,expected', [
    ('training', '训练模式'), ('training_ground', '大家的训练场')])
def test_startup_boss_detail_training_scene_rejects_a_clan_page(calibration, tmp_path,
        monkeypatch, scene, expected):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene=scene)
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_boss_detail'], choose=scene_choose(AXClanMode='AXClanMode'))
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_mismatch:' + scene + ':clan'
    assert result['inputs'] == [] and result['battle_start'] == 'not_sent'
    assert events == ['configure']
    assert any('起始页与开始设置不一致（期望 ' + expected + '，实际 会战页面）' in message
        for message in messages)
    assert not any('正在点击“挑战”' in message for message in messages)


def test_startup_boss_detail_clan_simulation_scene_confirms_the_simulation_page(calibration,
        tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene='clan_simulation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path, pages=BOSS_PAGES,
        choose=scene_choose(AXClanMode='AXClanMode', AXSimulationMarker='AXSimulationMarker'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_scene'] == 'clan_simulation'
    assert result['start_variant'] == 'clan_simulation'
    assert events[:4] == ['configure', 'AXChallenge', 'AXStartBattle', 'AXOpenMenu']
    assert any('已确认起始页（公会战模拟战魔物详情页）。' in message for message in messages)
    assert any('已确认是公会战模拟战编队。' in message for message in messages)


def test_startup_boss_detail_clan_simulation_scene_rejects_a_training_page(calibration,
        tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene='clan_simulation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_boss_detail'], choose=scene_choose(AXClanMode='AXUnknown'))
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_mismatch:clan_simulation:training'
    assert result['inputs'] == [] and events == ['configure']
    assert any('起始页与开始设置不一致（期望 公会战模拟战，实际 非会战页面）' in message
        for message in messages)


def test_startup_boss_detail_clan_formal_scene_warns_and_runs(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene='clan_formal')
    runner, events, calls = start_script_runner(calibration, request, tmp_path,
        pages=BOSS_PAGES, choose=scene_choose(AXClanMode='AXClanMode',
            AXActionLabel_start='AXActionLabel_start'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_scene'] == 'clan_formal'
    assert result['start_variant'] == 'clan_formal'
    assert events[:4] == ['configure', 'AXChallenge', 'AXStartBattle', 'AXOpenMenu']
    assert any('已确认起始页（公会战正式战魔物详情页，未实机验证）。' in message
        for message in messages)
    assert any(module.FORMAL_START_WARNING in message for message in messages)
    # 正式战 skips the simulation gate but must read its own formal-formation
    # evidence (the formal start label) before any party input; the warning
    # replaces the confirmation line.
    assert any(names[0] == 'AXClanMode' for names in calls)
    assert any(names[0] == 'AXSimulationMarker' for names in calls)
    assert any(names[0] == 'AXActionLabel_start' for names in calls)
    assert not any('已确认是公会战模拟战编队。' in message for message in messages)


def test_startup_formation_start_does_not_click_challenge_or_wait_formation(calibration,
        tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation', start_scene='training')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES, choose=scene_choose(AXSimulationMarker='AXUnknown'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_page'] == 'AXPage_formation'
    assert result['start_scene'] == 'training' and result['start_variant'] == 'training'
    assert runner.script_waits[0][0] == 'AXPage_formation'
    assert 'AXChallenge' not in events
    assert events[:2] == ['configure', 'AXStartBattle']
    assert any('已确认起始页（队伍编组页：训练模式）。' in message for message in messages)
    assert any('已进入队伍编组页，正在核对编队。' in message for message in messages)
    assert not any('正在点击“挑战”' in message for message in messages)


def test_startup_formation_auto_detects_the_simulation(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES, choose=scene_choose(AXSimulationMarker='AXSimulationMarker'))
    returns = []
    runner.return_to_list = lambda **kwargs: returns.append(kwargs) or 'AXPage_clan_lobby'
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_scene'] == 'auto' and result['start_variant'] == 'clan_simulation'
    assert returns == [dict(clan=True)]
    assert any('已确认起始页（队伍编组页，自动识别：训练模式／公会战模拟战）。' in message
        for message in messages)


def test_startup_formation_auto_falls_back_to_training(calibration, tmp_path, monkeypatch):
    monkeypatch.setattr(module.player_log, 'text', lambda message: None)
    request = request_from_document(document(), start_page='formation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES, choose=scene_choose(AXSimulationMarker='AXUnknown'))
    returns = []
    runner.return_to_list = lambda **kwargs: returns.append(kwargs) or 'AXPage_training_list'
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_variant'] == 'training'
    assert returns == [dict(clan=False)]


@pytest.mark.parametrize('scene,expected', [
    ('training', '训练模式'), ('training_ground', '大家的训练场')])
def test_startup_formation_training_scene_rejects_a_simulation_formation(calibration,
        tmp_path, monkeypatch, scene, expected):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation', start_scene=scene)
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_formation'], choose=scene_choose(AXSimulationMarker='AXSimulationMarker'))
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_mismatch:' + scene + ':clan_simulation'
    assert result['inputs'] == [] and events == ['configure'] and 'AXStartBattle' not in events
    assert any('起始页与开始设置不一致（期望 ' + expected + '，实际 模拟战编队）' in message
        for message in messages)


def test_startup_formation_clan_simulation_scene_uses_the_existing_gate(calibration,
        tmp_path, monkeypatch):
    monkeypatch.setattr(module.player_log, 'text', lambda message: None)
    request = request_from_document(document(), start_page='formation',
        start_scene='clan_simulation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES, choose=scene_choose(AXSimulationMarker='AXSimulationMarker'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_variant'] == 'clan_simulation'
    assert events[:3] == ['configure', 'AXStartBattle', 'AXOpenMenu']
    # The failure keeps the existing error instead of a new mismatch code.
    failing, failing_events, _ = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_formation'])
    result = failing.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_clan_battle_not_simulation'
    assert result['inputs'] == [] and failing_events == ['configure']


def test_startup_formation_clan_formal_scene_needs_formal_formation_evidence(
        calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation',
        start_scene='clan_formal')
    runner, events, calls = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES, choose=scene_choose(AXSimulationMarker='AXUnknown',
            AXActionLabel_start='AXActionLabel_start'))
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert result['start_scene'] == 'clan_formal'
    assert result['start_variant'] == 'clan_formal'
    assert events[:3] == ['configure', 'AXStartBattle', 'AXOpenMenu']
    assert any('已确认起始页（队伍编组页：公会战正式战，未实机验证）。' in message
        for message in messages)
    assert any(module.FORMAL_START_WARNING in message for message in messages)
    # Generic formation-page evidence alone is not enough for 正式战: the formal
    # start label is read (read-only) before any party input.
    assert any('AXSimulationMarker' in names for names in calls)
    assert any(names[0] == 'AXActionLabel_start' for names in calls)


@pytest.mark.parametrize(('start_page', 'pages', 'navigation'), [
    ('formation', FORMATION_PAGES, []),
    ('boss_detail', BOSS_PAGES, ['AXChallenge']),
])
@pytest.mark.parametrize('start_label', ['', '挑战'])
def test_startup_clan_formal_stops_on_generic_formation_evidence(
        calibration, tmp_path, monkeypatch, start_page, pages, navigation, start_label):
    """Both entrances refuse a generic button before editing or starting the team."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page=start_page,
        start_scene='clan_formal')
    expected = configure_nodes(calibration, request, tmp_path)['AXActionLabel_start']['expected']
    start_hit = 'AXActionLabel_start' if re.fullmatch(expected, start_label) else 'AXUnknown'
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=pages, choose=scene_choose(AXClanMode='AXClanMode', AXActionLabel_start=start_hit))
    runner.form_team = lambda: pytest.fail('Unverified formal formation must not call form_team')
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_unverified:clan_formal:unknown'
    assert result['inputs'] == [] and result['battle_start'] == 'not_sent'
    assert events == ['configure', *navigation]
    assert any('无法从编队页确认是公会战正式战编队' in message for message in messages)


def test_startup_formation_formal_scene_rejects_a_confirmed_simulation_formation(
        calibration, tmp_path, monkeypatch):
    """正式战 with a simulation formation stops before any party/start input."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation',
        start_scene='clan_formal')
    runner, events, calls = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_formation'],
        choose=scene_choose(AXSimulationMarker='AXSimulationMarker'))
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_mismatch:clan_formal:clan_simulation'
    assert result['inputs'] == [] and events == ['configure']
    assert 'AXStartBattle' not in events
    assert any(names[0] == 'AXSimulationMarker' for names in calls)
    assert any('起始页与开始设置不一致（期望 公会战正式战，实际 模拟战编队）' in message
        for message in messages)


def test_startup_boss_detail_formal_scene_rejects_a_confirmed_simulation_formation(
        calibration, tmp_path, monkeypatch):
    """The same read-only check runs before form_team on a boss-detail start."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene='clan_formal')
    runner, events, calls = start_script_runner(calibration, request, tmp_path,
        pages=BOSS_PAGES, choose=scene_choose(AXClanMode='AXClanMode',
            AXSimulationMarker='AXSimulationMarker'))
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_scene_mismatch:clan_formal:clan_simulation'
    assert events == ['configure', 'AXChallenge']
    assert result['inputs'] == [] and result['battle_start'] == 'not_sent'
    assert any('起始页与开始设置不一致（期望 公会战正式战，实际 模拟战编队）' in message
        for message in messages)


def test_startup_formation_wrong_page_keeps_the_formation_refusal(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_page='formation')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=['AXPage_boss_detail'])
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_page_invalid:AXPage_boss_detail'
    assert result['start_page'] == 'AXPage_boss_detail'
    assert result['inputs'] == [] and events == ['configure']
    assert any('当前页面不是队伍编组页，本次未发出任何输入。' in message for message in messages)
    assert not any('当前页面不是魔物详情页' in message for message in messages)


def configure_nodes(calibration, request, tmp_path):
    """The pipeline nodes a runner installs in configure(), without a device."""
    runner = runner_for(calibration, request, tmp_path)
    captured = []
    runner.tasker.resource = NS(
        override_pipeline=lambda nodes: captured.append(nodes) or True,
        register_custom_recognition=lambda *args: True)
    runner.configure()
    assert len(captured) == 1
    return captured[0]


@pytest.mark.parametrize('scene', ['auto', 'training', 'clan_simulation', 'training_ground'])
def test_pipeline_keeps_the_reviewed_start_label_for_non_formal_scenes(calibration, tmp_path,
        scene):
    request = request_from_document(document(), start_scene=scene)
    nodes = configure_nodes(calibration, request, tmp_path)
    assert nodes['AXActionLabel_start']['expected'] == module.START_LABEL
    assert re.fullmatch(nodes['AXActionLabel_start']['expected'], '实战') is None


def test_pipeline_installs_the_formal_start_label_only_for_the_formal_scene(calibration,
        tmp_path):
    request = request_from_document(document(), start_scene='clan_formal')
    nodes = configure_nodes(calibration, request, tmp_path)
    assert nodes['AXActionLabel_start']['expected'] == module.FORMAL_START_LABEL
    assert re.fullmatch(module.FORMAL_START_LABEL, '实战')
    assert re.fullmatch(module.FORMAL_START_LABEL, '消耗挑战次数')
    assert re.fullmatch(module.FORMAL_START_LABEL, '挑战') is None
    assert re.fullmatch(module.FORMAL_START_LABEL, '战斗开始') is None
    assert re.fullmatch(module.FORMAL_START_LABEL, '模拟战开始') is None
    assert re.fullmatch(module.FORMAL_START_LABEL, '开始模拟战') is None


def test_startup_formal_start_button_unrecognised_has_its_own_error(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    request = request_from_document(document(), start_scene='clan_formal')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=BOSS_PAGES, choose=scene_choose(AXClanMode='AXClanMode',
            AXActionLabel_start='AXActionLabel_start'))

    def run(node, *, click=False, record=True, tolerate_failure=False):
        events.append(node)
        if node == 'AXStartBattle':
            raise module.native.NativeInputNotSent(dict(native_ok=False, nodes=[]))
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_formal_start_unverified'
    assert result['battle_start'] == 'not_sent' and result['inputs'] == []
    assert 'AXOpenMenu' not in events
    assert any(module.FORMAL_START_UNVERIFIED in message for message in messages)


def test_startup_non_formal_start_button_unrecognised_keeps_the_raw_error(calibration,
        tmp_path, monkeypatch):
    monkeypatch.setattr(module.player_log, 'text', lambda message: None)
    request = request_from_document(document(), start_scene='training')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=BOSS_PAGES, choose=scene_choose(AXClanMode='AXUnknown'))

    def run(node, *, click=False, record=True, tolerate_failure=False):
        events.append(node)
        if node == 'AXStartBattle':
            raise module.native.NativeInputNotSent(dict(native_ok=False, nodes=[]))
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'native_input_not_sent'
    assert result['battle_start'] == 'not_sent'


def test_startup_formation_start_closure_returns_to_the_clan_lobby(calibration, tmp_path,
        monkeypatch):
    """formation + clan_formal still uses return_to_list(clan=True) after the axis."""
    monkeypatch.setattr(module.player_log, 'text', lambda message: None)
    request = request_from_document(document(), start_page='formation',
        start_scene='clan_formal')
    runner, events, _ = start_script_runner(calibration, request, tmp_path,
        pages=FORMATION_PAGES,
        choose=scene_choose(AXActionLabel_start='AXActionLabel_start'))
    returns = []
    runner.return_to_list = lambda **kwargs: returns.append(kwargs) or 'AXPage_clan_lobby'
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert returns == [dict(clan=True)]


def test_startup_rejects_steps_above_the_executable_window(calibration, tmp_path):
    request = axis_request_for([row(86, UNITS[0])])
    runner = runner_for(calibration, request, tmp_path)
    events = []
    runner.configure = lambda: events.append('configure')
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: events.append(node)
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_step_seconds_unsupported:86'
    assert events == [] and result['inputs'] == [] and result['cleanup'] is None


def test_startup_allows_a_step_at_the_executable_window_edge(calibration, tmp_path):
    request = axis_request_for([row(85, UNITS[0])])
    runner = runner_for(calibration, request, tmp_path)
    runner.configure = lambda: None
    runner.wait = lambda names, *, seconds=30: 'AXPage_formation'
    result = runner.run_startup()
    # The 85-second step passed the reachability check; the run then stopped on the page.
    assert result['error'] == 'axis_runner_start_page_invalid:AXPage_formation'


def test_startup_rejects_four_times_speed_before_any_input(calibration, axis_request, tmp_path):
    document_value = axis_contract.document_from_request(axis_request)
    document_value['battle_speed'] = 4
    four = request_from_document(document_value)
    runner = runner_for(calibration, four, tmp_path)
    events = []
    runner.configure = lambda: events.append('configure')
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: events.append(node)
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_speed_unsupported:4'
    assert events == [] and result['inputs'] == [] and result['cleanup'] is None


def test_startup_rejects_wrong_start_page(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None
    runner.wait = lambda names, *, seconds=30: 'AXPage_formation'
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_page_invalid:AXPage_formation'
    assert result['cleanup'] is None and result['inputs'] == []


def test_startup_reports_unknown_start_page_instead_of_a_context_deadline(calibration, axis_request, tmp_path):
    # The guild-battle simulation detail has no calibrated label, so the read-only
    # 5 s start scan can end after its deadline. The player must still see the
    # actionable start-page refusal, never the raw unknown-outcome diagnostic.
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None

    def wait(names, *, seconds=30):
        raise RuntimeError('Context deadline exceeded after synchronous return; outcome unknown')

    runner.wait = wait
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_start_page_invalid:AXUnknown'
    assert result['battle_start'] == 'not_sent' and result['inputs'] == []
    assert result['cleanup'] is None


def test_startup_keeps_unrelated_probe_errors(calibration, axis_request, tmp_path):
    # Only the late-read deadline is reclassified; infrastructure failures stay raw.
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None

    def wait(names, *, seconds=30):
        raise RuntimeError('Callback scope stopped or blocked; outcome unknown')

    runner.wait = wait
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'Callback scope stopped or blocked; outcome unknown'


def test_startup_stops_on_missed_opening_window(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None
    runner.form_team = lambda: dict(member_count=5)
    calls = []

    def run(node, *, click=False):
        calls.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[])

    runner.run = run
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.read_clock = lambda: 80
    runner.pause_for_user = lambda: dict(attempted=True, paused=True, page='AXPage_battle')
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'] == 'axis_runner_opening_window_missed:80'
    assert 'cleanup' not in calls
    assert result['cleanup'] is None and result['paused_for_user'] is True


def opening_state(axis_request, *, sets, auto, speed):
    return dict(unit_ids=axis_contract.slots_of(axis_request), sets=list(sets), auto=auto,
        battle_speed=speed, paused=True)


def test_apply_opening_orders_and_reads_back(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    target_sets = {unit: axis_request['set_by_unit'][str(unit)] for unit in axis_contract.units_of(axis_request)}
    display = axis_contract.slots_of(axis_request)
    initial = opening_state(axis_request, sets=[False] * 5, auto=True, speed=1)
    final = opening_state(axis_request, sets=[target_sets[unit] for unit in display], auto=True, speed=2)
    calls = []

    def toggle(node, *, params, confirmed):
        calls.append((node, dict(params), dict(confirmed)))
        return dict(confirmed)

    runner._toggle = toggle
    runner._read_opening = lambda: final
    result, actions = runner._apply_opening(initial)
    assert result == final
    # AUTO is already on, so only the false-target slots and the speed change are sent.
    assert [call[0] for call in calls] == ['AXOpeningSet', 'AXOpeningSet', 'AXOpeningSet', 'AXOpeningSpeed']
    assert [call[1]['slot'] for call in calls[:3]] == [1, 2, 4]
    assert all(call[1]['auto'] is True for call in calls)
    assert actions[-1] == dict(control='speed', previous=1, target=2)


def test_apply_opening_disables_auto_before_set_changes(calibration, tmp_path):
    doc = document()
    doc['auto'] = False
    manual_request = request_from_document(doc)
    runner = runner_for(calibration, manual_request, tmp_path)
    display = axis_contract.slots_of(manual_request)
    target = [manual_request['set_by_unit'][str(unit)] for unit in display]
    initial = opening_state(manual_request, sets=[not value for value in target], auto=True, speed=2)
    final = opening_state(manual_request, sets=target, auto=False, speed=2)
    calls = []
    runner._toggle = lambda node, *, params, confirmed: calls.append((node, dict(params))) or dict(confirmed)
    runner._read_opening = lambda: final
    _, actions = runner._apply_opening(initial)
    assert calls[0][0] == 'AXOpeningAuto' and calls[0][1]['desired'] is False
    assert [action['control'] for action in actions] == ['auto'] + ['set'] * 5


def test_apply_opening_stops_on_readback_mismatch(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    initial = opening_state(axis_request, sets=[False] * 5, auto=False, speed=1)
    def invalid(node, *, params, confirmed):
        raise RuntimeError('axis_runner_switch_readback_unknown')
    runner._toggle = invalid
    with pytest.raises(RuntimeError, match='axis_runner_switch_readback_unknown'):
        runner._apply_opening(initial)


# --------------------------------------------------------------------------
# stage 2: axis execution state machine (scripted ticks, no device)
# --------------------------------------------------------------------------
UNITS = document()['units']


def row(seconds, unit_id, *, auto=None, set_by_unit=None, delay_ms=None):
    return dict(remaining_seconds=seconds, unit_id=unit_id, action='ub', auto=auto,
        set_by_unit=dict(set_by_unit or {}), delay_ms=delay_ms)


def axis_request_for(rows, *, speed=1, auto=False, sets=None, end_mode='full'):
    doc = document()
    doc['battle_speed'] = speed
    doc['auto'] = auto
    doc['set_by_unit'] = {str(unit): False for unit in doc['units']}
    for unit, value in (sets or {}).items():
        doc['set_by_unit'][str(unit)] = value
    doc['axis'] = rows
    return request_from_document(doc, end_mode=end_mode)


def resumed_for(request):
    display = axis_contract.slots_of(request)
    targets = {int(unit): value for unit, value in request['set_by_unit'].items()}
    return dict(unit_ids=display, sets=[targets[unit] for unit in display],
        auto=request['auto'], battle_speed=request['battle_speed'])


def axis_runner(calibration, request, tmp_path):
    runner = runner_for(calibration, request, tmp_path)
    runner.configure = lambda: None
    runner.tasker.resource.override_pipeline = lambda pipeline: True
    return runner


def ready_tick(target, **values):
    tick = dict(page='battle', remaining_seconds=target, result=False, ub_ready=[True] * 5,
        auto=False)
    tick.update(values)
    return tick


def washed_tick(target, **values):
    """A frame whose bars are repainted by a bloom/overlay: no gauge reading."""
    values.setdefault('gauges_trusted', False)
    values.setdefault('ub_unknown', [40] * 5)
    return ready_tick(target, **values)


def receipt_detail(detail):
    return dict(native_ok=True, nodes=[dict(name='node',
        recognition={'best': {'detail': json.dumps(detail)}})])


def test_startup_answers_the_extension_time_dialog(calibration, axis_request, tmp_path, monkeypatch):
    """The guild battle can ask about extension time before the formation page."""
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner.configure = lambda: None

    def run(node, *, click=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[dict(name=node, completed=True)])

    runner.run = run
    formation = iter([RuntimeError('axis_runner_page_timeout:AXPage_formation')])
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])

    def wait(names, *, seconds=30):
        if names == ['AXPage_formation'] and seconds == 10:
            raise next(formation)
        return next(pages)

    runner.wait = wait
    runner.choose = lambda names, *, timeout=10000: 'AXPage_extension'
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(axis_request), sets=[True] * 5, auto=True,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)
    executed = dict(executed=[dict(index=0, remaining_seconds=71)], total=1, ticks=3,
        early_end=False)
    runner.run_axis = lambda resumed: executed
    runner.wait_result = lambda **kwargs: dict(page='result', title='RESULT', victory=None,
        damage=1, score=2, ratio='3.00%', unconfirmed=[])
    runner.return_to_list = lambda **kwargs: 'AXPage_training_list'
    result = runner.run_startup()
    assert result['outcome'] == 'complete'
    assert 'AXChallenge' in events and 'AXExtensionSkip' in events
    assert events.index('AXChallenge') < events.index('AXExtensionSkip') < events.index('AXStartBattle')
    assert any('确认使用延长时间' in message for message in messages)


def test_pipeline_handles_the_extension_time_dialog(calibration):
    nodes = module.build_pipeline(calibration)
    assert nodes['AXPage_extension']['recognition'] == 'And'
    assert nodes['AXPage_extension']['all_of'] == ['AXExtensionTitle', 'AXExtensionSkipLabel']
    assert nodes['AXExtensionSkip']['recognition'] == 'Custom'
    assert nodes['AXExtensionSkip']['action'] == 'Click'
    assert nodes['AXExtensionSkip']['custom_recognition_param']['action_name'] == 'extension_skip'
    assert nodes['AXActionLabel_extension_skip']['recognition'] == 'OCR'
    assert nodes['AXActionLabel_extension_skip']['expected'] == r'^挑战$'


def test_axis_resolves_saved_deltas_to_absolute_state(calibration, tmp_path):
    request = axis_request_for([
        row(80, UNITS[0], auto=False, set_by_unit={str(UNITS[1]): True}),
        row(80, 0, set_by_unit={str(UNITS[1]): False}, delay_ms=200),
        row(70, UNITS[2], auto=True),
    ], auto=True)
    runner = axis_runner(calibration, request, tmp_path)
    steps = runner._steps()
    assert [step['remaining_seconds'] for step in steps] == [80, 80, 70]
    assert steps[0]['auto'] is False and steps[0]['sets'][UNITS[1]] is True
    assert steps[0]['slot'] == axis_contract.slots_of(request).index(UNITS[0])
    assert steps[1]['slot'] is None and steps[1]['sets'][UNITS[1]] is False
    assert steps[1]['delay_ms'] == 200
    assert steps[0]['delay_ms'] is None
    assert steps[2]['auto'] is True and steps[2]['sets'][UNITS[1]] is False


def test_axis_confirms_each_ub_release_then_applies_its_state(calibration, tmp_path):
    request = axis_request_for([
        row(55, UNITS[2]),
        row(55, UNITS[1], set_by_unit={str(UNITS[0]): True}),
        row(55, 0, delay_ms=200),
        row(52, UNITS[0]),
    ])
    runner = axis_runner(calibration, request, tmp_path)
    events = []
    runner._monitor_row = lambda row, display: events.append(
        ('monitor', row['unit_id'], row['remaining_seconds']))
    def apply_state(row):
        events.append(('state', row['auto'],
            sorted(unit for unit, value in row['sets'].items() if value)))
        runner.current_auto = row['auto']
        runner.current_sets = dict(row['sets'])

    runner._apply_step_state = apply_state
    evidence = runner.run_axis(resumed_for(request))
    # Same-second rows keep table order; each row's state follows its release.
    assert events == [
        ('monitor', UNITS[2], 55),
        ('monitor', UNITS[1], 55),
        ('state', False, [UNITS[0]]),
        ('monitor', 0, 55),
        ('monitor', UNITS[0], 52),
    ]
    assert [executed['index'] for executed in evidence['executed']] == [0, 1, 2, 3]
    assert evidence['total'] == 4 and evidence['early_end'] is False


def test_axis_stops_when_a_state_apply_fails(calibration, tmp_path):
    """A wrong AUTO/SET state would corrupt every later step, so the axis stops."""
    request = axis_request_for([row(55, UNITS[2], set_by_unit={str(UNITS[0]): True}),
        row(52, UNITS[1])])
    runner = axis_runner(calibration, request, tmp_path)
    runner._monitor_row = lambda row, display: None

    def apply_step(row):
        raise RuntimeError('axis_runner_pause_unverified')

    runner._apply_step_state = apply_step
    with pytest.raises(RuntimeError, match='axis_runner_state_apply_failed:0'):
        runner.run_axis(resumed_for(request))
    assert runner.state_skips == [
        dict(index=0, remaining_seconds=55, error='axis_runner_pause_unverified')]


def test_axis_state_apply_failure_keeps_the_confirmed_pause(calibration, tmp_path):
    """A failed SET/AUTO apply must not resume the battle it just paused.

    The failure handler re-reads the page and only pauses from a live battle HUD;
    clicking 返回 here would force a second pause (2026-12 wall-clock review P1).
    """
    request = axis_request_for([row(55, UNITS[2], set_by_unit={str(UNITS[0]): True})])
    runner = axis_runner(calibration, request, tmp_path)
    runner._monitor_row = lambda row, display: None
    leaves = []
    runner._leave_pause = lambda: leaves.append('leave')
    runner._resume_from_pause = lambda state: pytest.fail('must not resume a paused battle')

    def apply_step(row):
        raise RuntimeError('axis_runner_opening_readback_mismatch:sets')

    runner._apply_step_state = apply_step
    with pytest.raises(RuntimeError, match='axis_runner_state_apply_failed:0'):
        runner.run_axis(resumed_for(request))
    assert leaves == []
    assert not hasattr(module.NativeAxisRunner, '_ensure_battle_resumed')
    assert runner.state_skips == [dict(index=0, remaining_seconds=55,
        error='axis_runner_opening_readback_mismatch:sets')]


def test_stop_after_state_apply_failure_uses_the_paused_readback(calibration, tmp_path,
        monkeypatch):
    """The stop report/popup follow the failure handler's paused readback."""
    messages, notices = [], []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    monkeypatch.setattr(module.player_log, 'notice',
        lambda message, level='warn': notices.append((message, level)))
    request = axis_request_for([row(55, UNITS[0], set_by_unit={str(UNITS[1]): True})])
    runner = runner_for(calibration, request, tmp_path)
    events = []
    runner.configure = lambda: events.append('configure')

    def run(node, *, click=False, record=True, tolerate_failure=False):
        events.append(node)
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[])
    runner.run = run
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5,
        unit_ids=axis_contract.slots_of(request))
    runner.read_clock = lambda: 89
    opening = opening_state(request, sets=[True] * 5, auto=True, speed=2)
    runner._read_opening = lambda: opening
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)
    runner._monitor_row = lambda row, display: None

    def apply_step(row):
        raise RuntimeError('axis_runner_opening_readback_mismatch:sets')

    runner._apply_step_state = apply_step
    # The failure handler reads the paused page; it must keep it and not click.
    runner.choose = lambda names, *, timeout=4000: 'AXPage_paused'
    result = runner.run_startup()
    assert result['outcome'] == 'stopped'
    assert result['error'].startswith('axis_runner_state_apply_failed:0:')
    assert result['paused_for_user'] is True
    assert result['pause'] == dict(attempted=True, paused=True, page='AXPage_paused')
    assert 'AXLeavePause' not in events
    assert events.count('AXOpenMenu') == 1
    assert notices and '已暂停战斗' in notices[0][0] and notices[0][1] == 'warn'


def test_axis_skips_the_pause_when_the_row_state_is_unchanged(calibration, tmp_path):
    request = axis_request_for([row(55, UNITS[2]), row(52, UNITS[1])])
    runner = axis_runner(calibration, request, tmp_path)
    runner._monitor_row = lambda row, display: None

    def fail(row):
        raise AssertionError('a row without a state change must not pause')

    runner._apply_step_state = fail
    evidence = runner.run_axis(resumed_for(request))
    assert len(evidence['executed']) == 2


def test_axis_step_logs_report_the_second_character_and_set_pattern(calibration, tmp_path,
        monkeypatch):
    request = axis_request_for([row(80, UNITS[0]),
        row(80, 0, delay_ms=300, auto=True, set_by_unit={str(UNITS[1]): True}),
        row(32, UNITS[1])], sets={UNITS[0]: True})
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner._monitor_row = lambda row, shown: None

    def apply_step(row):
        runner.current_auto = row['auto']
        runner.current_sets = dict(row['sets'])
        runner.last_applied = dict(actions=[
            dict(control='set', unit_id=UNITS[1], slot=display.index(UNITS[1]),
                previous=False, target=True),
            dict(control='auto', previous=False, target=True)],
            auto=row['auto'], flags=[row['sets'][uid] for uid in display])

    runner._apply_step_state = apply_step
    runner.run_axis(resumed_for(request))
    assert messages[0] == '打轴器：开始按轴执行，共 3 步。'
    assert messages[1] == ('打轴器：[1/3] 第 80 秒 角色「角色' + str(UNITS[0])
        + '」UB（当前 计时未读到）；⑤④③②① ××××○，AUTO 关。')
    assert messages[2] == ('打轴器：[1/3] 第 80 秒「角色' + str(UNITS[0])
        + '」UB 已确认发动。')
    assert messages[3] == ('打轴器：[2/3] 第 80 秒 跳秒 300ms（当前 计时未读到）；'
        '⑤④③②① ×××○○，AUTO 开。')
    assert messages[4] == '打轴器：[2/3] 第 80 秒 跳秒已到点。'
    assert messages[5] == ('打轴器：[2/3] 已应用：②号位 SET 打开、AUTO 打开；'
        '读回 ⑤④③②① ×××○○，AUTO 开。')


def test_form_team_reuses_a_matching_team(calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.characters = NS(require_slots=lambda detail, *, page: None)
    runner._read_team = lambda: dict(page='formation', member_count=5,
        unit_ids=axis_contract.slots_of(axis_request))
    assert runner.form_team()['member_count'] == 5
    assert messages == ['打轴器：编队已是保存的五人，直接复用。']


def test_form_team_logs_each_automatically_selected_character(calibration, axis_request,
        tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    added, cleared = [], []

    def current():
        members = [None] * 5
        for index, uid in enumerate(added):
            members[4 - index] = uid
        return dict(page='formation', member_count=len(added), unit_ids=members)

    def read_team():
        if not cleared:
            return dict(page='formation', member_count=2,
                unit_ids=[None, None, 777, 888, None])
        return current()

    def read_after(previous_count, *, adding_uid=None):
        if adding_uid is None:
            cleared.append(True)
            return dict(page='formation', member_count=0, unit_ids=[None] * 5)
        added.append(adding_uid)
        return current()

    calls = []

    def require_slots(detail, *, page):
        calls.append(page)
        if len(calls) == 1:
            raise RuntimeError('axis_runner_team_mismatch:formation')

    runner.characters = NS(require_slots=require_slots)
    runner._read_team = read_team
    runner._read_team_after_edit = read_after
    runner._click_edit = lambda **params: None
    units = axis_contract.units_of(axis_request)
    steps = []
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: dict(top=100)
    runner._frame_top = lambda frame: frame['top']
    runner._scan_candidate = lambda frame, uid, strict=True: (
        'full' if uid in units else 'absent')
    runner._next_list = lambda: steps.append('scroll')
    runner._find_unit = lambda uid: pytest.fail('no rescan needed')
    team = runner.form_team()
    assert steps == []
    assert team['unit_ids'] == axis_contract.slots_of(axis_request)
    expected = ['打轴器：编队与保存的五人不同（当前 2 人），正在清空。',
        '打轴器：正在按配置选人（扫到即加入，游戏自动从右往左填位）。']
    for index, uid in enumerate(axis_contract.units_of(axis_request)):
        mark = module.SLOT_MARKS[index]
        expected.append('打轴器：已加入 ' + mark + '号位角色「角色' + str(uid) + '」。')
    expected.append('打轴器：五人编队已重建完成。')
    assert messages == expected


def test_select_units_rescans_a_cut_character_the_nudges_could_not_fix(
        calibration, axis_request, tmp_path, monkeypatch):
    """A clipped sighting that the nudges cannot recover gets the full search."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    units = axis_contract.units_of(axis_request)
    added = []

    def current():
        members = [None] * 5
        for index, uid in enumerate(added):
            members[4 - index] = uid
        return dict(page='formation', member_count=len(added), unit_ids=members)

    def read_after(previous_count, *, adding_uid=None):
        added.append(adding_uid)
        return current()

    runner.characters = NS(require_slots=lambda detail, *, page: None)
    runner._click_edit = lambda **params: None
    runner._read_team_after_edit = read_after
    frame = dict(top=100)
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: frame
    runner._frame_top = lambda item: item['top']
    # The first character is cut and two nudges cannot recover it.
    runner._scan_candidate = lambda item, uid, strict=True: (
        'bottom-clip' if uid == units[0] else 'full' if uid in units else 'absent')
    runner._unclip = lambda uid, state: False
    runner._next_list = lambda: None
    rescans = []

    def find_unit(uid):
        rescans.append(uid)
        return True

    runner._find_unit = find_unit
    team = runner._select_units(list(units), dict(page='formation', member_count=0,
        unit_ids=[None] * 5))
    assert rescans == [units[0]]
    assert added[-1] == units[0]
    assert team['member_count'] == 5


def test_form_team_reports_a_character_the_list_never_shows(calibration, axis_request,
        tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)

    def require_slots(detail, *, page):
        raise RuntimeError('axis_runner_team_mismatch:formation')

    runner.characters = NS(require_slots=require_slots)
    runner._read_team = lambda: dict(page='formation', member_count=0, unit_ids=[None] * 5)
    frames = iter([dict(top=100), dict(top=200), None])
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: dict(top=100)
    runner._frame_top = lambda frame: frame['top']
    runner._scan_candidate = lambda frame, uid, strict=True: 'absent'
    runner._next_list = lambda: next(frames)
    runner._find_unit = lambda uid: pytest.fail('a completed pass is proof')
    with pytest.raises(RuntimeError, match='axis_runner_character_not_found'):
        runner.form_team()
    assert messages[-1] == ('打轴器：没有找到 ①号位角色「角色'
        + str(axis_contract.units_of(axis_request)[0]) + '」，已停止。')


def test_select_units_clicks_each_character_as_soon_as_it_is_seen(
        calibration, axis_request, tmp_path, monkeypatch):
    """The pass adds characters in roster order, not in a fixed slot order."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    units = axis_contract.units_of(axis_request)
    added = []

    def current():
        members = [None] * 5
        for index, uid in enumerate(added):
            members[4 - index] = uid
        return dict(page='formation', member_count=len(added), unit_ids=members)

    def read_after(previous_count, *, adding_uid=None):
        added.append(adding_uid)
        return current()

    runner.characters = NS(require_slots=lambda detail, *, page: None)
    runner._click_edit = lambda **params: None
    runner._read_team_after_edit = read_after
    first = dict(top=100)
    second = dict(top=370)
    frames = iter([second, None])

    def scan(frame, uid, strict=True):
        if frame is first:
            return 'full' if uid == units[0] else 'absent'
        return 'full' if uid in units[1:] else 'absent'

    steps = []
    order = [first, second]
    state = dict(index=0)

    def next_list():
        steps.append('scroll')
        state['index'] += 1
        return order[state['index']] if state['index'] < len(order) else None

    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: order[state['index']]
    runner._frame_top = lambda frame: frame['top']
    runner._scan_candidate = scan
    runner._next_list = next_list
    runner._find_unit = lambda uid: pytest.fail('no rescan needed')
    team = runner._select_units(list(units), dict(page='formation', member_count=0,
        unit_ids=[None] * 5))
    # ① was visible on the first frame; ②…⑤ were all visible on the second frame and
    # were clicked there in roster order, so the pass never restarted.
    assert added == [units[0], units[1], units[2], units[3], units[4]]
    assert len(steps) == 1
    assert messages[-1] == ('打轴器：已加入 ⑤号位角色「角色' + str(units[4]) + '」。')


def test_find_unit_nudges_an_avatar_cut_by_the_top_edge(
        calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    uid = axis_contract.units_of(axis_request)[0]
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: object()
    states = iter(['top-clip', 'full'])

    def scan(frame, unit, *, strict=True):
        assert unit == uid
        return next(states)

    runner._scan_candidate = scan
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    runner.tasker.controller.cached_image = np.zeros((720, 1280, 3), np.uint8)
    assert runner._find_unit(uid) is True
    assert scrolls == ['AXNudgeTopClip']
    assert messages == ['打轴器：角色头像贴到列表边缘，先用小步滑动重新识别。']


def test_find_unit_nudges_an_avatar_cut_by_the_bottom_edge(
        calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    uid = axis_contract.units_of(axis_request)[0]
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: object()
    states = iter(['bottom-clip', 'full'])

    runner._scan_candidate = lambda frame, unit, *, strict=True: next(states)
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    runner.tasker.controller.cached_image = np.zeros((720, 1280, 3), np.uint8)
    assert runner._find_unit(uid) is True
    assert scrolls == ['AXNudgeBottomClip']
    assert messages == ['打轴器：角色头像贴到列表边缘，先用小步滑动重新识别。']


def test_find_unit_keeps_a_clip_fatal_when_two_nudges_do_not_resolve_it(
        calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    uid = axis_contract.units_of(axis_request)[0]
    runner._reset_list = lambda **params: False
    runner._guard_frame = lambda: object()
    runner._scan_candidate = lambda frame, unit, *, strict=True: 'top-clip'
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    runner.tasker.controller.cached_image = np.zeros((720, 1280, 3), np.uint8)
    with pytest.raises(RuntimeError, match='axis_runner_candidate_clipped'):
        runner._find_unit(uid)
    assert scrolls == ['AXNudgeTopClip', 'AXNudgeTopClip']
    assert messages == ['打轴器：角色头像贴到列表边缘，先用小步滑动重新识别。',
        '打轴器：角色头像被角色列表边缘截断，无法确认，已停止。']


def _stuck_position(top=200):
    return dict(position=.10, can_scroll=True, absolute_top=top)


def test_next_list_retries_one_dropped_swipe(calibration, axis_request, tmp_path, monkeypatch):
    """2026-11-29 01:30: the fourth scan swipe did not move the list."""
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    image = np.zeros((720, 1280, 3), np.uint8)
    runner.tasker.controller.cached_image = image
    positions = iter([_stuck_position(), _stuck_position(), _stuck_position(),
                      dict(position=.14, can_scroll=True, absolute_top=210)])
    runner._list_position = lambda: next(positions)
    runner._guard_frame = lambda: image
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    assert runner._next_list() is image
    assert scrolls == ['AXScrollNext', 'AXScrollNext']
    assert messages == ['打轴器：角色列表没有滚动，重试一次。']


def test_next_list_accepts_a_swipe_that_lands_after_the_first_read(
        calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    image = np.zeros((720, 1280, 3), np.uint8)
    runner.tasker.controller.cached_image = image
    positions = iter([_stuck_position(), _stuck_position(),
                      dict(position=.14, can_scroll=True, absolute_top=210)])
    runner._list_position = lambda: next(positions)
    runner._guard_frame = lambda: image
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    assert runner._next_list() is image
    assert scrolls == ['AXScrollNext']
    assert messages == []


def test_next_list_stops_when_two_swipes_do_not_move(calibration, axis_request, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = runner_for(calibration, axis_request, tmp_path)
    image = np.zeros((720, 1280, 3), np.uint8)
    runner.tasker.controller.cached_image = image
    stuck = _stuck_position()
    positions = iter([stuck, stuck, stuck, stuck])
    runner._list_position = lambda: next(positions)
    runner._guard_frame = lambda: image
    scrolls = []
    runner._scroll = lambda node: scrolls.append(node)
    with pytest.raises(RuntimeError, match='axis_runner_list_unchanged_no_retry'):
        runner._next_list()
    assert scrolls == ['AXScrollNext', 'AXScrollNext']
    assert messages == ['打轴器：角色列表没有滚动，重试一次。',
                        '打轴器：角色列表向下滚动后没有位移，已停止。']


def test_reset_list_covers_a_full_roster_of_short_swipes(calibration, axis_request, tmp_path):
    """A ~5.9k px roster needs more than the old 24/32-step reset budget."""

    def fake_runner(rows):
        runner = runner_for(calibration, axis_request, tmp_path)
        state = dict(top=100 + 147 * rows)
        swipes = []
        runner._list_position = lambda: dict(
            position=(state['top'] - 100) / (147 * rows), can_scroll=True,
            absolute_top=state['top'])

        def scroll(node):
            assert node == 'AXScrollTop'
            swipes.append(node)
            state['top'] -= 147

        runner._scroll = scroll
        runner.tasker.controller.cached_image = np.zeros((720, 1280, 3), np.uint8)
        return runner, state, swipes

    runner, state, swipes = fake_runner(24)
    assert runner._reset_list() is False
    # The scrollbar position tolerance (.06) accepts the row next to the top; a
    # clipped avatar from that residual offset is recovered by _unclip above.
    assert len(swipes) == 23 and state['top'] == 100 + 147
    # Beyond the budget the reset still stops instead of swiping forever.
    runner, state, swipes = fake_runner(80)
    with pytest.raises(RuntimeError, match='axis_runner_list_top_not_verified'):
        runner._reset_list()
    assert len(swipes) == 64


def test_monitor_confirms_the_ub_release_at_the_recorded_second(calibration, tmp_path):
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(72, ub_fractions=full), ready_tick(71, ub_fractions=empty),
        ready_tick(71, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 71
    assert runner.last_gauge[display.index(UNITS[0])] < .1


def test_monitor_waits_for_a_trusted_frame_to_confirm_a_release(calibration, tmp_path):
    """A washed/unreadable follow-up never confirms a drop on its own."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    washed = [.655] * 5
    # The drop is in the recorded second, but its confirmation frames are washed
    # (or unreadable): only the later trusted frame may accept the release.
    ticks = iter([ready_tick(71, ub_fractions=full),
        ready_tick(71, ub_fractions=empty),
        None,
        ready_tick(71, ub_fractions=washed, gauges_trusted=False),
        ready_tick(71, ub_fractions=washed, gauges_trusted=False),
        ready_tick(71, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 71
    assert runner.unconfirmed_steps == []
    assert runner.release_evidence and runner.release_evidence[0]['previous'] == .98


def test_monitor_never_confirms_a_release_from_washed_frames(calibration, tmp_path):
    """Unreadable/washed frames cannot prove the reset: the row stops unconfirmed."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(71, ub_fractions=full), ready_tick(71, ub_fractions=empty)]
        + [washed_tick(70, ub_fractions=[.5] * 5)] * 3
        + [washed_tick(69, ub_fractions=[.5] * 5)] * 30)
    runner._poll_tick = lambda: next(ticks)
    with pytest.raises(RuntimeError, match='axis_runner_miss:ub_release:71'):
        runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert runner.release_evidence == []
    assert runner.unconfirmed_steps == [dict(index=0, unit_id=UNITS[0],
        remaining_seconds=71, observed_seconds=69)]


def test_monitor_leaves_a_same_frame_drop_for_the_second_row(calibration, tmp_path):
    """Two slots drop on one frame: each same-second row gets its own evidence.

    The first row moves both baselines when it accepts its own drop, so the second
    row's first tick can no longer show its drop. The recorded frame is handed to
    it instead, or the same-second chain stops as unconfirmed (review issue 3).
    """
    request = axis_request_for([row(55, UNITS[0]), row(55, UNITS[1])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot0, slot1 = display.index(UNITS[0]), display.index(UNITS[1])
    full = [.5] * 5
    full[slot0] = full[slot1] = .98
    empty = [.5] * 5
    empty[slot0] = empty[slot1] = .02
    ticks = iter([ready_tick(55, ub_fractions=full),
        ready_tick(55, ub_fractions=empty), ready_tick(55, ub_fractions=empty),
        ready_tick(55, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    first = runner._monitor_row(dict(index=0, remaining_seconds=55, unit_id=UNITS[0]),
        display)
    assert first['remaining_seconds'] == 55
    assert slot1 in runner.pending_drops
    second = runner._monitor_row(dict(index=1, remaining_seconds=55, unit_id=UNITS[1]),
        display)
    assert second['remaining_seconds'] == 55
    assert runner.unconfirmed_steps == []
    assert [entry['unit_id'] for entry in runner.release_evidence] == [UNITS[0], UNITS[1]]


def test_monitor_ignores_a_transient_flash_in_the_recorded_second(calibration, tmp_path):
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    dark = [.5] * 5
    dark[slot] = .3
    empty = [.5] * 5
    empty[slot] = .02
    # The first drop inside the second is a HUD flash that recovers; the real
    # release follows and stays low.
    ticks = iter([ready_tick(71, ub_fractions=full), ready_tick(71, ub_fractions=dark),
        ready_tick(71, ub_fractions=full), ready_tick(71, ub_fractions=empty),
        ready_tick(71, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 71


def test_monitor_ignores_a_release_before_the_recorded_second(calibration, tmp_path):
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    mid = [.5] * 5
    mid[slot] = .4
    # A release at 74 is an unrelated earlier UB (characters release repeatedly);
    # the row's own release must be the drop spanning the recorded second.
    ticks = iter([ready_tick(75, ub_fractions=full), ready_tick(74, ub_fractions=empty),
        ready_tick(72, ub_fractions=mid), ready_tick(71, ub_fractions=full),
        ready_tick(71, ub_fractions=empty), ready_tick(71, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 71


def test_monitor_accepts_a_release_confirmed_one_second_before_the_recorded_second(
        calibration, tmp_path):
    """2026-11-28 00:09 replay: the TP reset was read while the countdown showed 46."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])

    def gauge(value):
        bars = [.5] * 5
        bars[slot] = value
        return bars

    # The recorded row is 45; the slot resets from 0.504 to 0.000 while both
    # bracketing ticks still read 46, then refills during 45. The fallback is
    # accepted on the first 45 read because this row pauses (early_hold), so
    # waiting for 45 to pass would push the pause past a same-second row's window
    # (2026-11-29 02:10 live run).
    ticks = iter([ready_tick(47, ub_fractions=gauge(.37)),
        ready_tick(46, ub_fractions=gauge(.504)), ready_tick(46, ub_fractions=gauge(.0)),
        ready_tick(46, ub_fractions=gauge(.202)), ready_tick(45, ub_fractions=gauge(.202)),
        ready_tick(45, ub_fractions=gauge(.336)), ready_tick(44, ub_fractions=gauge(.353))])
    polls = []
    runner._poll_tick = lambda: polls.append(next(ticks)) or polls[-1]
    tick = runner._monitor_row(dict(index=0, remaining_seconds=45, unit_id=UNITS[0],
        early_hold=True), display)
    assert tick['remaining_seconds'] == 46
    # The 45 read decides; the later 45/44 ticks are never polled.
    assert [poll['remaining_seconds'] for poll in polls] == [47, 46, 46, 46, 45]
    assert runner.early_releases == [dict(index=0, unit_id=UNITS[0],
        remaining_seconds=45, observed_seconds=46)]


def test_monitor_keeps_the_whole_recorded_second_when_no_pause_follows(
        calibration, tmp_path):
    """A row with no pause and no near follower still lets 45 pass before fallback."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])

    def gauge(value):
        bars = [.5] * 5
        bars[slot] = value
        return bars

    ticks = iter([ready_tick(47, ub_fractions=gauge(.37)),
        ready_tick(46, ub_fractions=gauge(.504)), ready_tick(46, ub_fractions=gauge(.0)),
        ready_tick(46, ub_fractions=gauge(.202)), ready_tick(45, ub_fractions=gauge(.202)),
        ready_tick(45, ub_fractions=gauge(.336)), ready_tick(44, ub_fractions=gauge(.353))])
    polls = []
    runner._poll_tick = lambda: polls.append(next(ticks)) or polls[-1]
    tick = runner._monitor_row(dict(index=0, remaining_seconds=45, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 46
    assert [poll['remaining_seconds'] for poll in polls] == [47, 46, 46, 46, 45, 45, 44]
    assert runner.early_releases == [dict(index=0, unit_id=UNITS[0],
        remaining_seconds=45, observed_seconds=46)]


def test_axis_keeps_the_same_second_chain_after_an_early_release(calibration, tmp_path):
    """2026-11-29 02:10 replay: row 7 lost its 45 s window after row 6's wait.

    Row 6 (134601, 45 s) resets one display second early; the old code waited
    until 44 s to accept it, paused there, and row 7 (129501, 45 s) then read 44 s
    on its first tick and stopped. The early release is now accepted on the 45 s
    read, before the pause, so row 7's release still lands in its own second.
    """
    request = axis_request_for([
        row(45, UNITS[0], auto=True, set_by_unit={str(UNITS[1]): True}),
        row(45, UNITS[1], set_by_unit={str(UNITS[2]): True}),
    ])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot0, slot1 = display.index(UNITS[0]), display.index(UNITS[1])

    def gauges(slot, value):
        bars = [.5] * 5
        bars[slot] = value
        return bars

    ticks = iter([
        # Row 6: a persistent reset is read at 46 (one second early), then 45 has
        # no new reset of its own; the fallback is accepted on that read.
        ready_tick(47, ub_fractions=gauges(slot0, .37)),
        ready_tick(46, ub_fractions=gauges(slot0, .98)),
        ready_tick(46, ub_fractions=gauges(slot0, .02)),
        ready_tick(46, ub_fractions=gauges(slot0, .02)),
        ready_tick(45, ub_fractions=gauges(slot0, .02)),
        # Row 7: the state applied while paused at 45 resumes there, so its reset
        # still brackets the recorded 45 second.
        ready_tick(45, ub_fractions=gauges(slot1, .98)),
        ready_tick(45, ub_fractions=gauges(slot1, .02)),
        ready_tick(45, ub_fractions=gauges(slot1, .02)),
    ])
    runner._poll_tick = lambda: next(ticks)
    applied = []

    def apply_step(row):
        applied.append(row['index'])
        runner.current_auto = row['auto']
        runner.current_sets = dict(row['sets'])
        runner.last_applied = None

    runner._apply_step_state = apply_step
    evidence = runner.run_axis(resumed_for(request))
    assert applied == [0, 1]
    assert [step['index'] for step in evidence['executed']] == [0, 1]
    assert evidence['early_releases'] == [dict(index=0, unit_id=UNITS[0],
        remaining_seconds=45, observed_seconds=46)]


def test_resume_battle_retries_a_transient_read_miss(calibration, tmp_path):
    """2026-11-29 02:30: a cut-in hid the SET badge; retry the read, don't block.

    The battle read after '返回' sends no input, so a single recognition miss is
    provisional (tolerate_failure); the old call blocked the whole business scope
    on the first miss and the 15 s retry loop never ran.
    """
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    opening = dict(unit_ids=axis_contract.slots_of(request),
        sets=[False] * 5, auto=False, battle_speed=1)
    calls = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        calls.append((node, tolerate_failure))
        if node == 'AXOpeningResume':
            return dict(native_ok=True, nodes=[])
        if len([call for call in calls if call[0] == 'AXResumeConfirmed']) == 1:
            raise native.NativeInputNotSent(dict(native_ok=False), 'axis_runner_node_not_sent')
        return receipt_detail(dict(page='battle', unit_ids=opening['unit_ids'],
            sets=[False] * 5, auto=False))

    runner.run = run
    detail = runner.resume_battle(opening)
    assert detail['page'] == 'battle'
    assert calls == [('AXOpeningResume', False), ('AXResumeConfirmed', True),
        ('AXResumeConfirmed', True)]


def test_gauge_release_is_a_leftward_boundary_move():
    """The reading is the fill boundary, so a real leftward move is the release."""
    # 2026-11-28 01:47/01:51 replay: a TP grant filled the gauge and the SET-on
    # release happened between two polls, so the sampled drop was only 0.218 —
    # below the old 0.25 threshold, which missed a real release.
    assert module._gauge_released(.0, .218) is True
    # 90 % -> release -> recharged to 70 % is the shape a magnitude threshold
    # cannot express; as a boundary move it is a large, unambiguous left shift.
    assert module._gauge_released(.70, .90) is True
    assert module._gauge_released(.95, .90) is False
    # The calibrated step is three columns of the 119-px bar: two columns is the
    # jitter of a still bar, three is a release.
    columns = module.GAUGE_COLUMNS
    assert module._gauge_released(1 - 2 / columns, 1.0) is False
    assert module._gauge_released(1 - 3 / columns, 1.0) is True
    assert module._gauge_released(1 - 1 / columns, 1.0) is False
    assert module._gauge_released(None, .9) is False
    assert module._gauge_released(.0, None) is False


def test_tp_reading_is_the_fill_boundary_not_a_brightness_length(calibration):
    """Regression for the 2026-11-29 16:24 false release.

    Measured on a frozen live frame: filled columns are B253 G221 R64 (S≈189
    V≈251) and the empty track is B55 G50 R51 (S≈26 V≈55). The reading must be
    the fill boundary, so a brightness overlay cannot move it, and a wash
    towards white must leave the frame untrusted instead of reading as a reset
    (a single washed frame read 0.655 while 千爱瑠's gauge stayed full).
    """
    characters = module.AxisCharacters(request_from_document(document()), calibration)
    bars = calibration['pages']['battle']['ub']['tp_bars']
    width = bars[0][2]
    # BGR, as measured on the frozen frame: filled B253 G221 R64 / track B55 G50 R51.
    fill, track = (251, 221, 64), (55, 50, 51)

    def frame(columns):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        for x, y, bar_width, height in bars:
            image[y:y + height, x:x + bar_width] = track
            keep = max(0, min(bar_width, int(round(columns))))
            image[y:y + height, x:x + keep] = fill
        return image

    assert characters._tp_reading(frame(width), 0) == (1.0, 0)
    assert characters._tp_reading(frame(0), 0) == (0.0, 0)
    assert characters._tp_reading(frame(round(width * .655)), 0)[0] == pytest.approx(.655, abs=.01)
    # A dark overlay (pause-menu close, cut-in) scales the brightness only.
    full = frame(width)
    for factor in (.8, .6, .5):
        dimmed = np.clip(full.astype(np.float32) * factor, 0, 255).astype(np.uint8)
        assert characters._tp_reading(dimmed, 0) == (1.0, 0), factor
    # A wash towards white desaturates every column: no reading may come from it.
    for alpha in (.25, .35):
        washed = (full.astype(np.float32) * (1 - alpha) + 255 * alpha).astype(np.uint8)
        fraction, unknown = characters._tp_reading(washed, 0)
        assert unknown == width, alpha
        assert unknown > module.GAUGE_UNKNOWN_COLUMNS, alpha


def test_monitor_accepts_a_reset_sampled_well_below_the_old_drop_threshold(
        calibration, tmp_path):
    """2026-11-28 01:47/01:51: 31 s 格蕾丝 reset 0.218 -> 0.000 and stayed empty.

    The boundary rule no longer needs a magnitude special case for this shape.
    """
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])

    def gauge(value):
        bars = [.5] * 5
        bars[slot] = value
        return bars

    # The bar was hidden/partly filled at 32 and the TP grant plus the SET-on
    # release happened between two polls; the empty reset is the release.
    ticks = iter([ready_tick(32, ub_fractions=gauge(.218)),
        ready_tick(32, ub_fractions=gauge(.218)),
        ready_tick(31, ub_fractions=gauge(.0)), ready_tick(31, ub_fractions=gauge(.0)),
        ready_tick(31, ub_fractions=gauge(.0))])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=31, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 31
    assert runner.early_releases == []


def test_monitor_prefers_a_release_inside_the_recorded_second(calibration, tmp_path):
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    mid = [.5] * 5
    mid[slot] = .3
    # An early release at 72 is remembered, then the recorded second shows its own
    # release; that one wins and the early release stays out of the evidence.
    ticks = iter([ready_tick(72, ub_fractions=full), ready_tick(72, ub_fractions=empty),
        ready_tick(72, ub_fractions=mid), ready_tick(71, ub_fractions=mid),
        ready_tick(71, ub_fractions=full), ready_tick(71, ub_fractions=empty),
        ready_tick(71, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 71
    assert runner.early_releases == []


def test_monitor_ignores_a_washed_frame_caused_by_a_cut_in(calibration, tmp_path):
    """A washed frame is dropped as evidence instead of read as a reset.

    Regression for 2026-11-29 16:24: step 13 at 23 s was confirmed right after
    碧's release because one washed frame read 0.655 while the gauge stayed full
    for another 35 polls.
    """
    request = axis_request_for([row(68, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    washed = [.655] * 5          # the bloom's own reading: neither filled nor empty
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(68, ub_fractions=full),
        ready_tick(68, ub_fractions=washed, gauges_trusted=False, ub_unknown=[40] * 5),
        ready_tick(68, ub_fractions=full),         # bloom cleared, gauge unchanged
        ready_tick(68, ub_fractions=empty),        # the real reset
        ready_tick(68, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=68, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 68
    assert runner.hud_artifacts == 1
    assert runner.artifact_evidence[0]['slot'] == slot
    assert runner.artifact_evidence[0]['unknown'] == [40] * 5
    # The washed frame never became the baseline: the real reset is still measured
    # against the last trusted reading.
    assert runner.release_evidence[0]['previous'] == .98
    assert runner.release_evidence[0]['observed'] == 68


def test_monitor_recovers_a_release_hidden_behind_a_washed_frame(calibration, tmp_path):
    """A queued UB can reset its bar while the screen is washed; recover it later."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    washed = [0.0] * 5
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(71, ub_fractions=full),
        washed_tick(71, ub_fractions=washed),    # the bloom hides the reset
        washed_tick(71, ub_fractions=washed),
        ready_tick(70, ub_fractions=empty),      # bloom gone, the bar stays empty
        ready_tick(70, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 70
    assert runner.release_evidence[0]['previous'] == .98
    assert runner.release_evidence[0]['observed'] == 70
    assert runner.dim_releases == []
    assert runner.unconfirmed_steps == []


def test_monitor_does_not_accept_a_washed_frame_without_a_real_reset(calibration, tmp_path):
    """A washed frame followed by a refilled gauge is not a release."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    washed = [0.0] * 5
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(71, ub_fractions=full),
        washed_tick(71, ub_fractions=washed),
        ready_tick(71, ub_fractions=full),
        ready_tick(70, ub_fractions=full),
        ready_tick(70, ub_fractions=empty),
        ready_tick(70, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 70
    assert runner.hud_artifacts >= 1
    assert runner.dim_releases == []
    assert runner.unconfirmed_steps == []
    assert runner.release_evidence[0]['observed'] == 70


def test_monitor_accepts_a_release_whose_bracket_crosses_the_recorded_second(calibration, tmp_path):
    """Only the recorded second counts: the drop bracket must include it."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    # The reset became visible while the countdown was reading 70..71: the drop
    # bracket includes the recorded 71 s, so it is that second's release.
    ticks = iter([ready_tick(72, ub_fractions=full), ready_tick(71, ub_fractions=full),
        ready_tick(70, ub_fractions=empty), ready_tick(70, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 70
    assert runner.release_evidence[0]['observed'] == 70
    assert runner.unconfirmed_steps == []


def test_monitor_stops_when_the_release_is_only_seen_after_the_recorded_second(
        calibration, tmp_path):
    """A release read a second late means the axis is out of sync: stop."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(71, ub_fractions=full), ready_tick(70, ub_fractions=full),
        ready_tick(69, ub_fractions=empty), ready_tick(69, ub_fractions=empty),
        ready_tick(68, ub_fractions=empty), ready_tick(68, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    with pytest.raises(RuntimeError, match='axis_runner_miss:ub_release:71'):
        runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert runner.late_releases == []


def test_monitor_recovers_a_reset_hidden_until_after_the_next_row_target(calibration, tmp_path):
    """A washed-out reset must survive the same-second next row's give-up point.

    2026-11-29 14:16 live: the 51 s reset of 碧（驾驶员）was replaced by "未确认" because
    the next row's target (50 s) ended the window while the overlay still covered the bar.
    """
    request = axis_request_for([row(51, UNITS[0]), row(50, UNITS[1])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    other = display.index(UNITS[1])
    full = [.5] * 5
    full[slot] = .98
    washed = [0.0] * 5
    empty = [.5] * 5
    empty[slot] = .02
    empty[other] = .98
    ticks = iter([ready_tick(51, ub_fractions=full),
        washed_tick(51, ub_fractions=washed),   # overlay hides the reset
        washed_tick(50, ub_fractions=washed),
        washed_tick(50, ub_fractions=washed),
        ready_tick(50, ub_fractions=empty),     # overlay gone, the bar stays empty
        ready_tick(50, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=51, unit_id=UNITS[0],
        next_target=50, late_floor=49), display)
    assert tick['remaining_seconds'] == 50
    # The give-up point is deferred while the HUD is washed out, so the reset is
    # confirmed inside the post-target grace window instead of being lost.
    assert runner.late_releases[0]['observed_seconds'] == 50
    assert runner.unconfirmed_steps == []


def test_monitor_keeps_the_baseline_through_differently_washed_frames(calibration, tmp_path):
    """A weakly and a strongly washed frame are both non-evidence, not a reset."""
    request = axis_request_for([row(51, UNITS[0]), row(50, UNITS[1])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    other = display.index(UNITS[1])
    full = [.5] * 5
    full[slot] = .98
    partly = [.5] * 5
    partly[slot] = .5
    partly[other] = .5
    empty = [.5] * 5
    empty[slot] = .02
    empty[other] = .98
    ticks = iter([ready_tick(51, ub_fractions=full),
        ready_tick(51, ub_fractions=partly, gauges_trusted=False, ub_unknown=[8] * 5),
        ready_tick(51, ub_fractions=[0.0] * 5, gauges_trusted=False, ub_unknown=[60] * 5),
        ready_tick(50, ub_fractions=empty),   # overlay gone, bar stays empty
        ready_tick(50, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(index=0, remaining_seconds=51, unit_id=UNITS[0],
        next_target=50, late_floor=49), display)
    assert tick['remaining_seconds'] == 50
    assert runner.hud_artifacts == 2
    # The first trusted frame is bracketed 51..50, so the reset is confirmed on the
    # recorded second from the pre-overlay baseline.
    assert runner.release_evidence[0]['previous'] == .98
    assert runner.release_evidence[0]['observed'] == 50
    assert runner.unconfirmed_steps == []


def test_monitor_stops_without_a_release_after_the_grace_window(calibration, tmp_path):
    """A release that never shows up stops the axis: continuing would be wrong."""
    request = axis_request_for([row(71, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    ticks = iter([ready_tick(71, ub_fractions=[.97] * 5),
        ready_tick(70, ub_fractions=[.97] * 5),
        ready_tick(69, ub_fractions=[.97] * 5),
        ready_tick(68, ub_fractions=[.97] * 5),
        ready_tick(68, ub_fractions=[.97] * 5)])
    runner._poll_tick = lambda: next(ticks)
    with pytest.raises(RuntimeError, match='axis_runner_miss:ub_release:71'):
        runner._monitor_row(dict(index=0, remaining_seconds=71, unit_id=UNITS[0]), display)
    assert runner.unconfirmed_steps == [dict(index=0, unit_id=UNITS[0],
        remaining_seconds=71, observed_seconds=69)]
    assert runner.late_releases == []


def test_monitor_has_no_wall_clock_budget_while_the_countdown_advances(
        calibration, tmp_path, monkeypatch):
    """A slow battle is never cut short by wall time; only a frozen countdown stops it."""
    clock = dict(now=1000.0)
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    request = axis_request_for([row(35, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    slot = display.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    # One game second per 60 wall seconds: reaching the recorded second takes
    # 360 s of wall time, far beyond the retired 300 s battle budget, and the
    # row must still be executed because the countdown keeps advancing.
    queue = iter([(40, full), (39, full), (38, full), (37, full), (36, full),
                  (35, empty), (35, empty)])

    def poll():
        clock['now'] += 60
        remaining, gauge = next(queue)
        return ready_tick(remaining, ub_fractions=list(gauge))

    runner._poll_tick = poll
    tick = runner._monitor_row(dict(remaining_seconds=35, unit_id=UNITS[0]), display)
    assert tick['remaining_seconds'] == 35
    assert clock['now'] == 1000.0 + 7 * 60


@pytest.mark.parametrize('unit_id', [UNITS[0], 0])
def test_monitor_stops_when_the_countdown_makes_no_progress(
        calibration, tmp_path, monkeypatch, unit_id):
    clock = dict(now=1000.0)
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    request = axis_request_for([row(35, unit_id, delay_ms=None if unit_id else 200)])
    runner = axis_runner(calibration, request, tmp_path)
    runner.last_clock = 40

    def poll():
        clock['now'] += module.BATTLE_STALL_SECONDS
        return ready_tick(40, ub_fractions=[.5] * 5)

    runner._poll_tick = poll
    with pytest.raises(RuntimeError, match='axis_runner_axis_stalled:35:40:120'):
        runner._monitor_row(dict(remaining_seconds=35, unit_id=unit_id,
            delay_ms=None if unit_id else 200), axis_contract.slots_of(request))


@pytest.mark.parametrize('delay_ms', [200, 1000])
def test_monitor_waits_for_the_delay_point_then_sleeps_its_delay(
        calibration, tmp_path, monkeypatch, delay_ms):
    sleeps = []
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: sleeps.append(seconds))
    request = axis_request_for([row(71, 0, delay_ms=delay_ms)])
    runner = axis_runner(calibration, request, tmp_path)
    ticks = iter([ready_tick(72), ready_tick(71)])
    runner._poll_tick = lambda: next(ticks)
    tick = runner._monitor_row(dict(remaining_seconds=71, unit_id=0, delay_ms=delay_ms),
        axis_contract.slots_of(request))
    assert tick['remaining_seconds'] == 71
    assert sleeps[-1] == delay_ms / 1000


def test_state_step_applies_the_absolute_state_and_updates_tracking(calibration, tmp_path):
    request = axis_request_for([row(55, 0, auto=True, set_by_unit={str(UNITS[0]): True},
                                  delay_ms=200)])
    runner = axis_runner(calibration, request, tmp_path)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(
        native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    paused = opening_state(request, sets=[False] * 5, auto=False, speed=1)
    runner._read_opening = lambda: paused
    display = axis_contract.slots_of(request)
    final = dict(paused, sets=[uid == UNITS[0] for uid in display], auto=True)
    runner._apply_state = lambda state, **params: (
        final, [dict(control='set'), dict(control='auto')])
    runner._resume_from_pause = lambda state: ready_tick(54, auto=True)
    runner._apply_step_state(dict(auto=True,
        sets={unit: unit == UNITS[0] for unit in UNITS}))
    display = axis_contract.slots_of(request)
    assert runner.set_actions == [dict(control='set'), dict(control='auto')]
    assert runner.current_auto is True
    assert runner.current_sets == {uid: uid == UNITS[0] for uid in display}


def test_state_step_maps_sets_through_the_measured_paused_order(calibration, tmp_path):
    """SET flags follow the order the paused menu showed, not the saved slots."""
    request = axis_request_for([row(55, 0, auto=True, delay_ms=200)])
    runner = axis_runner(calibration, request, tmp_path)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(
        native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    measured = list(reversed(axis_contract.slots_of(request)))
    paused = dict(unit_ids=measured, sets=[False] * 5, auto=False, battle_speed=1)
    runner._read_opening = lambda: paused
    final = dict(paused, sets=[uid == UNITS[0] for uid in measured], auto=True)
    runner._apply_state = lambda state, **params: (final, [dict(control='auto')])
    runner._resume_from_pause = lambda state: ready_tick(54, auto=True)
    runner._apply_step_state(dict(auto=True, sets={unit: unit == UNITS[0] for unit in UNITS}))
    assert runner.current_sets == {uid: uid == UNITS[0] for uid in measured}
    assert runner.last_applied['flags'] == [uid == UNITS[0] for uid in measured]


def test_axis_tracks_gauges_in_the_measured_battle_order(calibration, tmp_path):
    """The UB gauge slot comes from the measured HUD order, not the saved axis."""
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    measured = list(reversed(axis_contract.slots_of(request)))
    resumed = dict(unit_ids=measured,
        sets=[request['set_by_unit'][str(unit)] for unit in measured],
        auto=request['auto'], battle_speed=request['battle_speed'])
    slot = measured.index(UNITS[0])
    full = [.5] * 5
    full[slot] = .98
    empty = [.5] * 5
    empty[slot] = .02
    ticks = iter([ready_tick(56, ub_fractions=full), ready_tick(55, ub_fractions=empty),
        ready_tick(55, ub_fractions=empty)])
    runner._poll_tick = lambda: next(ticks)
    seen = []
    monitor = runner._monitor_row

    def recorded(row, display):
        seen.append(tuple(display))
        return monitor(row, display)

    runner._monitor_row = recorded
    evidence = runner.run_axis(resumed)
    assert seen == [tuple(measured)]
    assert runner.axis_display == measured
    assert [entry['index'] for entry in evidence['executed']] == [0]


def test_open_pause_retries_a_swallowed_menu_click(calibration, tmp_path):
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    attempts = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        attempts.append(node)
        if len(attempts) == 1:
            raise module.native.NativeInputNotSent(dict(native_ok=False, nodes=[]))
        return dict(native_ok=True, nodes=[])

    runner.run = run
    runner._poll_tick = lambda: ready_tick(55)
    runner._countdown_moving = lambda **kwargs: True
    waits = iter(['AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(waits)
    paused = opening_state(request, sets=[False] * 5, auto=False, speed=1)
    runner._read_opening = lambda: paused
    assert runner._open_pause() == paused
    assert attempts == ['AXOpenMenu', 'AXOpenMenu']


def test_open_pause_never_reclicks_an_unknown_menu_click(calibration, tmp_path):
    """native_ok=False without proof is an unknown outcome: read, never re-click."""
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    clicks = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        clicks.append(node)
        raise RuntimeError('axis_runner_input_outcome_unknown:' + node)

    runner.run = run
    runner.choose = lambda names, *, timeout=4000: 'AXPage_battle'
    with pytest.raises(RuntimeError, match='axis_runner_pause_unverified'):
        runner._open_pause()
    # The page read shows a live battle, so the pause cannot be confirmed and the
    # click is not re-sent.
    assert clicks == ['AXOpenMenu']


def test_open_pause_uses_an_already_open_menu_after_an_unknown_click(calibration, tmp_path):
    """An unknown click that did open the menu is confirmed by the page read."""
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    clicks = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        clicks.append(node)
        raise RuntimeError('axis_runner_input_outcome_unknown:' + node)

    runner.run = run
    runner.choose = lambda names, *, timeout=4000: 'AXPage_paused'
    paused = opening_state(request, sets=[False] * 5, auto=False, speed=1)
    runner._read_opening = lambda: paused
    assert runner._open_pause() is paused
    assert clicks == ['AXOpenMenu']


def test_open_pause_does_not_reclick_after_a_sent_click_never_shows_the_menu(
        calibration, tmp_path):
    """A sent 菜单 click whose paused page never appears is not re-sent either."""
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    calls = []
    runner.run = lambda node, **kwargs: calls.append(node) or dict(native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: (_ for _ in ()).throw(
        RuntimeError('axis_runner_page_timeout:AXPage_paused'))
    with pytest.raises(RuntimeError, match='axis_runner_pause_unverified'):
        runner._open_pause()
    assert calls == ['AXOpenMenu']


def test_pause_at_01_reads_the_page_after_an_unknown_menu_click(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(1, damage=5)
    clicks = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        clicks.append(node)
        raise RuntimeError('axis_runner_input_outcome_unknown:' + node)

    runner.run = run
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    assert runner.pause_at_01() == dict(remaining_seconds=1, damage=5, paused=True)
    assert clicks == ['AXOpenMenu']


def test_pause_at_01_does_not_reclick_an_unknown_menu_click(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._poll_tick = lambda: ready_tick(1, damage=5)
    clicks = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        clicks.append(node)
        raise RuntimeError('axis_runner_input_outcome_unknown:' + node)

    runner.run = run
    runner.wait = lambda names, *, seconds=30: (_ for _ in ()).throw(
        RuntimeError('axis_runner_page_timeout:AXPage_paused'))
    with pytest.raises(RuntimeError, match='axis_runner_pause_unverified'):
        runner.pause_at_01()
    assert clicks == ['AXOpenMenu']


def test_read_opening_retries_a_transient_paused_miss(calibration, tmp_path):
    """2026-11-29 05:14: a read miss is provisional, not a scope-blocking failure."""
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    calls = []
    reading = dict(unit_ids=[1, 2, 3, 4, 5], sets=[False] * 5, auto=False, battle_speed=2)

    def run(node, *, click=False, record=True, tolerate_failure=False):
        calls.append((node, tolerate_failure))
        if len(calls) == 1:
            raise native.NativeInputNotSent(dict(native_ok=False, nodes=[]))
        return receipt_detail(reading)

    runner.run = run
    assert runner._read_opening() == reading
    assert calls == [('AXOpeningRead', True), ('AXOpeningRead', True)]


def test_open_pause_resumes_a_frozen_cutin_then_reads(calibration, tmp_path):
    """A card stuck dimmed by a paused cut-in: resume briefly, pause, read again."""
    request = axis_request_for([row(55, UNITS[0])])
    runner = axis_runner(calibration, request, tmp_path)
    calls = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        calls.append(node)
        return dict(native_ok=True, nodes=[])

    runner.run = run
    runner.tasker.resource.override_pipeline = lambda nodes: True
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    reads = iter([RuntimeError('axis_runner_paused_set_unknown'), dict(page='paused')])

    def read():
        value = next(reads)
        if isinstance(value, Exception):
            raise value
        return value

    runner._read_opening = read
    runner._countdown_moving = lambda **kwargs: True
    ticks = iter([ready_tick(54), ready_tick(53)])
    runner._poll_tick = lambda: next(ticks)
    assert runner._open_pause() == dict(page='paused')
    assert calls == ['AXOpenMenu', 'AXLeavePause', 'AXOpenMenu']


def test_pause_for_user_leaves_an_already_paused_battle(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    calls = []
    runner.choose = lambda names, timeout=4000: 'AXPage_paused'
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: calls.append(node)
    evidence = runner.pause_for_user()
    assert evidence['paused'] is True and evidence['page'] == 'AXPage_paused'
    assert calls == []


def test_pause_for_user_opens_the_menu_from_a_live_battle(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    calls = []
    runner.choose = lambda names, timeout=4000: 'AXPage_battle'
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: calls.append(node)
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    evidence = runner.pause_for_user()
    assert calls == ['AXOpenMenu'] and evidence['paused'] is True


def test_stop_pauses_the_battle_and_emits_a_notice(calibration, axis_request, tmp_path,
        monkeypatch):
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None
    runner.wait = lambda names, *, seconds=30: 'AXPage_boss_detail'
    def run(node, *, click=False, record=True, tolerate_failure=False):
        if node == 'AXStartBattle':
            runner.battle_start = 'sent'
        return dict(native_ok=True, nodes=[])

    runner.run = run
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    runner._read_opening = lambda: opening_state(axis_request, sets=[False] * 5, auto=False, speed=1)
    runner._apply_opening = lambda state: (state, [])
    runner.resume_battle = lambda final: dict(final)
    runner.run_axis = lambda resumed: (_ for _ in ()).throw(
        RuntimeError('axis_runner_miss:ub_release:55:' + str(UNITS[0])))
    runner.pause_for_user = lambda: dict(attempted=True, paused=True, page='AXPage_battle')
    notices = []
    monkeypatch.setattr(module.player_log, 'notice',
        lambda message, level='warn': notices.append((message, level)))
    monkeypatch.setattr(module.player_log, 'text', lambda message: None)
    result = runner.run_startup()
    assert result['outcome'] == 'stopped' and result['cleanup'] is None
    assert result['paused_for_user'] is True
    assert result['pause'] == dict(attempted=True, paused=True, page='AXPage_battle')
    assert notices and '已暂停战斗' in notices[0][0] and notices[0][1] == 'warn'


def test_tick_treats_a_recognition_miss_as_an_unreadable_frame(calibration, tmp_path):
    """A HUD recognition miss must not block the borrowed context."""
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    calls = []

    def run(node, *, click=False, record=True, tolerate_failure=False):
        calls.append((node, tolerate_failure))
        raise RuntimeError('Borrowed Context stopped or blocked; outcome unknown')

    runner.run = run
    tick = runner._tick()
    assert tick['page'] == 'unknown' and tick['remaining_seconds'] is None
    assert calls == [('AXBattleTick', True)]


def test_poll_tick_treats_unreadable_frames_as_transient_then_stops(calibration, tmp_path,
        monkeypatch):
    monkeypatch.setattr(module, 'MAX_READ_FAILURES', 2)
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._tick = lambda: dict(page='unknown', result=False)
    assert runner._poll_tick() is None
    assert runner._poll_tick() is None
    with pytest.raises(RuntimeError, match='axis_runner_tick_page_unknown'):
        runner._poll_tick()


def test_run_classifies_a_tolerated_node_miss_from_its_receipt(calibration, axis_request,
        tmp_path, monkeypatch):
    runner = runner_for(calibration, axis_request, tmp_path)
    # A receipt that proves the guarded node failed before any action is the only
    # retryable class: it carries the failed node and no action record at all.
    proven = dict(native_ok=False, tasker_inited=True, task_id=7,
        nodes=[dict(name='AXOpenMenu', completed=False, action=None, recognition={})])
    monkeypatch.setattr(module.native, 'run',
        lambda tasker, node, **kwargs: dict(proven))
    with pytest.raises(module.native.NativeInputNotSent):
        runner.run('AXOpenMenu', click=True, tolerate_failure=True)
    # A missing/empty receipt cannot prove the recognition failed: unknown outcome,
    # no retry classification.
    monkeypatch.setattr(module.native, 'run',
        lambda tasker, node, **kwargs: dict(native_ok=False, nodes=[]))
    with pytest.raises(RuntimeError, match='axis_runner_input_outcome_unknown:AXOpenMenu'):
        runner.run('AXOpenMenu', click=True, tolerate_failure=True)
    # A recorded action - even a failed one - is not proof that no input started.
    attempted = dict(native_ok=False, tasker_inited=True, task_id=8,
        nodes=[dict(name='AXOpenMenu', completed=False,
            action=dict(name='AXOpenMenu', success=False), recognition={})])
    monkeypatch.setattr(module.native, 'run',
        lambda tasker, node, **kwargs: dict(attempted))
    with pytest.raises(RuntimeError, match='axis_runner_input_outcome_unknown:AXOpenMenu'):
        runner.run('AXOpenMenu', click=True, tolerate_failure=True)
    # Without the tolerance the strict path cannot prove the outcome.
    monkeypatch.setattr(module.native, 'run',
        lambda tasker, node, **kwargs: dict(native_ok=False, nodes=[]))
    with pytest.raises(RuntimeError, match='outcome unknown'):
        runner.run('AXOpenMenu', click=True)


def test_wait_result_polls_until_the_result_page(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    ticks = iter([dict(result=False, remaining_seconds=10), dict(result=True)])
    runner._tick = lambda: next(ticks)
    detail = dict(page='result', title='RESULT', victory=None, damage=None, score=None,
        ratio=None, unconfirmed=['damage'])
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: receipt_detail(detail)
    assert runner.wait_result(seconds=5) == detail
    assert messages == ['打轴器：已读取战斗结果页，正在确认返回页面。']


def test_wait_result_next_step_false_logs_the_result_page_ending(calibration, tmp_path,
        monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    ticks = iter([dict(result=False, remaining_seconds=10), dict(result=True)])
    runner._tick = lambda: next(ticks)
    detail = result_page_detail()
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: receipt_detail(detail)
    assert runner.wait_result(seconds=5, next_step=False) == detail
    assert messages == ['打轴器：已读取战斗结果页，按结束设置停在结果页，不点击“下一步”。']


def test_wait_result_stops_when_no_result_page_appears(calibration, tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'RESULT_SECONDS', 0)
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner._tick = lambda: dict(result=False, remaining_seconds=10)
    with pytest.raises(RuntimeError, match='axis_runner_result_unverified'):
        runner.wait_result(seconds=0)


def test_return_to_list_confirms_the_training_list(calibration, tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(module.player_log, 'text', lambda message: messages.append(message))
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    events = []
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: events.append(node) or dict(
        native_ok=True, nodes=[])
    hits = iter(['AXPage_result', 'AXPage_training_list'])
    runner.choose = lambda names, timeout=4000: next(hits)
    assert runner.return_to_list() == 'AXPage_training_list'
    assert events == ['AXResultNext']
    assert messages == ['打轴器：已确认“下一步”返回训练场列表。']


def test_return_to_list_reports_a_boss_detail_page(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(native_ok=True, nodes=[])
    hits = iter(['AXPage_boss_detail'])
    runner.choose = lambda names, timeout=4000: next(hits)
    assert runner.return_to_list(seconds=5) == 'AXPage_boss_detail'


def test_return_to_list_accepts_the_clan_lobby_only_for_the_clan_variant(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(native_ok=True, nodes=[])
    seen = []

    def choose(names, timeout=4000):
        seen.append(tuple(names))
        return 'AXPage_clan_lobby'

    runner.choose = choose
    assert runner.return_to_list(seconds=5) == 'AXPage_clan_lobby'
    assert 'AXPage_clan_lobby' not in seen[0]
    assert runner.return_to_list(seconds=5, clan=True) == 'AXPage_clan_lobby'
    assert 'AXPage_clan_lobby' in seen[-1]


def test_return_to_list_fails_closed_when_no_page_is_confirmed(calibration, tmp_path):
    runner = axis_runner(calibration, axis_request_for([row(55, UNITS[0])]), tmp_path)
    runner.run = lambda node, *, click=False, record=True, tolerate_failure=False: dict(native_ok=True, nodes=[])
    with pytest.raises(RuntimeError, match='axis_runner_return_unverified'):
        runner.return_to_list(seconds=0)


def test_cleanup_abandons_a_paused_battle(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []
    pages = iter(['AXPage_paused', 'AXPage_abandon', 'AXPage_training_list'])
    runner.choose = lambda names, timeout=4000: events.append('choose') or next(pages)
    runner.run = lambda node, *, click=False: events.append(node) or dict(native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: pages_next(names)
    seen = []

    def pages_next(names):
        seen.append(names)
        return names[0]

    evidence = runner.cleanup()
    assert evidence == dict(attempted=True, page='AXPage_training_list')
    assert events == ['choose', 'AXAbandon', 'choose', 'AXAbandonConfirm', 'choose']


def test_cleanup_presses_next_step_on_the_result_page(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []
    pages = iter(['AXPage_result', 'AXPage_training_list'])
    runner.choose = lambda names, timeout=4000: events.append(('choose', tuple(names))) or next(pages)
    runner.run = lambda node, *, click=False: events.append(('run', node)) or dict(native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: names[0]
    evidence = runner.cleanup()
    assert evidence == dict(attempted=True, page='AXPage_training_list')
    assert events[1] == ('run', 'AXResultNext')


def test_cleanup_leaves_the_result_page_for_the_result_endings(calibration, axis_request, tmp_path):
    """结算页 / 01暂停 never press 下一步, even on the early-end failure cleanup."""
    runner = runner_for(calibration, axis_request, tmp_path)
    events = []
    pages = iter(['AXPage_result'])
    runner.choose = lambda names, timeout=4000: events.append(('choose', tuple(names))) or next(pages)
    runner.run = lambda node, *, click=False: events.append(('run', node)) or dict(
        native_ok=True, nodes=[])
    evidence = runner.cleanup(next_step=False)
    assert evidence == dict(attempted=True, page='AXPage_result')
    assert events == [('choose', ('AXPage_boss_detail', 'AXPage_training_list',
        'AXPage_formation', 'AXPage_battle', 'AXPage_paused', 'AXPage_abandon',
        'AXPage_character_detail', 'AXPage_result', 'AXPage_extension'))]


def test_open_pause_freezes_immediately_and_waits_only_on_retry(calibration, axis_request, tmp_path):
    """The first pause click must not wait for the countdown to tick.

    2026-11-29 09:29 live: waiting for the countdown before the first pause
    pushed every state apply 1-3 countdown seconds late, the party's UB timing
    drifted and the axis ended 11/19. Pausing immediately kept every resumed
    clock equal to its recorded second.
    """
    runner = runner_for(calibration, axis_request, tmp_path)
    calls = []
    runner._countdown_moving = lambda **kwargs: calls.append('countdown')
    runner.run = lambda node, **kwargs: calls.append(('run', node)) or dict(native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: calls.append(('wait', names[0])) or 'AXPage_paused'
    state = dict(unit_ids=module.slots_of(axis_request), sets=[True] * 5, auto=False, battle_speed=2)
    runner._read_opening = lambda: state
    assert runner._open_pause() is state
    assert calls == [('run', 'AXOpenMenu'), ('wait', 'AXPage_paused')]


def test_open_pause_waits_for_countdown_only_after_a_failed_read(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    calls = []
    runner._countdown_moving = lambda **kwargs: calls.append('countdown')
    runner._settle_battle = lambda: calls.append('settle')
    runner.run = lambda node, **kwargs: dict(native_ok=True, nodes=[])
    runner.wait = lambda names, *, seconds=30: 'AXPage_paused'
    state = dict(unit_ids=module.slots_of(axis_request), sets=[True] * 5, auto=False, battle_speed=2)
    reads = iter([RuntimeError('axis_runner_paused_set_unknown'), state])

    def read():
        item = next(reads)
        if isinstance(item, BaseException):
            raise item
        return item

    runner._read_opening = read
    assert runner._open_pause() is state
    assert calls.count('countdown') == 1 and calls.count('settle') == 1


def test_resume_returns_first_readable_tick_without_waiting_for_auto(calibration, axis_request, tmp_path):
    """The paused readback already verified AUTO; re-reading it after resume costs clock."""
    runner = runner_for(calibration, axis_request, tmp_path)
    runner._param = lambda *args, **kwargs: None
    runner.run = lambda node, **kwargs: dict(native_ok=True, nodes=[])
    tick = dict(page='battle', result=False, remaining_seconds=51, auto=None)
    runner._poll_tick = lambda: tick
    state = dict(unit_ids=module.slots_of(axis_request), sets=[True] * 5, auto=False, battle_speed=2)
    assert runner._resume_from_pause(state) is tick


def test_startup_reports_a_battle_that_ended_before_the_axis(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None
    runner.run = lambda node, *, click=False: (
        setattr(runner, 'battle_start', 'sent') if node == 'AXStartBattle' else None
    ) or dict(native_ok=True, nodes=[dict(name=node, completed=True)])
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(axis_request), sets=[False] * 5, auto=False,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening, battle_speed=1)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)

    def early(resumed):
        raise module.AxisBattleFinished(dict(result=True), step=dict(index=2, target=55))

    runner.run_axis = early
    runner.wait_result = lambda **kwargs: dict(page='result', title='RESULT', victory=None,
        damage=100, score=200, ratio='1.00%', unconfirmed=[])
    runner.return_to_list = lambda **kwargs: 'AXPage_training_list'
    result = runner.run_startup()
    # The battle ended by itself and the runner still read the result and
    # returned to the list: a clean finish with an early-end warning, no manual
    # handling (2026-11-29 unattended-run requirement).
    assert result['outcome'] == 'complete'
    assert result.get('error') is None
    assert result['supported_chain_complete'] is False
    assert result['early_end']['reason'].startswith('axis_runner_battle_finished_early')
    assert result['result_page']['title'] == 'RESULT' and result['returned_to_list'] is True
    assert result['cleanup'] == dict(attempted=True, page='AXPage_training_list', battle_ended=True)


def test_readback_words_name_the_differing_controls():
    readback = dict(fields=dict(
        battle_speed=dict(expected=2, actual=1),
        sets=dict(expected=[True, False], actual=[True, True]),
        auto=dict(expected=False, actual=None)))
    assert axis_contract.readback_words(readback) == (
        '倍速（期望 2，实际 1）、SET（期望 [开,关]，实际 [开,开]）、AUTO（期望 关，实际 读不到）')
    assert axis_contract.readback_words(None) == ''


def test_battle_step_adopts_the_other_executable_speed(calibration, tmp_path):
    request = axis_request_for([row(67, UNITS[0], auto=False)], speed=2, auto=False)
    runner = runner_for(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    paused = opening_state(request, sets=[False] * 5, auto=False, speed=1)
    final = opening_state(request, sets=[True] * 5, auto=False, speed=1)
    runner._toggle = lambda node, *, params, confirmed: dict(confirmed)
    runner._read_opening = lambda: final
    state, actions = runner._apply_state(paused, target_auto=False,
        target_sets={unit: True for unit in display}, target_speed=None)
    # A battle-time row only applies AUTO/SET, so the game's slower supported
    # speed is adopted and recorded instead of stopping the axis.
    assert state['battle_speed'] == 1
    assert [action['control'] for action in actions] == ['set'] * 5
    assert runner.speed_reads == [dict(step=None, requested=2, observed=1)]
    assert runner.noted_speed == 1 and runner.readback_failure is None


def test_battle_step_refuses_four_times_speed(calibration, tmp_path):
    request = axis_request_for([row(67, UNITS[0], auto=False)], speed=2, auto=False)
    runner = runner_for(calibration, request, tmp_path)
    display = axis_contract.slots_of(request)
    paused = opening_state(request, sets=[False] * 5, auto=False, speed=2)
    final = opening_state(request, sets=[True] * 5, auto=False, speed=4)
    runner._toggle = lambda node, *, params, confirmed: dict(confirmed)
    runner._read_opening = lambda: final
    with pytest.raises(RuntimeError, match='axis_runner_battle_speed_unsupported:4'):
        runner._apply_state(paused, target_auto=False,
            target_sets={unit: True for unit in display}, target_speed=None)


def test_opening_readback_names_the_mismatched_field(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    target_sets = {unit: axis_request['set_by_unit'][str(unit)]
                   for unit in axis_contract.units_of(axis_request)}
    display = axis_contract.slots_of(axis_request)
    initial = opening_state(axis_request, sets=[False] * 5, auto=True, speed=1)
    final = opening_state(axis_request, sets=[target_sets[unit] for unit in display],
        auto=True, speed=1)
    runner._toggle = lambda node, *, params, confirmed: dict(confirmed)
    runner._read_opening = lambda: final
    # The opening still requires the requested speed, but now names the field.
    with pytest.raises(RuntimeError, match='axis_runner_opening_readback_mismatch:battle_speed'):
        runner._apply_opening(initial)
    assert runner.readback_failure == dict(
        expected=dict(unit_ids=display, sets=[target_sets[unit] for unit in display],
            auto=True, battle_speed=2),
        actual=dict(unit_ids=display, sets=[target_sets[unit] for unit in display],
            auto=True, battle_speed=1),
        fields=dict(battle_speed=dict(expected=2, actual=1)))


def test_startup_stop_report_keeps_the_readback_detail(calibration, axis_request, tmp_path):
    runner = runner_for(calibration, axis_request, tmp_path)
    runner.configure = lambda: None
    runner.run = lambda node, *, click=False: (
        setattr(runner, 'battle_start', 'sent') if node == 'AXStartBattle' else None
    ) or dict(native_ok=True, nodes=[dict(name=node, completed=True)])
    pages = iter(['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused'])
    runner.wait = lambda names, *, seconds=30: next(pages)
    runner.form_team = lambda: dict(member_count=5, unit_ids=axis_contract.slots_of(axis_request))
    runner.read_clock = lambda: 89
    opening = dict(unit_ids=axis_contract.slots_of(axis_request), sets=[True] * 5, auto=True,
        battle_speed=2)
    runner._read_opening = lambda: dict(opening)
    runner._apply_opening = lambda state: (opening, [])
    runner.resume_battle = lambda final: dict(opening)

    def mismatch(resumed):
        runner.readback_failure = dict(expected=dict(auto=True), actual=dict(auto=False),
            fields=dict(auto=dict(expected=True, actual=False)))
        raise RuntimeError('axis_runner_opening_readback_mismatch:auto')

    runner.run_axis = mismatch
    runner.pause_for_user = lambda: dict(attempted=True, paused=True, page='AXPage_paused')
    result = runner.run_startup()
    assert result['outcome'] == 'stopped' and result['paused_for_user'] is True
    assert result['error'] == 'axis_runner_opening_readback_mismatch:auto'
    assert result['readback'] == dict(expected=dict(auto=True), actual=dict(auto=False),
        fields=dict(auto=dict(expected=True, actual=False)))
    stopped = json.loads(next(tmp_path.glob('*-stopped.json')).read_text(encoding='utf-8'))
    assert stopped['readback']['fields']['auto'] == dict(expected=True, actual=False)







# --------------------------------------------------------------------------
# owner channel bounds and child stream encoding
# --------------------------------------------------------------------------
def max_size_request():
    doc = document()
    doc['axis'] = [dict(remaining_seconds=89 - (index % 90), unit_id=TEAM[index % 5] if index % 7 else 0,
        action='ub', auto=(None if index % 3 else bool(index % 2)),
        set_by_unit={str(unit): bool((index + offset) % 2) for offset, unit in enumerate(TEAM)},
        delay_ms=None if index % 7 else 1000)
        for index in range(90)]
    # Keep the step seconds non-increasing for the contract.
    for index, step in enumerate(doc['axis']):
        step['remaining_seconds'] = 89 - index // 2
    return request_from_document(doc)


def test_owner_channel_line_bound_covers_a_max_axis_grant():
    from pcr_maa import alpha_owner
    request = max_size_request()
    line = 'pcr-owner-request:' + json.dumps(dict(root_task_id=1, controller_uuid='u', combination=request),
        ensure_ascii=False, allow_nan=False) + '\n'
    assert len(line) < alpha_owner.MAX_LINE
    assert len(line.encode('utf-8')) < 64 * 1024


def test_owner_child_decodes_utf8_pipes(monkeypatch):
    import importlib.util
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location('axis_owner_launcher', ROOT / 'scripts/start-alpha-owned-agent.py')
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    calls = []

    def recorder(name):
        return SimpleNamespace(reconfigure=lambda **kwargs: calls.append((name, kwargs)))

    streams = {name: recorder(name) for name in ('stdin', 'stdout', 'stderr')}
    for name, stream in streams.items():
        monkeypatch.setattr(launcher.sys, name, stream)
    launcher.bind_utf8_streams()
    assert {(name, kwargs['encoding']) for name, kwargs in calls} == {
        ('stdin', 'utf-8'), ('stdout', 'utf-8'), ('stderr', 'utf-8')}
    assert all(kwargs['errors'] == 'strict' for _, kwargs in calls)
