"""Phase-4 wave1: raw OCR tables stay anchored to the zh-Hans catalog.

These Chinese strings are intentional regression pins: the raw consumers now
resolve them through pcr_maa.ocr_texts, and historical receipts/tests still
observe the same concrete Chinese texts.
"""
from pcr_maa import abyss, activity_navigation, ocr_texts, onekey_page, optional_sweep_navigation, preset_scan, schedule


def test_onekey_tables_keep_zh_hans_texts():
    assert list(onekey_page.ROW_LABELS.values()) == [
        '领取1次竞技场币吧', '领取1次公主竞技场币吧', '挑战1次地下城吧',
        '用掉玛那关卡剩余挑战次数吧', '用掉经验值关卡剩余挑战次数吧',
        '抽取普通扭蛋吧', '给行会成员点赞吧', '领取公会之家的道具吧', '领取追忆战的报酬吧']
    assert onekey_page.HEADERS['mana_skip'] == '探索'
    assert onekey_page.HEADERS['house_items'] == '公会之家'
    assert onekey_page.SETTINGS['普通商店设定'] == (('不显示', '显示'), '不显示')
    assert onekey_page.SETTINGS['追忆战报酬领取设定'] == (('不显示', '显示', '领取'), '领取')
    assert len(onekey_page.SETTINGS) == 14
    assert {'活动的每日任务设定', '追忆战・霸设定', '追忆战·霸设定'} <= onekey_page.SETTINGS_PASSIVE
    assert len(onekey_page.SETTINGS_PASSIVE) == 10


def test_raw_keys_are_anchored_and_match_the_same_ocr_texts():
    for key, literal in (
            ('onekey.rows.arena_coins', '领取1次竞技场币吧'),
            ('onekey.settings.group.normal_shop', '普通商店设定'),
            ('onekey.settings.option.hide', '不显示'),
            ('onekey.settings.passive.daily_event_tasks', '活动的每日任务设定'),
            ('schedule.section.notifications', '来自可可萝的通知'),
            ('abyss.outpost', '前哨关卡'), ('abyss.title', '深渊讨伐战'),
            ('common.execute', '执行'), ('home.page.guild_house', '公会之家')):
        assert ocr_texts.text(key).startswith('^') and ocr_texts.text(key).endswith('$')
        assert ocr_texts.fullmatches(key, literal)


def test_raw_module_tables_keep_zh_hans_texts():
    assert schedule.LABELS == {'notifications': '来自可可萝的通知', 'delegated': '交给可可萝'}
    assert abyss.DIFFICULTIES == ('普通', '困难', '高难')
    assert abyss.MODE_TITLE == '深渊讨伐战' and abyss.OUTPOST_TITLE == '前哨关卡'
    assert activity_navigation.EVENT_LABELS == {'current': '剧情活动', 'revival': '复刻'}
    assert optional_sweep_navigation.SURVEYS == {
        'sanctum_survey': '圣迹调查', 'temple_survey': '神殿调查'}
    assert preset_scan.CATEGORIES == frozenset({'主线关卡', '外传', '深域关卡'})
    assert preset_scan.DIFFICULTIES == frozenset({'普通', '困难', '高难'})
