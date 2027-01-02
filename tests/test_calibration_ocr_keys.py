"""Phase 3 calibration markers: ocrKey/ocrParams resolution plus legacy expected compatibility."""
from copy import deepcopy
import hashlib
import json

import pytest

from pcr_maa import axis_calibration, clan_battle_calibration_data as data, native, ocr_texts

ROOT = native.ROOT
CLAN_DIR = 'assets/resource/clan-battle-calibrations'


def markers(value):
    found = []

    def walk(item):
        if isinstance(item, dict):
            recognition = item.get('recognition')
            if 'ocrKey' in item or (recognition == 'OCR' and 'expected' in item):
                found.append(item)
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(value)
    return found


def clan_entry(version):
    index = json.loads((ROOT / CLAN_DIR / 'index.json').read_text(encoding='utf-8'))
    return next(row for row in index['entries'] if row['content_version'] == version)


def test_axis_markers_resolve_ocr_keys_and_keep_the_timer_expected():
    profile = axis_calibration.load_calibration()
    found = markers(profile)
    keyed = [marker for marker in found if 'ocrKey' in marker]
    legacy = [marker for marker in found if 'ocrKey' not in marker]
    assert (len(found), len(keyed), len(legacy)) == (25, 24, 1)
    assert legacy[0]['expected'] == r'^(?:1[:：][0-5][0-9]|0[:：][0-5][0-9])$'
    for marker in keyed:
        assert marker['expected'] == ocr_texts.pattern(marker['ocrKey'], marker.get('ocrParams'))
    speed = profile['pages']['paused']['speed']['1']
    assert speed['ocrKey'] == 'common.speed_label' and speed['ocrParams'] == {'speed': '1'}
    assert speed['expected'] == '^1倍速$'
    # The in-memory resolved form stays valid for the tamper checks used by the runner tests.
    axis_calibration._validate(deepcopy(profile), ROOT)


def test_axis_keyed_marker_rejects_unknown_mismatched_or_legacy_invalid_expectations():
    base = axis_calibration.load_calibration()
    marker = base['pages']['training_mode']['labels'][0]
    assert marker['ocrKey'] == 'axis.training_mode_title' and marker['expected'] == '^训练模式$'
    unknown = deepcopy(base)
    unknown['pages']['training_mode']['labels'][0]['ocrKey'] = 'no.such.key'
    with pytest.raises(ValueError, match='axis_calibration_ocr_key_invalid'):
        axis_calibration._validate(unknown, ROOT)
    mismatch = deepcopy(base)
    mismatch['pages']['training_mode']['labels'][0]['expected'] = '^别的文案$'
    with pytest.raises(ValueError, match='axis_calibration_expected_invalid'):
        axis_calibration._validate(mismatch, ROOT)
    unanchored = deepcopy(base)
    unanchored['pages']['training_mode']['labels'][0]['expected'] = '训练模式'
    with pytest.raises(ValueError, match='axis_calibration_expected_invalid'):
        axis_calibration._validate(unanchored, ROOT)
    # Legacy expected-only markers still load; no ocrKey is required.
    legacy = deepcopy(base)
    marker = legacy['pages']['training_mode']['labels'][0]
    marker.pop('ocrKey')
    axis_calibration._validate(legacy, ROOT)
    bad_legacy = deepcopy(legacy)
    bad_legacy['pages']['training_mode']['labels'][0]['expected'] = '训练模式'
    with pytest.raises(ValueError, match='axis_calibration_expected_invalid'):
        axis_calibration._validate(bad_legacy, ROOT)


