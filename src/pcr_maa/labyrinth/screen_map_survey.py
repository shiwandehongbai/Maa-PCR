"""Certify the visible columns of a 1280×720 CN maze map on one captured frame."""
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import cv2
import numpy as np

from ..frame_recognition import frame_pixel_sha256

# The CN master 202611131613 column layout lives in map_layout so the protocol
# autoplay shares one measured source of truth instead of a second table.
from .map_layout import (COLUMN_PITCH, LAYOUT_VERSION, PLATFORM_OFFSET,
                         REGION_COLUMNS as _REGION_COLUMNS, ROW_Y as _ROW_Y,
                         boss_platform_offset)

# labyrinth_map_bg_data (area_id, column). Only applicable after START and all
# intervening adjacent columns have been independently registered.
_ART = Path(__file__).resolve().parents[3] / 'assets/resource/image/labyrinth'
_BODY = {'normal': 'normal_battle', 'ex': 'ex_battle', 'link': 'link',
         'event': 'event', 'relic': 'relic', 'shop': 'shop'}
_END = {1: ('relic', 'area1_end'), 3: ('boss', 'area3_end'),
        4: ('shop', 'area4_end'), 5: ('boss', 'area5_end')}


@lru_cache(maxsize=64)
def _art(relative):
    path = _ART / relative
    if not path.is_file():
        return None
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


def _match(image, template, x, y, radius, minimum=.78, max_error=30):
    """Match texture and absolute colour in a small window at the measured point."""
    if template is None:
        return None
    h, w = template.shape[:2]
    left, top = x-radius, y-radius
    if left < 0 or top < 0 or x+w+radius > 1280 or y+h+radius > 720:
        return None
    patch = image[top:y+h+radius, left:x+w+radius]
    scores = cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    found = patch[dy:dy+h, dx:dx+w]
    if score < minimum or np.mean(cv2.absdiff(found, template)) > max_error:
        return None
    return left+dx, top+dy


def _has_deck(image, row, current):
    """Check both flanks of the platform below the glyph, also for clipped glyph crops."""
    x, y, w, _ = row['box']
    if row['id'] == current and row.get('kind') is None:
        front = _art('map_anchor/occupied_platform_front.png')
        return _match(image, front, x+7, y+132, 3) is not None
    if row.get('kind') == 'boss' and type(row.get('active')) is bool:
        state = 'active' if row['active'] else 'locked'
        return all(_match(image, _art('map_survey/boss_'+state+'_'+side+'.png'),
                          x+dx, y+68, 3) is not None
                   for side, dx in (('left', 12), ('right', w-38)))
    name = _BODY.get(row.get('kind'))
    if name is None or type(row.get('active')) is not bool:
        return False
    state = 'active' if row['active'] else 'inactive'
    body = _art(f'node/node_{name}_{state}.png')
    if body is None or body.shape[1] != w or body.shape[0] < 151:
        return False
    # Sides stay visible when an enemy label, actor or chest covers the middle.
    return all(_match(image, body[122:150, dx:dx+13], x+dx, y+122, 3) is not None
               for dx in (3, w-16))


def _gate(image, row, region, actor_template):
    if row.get('kind') not in (None, 'start'):
        return False
    x, y, _, _ = row['box']
    if region in (1, 2, 3):
        # These area-1 pillar faces were verified again at the entrances
        # to areas 2 and 3 with the camera both following and centred.
        left_pillar = _art('map_survey/area1_start_pillar_left.png')
        left = _match(image, left_pillar, x, y+78, 3,
                      minimum=.90, max_error=12)
        right = _match(image, _art('map_survey/area1_start_pillar_right.png'), x+108, y+22, 3,
                       minimum=.90, max_error=12)
        if (left is not None and right is not None and abs(right[0]-left[0]-108) <= 3
                and abs(right[1]-left[1]+56) <= 3):
            return True
        if right is not None and left_pillar is not None:
            # A wide actor can hide the right half of the near pillar. Its
            # bevelled cap, bright rim and the corner between the two faces
            # remain visible on the left, at a fixed offset from the far pillar.
            face = _match(image, left_pillar[5:25, 3:16], right[0]-105, right[1]+61, 1,
                          minimum=.98, max_error=4)
            if face is not None:
                return True
            # Labyrista's hair can cover the centre of the cap. Verify both
            # exposed outer edges, using one offset for their rigid shape.
            if actor_template == 'labyrista':
                rim = _match(image, left_pillar[5:14, 1:8], right[0]-107, right[1]+61, 1,
                             minimum=.995, max_error=2)
                if rim is not None and _match(image, left_pillar[21:31, 1:8], rim[0], rim[1]+16, 0,
                                              minimum=.995, max_error=2) is not None:
                    return True
    left = _match(image, _art('map_anchor/start_pillar_left.png'), x-3, y+79, 5,
                  minimum=.72)
    right = _match(image, _art('map_anchor/start_pillar_right.png'), x+105, y+22, 5,
                   minimum=.72)
    return (left is not None and right is not None and
            abs(right[0]-left[0]-108) <= 3 and abs(right[1]-left[1]+57) <= 3)


