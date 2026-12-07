"""Axis runner request contract. Data and readback words only: no authority.

The GUI builds this request from the confirmed document of the active config in
`config/axis-runner/` and passes it to the Agent. The request is self-contained so
the runner never reads the player's saved document; `confirmed_for` is recomputed
from the request data before any input. The page-level ``end_mode`` is request
data for this run only: it is not part of the saved document or its fingerprint.
The page-level ``start_page``/``start_scene`` are the same kind of request data.
"""
from copy import deepcopy
import hashlib
import json
import re

KIND = 'axis_runner'
ADAPTER = 'axis_runner_v1'
UB = 'ub'
DELAY_UNIT_ID = 0
MIN_DELAY_MS = 200
MAX_DELAY_MS = 1000
DELAY_NAME = '跳秒'
MAX_STEPS = 90
SPEEDS = (1, 2, 4)
# The page-level "结束设置" only chooses where the run ends; it is request data
# for this run and deliberately not part of the saved axis or its fingerprint.
END_MODE_FULL = 'full'
END_MODE_RESULT = 'result'
END_MODE_PAUSE_01 = 'pause_01'
END_MODES = (END_MODE_FULL, END_MODE_RESULT, END_MODE_PAUSE_01)
# The page-level "开始设置" only chooses where the run starts; like ``end_mode``
# it is request data for this run and never part of the saved axis or its
# fingerprint.
START_PAGE_BOSS_DETAIL = 'boss_detail'
START_PAGE_FORMATION = 'formation'
START_PAGES = (START_PAGE_BOSS_DETAIL, START_PAGE_FORMATION)
START_SCENE_AUTO = 'auto'
START_SCENE_TRAINING = 'training'
START_SCENE_CLAN_SIMULATION = 'clan_simulation'
START_SCENE_CLAN_FORMAL = 'clan_formal'
START_SCENE_TRAINING_GROUND = 'training_ground'
START_SCENES = (START_SCENE_AUTO, START_SCENE_TRAINING, START_SCENE_CLAN_SIMULATION,
    START_SCENE_CLAN_FORMAL, START_SCENE_TRAINING_GROUND)
HEX = re.compile(r'[0-9a-f]{64}')
REQUEST_KEYS = {'version', 'kind', 'units', 'stars', 'battle_speed', 'auto', 'set_by_unit',
    'axis', 'confirmed_for', 'adapter', 'execution_available', 'end_mode', 'start_page',
    'start_scene'}
UNIT_KEYS = {'unit_id', 'name'}
STEP_KEYS = {'remaining_seconds', 'unit_id', 'name', 'action', 'auto', 'set_by_unit', 'delay_ms'}
DOCUMENT_KEYS = ('version', 'units', 'stars', 'battle_speed', 'auto', 'set_by_unit', 'axis')


def _integer(value, low, high, label):
    # bool is an int subclass; the GUI and Maa use integer tokens only.
    if type(value) is not int or not low <= value <= high:
        raise ValueError('axis_request_' + label + '_invalid')
    return value


def _text(value, label, *, length=100):
    if type(value) is not str or not value or len(value) > length:
        raise ValueError('axis_request_' + label + '_invalid')
    return value


def _bool(value, label):
    if type(value) is not bool:
        raise ValueError('axis_request_' + label + '_invalid')
    return value


def _bool_map(value, units, label):
    if type(value) is not dict or len(value) != len(units):
        raise ValueError('axis_request_' + label + '_invalid')
    keys = [str(unit) for unit in units]
    if set(value) != set(keys) or any(type(flag) is not bool for flag in value.values()):
        raise ValueError('axis_request_' + label + '_invalid')
    return {key: value[key] for key in keys}


def _step_sets(value, units, label):
    if type(value) is not dict or len(value) > len(units):
        raise ValueError('axis_request_' + label + '_invalid')
    keys = {str(unit) for unit in units}
    for key, flag in value.items():
        if key not in keys or type(flag) is not bool:
            raise ValueError('axis_request_' + label + '_invalid')
    return dict(value)


