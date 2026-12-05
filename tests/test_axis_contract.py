"""Offline axis request contract. Data only: no device, Agent or device input."""
import copy
import json

import pytest

from pcr_maa import axis_contract as contract

UNITS = (100101, 100201, 100301, 100401, 100501)
UNIT_NAMES = ('凯露', '可可萝', '佩可莉姆', '优衣', '千歌')


def document():
    return dict(version=2, units=list(UNITS), stars=[5, 5, 4, 3, 3], battle_speed=2, auto=True,
        set_by_unit={str(unit): flag for unit, flag in
                     zip(UNITS, (True, True, False, True, False))},
        axis=[
            dict(remaining_seconds=89, unit_id=contract.DELAY_UNIT_ID, action='ub',
                 auto=None, set_by_unit={}, delay_ms=200),
            dict(remaining_seconds=85, unit_id=contract.DELAY_UNIT_ID, action='ub',
                 auto=None, set_by_unit={}, delay_ms=1000),
            dict(remaining_seconds=80, unit_id=UNITS[0], action='ub',
                 auto=False, set_by_unit={str(UNITS[1]): False}, delay_ms=None),
            dict(remaining_seconds=80, unit_id=UNITS[2], action='ub',
                 auto=True, set_by_unit={str(UNITS[4]): True}, delay_ms=None),
        ])


def request(value=None, **changes):
    """Build the self-contained wire request for a saved document."""
    document_value = document() if value is None else value
    names = dict(zip(UNITS, UNIT_NAMES))
    result = dict(
        version=1, kind=contract.KIND,
        units=[dict(unit_id=unit, name=names[unit]) for unit in document_value['units']],
        stars=list(document_value['stars']), battle_speed=document_value['battle_speed'],
        auto=document_value['auto'],
        set_by_unit={str(unit): flag for unit, flag in document_value['set_by_unit'].items()},
        axis=[dict(remaining_seconds=step['remaining_seconds'], unit_id=step['unit_id'],
                   name=contract.DELAY_NAME if step['unit_id'] == contract.DELAY_UNIT_ID
                   else names.get(step['unit_id'], '未知角色'),
                   action=step['action'], auto=step['auto'],
                   set_by_unit=dict(step['set_by_unit']), delay_ms=step['delay_ms'])
              for step in document_value['axis']],
        confirmed_for=contract.fingerprint(document_value),
        adapter=contract.ADAPTER, execution_available=True, end_mode='full',
        start_page='boss_detail', start_scene='auto')
    result.update(changes)
    return result


def request_for_axis(rows):
    """A request whose confirmation covers exactly these saved axis rows."""
    value = document()
    value['axis'] = rows
    return request(value)


def test_valid_request_is_canonical_and_round_trips():
    value = request()
    canonical = contract.validate_request(value)
    assert canonical == value
    assert contract.validate_request(canonical) == canonical
    assert contract.validate_request(copy.deepcopy(value)) == canonical
    rebuilt = contract.document_from_request(canonical)
    assert rebuilt == document()
    assert contract.fingerprint(rebuilt) == value['confirmed_for']


def test_end_mode_is_request_only_and_never_part_of_the_fingerprint():
    """结束设置 is chosen on the axis page for one run; it is not saved axis data."""
    saved = document()
    base = request()
    assert base['end_mode'] == 'full'
    for mode in contract.END_MODES:
        value = request(end_mode=mode)
        canonical = contract.validate_request(value)
        assert canonical['end_mode'] == mode and canonical == value
        assert contract.document_from_request(canonical) == saved
        assert canonical['confirmed_for'] == contract.fingerprint(saved)
        assert contract.fingerprint(saved) == base['confirmed_for']
    assert set(contract.END_MODES) == {'full', 'result', 'pause_01'}


@pytest.mark.parametrize('mode', ['', 'pause', 'PAUSE_01', 'result ', '01pause', 1, None, True,
                                  [], {}])
