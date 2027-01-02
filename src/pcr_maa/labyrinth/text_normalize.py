"""Shared OCR text normalization for the labyrinth raw readers.

Each function keeps the exact character folding of its former per-module table;
only the definitions live in one place now. The tables are intentionally small
and explicit: traditional/simplified OCR glyphs and full/half-width punctuation
used by the CN client screens. Data-catalog names are never translated here.
"""
import re
import unicodedata


# --- encounters / battle enemy names -------------------------------------
ENCOUNTER_SUBSTITUTIONS = str.maketrans('凱島鯨靈領質獸魚龍黃遺壞', '凯岛鲸灵领质兽鱼龙黄遗坏')
ENEMY_VARIANTS = str.maketrans('凱島鯨靈領質獸魚龍黃遺壞・•', '凯岛鲸灵领质兽鱼龙黄遗坏··')


def normalize_encounter(text, *, shadow_of, shadow):
    substitutions = ENCOUNTER_SUBSTITUTIONS
    return re.sub(r'\s+', '', text.translate(substitutions).replace('·', '・').replace('•', '・')
                  .replace(shadow_of, shadow).replace('（', '(').replace('）', ')')).lower()


def normalize_enemy_variants(text):
    return text.translate(ENEMY_VARIANTS)


# --- shop dialog text ------------------------------------------------------
SHOP_PUNCTUATION = str.maketrans({'（': '(', '）': ')', '：': ':', '＋': '+', '，': ','})
SHOP_IMPRINT_CHARS = str.maketrans('職隨選擇記紀纪', '职随选择记记记')
SHOP_DIALOG_CHARS = SHOP_IMPRINT_CHARS | str.maketrans('體機擊療強減擾', '体机击疗强减扰')


def normalize_shop(text):
    return re.sub(r'\s+', '', text).translate(SHOP_PUNCTUATION)


# --- shop lineup item names ------------------------------------------------
LINEUP_GLYPHS = str.maketrans({'職': '职', '隨': '随', '選': '选', '擇': '择', '記': '记'})


def normalize_lineup_key(name):
    return ''.join(unicodedata.normalize('NFKC', name).translate(LINEUP_GLYPHS).split())


# --- relics / links names --------------------------------------------------
RELIC_PUNCTUATION = str.maketrans({'（': '(', '）': ')', '：': ':', '＋': '+', '！': '!', '。': '.'})
RELIC_NAME_SEPARATORS = '·・‧•'
RELIC_PATTERN_PUNCTUATION = {
    '(': '[（(]', ')': '[）)]', ':': '[:：]', '+': '[+＋]', '!': '[!！]', '.': '[.。]',
}


def normalize_relic(text):
    return re.sub(r'\s+', '', text.translate(RELIC_PUNCTUATION))


# --- character reward names ------------------------------------------------
def parens_balanced(value):
    return value.count('(') + value.count('（') == value.count(')') + value.count('）')


def paren_tolerant_escaped(value):
    return value.replace(r'\(', '[（(]').replace(r'\)', '[）)]')