def _layouts(nodes):
    # The glyph top differs by at most 12 px between the regular-platform
    # crops (the shortest and clipped templates share their original top).
    heights = sorted(row['box'][1] + boss_platform_offset(row['active'])
                     if row.get('kind') == 'boss' else row['box'][1]+PLATFORM_OFFSET
                     for row in nodes)
    return [layout for layout in _ROW_Y if any(
        all(abs(measured-slot) <= 17 for measured, slot in zip(heights, slots))
        for slots in combinations(layout, len(heights)))]


def _background(image, name, cx, cy):
    template = _art(f'map_survey/{name}.png')
    # These samples are literal rendered world texture across the place where
    # the deck would cover it. A lack of node-template hits is insufficient.
    if template is None or np.max(np.std(template, axis=(0, 1))) < 5:
        return False
    return _match(image, template, cx-48, cy-15, 4, minimum=.95, max_error=10) is not None


def _single(image, region, row, start):
    kind = row.get('kind')
    if region in _END and kind == _END[region][0]:
        source = _END[region][1]
    elif region == 2 and row['id'] == start:
        source = 'area2_start'
    else:
        return None
    x, _, w, _ = row['box']
    cx = round(x+w/2)
    # A large boss sprite can cover the upper row. Positive background texture
    # at the lower slot alone contradicts every legal three-row layout.
    slots = ([('lower', _ROW_Y[2][2])] if kind == 'boss'
             else [('lower', _ROW_Y[2][2]), ('upper', _ROW_Y[2][0])])
    if all(_background(image, source+'_'+side, cx, y) for side, y in slots):
        return source
    return None


def _right_column_x(image, groups, group, current):
    if len(groups) < 2 or groups[-1] is not group:
        return None
    row = group[0]
    x, _, w, _ = row['box']
    center = round(x+w/2)
    for previous in groups[-2]:
        px, _, pw, _ = previous['box']
        pitch = center-round(px+pw/2)
        if COLUMN_PITCH-6 <= pitch <= COLUMN_PITCH+6 and _has_deck(image, previous, current):
            return center+pitch
    return None


def _columns(graph):
    rows, seen = [], set()
    if not isinstance(graph.get('nodes'), list):
        return []
    for row in graph['nodes']:
        if not isinstance(row, dict):
            return []
        box, index = row.get('box'), row.get('id')
        if (type(index) is not int or type(row.get('active')) is not bool
                or index in seen or not isinstance(box, (list, tuple))
                or len(box) != 4 or any(type(v) is not int for v in box)):
            return []
        x, y, w, h = box
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > 1280 or y+h > 720:
            return []
        seen.add(index)
        rows.append((x+w/2, y, row))
    if type(graph.get('current')) is not int or graph['current'] not in seen:
        return []
    columns = []
    for center, _, row in sorted(rows, key=lambda v: v[:2]):
        if not columns or center-columns[-1][0] > 50:
            columns.append((center, []))
        if center-columns[-1][0] > 12:
            return []
        columns[-1][1].append(row)
    return [sorted(group, key=lambda r: r['box'][1]) for _, group in columns]


def survey(image, graph):
    result = dict(start=None, end=None, columns=[], frame_sha256=None)
    if (not isinstance(graph, dict) or type(graph.get('region')) is not int
            or not 1 <= graph['region'] <= 5 or not isinstance(image, np.ndarray)
            or image.shape != (720, 1280, 3) or image.dtype != np.uint8):
        return result
    digest = frame_pixel_sha256(image)
    if digest != graph.get('frame_sha256'):
        return result
    region = graph['region']
    result.update(frame_sha256=digest, map_layout_version=LAYOUT_VERSION,
                  expected_columns=_REGION_COLUMNS[region-1])
    groups = _columns(graph)
    starts = [r['id'] for group in groups for r in group
              if _gate(image, r, region, graph.get('actor_template') if r['id'] == graph['current'] else None)
              and _has_deck(image, r, graph['current'])]
    if len(starts) == 1:
        result['start'] = starts[0]
    for group in groups:
        candidates = _layouts(group)
        if not candidates or not all(_has_deck(image, r, graph['current']) for r in group):
            continue
        complete = len(candidates) == 1 and len(candidates[0]) == len(group)
        if len(group) == 1 and candidates == [_ROW_Y[0], _ROW_Y[2]]:
            row = group[0]
            source = _single(image, region, row, result['start'])
            complete = source is not None
            if complete and region in _END and source == _END[region][1]:
                # The next column would have to be 350 px to the right. The
                # visible scenery must rule out at least one slot of *every*
                # legal layout (y=395 is shared by the 1- and 3-node layouts).
                next_x = _right_column_x(image, groups, group, graph['current'])
                if next_x is not None and all(
                        _background(image, source+'_beyond_'+name, next_x, y)
                        for name, y in (('one', _ROW_Y[0][0]), ('two', _ROW_Y[1][0]),
                                        ('four', _ROW_Y[3][0]))):
                    result['end'] = row['id']
        if complete:
            result['columns'].append([r['id'] for r in group])
    return result