def validate_request(value):
    """Return a canonical request with exactly the fields the GUI sends."""
    if type(value) is not dict or set(value) != REQUEST_KEYS:
        raise ValueError('axis_request_fields_invalid')
    _integer(value['version'], 1, 1, 'version')
    if value['kind'] != KIND:
        raise ValueError('axis_request_kind_invalid')
    if value['adapter'] != ADAPTER:
        raise ValueError('axis_request_adapter_invalid')
    if value['execution_available'] is not True:
        raise ValueError('axis_request_execution_unavailable')
    end_mode = value['end_mode']
    if type(end_mode) is not str or end_mode not in END_MODES:
        raise ValueError('axis_request_end_mode_invalid')
    start_page = value['start_page']
    if type(start_page) is not str or start_page not in START_PAGES:
        raise ValueError('axis_request_start_page_invalid')
    start_scene = value['start_scene']
    if type(start_scene) is not str or start_scene not in START_SCENES:
        raise ValueError('axis_request_start_scene_invalid')
    confirmed = value['confirmed_for']
    if type(confirmed) is not str or HEX.fullmatch(confirmed) is None:
        raise ValueError('axis_request_confirmation_invalid')
    rows = value['units']
    if type(rows) is not list or len(rows) != 5:
        raise ValueError('axis_request_units_invalid')
    units, names = [], []
    for row in rows:
        if type(row) is not dict or set(row) != UNIT_KEYS:
            raise ValueError('axis_request_units_invalid')
        unit = _integer(row['unit_id'], 1, 100_000_000, 'unit_id')
        if unit in units:
            raise ValueError('axis_request_units_invalid')
        units.append(unit)
        names.append(_text(row['name'], 'unit_name'))
    stars = value['stars']
    if type(stars) is not list or len(stars) != 5:
        raise ValueError('axis_request_stars_invalid')
    stars = [_integer(star, 1, 6, 'star') for star in stars]
    speed = _integer(value['battle_speed'], 1, 4, 'battle_speed')
    if speed not in SPEEDS:
        raise ValueError('axis_request_battle_speed_invalid')
    auto = _bool(value['auto'], 'auto')
    set_by_unit = _bool_map(value['set_by_unit'], units, 'set_by_unit')
    axis = value['axis']
    if type(axis) is not list or len(axis) > MAX_STEPS:
        raise ValueError('axis_request_axis_invalid')
    steps, previous = [], 90
    for row in axis:
        if type(row) is not dict or set(row) != STEP_KEYS:
            raise ValueError('axis_request_step_invalid')
        remaining = _integer(row['remaining_seconds'], 0, 89, 'remaining_seconds')
        if remaining > previous:
            raise ValueError('axis_request_step_order_invalid')
        previous = remaining
        unit = _integer(row['unit_id'], 0, 100_000_000, 'step_unit_id')
        if unit != DELAY_UNIT_ID and unit not in units:
            raise ValueError('axis_request_step_unit_invalid')
        name = _text(row['name'], 'step_name')
        if unit == DELAY_UNIT_ID:
            delay = _integer(row['delay_ms'], MIN_DELAY_MS, MAX_DELAY_MS, 'step_delay')
        elif row['delay_ms'] is None:
            delay = None
        else:
            raise ValueError('axis_request_step_delay_invalid')
        if row['action'] != UB:
            raise ValueError('axis_request_step_action_invalid')
        step_auto = row['auto']
        if step_auto is not None and type(step_auto) is not bool:
            raise ValueError('axis_request_step_auto_invalid')
        steps.append(dict(remaining_seconds=remaining, unit_id=unit, name=name, action=UB,
            auto=step_auto, set_by_unit=_step_sets(row['set_by_unit'], units, 'step_set_by_unit'),
            delay_ms=delay))
    request = dict(version=1, kind=KIND,
        units=[dict(unit_id=unit, name=name) for unit, name in zip(units, names)],
        stars=stars, battle_speed=speed, auto=auto, set_by_unit=set_by_unit, axis=steps,
        confirmed_for=confirmed, adapter=ADAPTER, execution_available=True, end_mode=end_mode,
        start_page=start_page, start_scene=start_scene)
    if fingerprint(document_from_request(request)) != confirmed:
        raise ValueError('axis_request_confirmation_mismatch')
    return request


def document_from_request(request):
    """Rebuild the saved document shape so the confirmation can be recomputed."""
    units = [row['unit_id'] for row in request['units']]
    axis = []
    for step in request['axis']:
        axis.append(dict(remaining_seconds=step['remaining_seconds'], unit_id=step['unit_id'],
            action=step['action'], auto=step['auto'], set_by_unit=dict(step['set_by_unit']),
            delay_ms=step['delay_ms']))
    return dict(version=2, units=units, stars=list(request['stars']),
        battle_speed=request['battle_speed'], auto=request['auto'],
        set_by_unit={str(unit): request['set_by_unit'][str(unit)] for unit in units}, axis=axis)


def canonical(value):
    """Newtonsoft JObject canonical form: sorted object keys, compact arrays."""
    if isinstance(value, dict):
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


def fingerprint(document):
    data = {key: document[key] for key in DOCUMENT_KEYS}
    encoded = json.dumps(canonical(data), ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def units_of(request):
    return [row['unit_id'] for row in request['units']]


def slots_of(request):
    """Formation slots are displayed ⑤…① left to right; the request is ①…⑤."""
    return list(reversed(units_of(request)))


def set_targets(request):
    return {int(unit): flag for unit, flag in request['set_by_unit'].items()}


def clone(value):
    return deepcopy(value)


# ---- player-facing readback words (display only, never decisions) ----------
READBACK_LABELS = dict(unit_ids='站位', sets='SET', auto='AUTO', battle_speed='倍速')


def readback_value_words(value):
    """One paused-control value in player words; unreadable stays explicit."""
    if type(value) is bool:
        return '开' if value else '关'
    if type(value) is list:
        return '[' + ','.join(readback_value_words(row) for row in value) + ']'
    if value is None:
        return '读不到'
    return str(value)


def readback_words(readback):
    """Player words for every field of one failed paused readback."""
    fields = readback.get('fields') if type(readback) is dict else None
    if type(fields) is not dict:
        return ''
    rows = []
    for key, value in fields.items():
        if type(value) is not dict:
            continue
        rows.append(READBACK_LABELS.get(key, str(key)) + '（期望 '
            + readback_value_words(value.get('expected')) + '，实际 '
            + readback_value_words(value.get('actual')) + '）')
    return '、'.join(rows)
