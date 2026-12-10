"""Inspect the exposed span between visible platforms on the same 720p map frame."""
import cv2
import numpy as np

from ..frame_recognition import frame_pixel_sha256
from .map_layout import (BOSS_PLATFORM_SIZE, BOSS_PLATFORM_SIZE_INACTIVE,
                         PLATFORM_OFFSET, boss_platform_offset)
from .visible_edges import _masks


def _count(mask, height):
    return cv2.boxFilter(mask.astype(np.uint8), cv2.CV_16U, (1, height),
                         normalize=False, borderType=cv2.BORDER_CONSTANT)


def _rail_pixels(image):
    # Grey rails have a light neutral body and dark violet outlines on both
    # sides. The brighter walkable rails have white bodies and purple outlines.
    b, g, r = (c.astype(np.int16) for c in cv2.split(image))
    neutral, lit = _masks(image)
    grey = neutral & (b-g >= -2) & (b-g <= 45) & (abs(r-g) <= 19)
    rim = (b >= 82) & (b <= 173) & (g >= 17) & (g <= 91) & (b-g >= 36)
    bright_rim = (b >= 140) & (b-g >= 30) & (b-r >= 25)
    def ribbon(body, border):
        inner = _count(body, 15) >= 2
        outline = _count(border, 11) >= 2
        pixels = np.zeros_like(inner)
        pixels[7:-7] = inner[7:-7] & outline[:-14] & outline[14:]
        # The slanted stripe on the bridge sprite shifts the apparent rail
        # centre by several pixels while leaving its two outlines continuous.
        return cv2.dilate(pixels.astype(np.uint8), np.ones((5, 1), np.uint8)) != 0
    return ribbon(grey, rim), ribbon(lit, bright_rim)


def platform_center(node):
    x, y, w, _ = node['box']
    if node.get('kind') == 'boss':
        # final_boss expands a 首领 nameplate, whereas ordinary boxes include
        # the whole map icon above the bridge. Both offsets land on the deck.
        return x+w/2, y + boss_platform_offset(node['active'])
    return x+w/2, y+PLATFORM_OFFSET


def _foreground_on_horizontal_bridge(image, node, source):
    """Measure a boss foreground that overlaps the rail but leaves its lower rim visible."""
    if source is None:
        return 0
    box = source['box'] if isinstance(source, dict) else source
    x, y, _, _ = node['box']
    cy = y + boss_platform_offset(True)
    if abs(box[1] + PLATFORM_OFFSET - cy) > 8 or x < 90 or cy < 18 or x+5 > 1280 or cy+11 > 720:
        return 0
    # Detect where the purple foreground grows into the platform. The leading
    # edge is measured on this frame, independently of which boss is present.
    x0 = x-90
    b, g, r = np.moveaxis(image[cy-8:cy+10, x0:x+5].astype(np.int16), 2, 0)
    fill = (r >= 100) & (b >= 105) & (np.minimum(r, b)-g >= 36) & (abs(r-b) <= 72)
    gaps = np.flatnonzero(fill.sum(axis=0) < 2)
    if not len(gaps):
        return 0
    start = int(gaps[-1]) + 1
    covered = x - (x0 + start)
    # Keep a majority of the actual gap exposed for the independent bright
    # bridge check. The sprite's foreground must reach inside the platform.
    gap_width = x - (box[0] + box[2])
    if not 24 <= covered <= 78 or covered > gap_width*.45 or gap_width-covered < 90:
        return 0
    rows = np.arange(-8, 10)[:, None]
    depth = np.where(fill[:, start:], rows, -9).max(axis=0)
    # A rounded edge descends towards the platform. Check its dark outline,
    # as well as the thin blue side of the rail directly underneath it.
    if (np.median(depth[:12]) > 0 or np.median(depth[-16:]) < 5
            or np.mean(np.diff(depth) >= -1) < .90):
        return 0
    rim = (r >= 70) & (r <= 155) & (g <= 78) & (b-r >= -5) & (b-r <= 78) & (r-g >= 40)
    on_edge = rim[:, start:] & (rows >= depth-2) & (rows <= depth)
    if on_edge.any(axis=0).mean() < .85:
        return 0
    b, g, r = np.moveaxis(image[cy+3:cy+11, x0+start-7:x-15].astype(np.int16), 2, 0)
    blue = (b >= 215) & (b-r >= 50) & (b-g >= 62) & (r >= 89) & (g >= 72) & (r > g+12)
    return covered if (blue.sum(axis=0) >= 2).all() else 0


