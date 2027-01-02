"""Load the reviewed axis training-ground calibration profile.

The index and every referenced frame/template are digest-verified. The profile
is bundled with the source; no player document can select or alter it.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from . import ocr_texts

INDEX_PATH = 'assets/resource/axis-calibrations/index.json'
INDEX_SHA256 = 'd5090492fc2d9bfa9ba25c0c5eea2196354ae81735bfdd5fa98d32496378e89e'
IMAGE_ROOT = 'assets/resource/image'
HEX = re.compile(r'[0-9a-f]{64}')
OCR_KEY = re.compile(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+')
FRAME = (1280, 720)
PROFILE_KEYS = {'version', 'calibration_id', 'frame_size', 'evidence_kind', 'pages', 'actions',
    'formation', 'samples'}
PAGE_KEYS = {'boss_detail', 'formation', 'battle', 'paused', 'abandon', 'training_list',
    'training_mode', 'character_detail', 'result'}
BATTLE_KEYS = {'labels', 'fields', 'auto_on', 'auto_off', 'set_badge', 'team_slots', 'badge_rois',
    'set_borders', 'ub', 'controls'}
UB_KEYS = {'tp_bars', 'targets', 'ready_fraction', 'idle_fraction'}
RESULT_KEYS = {'labels', 'fields', 'next_step'}
RESULT_FIELD_KEYS = {'title_result', 'title_win', 'damage', 'score', 'ratio'}
ACTION_KEYS = {'challenge', 'start', 'cancel', 'abandon', 'abandon_confirm', 'character_detail_confirm',
    'characters_top', 'characters_next'}
MARKER_ALGORITHMS = ('OCR', 'TemplateMatch')
CLOCK = re.compile(r'^(?:1[:：][0-5][0-9]|0[:：][0-5][0-9])$')
# AxisCharacters matches the avatar pack resized to 124/126/128 and keeps only
# the central band of the box (22%..68% of its height). The largest box and its
# band decide when an avatar is still recognizable inside the candidate ROI.
MAX_CHARACTER_BOX = 128
CHARACTER_BAND = (28, 87)  # int(128*.22), int(128*.68)
# The live probe measured the game scrolling about 1.19x the drag distance at
# 700 ms (225 px -> 267, 230 px -> 273, 85 px nudge -> 101); 1.2 is the
# conservative planning factor for the expected step.
SCROLL_FACTOR = (6, 5)


def _safe(root, relative):
    if (type(relative) is not str or not relative or '\\' in relative or ':' in relative
            or PurePosixPath(relative).is_absolute() or '..' in PurePosixPath(relative).parts):
        raise ValueError('axis_calibration_path_invalid')
    target = root / relative
    if target.resolve() != target or target.is_symlink():
        raise ValueError('axis_calibration_path_invalid')
    return target


def _read(root, relative, digest, *, limit):
    target = _safe(root, relative)
    if type(digest) is not str or HEX.fullmatch(digest) is None:
        raise ValueError('axis_calibration_digest_invalid')
    if not target.is_file() or not 0 < target.stat().st_size <= limit:
        raise ValueError('axis_calibration_file_missing')
    data = target.read_bytes()
    if len(data) > limit or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('axis_calibration_file_changed')
    return target, data


def _json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('axis_calibration_duplicate_field')
            result[key] = value
        return result

    def invalid(_):
        raise ValueError('axis_calibration_invalid_json')

    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=unique, parse_constant=invalid)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('axis_calibration_invalid_json') from exc


def _roi(value):
    if (type(value) is not list or len(value) != 4 or any(type(n) is not int for n in value)
            or value[0] < 0 or value[1] < 0 or value[2] <= 0 or value[3] <= 0
            or value[0] + value[2] > FRAME[0] or value[1] + value[3] > FRAME[1]):
        raise ValueError('axis_calibration_roi_invalid')
    return list(value)


def _resolve_ocr_key(value, *, catalog=None):
    """Resolve a marker's ocrKey/ocrParams to the final pattern (raises ValueError)."""
    key, params = value.get('ocrKey'), value.get('ocrParams')
    if type(key) is not str or OCR_KEY.fullmatch(key) is None:
        raise ValueError('axis_calibration_ocr_key_invalid')
    if params is not None and type(params) is not dict:
        raise ValueError('axis_calibration_ocr_params_invalid')
    try:
        return ocr_texts.pattern(key, params, catalog=catalog)
    except ocr_texts.OcrTextError as exc:
        raise ValueError('axis_calibration_ocr_key_invalid') from exc