def test_invalid_end_mode_rejected(mode):
    with pytest.raises(ValueError, match='axis_request_end_mode_invalid'):
        contract.validate_request(request(end_mode=mode))


def test_missing_end_mode_is_a_missing_request_field():
    value = request()
    value.pop('end_mode')
    with pytest.raises(ValueError, match='axis_request_fields_invalid'):
        contract.validate_request(value)


def test_start_settings_are_request_only_and_never_part_of_the_fingerprint():
    """开始设置 is chosen on the axis page for one run; it is not saved axis data."""
    saved = document()
    base = request()
    assert base['start_page'] == 'boss_detail' and base['start_scene'] == 'auto'
    for page in contract.START_PAGES:
        for scene in contract.START_SCENES:
            value = request(start_page=page, start_scene=scene)
            canonical = contract.validate_request(value)
            assert canonical['start_page'] == page
            assert canonical['start_scene'] == scene
            assert canonical == value
            assert contract.document_from_request(canonical) == saved
            assert canonical['confirmed_for'] == contract.fingerprint(saved)
            assert contract.fingerprint(saved) == base['confirmed_for']
    # The two page-level settings do not travel into the saved document or its hash.
    assert 'start_page' not in contract.DOCUMENT_KEYS
    assert 'start_scene' not in contract.DOCUMENT_KEYS


def test_start_page_and_scene_constants_match_the_shared_spec():
    assert set(contract.START_PAGES) == {'formation', 'boss_detail'}
    assert len(set(contract.START_PAGES)) == 2
    assert contract.START_PAGES[0] == 'boss_detail'
    assert contract.START_SCENES == ('auto', 'training', 'clan_simulation', 'clan_formal',
        'training_ground')
    for key in ('start_page', 'start_scene'):
        assert key in contract.REQUEST_KEYS


@pytest.mark.parametrize('page', ['', 'boss', 'Boss_Detail', 'formation ', 'page', None, 1,
                                  True, [], {}])
def test_invalid_start_page_rejected(page):
    with pytest.raises(ValueError, match='axis_request_start_page_invalid'):
        contract.validate_request(request(start_page=page))


@pytest.mark.parametrize('scene', ['', 'auto ', 'AUTO', 'clanformal', 'formal', 'training-ground',
                                   None, 1, True, [], {}])
def test_invalid_start_scene_rejected(scene):
    with pytest.raises(ValueError, match='axis_request_start_scene_invalid'):
        contract.validate_request(request(start_scene=scene))


@pytest.mark.parametrize('key', ['start_page', 'start_scene'])
def test_missing_start_setting_is_a_missing_request_field(key):
    value = request()
    value.pop(key)
    with pytest.raises(ValueError, match='axis_request_fields_invalid'):
        contract.validate_request(value)


def test_fingerprint_is_known_canonical_form_regression():
    # Rebuilt from the contract itself, never from a player file: the saved
    # document shape and its JSON canonicalisation are both pinned here.
    assert contract.fingerprint(document()) == (
        '7ea680df224821776015fb5f20e809f806a0ca1398957a07a6af295693be506c')


def test_fingerprint_ignores_object_key_order_and_extra_document_fields():
    first = document()
    second = document()
    second['set_by_unit'] = dict(reversed(list(second['set_by_unit'].items())))
    second['confirmed_for'] = 'not part of the fingerprint'
    assert contract.fingerprint(first) == contract.fingerprint(second)
    assert contract.canonical(second)['set_by_unit'] == dict(sorted(second['set_by_unit'].items()))


def test_request_exposes_units_slots_and_set_targets():
    value = contract.validate_request(request())
    assert contract.units_of(value) == list(UNITS)
    assert contract.slots_of(value) == list(reversed(UNITS))
    assert contract.set_targets(value) == {unit: flag for unit, flag in
                                           zip(UNITS, (True, True, False, True, False))}
    assert contract.clone(value) == value and contract.clone(value) is not value


