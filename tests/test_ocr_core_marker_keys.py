"""Phase-3 core factories: calibration markers and language fragments come from the OCR catalog."""
from pcr_maa import (axis_runner_native, clan_battle_daily_native, clan_battle_native,
                     guide_trial_battle, ocr_texts)

ROI = [10, 20, 100, 30]


def test_axis_node_resolves_ocr_key_and_prefers_it_over_an_old_expected():
    marker = dict(recognition='OCR', roi=ROI, ocrKey='common.confirm')
    node = axis_runner_native._node(marker, name='AXCatalogMarker')
    assert node['expected'] == ocr_texts.text('common.confirm')
    assert ocr_texts.evidence_for('AXCatalogMarker') == [ocr_texts.evidence('common.confirm')]
    stale = dict(recognition='OCR', roi=ROI, ocrKey='common.cancel', expected='^旧文案$')
    assert axis_runner_native._node(stale)['expected'] == ocr_texts.text('common.cancel')
    legacy = dict(recognition='OCR', roi=ROI, expected='^旧版标签$')
    assert axis_runner_native._node(legacy)['expected'] == '^旧版标签$'
    assert ocr_texts.evidence_for('AXLegacyMarker') == []
    assert axis_runner_native._node(legacy, name='AXLegacyMarker')['expected'] == '^旧版标签$'
    assert ocr_texts.evidence_for('AXLegacyMarker') == []


def test_axis_template_marker_uses_catalog_params():
    marker = dict(recognition='OCR', roi=ROI, ocrKey='common.speed_label', ocrParams={'speed': '2'})
    node = axis_runner_native._node(marker, name='AXCatalogSpeed')
    assert node['expected'] == '^2倍速$'
    assert ocr_texts.evidence_for('AXCatalogSpeed') == [
        ocr_texts.evidence('common.speed_label', {'speed': '2'})]


def test_clan_node_marker_contract_override_and_evidence():
    marker = dict(recognition='OCR', roi=ROI, ocrKey='clan_battle.mode_label')
    node = clan_battle_native._node(marker, name='CBCatalogMarker')
    assert node['expected'] == ocr_texts.text('clan_battle.mode_label')
    assert ocr_texts.evidence_for('CBCatalogMarker') == [ocr_texts.evidence('clan_battle.mode_label')]
    # A code-side override (e.g. action_label_node) wins over the profile marker.
    assert clan_battle_native._node(dict(marker, expected='^冲突$'), expected='^覆盖$')['expected'] == '^覆盖$'
    legacy = dict(recognition='OCR', roi=ROI, expected='^旧版标签$')
    assert clan_battle_native._node(legacy)['expected'] == '^旧版标签$'


def test_clan_boss_level_word_comes_from_catalog():
    calibration = {
        'pages': {'boss_detail': {'nameplate_levels': {'C': [230, 235, 240, 245, 250]}}},
        'boss_targets': {str(index): {'name': name}
                         for index, name in enumerate(['甲', '乙', '丙', '丁', '戊'], 1)},
    }
    level = ocr_texts.text('clan_battle.boss_level_word')
    assert level == '等级'
    assert clan_battle_native._boss_name_pattern(calibration, [2], phase='C') == (
        '^(?:乙\\s*-?\\s*' + level + '\\s*[.．]?\\s*(?:235))$')
    assert clan_battle_native._boss_name_pattern(calibration, [2], phase='C', with_level=False) == '^(?:乙)$'


def test_daily_patterns_use_catalog_fragments_and_marker_resolution():
    fragment = ocr_texts.text('clan_battle.daily.cp_full_fragment')
    assert clan_battle_daily_native.PATTERNS['cp'] == (
        r'^(?:[0-9]{1,3}\s*/\s*900|' + fragment + ')$')
    assert clan_battle_daily_native.PATTERNS['phase'] == ocr_texts.text('clan_battle.daily.phase')
    assert clan_battle_daily_native._marker_expected({'ocrKey': 'clan_battle.defeated'}) == (
        ocr_texts.text('clan_battle.defeated'))
    assert clan_battle_daily_native._marker_expected({'ocrKey': 'common.speed_label',
        'ocrParams': {'speed': '4'}}) == ocr_texts.pattern('common.speed_label', {'speed': '4'})
    assert clan_battle_daily_native._marker_expected({'expected': '^旧版标签$'}) == '^旧版标签$'
    assert clan_battle_daily_native._marker_expected({'ocrKey': 'clan_battle.defeated',
        'expected': '^旧文案$'}) == ocr_texts.text('clan_battle.defeated')


def test_guide_stage_template_comes_from_catalog():
    expected = ocr_texts.pattern('guide.stage_label', {'area': '8', 'level': '2'})
    assert guide_trial_battle.battle_pipeline('红焰深域 8-2')['GTPausedStage']['expected'] == expected
    assert guide_trial_battle.battle_pipeline()['GTPausedStage']['expected'] == (
        ocr_texts.pattern('guide.stage_label', {'area': '7', 'level': '3'}))