def test_clan_profiles_resolve_ocr_keys_and_keep_data_exceptions():
    for version, keyed_count, legacy_count in (('202611131613', 154, 5), ('202612111840', 154, 5)):
        calibration = data.read_profile(ROOT, clan_entry(version))
        found = markers(calibration)
        keyed = [marker for marker in found if 'ocrKey' in marker]
        legacy = [marker for marker in found if 'ocrKey' not in marker]
        assert (len(found), len(keyed), len(legacy)) == (159, keyed_count, legacy_count)
        assert all('expected' not in marker for marker in keyed)
        data.resolve_markers(calibration)
        for marker in keyed:
            assert marker['expected'] == ocr_texts.pattern(marker['ocrKey'], marker.get('ocrParams'))
        patterns = {marker['expected'] for marker in legacy}
        assert len(patterns) == 2
        assert any('|' in pattern for pattern in patterns)      # boss-name alternation data exception
        assert any('[:：]' in pattern for pattern in patterns)  # countdown timer kept inline
    legacy_profile = f'{CLAN_DIR}/cn-bilibili-202610141448/profile.json'
    entry = dict(calibration_id='cn-bilibili-202610141448-clan-simulation', server='cn-bilibili',
                 frame_size=[1280, 720], profile_path=legacy_profile,
                 profile_sha256=hashlib.sha256((ROOT / legacy_profile).read_bytes()).hexdigest())
    calibration = data.read_profile(ROOT, entry)
    found = markers(calibration)
    keyed = [marker for marker in found if 'ocrKey' in marker]
    legacy = [marker for marker in found if 'ocrKey' not in marker]
    assert (len(found), len(keyed), len(legacy)) == (163, 158, 5)
    data.resolve_markers(calibration)
    for marker in keyed:
        assert marker['expected'] == ocr_texts.pattern(marker['ocrKey'], marker.get('ocrParams'))


def candidate(tmp_path, mutate):
    source = ROOT / CLAN_DIR / 'cn-bilibili-202611131613/profile.json'
    raw = json.loads(source.read_text(encoding='utf-8'))
    mutate(raw)
    relative = f'{CLAN_DIR}/candidate/profile.json'
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
    entry = dict(calibration_id=raw['calibration_id'], server='cn-bilibili', frame_size=[1280, 720],
                 content_version='202611131613', profile_path=relative,
                 profile_sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    return tmp_path, entry


def first_keyed(raw):
    return next(marker for marker in markers(raw) if 'ocrKey' in marker)


def test_clan_raw_profile_rejects_malformed_keyed_markers(tmp_path):
    def both(raw):
        marker = first_keyed(raw)
        marker['expected'] = '^额外文案$'

    with pytest.raises(ValueError, match='clan_battle_calibration_marker_invalid'):
        data.read_profile(*candidate(tmp_path / 'both', both))

    def missing(raw):
        first_keyed(raw).pop('ocrKey')

    with pytest.raises(ValueError, match='clan_battle_calibration_marker_invalid'):
        data.read_profile(*candidate(tmp_path / 'missing', missing))

    def bad_key(raw):
        first_keyed(raw)['ocrKey'] = 'Bad Key'

    with pytest.raises(ValueError, match='clan_battle_calibration_ocr_key_invalid'):
        data.read_profile(*candidate(tmp_path / 'bad_key', bad_key))

    def params_without_key(raw):
        legacy = next(marker for marker in markers(raw) if 'ocrKey' not in marker)
        legacy['ocrParams'] = {'speed': '1'}

    with pytest.raises(ValueError, match='clan_battle_calibration_marker_invalid'):
        data.read_profile(*candidate(tmp_path / 'params', params_without_key))

    def bad_params(raw):
        first_keyed(raw)['ocrParams'] = {'Bad': 'x'}

    with pytest.raises(ValueError, match='clan_battle_calibration_ocr_params_invalid'):
        data.read_profile(*candidate(tmp_path / 'bad_params', bad_params))

    def bad_param_type(raw):
        first_keyed(raw)['ocrParams'] = {'speed': True}

    with pytest.raises(ValueError, match='clan_battle_calibration_ocr_params_invalid'):
        data.read_profile(*candidate(tmp_path / 'bad_param_type', bad_param_type))

    def list_params(raw):
        first_keyed(raw)['ocrParams'] = []

    with pytest.raises(ValueError, match='clan_battle_calibration_ocr_params_invalid'):
        data.read_profile(*candidate(tmp_path / 'list_params', list_params))


def test_clan_resolution_rejects_unknown_key(tmp_path):
    def unknown(raw):
        first_keyed(raw)['ocrKey'] = 'no.such.key'

    root, entry = candidate(tmp_path / 'unknown', unknown)
    calibration = data.read_profile(root, entry)
    with pytest.raises(ValueError, match='clan_battle_calibration_ocr_key_invalid'):
        data.resolve_markers(calibration)