def _marker(value, *, catalog=None):
    """Validate one OCR/Template marker and return a copy for the pipeline.

    OCR markers carry either a legacy `expected` regex or an `ocrKey` with
    optional `ocrParams`. A profile already resolved in memory may carry both,
    in which case the expected regex must equal the resolved key pattern.
    """
    if type(value) is not dict:
        raise ValueError('axis_calibration_marker_invalid')
    algorithm = value.get('recognition')
    if algorithm not in MARKER_ALGORITHMS:
        raise ValueError('axis_calibration_algorithm_invalid')
    _roi(value.get('roi'))
    keys = {'recognition', 'roi'}
    if algorithm == 'OCR':
        has_expected, has_key = 'expected' in value, 'ocrKey' in value
        if 'ocrParams' in value and not has_key:
            raise ValueError('axis_calibration_marker_invalid')
        if not has_expected and not has_key:
            raise ValueError('axis_calibration_expected_invalid')
        resolved = None
        if has_key:
            resolved = _resolve_ocr_key(value, catalog=catalog)
            keys.add('ocrKey')
            if 'ocrParams' in value:
                keys.add('ocrParams')
        if has_expected:
            expected = value.get('expected')
            if type(expected) is not str or not expected.startswith('^') or not expected.endswith('$'):
                raise ValueError('axis_calibration_expected_invalid')
            try:
                re.compile(expected)
            except re.error as exc:
                raise ValueError('axis_calibration_expected_invalid') from exc
            if resolved is not None and expected != resolved:
                raise ValueError('axis_calibration_expected_invalid')
            keys.add('expected')
    else:
        names, digests = value.get('template'), value.get('sha256')
        names = [names] if type(names) is str else names
        digests = [digests] if type(digests) is str else digests
        if (type(names) is not list or not 1 <= len(names) <= 16
                or type(digests) is not list or len(names) != len(digests)):
            raise ValueError('axis_calibration_template_invalid')
        for name, digest in zip(names, digests):
            if type(name) is not str or type(digest) is not str or HEX.fullmatch(digest) is None:
                raise ValueError('axis_calibration_template_invalid')
        keys |= {'template', 'sha256'}
    if 'threshold' in value:
        if type(value['threshold']) not in (int, float) or not 0 < value['threshold'] <= 1:
            raise ValueError('axis_calibration_threshold_invalid')
        keys.add('threshold')
    if set(value) != keys:
        raise ValueError('axis_calibration_marker_invalid')
    return deepcopy(value)


def _verify_templates(value, root):
    if type(value) is dict:
        if value.get('recognition') == 'TemplateMatch':
            names, digests = value.get('template'), value.get('sha256')
            names = [names] if type(names) is str else names
            digests = [digests] if type(digests) is str else digests
            for name, digest in zip(names, digests):
                _read(root, IMAGE_ROOT + '/' + name, digest, limit=4 * 1024 * 1024)
        for item in value.values():
            _verify_templates(item, root)
    elif type(value) is list:
        for item in value:
            _verify_templates(item, root)


def _labels(value, *, least=1, most=8, catalog=None):
    if type(value) is not list or not least <= len(value) <= most:
        raise ValueError('axis_calibration_labels_invalid')
    return [_marker(marker, catalog=catalog) for marker in value]


def _check_clock(value):
    if (type(value) is not str or not value.startswith('^') or not value.endswith('$')
            or re.fullmatch(r'^(?:1\[:|：\](?:0\[1-9\]|\[1-5\]\[0-9\])|0\[:：\]\[0-5\]\[0-9\])$', value) is None
            and value != CLOCK.pattern):
        raise ValueError('axis_calibration_clock_invalid')
    return value


