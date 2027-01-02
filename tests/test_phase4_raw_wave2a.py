"""Phase-4 wave2a: remaining non-overlapping raw OCR consumers.

The Chinese texts are intentional regression pins: public receipts keep the
same zh-Hans values while the comparisons resolve them through ocr_texts.
"""
from pcr_maa import ocr_texts, observation, onekey_completed_reconcile, preset_execution, schedule


def _row(category, difficulty, **extra):
    return dict(category=category, difficulty=difficulty, title='1-1', title_score=.99, **extra)


def test_preset_execution_identity_accepts_the_same_zh_hans_rows():
    assert preset_execution.identity_ok(
        [_row('主线关卡', '普通', unlimited=True, remaining=None, limit=None)], 'normal')
    assert preset_execution.identity_ok([_row('深域关卡', None, limit=10)], 'deep')
    assert preset_execution.identity_ok([_row('主线关卡', '困难', limit=3)], 'hard')
    assert preset_execution.identity_ok([_row('主线关卡', '困难', limit=6)], 'hard')
    assert preset_execution.identity_ok([_row('外传', '高难', limit=5)], 'very_hard')
    assert not preset_execution.identity_ok([_row('外传', '困难', limit=3)], 'hard')
    assert not preset_execution.identity_ok([_row('主线关卡', '普通')], 'normal')


def test_observation_page_marker_comes_from_catalog():
    assert observation.summarize(
        [dict(text='关卡一览', box=[450, 25, 100, 30])])['page'] == 'presets'
    assert observation.summarize(
        [dict(text='关卡', box=[450, 25, 100, 30])])['page'] == 'unknown'
    assert ocr_texts.text('common.preset_list') == '^关卡一览$'


def test_onekey_completed_reconcile_uses_shared_delegated_label():
    assert onekey_completed_reconcile.DELEGATED_LABEL == '交给可可萝'
    assert onekey_completed_reconcile.DELEGATED_LABEL == schedule.LABELS['delegated']
    assert ocr_texts.text('schedule.section.delegated') == '^交给可可萝$'
