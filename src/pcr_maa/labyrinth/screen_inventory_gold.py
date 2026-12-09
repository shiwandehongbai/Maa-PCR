"""Read the map's alpha coins and inventory badge counts from the same frame."""

import re

from ..frame_recognition import same_frame_context
from .area import _inside
from .batch import BatchStopped
from .scene import _primitive


_PREFIX = 'LabyScreenMapStatus'
_AMOUNT = r'(?:0|[1-9][0-9]{0,6}|[1-9][0-9]{0,2}(?:(?:,[0-9]{3}){1,2}|(?:\.[0-9]{3}){1,2}))'
_COUNT = r'(?:0|[1-9][0-9]{0,2})'
# Coordinates are from the native 1280x720 capture. Each number has its own
# icon. The neighboring chest count and the coloured category totals are separate.
_FIELDS = {
    'gold': ('Coins', 'AlphaCoin', [1020, 18, 144, 28], _AMOUNT),
    'unit_count': ('Units', 'Characters', [80, 654, 26, 22], _COUNT),
    'relic_count': ('Relics', 'RelicBook', [173, 654, 26, 22], _COUNT),
}


def install(resource):
    nodes = {}
    for key, (name, roi) in {
        'AlphaCoin': ('map_anchor/alpha_coin.png', [971, 14, 43, 39]),
        'Characters': ('scene/node_characters_standard.png', [25, 618, 77, 84]),
        'RelicBook': ('scene/node_relics_standard.png', [113, 618, 90, 84]),
    }.items():
        nodes[_PREFIX + key] = dict(recognition='TemplateMatch',
            template='labyrinth/' + name, roi=roi, threshold=.85 if key == 'AlphaCoin' else .7,
            method=5, action='DoNothing', next=[])
    for name, _, roi, expr in _FIELDS.values():
        nodes[_PREFIX + name] = dict(recognition='OCR', roi=roi, expected='^' + expr + '$',
            only_rec=True, threshold=.8, action='DoNothing', next=[])
    if not resource.override_pipeline(nodes):
        raise BatchStopped('screen_inventory_counter_install_failed')


def _corroborated_badge(result, image, roi):
    # Only-rec reports its single candidate even when the ordinary OCR confidence
    # is too low. The enclosed game glyph is an independent check of that same digit.
    raw = getattr(result, 'raw_detail', None)
    words = raw.get('all') if isinstance(raw, dict) else None
    if not isinstance(words, list) or len(words) != 1 or not isinstance(words[0], dict):
        return None
    word = words[0]
    if (word.get('text') not in ('1', '2', '3') or word.get('box') != roi
            or type(word.get('score')) not in (int, float) or not 0 < word['score'] <= 1):
        return None
    from .relics import map_small_counter
    value = map_small_counter(image, roi, single_glyph=True)['value']
    return word if str(value) == word['text'] else None


def _badge_glyphs(stats):
    glyphs = sorted((int(left), int(left + w), index)
                    for index, (left, top, w, h, _) in enumerate(stats)
                    if index and 0 < left and left + w < 42 and 1 <= w <= 12
                    and 3 <= top <= 8 and 9 <= h <= 16 and 17 <= top + h <= 21)
    if (not 1 <= len(glyphs) <= 3 or not 33 <= glyphs[-1][1] <= 38
            or any(not 0 <= b[0] - a[1] <= 6 for a, b in zip(glyphs, glyphs[1:]))):
        return None
    return glyphs


def _badge_digits(image, nominal, *, split_badge=False):
    """Find whole, aligned white numerals within the outlined count, including hundreds."""
    import cv2
    import numpy as np
    x, y = nominal[:2]
    left_pad = 16
    crop = image[y - 1:y + 23, x - left_pad:x + 26, :3]
    brightness = crop.min(axis=2)
    neutral = np.ptp(crop.astype('int16'), axis=2) < 46
    white = (brightness >= 145) & neutral
    _, labels, stats, _ = cv2.connectedComponentsWithStats(white.astype('uint8'), connectivity=4)
    glyphs = _badge_glyphs(stats)
    if glyphs is not None:
        return crop, labels, glyphs
    if not split_badge:
        return None
    # A dim anti-aliased bridge can connect a white digit to the larger badge rim.
    brighter = (brightness >= 165) & neutral
    _, split, split_stats, _ = cv2.connectedComponentsWithStats(brighter.astype('uint8'), connectivity=4)
    glyphs = _badge_glyphs(split_stats)
    if glyphs is None or len(glyphs) != 1 or glyphs[0][0] < left_pad:
        return None
    original = labels[split == glyphs[0][2]][0]
    left, top, _, height, _ = stats[original]
    if left >= left_pad or top != 0 or height != crop.shape[0]:
        return None
    return crop, split, glyphs