def test_document_from_request_drops_names_and_normalises_keys():
    rebuilt = contract.document_from_request(request())
    assert set(rebuilt) == set(contract.DOCUMENT_KEYS)
    assert rebuilt['units'] == list(UNITS)
    assert all(type(key) is str for key in rebuilt['set_by_unit'])
    assert rebuilt['version'] == 2
    assert 'name' not in rebuilt['axis'][0]
    assert [step['delay_ms'] for step in rebuilt['axis']] == [200, 1000, None, None]


@pytest.mark.parametrize('kind', ['daily', 'axis', 'Axis_Runner', None, 1])
def test_wrong_kind_rejected(kind):
    with pytest.raises(ValueError, match='axis_request_kind_invalid'):
        contract.validate_request(request(kind=kind))


@pytest.mark.parametrize('adapter', ['axis_runner_v2', None, 1, ''])
def test_wrong_adapter_rejected(adapter):
    with pytest.raises(ValueError, match='axis_request_adapter_invalid'):
        contract.validate_request(request(adapter=adapter))


@pytest.mark.parametrize('available', [False, None, 1, 'true'])
def test_execution_unavailable_rejected(available):
    with pytest.raises(ValueError, match='axis_request_execution_unavailable'):
        contract.validate_request(request(execution_available=available))


@pytest.mark.parametrize('version', [0, 2, True, '1', 1.0])
def test_wrong_version_rejected(version):
    with pytest.raises(ValueError, match='axis_request_version_invalid'):
        contract.validate_request(request(version=version))


@pytest.mark.parametrize('key', sorted(contract.REQUEST_KEYS))
def test_missing_request_field_rejected(key):
    value = request()
    value.pop(key)
    with pytest.raises(ValueError, match='axis_request_fields_invalid'):
        contract.validate_request(value)


@pytest.mark.parametrize('key', ['blocked_reason', 'execute', 'selection_mode', 'grant',
    'capture_backend'])
def test_extra_request_field_rejected(key):
    with pytest.raises(ValueError, match='axis_request_fields_invalid'):
        contract.validate_request(request(**{key: True}))


def test_unit_count_duplicate_range_and_row_shape():
    rows = [dict(unit_id=unit, name=name) for unit, name in zip(UNITS, UNIT_NAMES)]
    for units in (rows[:4], rows + [dict(unit_id=100601, name='镜华')]):
        with pytest.raises(ValueError, match='axis_request_units_invalid'):
            contract.validate_request(request(units=units))
    for unit in (0, -1, True, 100_000_001, 1.0, '100101'):
        broken = [dict(rows[0], unit_id=unit)] + rows[1:]
        with pytest.raises(ValueError, match='axis_request_unit'):
            contract.validate_request(request(units=broken))
    duplicate = [rows[0], dict(rows[1], unit_id=UNITS[0]), rows[2], rows[3], rows[4]]
    with pytest.raises(ValueError, match='axis_request_units_invalid'):
        contract.validate_request(request(units=duplicate))
    for broken in (rows[:4] + [dict(rows[4], extra=True)], rows[:4] + [dict(unit_id=UNITS[4])],
                   rows[:4] + ['not-a-row'], rows[:4] + [dict(unit_id=UNITS[4], name='')],
                   rows[:4] + [dict(unit_id=UNITS[4], name=1)]):
        with pytest.raises(ValueError):
            contract.validate_request(request(units=broken))
    assert contract.validate_request(request(units=rows))['units'] == rows


@pytest.mark.parametrize('stars', [[1, 2, 3, 4], [1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 0],
                                   [1, 2, 3, 4, 7], [1, 2, 3, 4, True], [1, 2, 3, 4, '5'],
                                   'not-a-list'])
def test_stars_rejected(stars):
    with pytest.raises(ValueError, match='axis_request_star'):
        contract.validate_request(request(stars=stars))


@pytest.mark.parametrize('speed', [0, 3, 5, True, 2.0, '2'])
def test_battle_speed_rejected(speed):
    with pytest.raises(ValueError, match='axis_request_battle_speed_invalid'):
        contract.validate_request(request(battle_speed=speed))