def boss_foot_occlusion(image, node, source=None):
    if node.get('kind') != 'boss' or node.get('active') is not True:
        return 0
    x, y, w, h = node['box']
    if (w, h) != BOSS_PLATFORM_SIZE:
        return 0
    from .screen_map_survey import _art, _match
    if source is not None:
        box = source['box'] if isinstance(source, dict) else source
        gap = x - (box[0] + box[2])
        if abs(box[1] + PLATFORM_OFFSET - platform_center(node)[1]) <= 8:
            # The green dragon's moving jaw covers the light ribbon before
            # its claw. Match the jaw above the ribbon, then verify the full
            # exposed span with the same bridge checks used on other bosses.
            for pose in ('boss_green_dragon_jaw.png', 'boss_green_dragon_jaw_open.png'):
                jaw = _art('map_anchor/' + pose)
                found = _match(image, jaw, x-78, y-12, 4, minimum=.92, max_error=10)
                if found is not None:
                    covered = x - found[0]
                    if covered * 2 < gap and gap - covered >= 90:
                        return covered
    # On both dragon captures the left claw covers the final 27 pixels of
    # the otherwise visible ribbon. That exception requires the same sprite
    # detail at the measured position relative to this specific nameplate.
    foot = _art('map_anchor/boss_dragon_left_foot.png')
    found = _match(image, foot, x-27, y+18, 0, minimum=.88, max_error=9)
    return 27 if found is not None else _foreground_on_horizontal_bridge(image, node, source)


def _profile(mask, source, target, xs):
    sx, sy = platform_center(source)
    tx, ty = platform_center(target)
    t = (xs-sx) / (tx-sx)
    # The visible diagonals join different parts of the oval platform rim.
    # Their intersections projected to the centre vary with slope and artwork.
    delta = np.arange(-34, 35, 5)
    starts = (sy+delta[:, None, None]) * (1-t)
    ends = (ty+delta[None, :, None]) * t
    ys = np.rint(starts+ends).astype(int)
    if ys.min() < 81 or ys.max() >= 635:
        return None
    hits = mask[ys, xs].reshape(-1, len(xs))
    # Test each span in thirds. A missing half or obscured tip cannot establish
    # a connection, even on a frame with other correctly recognised bridges.
    thirds = np.stack([part.mean(axis=1) for part in np.array_split(hits, 3, axis=1)])
    coverage = hits.mean(axis=1)
    qualified = ((coverage >= .94) & (thirds.min(axis=0) >= .9)
                 & (hits[:, :10].sum(axis=1) >= 8) & (hits[:, -10:].sum(axis=1) >= 8))
    for index in np.flatnonzero(qualified):
        positive = np.flatnonzero(np.r_[True, hits[index], True])
        if np.diff(positive).max() <= 8:
            return 'connected'
    # Absence needs clear space throughout the expected corridor. A surviving
    # rail stub at either end, or a convincing middle fragment, stays unknown.
    if coverage.max() < .32 and thirds.max() < .52:
        return 'clear'
    return 'unknown'


def _background_exposed(image, source, target, xs):
    sx, sy = platform_center(source)
    tx, ty = platform_center(target)
    y = np.rint(sy+(ty-sy)*(xs-sx)/(tx-sx)).astype(int)
    # A flat panel or a wiped/black strip may hide a rail. A negative needs
    # observable, varying background along the candidate itself, not just a
    # correctly recognised bridge somewhere on the same screen.
    if y.min() < 104 or y.max() > 605:
        return False
    for part in np.array_split(np.arange(len(xs)), 3):
        crop = image[y[part][None, :] + np.arange(-18, 19)[:, None], xs[part]]
        light = crop.max(axis=2)
        if ((light > 32) & (light < 246)).mean() < .57:
            return False
        flat = crop.reshape(-1, 3)
        if not np.any(np.percentile(flat, 88, axis=0)-np.percentile(flat, 12, axis=0) >= 12):
            return False
    return True


