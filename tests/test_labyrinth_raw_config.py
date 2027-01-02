"""Raw labyrinth readers keep their Chinese regression behaviour through config."""
from types import SimpleNamespace as NS

from pcr_maa.labyrinth import (character_recognition, relics, scene, screen_event_gold,
                               screen_guild_entry, shop_execution)


def test_scene_move_type_keeps_chinese_label_mapping():
    assert scene._move_type('将移动到战斗格子(普通)确定吗?') == 2
    assert scene._move_type('将移动到战斗格子(极难)') == 3
    assert scene._move_type('将移动到首领格子') == 8
    assert scene._move_type('将移动到连结印记格子') == 4
    assert scene._move_type('将移动到迷宫遗物格子') == 6
    assert scene._move_type('将移动到商店格子') == 7
    assert scene._move_type('将移动到事件格子') == 5


def test_relic_attribute_keeps_current_word_parsing():
    assert relics._attribute('守备＋3 当前 2') == ('守备', 3, 2)
    assert relics._normalized('【守备＋3】（当前：14）') == '【守备+3】(当前:14)'


def test_event_gold_card_parsing_keeps_chinese_labels():
    assert screen_event_gold._parse_card(
        '向战斗格子(普通难度)的敌人发起挑战+阿尔法金币×200。') == (200, 'normal_challenge')
    assert screen_event_gold._parse_guild_card(
        '想要坦克型成为伙伴!坦克型职能的随机印记×2+阿尔法金币×300。') == (300, '坦克型', 2)


def test_shop_imprint_identity_keeps_role_classes():
    assert shop_execution.imprint_identity('全体选择印记') == dict(
        imprint_label='全体选择印记', choice_imprint=True, role_class=None)
    assert shop_execution.imprint_identity('坦克型职能选择印记') == dict(
        imprint_label='坦克型职能印记', choice_imprint=True, role_class='掩护者')
    assert shop_execution.imprint_identity('随机职能随机印记') == dict(
        imprint_label='随机职能印记', choice_imprint=False, role_class=None)


def test_guild_nightmare_suffix_and_oath_name_stay_compatible():
    assert screen_guild_entry._departure_mark_guild('王宫骑士团(NIGHTMARE)') == 4
    assert screen_guild_entry._departure_mark_guild('王宫骑士团') == 4
    assert screen_guild_entry._departure_mark_guild('咲恋救济院') == 3
    assert screen_guild_entry._GUILD_IDS['联恋救济院'] == 3


def test_opening_filter_header_compares_configured_labels():
    labels = ['全部', '火', '水', '风', '光', '暗']
    words = [dict(text=text, box=[50 + i * 100, 130, 80, 20], score=.99) for i, text in enumerate(labels)]
    raw = dict(all=words, filtered=words[:1], best=words[0])
    result = NS(algorithm='OCR', reco_id=1, hit=True, raw_detail=raw)
    assert character_recognition._complete_opening_header(result) == words
    bad = [dict(word, text='有效效果') for word in words]
    raw_bad = dict(all=bad, filtered=bad[:1], best=bad[0])
    assert character_recognition._complete_opening_header(
        NS(algorithm='OCR', reco_id=1, hit=True, raw_detail=raw_bad)) is None
