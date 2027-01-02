"""Shared labyrinth OCR normalization keeps each former per-module table exact."""
import re

from pcr_maa.labyrinth import text_normalize as N
from pcr_maa.labyrinth import relics
from pcr_maa import ocr_texts


def normalize_encounter(text):
    return N.normalize_encounter(text, shadow_of=ocr_texts.text('labyrinth.encounter.shadow_of'),
                                 shadow=ocr_texts.text('labyrinth.encounter.shadow'))


def test_encounter_normalization_keeps_glyph_and_shadow_semantics():
    assert normalize_encounter('凱島鯨靈領質獸魚龍黃遺壞') == '凯岛鲸灵领质兽鱼龙黄遗坏'
    assert normalize_encounter('甲 的暗影') == '甲暗影'
    assert normalize_encounter('甲·乙•丙（丁）') == '甲・乙・丙(丁)'
    assert normalize_encounter('ABC') == 'abc'


def test_enemy_variants_normalization():
    assert N.normalize_enemy_variants('凱島鯨靈領質獸魚龍黃遺壞・•') == '凯岛鲸灵领质兽鱼龙黄遗坏··'
    assert N.normalize_enemy_variants('爆炸・遗物') == N.normalize_enemy_variants('爆炸·遗物')


def test_shop_and_lineup_normalization():
    assert N.normalize_shop('（）：＋，') == '():+,'
    assert N.normalize_shop(' 用 1,200 更新 ') == '用1,200更新'
    assert N.normalize_lineup_key('職 隨 選 擇 記') == '职随选择记'
    assert N.SHOP_DIALOG_CHARS != N.SHOP_IMPRINT_CHARS
    assert N.normalize_shop('體機擊療強減擾') == '體機擊療強減擾'
    assert '職隨選擇記紀纪'.translate(N.SHOP_IMPRINT_CHARS) == '职随选择记记记'
    assert '體機擊療強減擾'.translate(N.SHOP_DIALOG_CHARS) == '体机击疗强减扰'


def test_relic_normalization_and_pattern_punctuation():
    assert N.normalize_relic('【守备＋3】（当前：14）') == '【守备+3】(当前:14)'
    assert N.normalize_relic('！。') == '!.'
    assert N.RELIC_PATTERN_PUNCTUATION == {
        '(': '[（(]', ')': '[）)]', ':': '[:：]', '+': '[+＋]', '!': '[!！]', '.': '[.。]'}
    assert relics._normalized('【守备＋3】（当前：14）') == '【守备+3】(当前:14)'


def test_reward_paren_normalization():
    assert N.parens_balanced('步美(怪盗)') and N.parens_balanced('步美（怪盗）')
    assert not N.parens_balanced('步美(怪盗')
    escaped = re.escape('步美(怪盗)')
    assert N.paren_tolerant_escaped(escaped) == '步美[（(]怪盗[）)]'