def test_four_times_speed_still_validates_for_the_saved_configuration():
    # The request contract is unchanged: 4x stays a valid saved/request speed.
    # Battle-time execution refuses it before any input instead of rewriting it.
    value = document()
    value['battle_speed'] = 4
    canonical = contract.validate_request(request(value))
    assert canonical['battle_speed'] == 4
    assert contract.document_from_request(canonical)['battle_speed'] == 4


@pytest.mark.parametrize('auto', [0, 1, None, 'true', [], {}])
def test_auto_rejected(auto):
    with pytest.raises(ValueError, match='axis_request_auto_invalid'):
        contract.validate_request(request(auto=auto))


@pytest.mark.parametrize('flags', [
    {'100101': True}, {'100101': True, '100201': True, '100301': False, '100401': True},
    {'100101': True, '100201': True, '100301': False, '100401': True, '100501': False, '100601': True},
    {'100101': 1, '100201': True, '100301': False, '100401': True, '100501': False},
    {'100101': True, '100201': None, '100301': False, '100401': True, '100501': False},
    {'1': True, '2': True, '3': False, '4': True, '5': False},
    'not-a-map'])
def test_set_by_unit_map_rejected(flags):
    with pytest.raises(ValueError, match='axis_request_set_by_unit_invalid'):
        contract.validate_request(request(set_by_unit=flags))


def test_delay_step_and_subset_sets_are_accepted():
    value = request()
    assert value['axis'][0]['unit_id'] == contract.DELAY_UNIT_ID
    assert value['axis'][0]['set_by_unit'] == {}
    assert [step['delay_ms'] for step in value['axis'][:2]] == [200, 1000]
    assert value['axis'][2]['set_by_unit'] == {str(UNITS[1]): False}
    canonical = contract.validate_request(value)
    assert canonical['axis'][0]['unit_id'] == contract.DELAY_UNIT_ID
    assert canonical['axis'][1]['delay_ms'] == 1000


@pytest.mark.parametrize('delay_ms', [contract.MIN_DELAY_MS, contract.MAX_DELAY_MS])
def test_delay_step_accepts_the_bounded_delay(delay_ms):
    value = request_for_axis([saved_step(remaining_seconds=50,
                                         unit_id=contract.DELAY_UNIT_ID, delay_ms=delay_ms)])
    canonical = contract.validate_request(value)
    assert canonical['axis'][0]['unit_id'] == contract.DELAY_UNIT_ID
    assert canonical['axis'][0]['delay_ms'] == delay_ms
    rebuilt = contract.document_from_request(canonical)
    assert rebuilt['axis'][0]['delay_ms'] == delay_ms
    assert rebuilt['version'] == 2


@pytest.mark.parametrize('delay_ms', [199, 1001, 0, -200, True, 200.0, '200', [], {}])
def test_delay_step_rejects_delays_outside_the_recorded_range(delay_ms):
    with pytest.raises(ValueError, match='axis_request_step_delay_invalid'):
        contract.validate_request(request_for_axis([
            saved_step(remaining_seconds=50, unit_id=contract.DELAY_UNIT_ID,
                       delay_ms=delay_ms)]))


def test_character_step_rejects_a_delay():
    with pytest.raises(ValueError, match='axis_request_step_delay_invalid'):
        contract.validate_request(request_for_axis([saved_step(delay_ms=200)]))


def test_delay_step_requires_a_delay():
    with pytest.raises(ValueError, match='axis_request_step_delay_invalid'):
        contract.validate_request(request_for_axis([
            saved_step(remaining_seconds=50, unit_id=contract.DELAY_UNIT_ID,
                       delay_ms=None)]))


def test_request_step_requires_the_delay_key():
    value = request()
    value['axis'][0].pop('delay_ms')
    with pytest.raises(ValueError, match='axis_request_step_invalid'):
        contract.validate_request(value)