def _paused(spec, *, catalog=None):
    if (type(spec) is not dict or set(spec) != {'labels', 'auto_on', 'auto_off', 'speed', 'set_badge',
            'team_slots', 'team_scale', 'controls'}):
        raise ValueError('axis_calibration_paused_invalid')
    _labels(spec['labels'], least=2, catalog=catalog)
    _marker(spec['auto_on'], catalog=catalog)
    _marker(spec['auto_off'], catalog=catalog)
    if type(spec['speed']) is not dict or set(spec['speed']) != {'1', '2', '4'}:
        raise ValueError('axis_calibration_paused_invalid')
    for marker in spec['speed'].values():
        _marker(marker, catalog=catalog)
    _marker(spec['set_badge'], catalog=catalog)
    if type(spec['team_slots']) is not list or len(spec['team_slots']) != 5:
        raise ValueError('axis_calibration_paused_invalid')
    for slot in spec['team_slots']:
        _roi(slot)
    if type(spec['team_scale']) not in (int, float) or not 1 <= spec['team_scale'] <= 2:
        raise ValueError('axis_calibration_paused_invalid')
    controls = spec['controls']
    if (type(controls) is not dict or set(controls) != {'auto', 'speed', 'set_slot_base', 'resume', 'abandon'}):
        raise ValueError('axis_calibration_paused_invalid')
    for roi in controls.values():
        _roi(roi)


def _battle(spec, *, catalog=None):
    if type(spec) is not dict or set(spec) != BATTLE_KEYS:
        raise ValueError('axis_calibration_battle_invalid')
    _labels(spec['labels'], least=2, catalog=catalog)
    # The live HUD clock is read every tick; the 伤害合计 counter is only read when
    # the 01-pause end setting needs the current damage (one OCR per run).
    if type(spec['fields']) is not dict or set(spec['fields']) != {'remaining_seconds', 'damage'}:
        raise ValueError('axis_calibration_battle_invalid')
    for roi in spec['fields'].values():
        _roi(roi)
    _marker(spec['auto_on'], catalog=catalog)
    _marker(spec['auto_off'], catalog=catalog)
    _marker(spec['set_badge'], catalog=catalog)
    for key in ('team_slots', 'badge_rois', 'set_borders'):
        if type(spec[key]) is not list or len(spec[key]) != 5:
            raise ValueError('axis_calibration_battle_invalid')
        for roi in spec[key]:
            _roi(roi)
    ub = spec['ub']
    if type(ub) is not dict or set(ub) != UB_KEYS:
        raise ValueError('axis_calibration_battle_invalid')
    for key in ('tp_bars', 'targets'):
        if type(ub[key]) is not list or len(ub[key]) != 5:
            raise ValueError('axis_calibration_battle_invalid')
        for roi in ub[key]:
            _roi(roi)
    # The tappable-UB gauge has two thresholds: at or above ready is ready, at
    # or below idle is idle, and the narrow band between them stays unknown.
    ready, idle = ub['ready_fraction'], ub['idle_fraction']
    if (type(ready) not in (int, float) or type(idle) not in (int, float)
            or not 0 < idle < ready <= 1):
        raise ValueError('axis_calibration_battle_invalid')
    if type(spec['controls']) is not dict or set(spec['controls']) != {'auto'}:
        raise ValueError('axis_calibration_battle_invalid')
    _roi(spec['controls']['auto'])


def _result(spec, *, catalog=None):
    if type(spec) is not dict or set(spec) != RESULT_KEYS:
        raise ValueError('axis_calibration_result_invalid')
    _labels(spec['labels'], least=2, catalog=catalog)
    if type(spec['fields']) is not dict or set(spec['fields']) != RESULT_FIELD_KEYS:
        raise ValueError('axis_calibration_result_invalid')
    for roi in spec['fields'].values():
        _roi(roi)
    _roi(spec['next_step'])