def _clipped_start_span(graph, nodes, clipped):
    """Isolate the entrance span when a stray lower-HUD glyph crosses it."""
    survey = graph.get('survey')
    current = graph.get('current')
    if (graph.get('region') != 2 or not isinstance(survey, dict) or type(current) is not int
            or type(survey.get('start')) is not int or survey['start'] != current
            or survey.get('frame_sha256') != graph['frame_sha256']):
        return None
    columns = survey.get('columns')
    edges = graph.get('edges')
    if (not isinstance(columns, list) or len(columns) < 2 or columns[0] != [current]
            or not isinstance(columns[1], list) or not columns[1]
            or any(type(dest) is not int for dest in columns[1])
            or len(set(columns[1])) != len(columns[1]) or not isinstance(edges, list)
            or len(edges) != len(columns[1]) or any([current, dest] not in edges for dest in columns[1])):
        return None
    by_id = {node['id']: node for node in nodes}
    source = by_id.get(current)
    targets = [by_id.get(dest) for dest in columns[1]]
    if (source is None or source.get('active') is not False or source.get('kind') not in (None, 'start')
            or any(not target or target.get('active') is not True for target in targets)):
        return None
    sx, _ = platform_center(source)
    tx = min(platform_center(target)[0] for target in targets)
    if any(node.get('active') is not False or not sx < platform_center(node)[0] < tx
           for node in clipped):
        return None
    return [source, *targets]


def observe_rails(image, graph):
    """Return positive, negative and unknown *pair* evidence, with frame-local IDs.

    A result says nothing about undiscovered platforms or the extent of a region.
    An unrecognized colour scheme cannot establish absence. A negative requires
    another completely observed grey bridge in the same inter-column span.
    """
    if (not isinstance(image, np.ndarray) or image.shape != (720, 1280, 3)
            or image.dtype != np.uint8 or not isinstance(graph, dict)):
        return {'pairs': []}
    digest = frame_pixel_sha256(image)
    if digest != graph.get('frame_sha256'):
        return {'pairs': []}
    nodes = graph.get('nodes')
    if not isinstance(nodes, list) or not nodes:
        return {'pairs': []}
    ids = set()
    clipped = []
    for node in nodes:
        if (not isinstance(node, dict) or type(node.get('id')) is not int or node['id'] in ids
                or not isinstance(node.get('box'), (list, tuple)) or len(node['box']) != 4
                or any(type(v) is not int for v in node['box'])):
            return {'pairs': []}
        x, y, w, h = node['box']
        if x < 0 or y < 70 or w < 1 or h < 1 or x+w > 1280 or y+h > 720:
            return {'pairs': []}
        if y+h > 650:
            clipped.append(node)
        if node.get('kind') == 'boss' and not (
                (node.get('active') is True and (w, h) == BOSS_PLATFORM_SIZE) or
                (node.get('active') is False and (w, h) == BOSS_PLATFORM_SIZE_INACTIVE)):
            return {'pairs': []}
        ids.add(node['id'])
    if clipped:
        nodes = _clipped_start_span(graph, nodes, clipped)
        if not nodes:
            return {'pairs': []}
    columns = []
    for node in sorted(nodes, key=platform_center):
        if not columns or platform_center(node)[0] - platform_center(columns[-1][0])[0] > 90:
            columns.append([])
        columns[-1].append(node)
    grey, bright = _rail_pixels(image)
    result = []
    for left, right in zip(columns, columns[1:]):
        if not 260 <= platform_center(right[0])[0] - platform_center(left[0])[0] <= 450:
            continue
        # The focus halo around available platforms covers their outer rim.
        # Continue to require evidence across the entire *exposed* section.
        x0 = max(n['box'][0]+n['box'][2] for n in left) + 17
        x1 = min(n['box'][0] for n in right) - 17
        if x0 < 0 or x1 > 1279 or x1 - x0 < 85:
            continue
        xs = np.arange(x0, x1+1)
        span = []
        for a in left:
            for b in right:
                occlusion = boss_foot_occlusion(image, b, a)
                end = b['box'][0] - occlusion - 2
                exposed = xs[xs < end] if occlusion else xs
                normal = _profile(grey, a, b, exposed)
                lit = _profile(bright, a, b, exposed)
                if normal == 'connected' or lit == 'connected':
                    evidence = 'grey_ribbon' if normal == 'connected' else 'bright_ribbon'
                elif not occlusion and normal == lit == 'clear' and _background_exposed(image, a, b, xs):
                    evidence = 'clear_corridor'
                else:
                    evidence = 'ambiguous_corridor'
                span.append(dict(source=a['id'], target=b['id'], evidence=evidence))
        calibrated = any(pair['evidence'] == 'grey_ribbon' for pair in span)
        for pair in span:
            evidence = pair['evidence']
            pair['state'] = ('connected' if evidence.endswith('_ribbon') else
                             'disconnected' if calibrated and evidence == 'clear_corridor' else 'unknown')
        result.extend(span)
    if clipped and (len(result) != len(nodes)-1 or any(pair['evidence'] != 'bright_ribbon' for pair in result)):
        return {'pairs': []}
    return {'frame_sha256': digest, 'pairs': result}