@pytest.mark.parametrize('axis', ['not-a-list', {'a': 1}, [dict(
    remaining_seconds=50, unit_id=UNITS[0], name='凯露', action='ub', auto=None,
    set_by_unit={})] * 91])
def test_axis_list_rejected(axis):
    with pytest.raises(ValueError, match='axis_request_axis_invalid'):
        contract.validate_request(request(axis=axis))


def step(**changes):
    value = dict(remaining_seconds=80, unit_id=UNITS[0], name='凯露', action='ub',
                 auto=None, set_by_unit={}, delay_ms=None)
    value.update(changes)
    return value


def saved_step(**changes):
    value = dict(remaining_seconds=80, unit_id=UNITS[0], action='ub',
                 auto=None, set_by_unit={}, delay_ms=None)
    value.update(changes)
    return value


@pytest.mark.parametrize('broken', [
    step(remaining_seconds=-1), step(remaining_seconds=90), step(remaining_seconds=True),
    step(remaining_seconds='80'), step(unit_id=999), step(unit_id=-1), step(unit_id=True),
    step(name=''), step(name=1), step(action='set'), step(action='UB'), step(action=None),
    step(auto=1), step(auto='false'), step(set_by_unit='not-a-map'),
    step(set_by_unit={str(UNITS[0]): 1}), step(set_by_unit={'999': True}),
    dict(step(), extra=True)])
def test_axis_step_rejected(broken):
    with pytest.raises(ValueError):
        contract.validate_request(request(axis=[broken]))


def test_axis_step_is_increasing_or_equal_and_equals_are_ordered():
    equal = request_for_axis([saved_step(remaining_seconds=80), saved_step(remaining_seconds=80)])
    assert [row['remaining_seconds'] for row in
            contract.validate_request(equal)['axis']] == [80, 80]
    with pytest.raises(ValueError, match='axis_request_step_order_invalid'):
        contract.validate_request(request_for_axis([saved_step(remaining_seconds=80),
                                                    saved_step(remaining_seconds=81)]))
    with pytest.raises(ValueError, match='axis_request_step_order_invalid'):
        contract.validate_request(request_for_axis([saved_step(remaining_seconds=0),
                                                    saved_step(remaining_seconds=1)]))


@pytest.mark.parametrize('confirmed', ['A' * 64, 'a' * 63, 'a' * 65, None, 1, 'z' * 64])
def test_tampered_confirmation_rejected(confirmed):
    with pytest.raises(ValueError, match='axis_request_confirmation_invalid'):
        contract.validate_request(request(confirmed_for=confirmed))


def test_confirmation_for_other_request_data_rejected():
    other = request()
    other['axis'][0]['auto'] = False
    with pytest.raises(ValueError, match='axis_request_confirmation_mismatch'):
        contract.validate_request(other)
    other = request()
    other['battle_speed'] = 1
    with pytest.raises(ValueError, match='axis_request_confirmation_mismatch'):
        contract.validate_request(other)
    other = request()
    other['confirmed_for'] = '0' * 64
    with pytest.raises(ValueError, match='axis_request_confirmation_mismatch'):
        contract.validate_request(other)


def test_maximum_step_count_is_bounded_but_allowed():
    rows = [saved_step(remaining_seconds=89 - index, unit_id=UNITS[index % 5])
            for index in range(contract.MAX_STEPS)]
    assert len(contract.validate_request(request_for_axis(rows))['axis']) == contract.MAX_STEPS
    with pytest.raises(ValueError, match='axis_request_axis_invalid'):
        contract.validate_request(request_for_axis(rows + [saved_step(remaining_seconds=0)]))


def test_oversized_serialised_request_still_validates():
    rows = [saved_step(remaining_seconds=89 - index, unit_id=UNITS[index % 5])
            for index in range(60)]
    value = request_for_axis(rows)
    assert len(json.dumps(value, ensure_ascii=False)) > 4096
    assert len(contract.validate_request(value)['axis']) == 60
