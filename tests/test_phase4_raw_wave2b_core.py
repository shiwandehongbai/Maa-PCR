"""Phase-4 wave2b-core: raw OCR comparisons in the core modules come from the catalog."""
from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace

import pytest

from pcr_maa import clan_battle_daily_native, clan_battle_native, event_native, ocr_texts


def test_event_raw_row_vocabulary_keeps_chinese_values_and_catalog_source():
    assert event_native.CATEGORY_TITLE == '活动'
    assert event_native.DIFFICULTY_HARD == '困难'
    assert event_native.ROW_EXHAUSTED_PATTERN == '已无剩余挑战次数.?'
    assert event_native.CATEGORY_TITLE == ocr_texts.text('event.title')[1:-1]
    assert event_native.DIFFICULTY_HARD == ocr_texts.text('common.hard')[1:-1]
    assert event_native.ROW_EXHAUSTED_PATTERN == ocr_texts.text('event.row_exhausted')
    assert re.fullmatch(event_native.ROW_EXHAUSTED_PATTERN, '已无剩余挑战次数')
    assert re.fullmatch(event_native.ROW_EXHAUSTED_PATTERN, '已无剩余挑战次数。')
    assert not re.fullmatch(event_native.ROW_EXHAUSTED_PATTERN, '还剩1次')


def test_event_story_period_normalizes_both_colons_to_catalog_label():
    def recognition(text, score=.99):
        return {'name': 'StoryEventPeriod', 'detail': {'filtered': [{'text': text, 'score': score}]}}

    canonical = '举办时间：12/0105:00~12/0523:59'
    for raw in (' 举 办 时 间 ： 12/01 05:00 ～ 12/05 23:59 ',
                '举办时间:12/01 05:00~12/05 23:59',
                '举办时间：12/01 05:00~12/05 23:59',
                '举办时间：12/01 05:00～12/05 23:59'):
        assert event_native._story_identity(recognition(raw)) == {
            'layout': 'story_event_h', 'period': canonical}
    assert event_native.PERIOD_LABEL == '举办时间'
    with pytest.raises(RuntimeError):
        event_native._story_identity(recognition('举办时间：13/01 05:00~12/05 23:59'))
    with pytest.raises(RuntimeError):
        event_native._story_identity(recognition('其他：12/01 05:00~12/05 23:59'))


def test_event_closed_adventure_anchors_and_cues_are_catalog_words():
    expected = ('冒险', '我的主页', '主线关卡', '特别', '关卡', '追忆的战场', '探险',
                '深域关卡', '团队战', '竞技场', '公主竞技场', '黎明界迷宫', '驾车游')
    assert tuple(label for label, *_ in event_native.ClosedAdventurePage.ANCHORS) == expected
    assert event_native.DRIVE_LABEL == '驾车游'
    risk = ocr_texts.pattern('event.risk.adventure_cues')
    assert risk == '活动|复刻|首领|困难|联动|讨伐'

    def word(text, box, score=.99):
        return {'text': text, 'score': score, 'box': list(box)}

    def words(cue):
        rows = [word(text, [left + 1, top + 1, 10, 10])
                for text, left, top, right, bottom in event_native.ClosedAdventurePage.ANCHORS]
        if cue:
            rows.append(word(cue, [50, 150, 100, 30], score=.1))
        return rows

    class Context:
        def __init__(self, rows):
            self.rows = rows
        def run_recognition(self, name, image):
            return SimpleNamespace(hit=True, raw_detail={'all': self.rows})

    page = event_native.ClosedAdventurePage()
    result = page.analyze(Context(words('')), SimpleNamespace(image=None))
    assert result is not None and result.detail['entry'] == '驾车游'
    for cue in ('复刻', '剧情活动', '联动讨伐', '首领', '困难'):
        assert re.search(risk, cue)
        assert page.analyze(Context(words(cue)), SimpleNamespace(image=None)) is None


def test_clan_period_units_and_raw_range_pattern_are_catalog_words():
    assert clan_battle_native.PERIOD_YEAR_UNIT == '年'
    assert clan_battle_native.PERIOD_MONTH_UNIT == '月'
    assert clan_battle_native._current_period('2026年11月') == '2026-11'
    assert clan_battle_native._current_period('2027年1月') == '2027-1'
    now = datetime.now(timezone(timedelta(hours=8)))
    assert clan_battle_native._current_period('01/01 00:00~12/31 23:59') == now.strftime('%Y-%m')
    for text in ('01/01 00:00至12/31 23:59', '01/01 00:00～12/31 23:59'):
        assert re.fullmatch(clan_battle_native.PERIOD_RANGE_PATTERN, text)
    with pytest.raises(RuntimeError, match='clan_battle_period_unknown'):
        clan_battle_native._current_period('01/01 不是一个期间')
    assert clan_battle_native.SIMULATION_FIELD_LABEL == '模拟战'
    assert clan_battle_native.SIMULATION_RESULT_PREFIX == '模拟战的战斗结果不会显示在团队战成绩中'
    assert clan_battle_native.SIMULATION_SETTING_PREFIX == '设定为模拟战'
    assert '模拟战的战斗结果不会显示在团队战成绩中。'.startswith(
        clan_battle_native.SIMULATION_RESULT_PREFIX)
    assert '设定为模拟战。'.startswith(clan_battle_native.SIMULATION_SETTING_PREFIX)


def test_daily_period_pattern_comes_from_catalog_and_matches_raw_separators():
    pattern = clan_battle_daily_native.PATTERNS['period']
    assert pattern == ocr_texts.text('clan_battle.daily.period')
    for text in ('01/01 00:00~12/31 23:59', '01/01 00:00至12/31 23:59',
                 '1/1 05:00～1/2 06:00'):
        assert re.fullmatch(pattern, text)
    assert not re.fullmatch(pattern, '01/01 00:00')


def test_abyss_raw_row_labels_keep_chinese_values_and_catalog_source():
    from pcr_maa import abyss_native
    assert abyss_native.ABYSS_OUTPOST_TITLE == '前哨关卡'
    assert abyss_native.ABYSS_MODE_TITLE == '深渊讨伐战'
    assert abyss_native.ABYSS_OUTPOST_TITLE == ocr_texts.text('abyss.outpost')[1:-1]
    assert abyss_native.ABYSS_MODE_TITLE == ocr_texts.text('abyss.title')[1:-1]