def _read_badge(context, image, field, result):
    import cv2
    import numpy as np
    name, _, roi, _ = _FIELDS[field]
    direct = _primitive(result, name)
    text = direct['text'] if direct and _inside(direct['box'], roi) else None
    parts = _badge_digits(image, roi)
    split = parts is None
    if split:
        if not isinstance(text, str) or direct['box'] != roi or re.fullmatch(r'[0-9]', text) is None:
            return None
        parts = _badge_digits(image, roi, split_badge=True)
        if parts is None:
            return None
    crop, labels, glyphs = parts
    if not split and isinstance(text, str) and re.fullmatch(_COUNT, text) and len(text) == len(glyphs):
        return int(text)
    # The small one-to-three glyph reference corroborates uncertain single digits.
    if not split and len(glyphs) == 1:
        word = _corroborated_badge(result, image, roi)
        if word is not None:
            return int(word['text'])
    raw = getattr(result, 'raw_detail', None)
    words = raw.get('all') if isinstance(raw, dict) else None
    if isinstance(words, list) and len(words) == 1:
        candidate = words[0].get('text', '')
        if isinstance(candidate, str) and re.search('[A-Za-z]', candidate):
            return None
    # Read both the isolated glyphs and the complete original colour crop. A
    # clipped suffix from the nominal 26px box cannot qualify the total.
    mask = np.where(np.isin(labels, [g[2] for g in glyphs]), 0, 255).astype('uint8')
    first, last = glyphs[0][0], glyphs[-1][1]
    bounds = np.s_[2:21, max(0, first - 2):last + 2]
    # Remove the empty space before narrow multi-digit badges from the mask OCR.
    mask_crop = mask[bounds] if len(glyphs) > 1 else mask
    sources = (cv2.cvtColor(mask_crop, cv2.COLOR_GRAY2BGR), crop[bounds])
    values = []
    node = _PREFIX + name
    for source in sources:
        scaled = cv2.resize(source, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        box = [0, 0, scaled.shape[1], scaled.shape[0]]
        word = _primitive(context.run_recognition(node, scaled, {node: dict(roi=box)}), name)
        if (word is None or word['box'] != box or not re.fullmatch(_COUNT, word['text'])
                or len(word['text']) != len(glyphs) or (split and word['text'] != text)):
            return None
        values.append(word['text'])
        if len(values) == 1 and _matches_badge_templates(crop, glyphs, word['text']):
            return int(word['text'])
    return int(values[0]) if values[0] == values[1] else None

def _matches_badge_templates(crop, glyphs, text):
    """Corroborate a full mask OCR read for narrow digits on the original colour frame."""
    if len(text) < 2 or any(char not in '123' for char in text):
        return False
    from .relics import map_small_counter
    for (left, right, _), char in zip(glyphs, text):
        roi = [left - 1, 0, right - left + 2, crop.shape[0]]
        if map_small_counter(crop, roi)['value'] != int(char):
            return False
    return True


def _coin_ink_layout(image, roi):
    """Locate the complete right-aligned amount, including its printed separators."""
    import numpy as np
    x, y, w, _ = roi
    # Exclude the rounded rim of the coin bar. Its baseline and right edge are
    # fixed across the sampled map areas; only the number's left edge moves.
    crop = image[y + 6:y + 25, x:x + w - 4, :3].astype('int16')
    ink = (crop.mean(axis=2) < 145) & (np.ptp(crop, axis=2) < 55)
    edges = np.diff(np.r_[False, ink.any(axis=0), False].astype('int8'))
    spans = list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))
    if not spans or spans[0][0] < 2 or not w - 11 <= spans[-1][1] <= w - 5:
        return None
    layout = ''
    for left, right in spans:
        rows = np.flatnonzero(ink[:, left:right].any(axis=1))
        height = rows[-1] - rows[0] + 1
        if 3 <= right - left <= 14 and 12 <= height <= 17 and rows[0] <= 4:
            layout += '#'
        elif 1 <= right - left <= 5 and height <= 6 and rows[0] >= 11:
            layout += ','
        else:
            return None
    if not re.fullmatch(r'(?:#{1,7}|#{1,3}(?:,#{3}){1,2})', layout):
        return None
    left, right = int(spans[0][0]), int(spans[-1][1])
    return [x + left - 2, y + 4, right - left + 4, 23], layout


def _tight_map_gold(context, image, node, roi):
    found = _coin_ink_layout(image, roi)
    if found is None:
        return None
    tight, layout = found
    word = _primitive(context.run_recognition(node, image, {node: dict(roi=tight)}), node)
    if word is None or not _inside(word['box'], tight):
        return None
    raw = word['text']
    if not isinstance(raw, str) or not re.fullmatch(_AMOUNT, raw):
        return None
    value = int(raw.replace(',', '').replace('.', ''))
    digits = re.sub(r'[0-9]', '#', raw.replace('.', ','))
    grouped = re.sub(r'[0-9]', '#', format(value, ',d'))
    return value if layout in (digits, grouped) else None


def _read_counter(context, image, field):
    name, anchor, roi, expr = _FIELDS[field]
    result = context.run_recognition(_PREFIX + anchor, image)
    if result is None or result.hit is not True:
        return None
    result = context.run_recognition(_PREFIX + name, image)
    if field != 'gold':
        return _read_badge(context, image, field, result)
    word = _primitive(result, name)
    if word is None:
        return _tight_map_gold(context, image, _PREFIX + name, roi)
    if not _inside(word['box'], roi):
        return None
    raw = word['text']
    if isinstance(raw, str) and re.fullmatch(expr, raw):
        return int(raw.replace(',', '').replace('.', ''))
    return None


def read_dialog_gold(context, image):
    """Read the alpha-coin HUD behind a reward dialog the caller has identified."""
    if getattr(image, 'shape', None) != (720, 1280, 3):
        return None
    return _read_counter(same_frame_context(context, image), image, 'gold')


def read_map_status(context, image):
    if image is None or image.shape != (720, 1280, 3):
        return {}
    context = same_frame_context(context, image)

    footer = context.run_recognition('LabyMapFooterBright', image)
    if footer is None or footer.hit is not True:
        return {}
    values = {}
    for field in _FIELDS:
        value = _read_counter(context, image, field)
        if value is not None:
            values[field] = value
    return values