def _validate(profile, root, *, catalog=None):
    catalog = catalog or ocr_texts.load_catalog()
    if (type(profile) is not dict or set(profile) != PROFILE_KEYS
            or profile.get('version') != 1
            or type(profile.get('calibration_id')) is not str
            or profile.get('frame_size') != list(FRAME)
            or profile.get('evidence_kind') != 'device_saved_frame'):
        raise ValueError('axis_calibration_profile_invalid')
    pages = profile.get('pages')
    if type(pages) is not dict or set(pages) != PAGE_KEYS:
        raise ValueError('axis_calibration_pages_invalid')
    if set(pages['boss_detail']) != {'labels'} or set(pages['formation']) != {'labels'}:
        raise ValueError('axis_calibration_page_invalid')
    _labels(pages['boss_detail']['labels'], catalog=catalog)
    _labels(pages['formation']['labels'], catalog=catalog)
    _battle(pages['battle'], catalog=catalog)
    _paused(pages['paused'], catalog=catalog)
    _result(pages['result'], catalog=catalog)
    for page in ('abandon', 'training_list', 'training_mode', 'character_detail'):
        if set(pages[page]) != {'labels'}:
            raise ValueError('axis_calibration_page_invalid')
        _labels(pages[page]['labels'], catalog=catalog)
    actions = profile.get('actions')
    if type(actions) is not dict or set(actions) != ACTION_KEYS:
        raise ValueError('axis_calibration_actions_invalid')
    for name, action in actions.items():
        if type(action) is not dict:
            raise ValueError('axis_calibration_action_invalid')
        if name in ('characters_top', 'characters_next'):
            if set(action) != {'page', 'begin', 'distance', 'duration', 'post_delay'}:
                raise ValueError('axis_calibration_action_invalid')
            if action.get('page') != 'formation':
                raise ValueError('axis_calibration_action_invalid')
            _roi(action.get('begin'))
            for key in ('distance', 'duration', 'post_delay'):
                if type(action[key]) is not int or not 0 < action[key] <= 5000:
                    raise ValueError('axis_calibration_action_invalid')
        else:
            expected_page = {'challenge': 'boss_detail', 'start': 'formation', 'cancel': 'formation',
                'abandon': 'paused', 'abandon_confirm': 'abandon',
                'character_detail_confirm': 'character_detail'}[name]
            if set(action) != {'page', 'label'} or action.get('page') != expected_page:
                raise ValueError('axis_calibration_action_invalid')
            _marker(action['label'], catalog=catalog)
    formation = profile.get('formation')
    if (type(formation) is not dict
            or set(formation) != {'slots', 'candidates', 'empty', 'top', 'bottom',
                                  'row_height', 'nudge'}):
        raise ValueError('axis_calibration_formation_invalid')
    if type(formation['slots']) is not list or len(formation['slots']) != 5:
        raise ValueError('axis_calibration_formation_invalid')
    for slot in formation['slots']:
        _roi(slot)
    if type(formation['candidates']) is not list or not 1 <= len(formation['candidates']) <= 8:
        raise ValueError('axis_calibration_formation_invalid')
    for candidate_roi in formation['candidates']:
        _roi(candidate_roi)
    for marker in (formation['empty'], formation['top'], formation['bottom']):
        _marker(marker, catalog=catalog)
    row_height = formation['row_height']
    if type(row_height) is not int or not MAX_CHARACTER_BOX <= row_height < FRAME[1]:
        raise ValueError('axis_calibration_row_height_invalid')
    nudge = formation['nudge']
    if type(nudge) is not int or not 0 < nudge < FRAME[1]:
        raise ValueError('axis_calibration_nudge_invalid')
    candidate = formation['candidates'][0]
    cell = candidate[2] // 8
    if cell <= 0:
        raise ValueError('axis_calibration_scroll_step_invalid')
    # An avatar is recognizable while its template band stays inside the scan
    # ROI, so one scan step must stay inside (ROI height - band height): a longer
    # step could jump a row from below the scan area to above it between two
    # samples, and the row would never be matched. The 2026-11-28 clipped-avatar
    # failure was the same window and the 2026-11-29 speed pass moves the step up
    # to (but not past) it.
    matchable = min(roi[3] for roi in formation['candidates']) - (
        CHARACTER_BAND[1] - CHARACTER_BAND[0])
    numerator, denominator = SCROLL_FACTOR

    def expected_step(distance):
        return distance * numerator // denominator

    for action, direction in ((actions['characters_next'], -1), (actions['characters_top'], 1)):
        # The swipe column runs in the blank gutter between two character cells,
        # never over a card. The 2026-11-29 live run and the on-device probe
        # (2026-11-29 00:58) show a slow drag that starts on a card is taken as a
        # long press while the list scrolls (角色详情 opens), and that the blank
        # strip left of the grid does not scroll at all.
        x = action['begin'][0]
        offset = (x - candidate[0]) % cell
        if not (candidate[0] <= x < candidate[0] + candidate[2]
                and MAX_CHARACTER_BOX <= offset < cell):
            raise ValueError('axis_calibration_scroll_column_invalid')
        step = expected_step(action['distance'])
        if step <= 0 or step > matchable:
            raise ValueError('axis_calibration_scroll_step_invalid')
        if not 500 <= action['duration'] <= 1000:
            raise ValueError('axis_calibration_action_invalid')
        end_y = action['begin'][1] + direction * action['distance']
        if not 0 <= end_y < FRAME[1]:
            raise ValueError('axis_calibration_action_invalid')
    # The small recovery nudge must bring a clipped avatar (at most ~40 px outside
    # the ROI) fully inside without jumping to the opposite edge.
    nudge_step = expected_step(nudge)
    if not 40 <= nudge_step <= 240:
        raise ValueError('axis_calibration_nudge_invalid')
    for action, direction in ((actions['characters_next'], -1), (actions['characters_top'], 1)):
        nudge_end_y = action['begin'][1] + direction * nudge
        if not 0 <= nudge_end_y < FRAME[1]:
            raise ValueError('axis_calibration_nudge_invalid')
    samples = profile.get('samples')
    if type(samples) is not list or not 1 <= len(samples) <= 32:
        raise ValueError('axis_calibration_samples_invalid')
    seen = set()
    for entry in samples:
        if (type(entry) is not dict or set(entry) != {'page', 'path', 'sha256'}
                or entry.get('page') not in PAGE_KEYS or entry.get('path') in seen):
            raise ValueError('axis_calibration_sample_invalid')
        seen.add(entry.get('path'))
        _read(root, entry['path'], entry['sha256'], limit=32 * 1024 * 1024)
    _verify_templates(profile, root)
    return profile


def _load_index(root):
    _, data = _read(root, INDEX_PATH, INDEX_SHA256, limit=1024 * 1024)
    index = _json(data)
    if (type(index) is not dict or set(index) != {'version', 'entries'}
            or index['version'] != 1 or type(index['entries']) is not list
            or len(index['entries']) != 1):
        raise ValueError('axis_calibration_index_invalid')
    entry = index['entries'][0]
    if (type(entry) is not dict
            or set(entry) != {'calibration_id', 'server', 'frame_size', 'profile_path', 'profile_sha256'}
            or entry['server'] != 'cn-bilibili' or entry['frame_size'] != list(FRAME)
            or type(entry['calibration_id']) is not str or not entry['calibration_id']
            or type(entry['profile_path']) is not str):
        raise ValueError('axis_calibration_index_invalid')
    return entry


def _resolve_markers(value, *, catalog=None):
    """Add the resolved `expected` regex to every keyed OCR marker in memory."""
    catalog = catalog or ocr_texts.load_catalog()
    if type(value) is dict:
        if 'ocrKey' in value and (value.get('recognition') == 'OCR' or 'roi' in value):
            resolved = _resolve_ocr_key(value, catalog=catalog)
            if 'expected' in value and value['expected'] != resolved:
                raise ValueError('axis_calibration_expected_invalid')
            value['expected'] = resolved
        for item in value.values():
            _resolve_markers(item, catalog=catalog)
    elif type(value) is list:
        for item in value:
            _resolve_markers(item, catalog=catalog)


def load_calibration(*, root=None, catalog=None):
    """The optional root is a Python test dependency, never a task/config field."""
    from . import native
    root = Path(native.ROOT if root is None else root).resolve()
    if not _safe(root, INDEX_PATH).is_file():
        raise RuntimeError('axis_calibration_missing')
    entry = _load_index(root)
    _, data = _read(root, entry['profile_path'], entry['profile_sha256'], limit=4 * 1024 * 1024)
    catalog = catalog or ocr_texts.load_catalog()
    profile = _validate(_json(data), root, catalog=catalog)
    if (profile['calibration_id'] != entry['calibration_id']
            or profile['frame_size'] != entry['frame_size']):
        raise ValueError('axis_calibration_index_mismatch')
    _resolve_markers(profile, catalog=catalog)
    return deepcopy(profile)


def sample_paths(profile):
    return {entry['page']: entry['path'] for entry in profile['samples']}
