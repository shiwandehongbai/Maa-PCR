"""Observe the occupied platform and its visibly illuminated outgoing bridges."""
from pathlib import Path
import re

import cv2
import numpy as np

from .. import ocr_texts
from ..frame_recognition import frame_pixel_sha256
from .area import area_pipeline, CURRENT_ROI, TOTAL_ROI, LABEL_ROI, _rows, _word
from .node_pixels import NodePixels
from .partial_map import PartialMapFailure, _area
from .batch import BatchStopped
from .visible_edges import _masks
from .screen_map_rails import boss_foot_occlusion, platform_center


_ART = Path(__file__).resolve().parents[3] / 'assets/resource/image/labyrinth/map_anchor'
_KINDS = {2: 'normal', 3: 'ex', 4: 'link', 5: 'event', 6: 'relic', 7: 'shop', 8: 'boss'}
_PREVIEW = 'LabyScreenRelicPreviewArea'
_PREVIEW_WORDS = {
    'LabyAreaLabel': (LABEL_ROI, ocr_texts.text('labyrinth.region_label')),
    'LabyMapMenu': ((1180, 55, 90, 55), ocr_texts.text('labyrinth.menu')),
    'LabyMapRetreatLabel': ((850, 620, 110, 65), ocr_texts.text('labyrinth.retreat')),
    'LabyMapReturnLabel': ((1100, 620, 110, 65), ocr_texts.text('labyrinth.return')),
}
_PREVIEW_PARTS = [*_PREVIEW_WORDS, 'LabyAreaCurrent', 'LabyAreaTotal', 'LabyMapFooterBright']
_PECORINE_STANDING = ((3,54,20,61,.90), (24,85,13,57,.85))
_PECORINE_EXTENDED = ((3,40,21,60,.93), (46,80,18,53,.93))


def _art(name):
    image = cv2.imdecode(np.frombuffer((_ART / name).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('screen_map_anchor_art_missing')
    return image


def _paired_pose_matches(patch, pose, head, body):
    """Both foreground fragments must agree on the whole pose origin."""
    height = patch.shape[0] - pose.shape[0] + 1
    width = patch.shape[1] - pose.shape[1] + 1

    def match(part):
        top, bottom, left, right, threshold = part
        scores = cv2.matchTemplate(patch, pose[top:bottom, left:right], cv2.TM_CCOEFF_NORMED)
        return scores[top:top+height, left:left+width] >= threshold

    return np.any(match(head) & match(body))


def _actor_matches(patch, pose, name, *, front_matched=False):
    scores = cv2.matchTemplate(patch, pose, cv2.TM_CCOEFF_NORMED)
    if cv2.minMaxLoc(scores)[1] >= .71:
        return True
    if name == 'pecorine' and front_matched:
        # A different map backdrop can lower the full-pose score despite a
        # clear leader above a matched platform face.
        return _paired_pose_matches(patch, pose, *_PECORINE_STANDING)
    if name == 'jun' and front_matched:
        # The cleared-node effect shows through the area beside Jun. The
        # helmet and upper armour still align above the same platform.
        return _paired_pose_matches(patch, pose, (9,37,26,54,.93), (39,55,30,54,.93))
    if name not in ('saren', 'labyrista'):
        return False
    # Both pose crops include background beside the hair. When the camera pans
    # over a cleared platform, compare the face and armour at the same offset.
    inner = np.s_[4:-6, 8:-11]
    face_and_armour = cv2.matchTemplate(patch[inner], pose[inner], cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(face_and_armour)[1] >= .80


def _occupied(image, actors, front, *, pecorine_sword_pose=None):
    # The illustrated actor and a separate front-face crop were measured together.
    # An active destination also glows but cannot prove the player is standing there.
    top = 79
    scores = cv2.matchTemplate(image[top:640], front, cv2.TM_CCOEFF_NORMED)
    candidates = []
    while True:
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .75:
            break
        scores[max(0, y-14):y+15, max(0, x-20):x+21] = -1
        y += top
        left, upper = x+35-8, y-116-12
        if left < 0 or upper < top or left+83 > 1280 or upper+109 > 640:
            continue
        patch = image[upper:upper+109, left:left+83]
        matched = [name for name, poses in actors.items() if any(
            _actor_matches(patch, pose, name, front_matched=True) for pose in poses)]
        # With the sword extended, the old hand crop moves. Verify the head
        # and armour of this pose instead, inside the same occupied platform.
        if (pecorine_sword_pose is not None and 'pecorine' in actors and 'pecorine' not in matched
                and _paired_pose_matches(patch, pecorine_sword_pose, *_PECORINE_EXTENDED)):
            matched.append('pecorine')
        if len(matched) > 1:
            return None
        if matched:
            # Normalized to the map-node artwork footprint used by NodePixels.
            candidates.append((matched[0], [x-7, y-132, 149, 166]))
            if len(candidates) > 1:
                return None
    return candidates[0] if len(candidates) == 1 else None


def _relic_fragment(sample, body, mask, box, threshold=.80):
    left, top, right, bottom = box
    region = np.s_[top:bottom, left:right]
    opaque = mask[region]
    observed = sample[region][opaque].astype(np.float32)
    expected = body[region][opaque].astype(np.float32)
    if not observed.size or np.mean(np.abs(observed - expected)) > 30:
        return False
    observed -= observed.mean(axis=0)
    expected -= expected.mean(axis=0)
    norm = np.linalg.norm(observed) * np.linalg.norm(expected)
    return norm > 0 and np.sum(observed * expected) >= threshold * norm


def _relic_occupied(image, actors, templates, *, pecorine_sword_pose=None):
    # The upper fragments are the relic's floating blue stones. The two low
    # fragments are opposite corners of its platform; the leader overlays the middle.
    body, mask = next(t[2:4] for t in templates if t[0] == 'node_relic_active.png')
    primary = body[147:169, 5:32]
    scores = cv2.matchTemplate(image[79:650], primary, cv2.TM_CCOEFF_NORMED)
    candidates = []
    while True:
        _, score, _, (px, py) = cv2.minMaxLoc(scores)
        if score < .88:
            break
        scores[max(0, py-8):py+9, max(0, px-8):px+9] = -1
        x, y = px-5, py+79-147
        if x < 0 or y < 70 or x+150 > 1280 or y+174 > 650:
            continue
        sample = image[y:y+174, x:x+150]
        corners = ((5,147,32,169), (115,146,143,172), (8,10,34,42))
        if not all(_relic_fragment(sample, body, mask, box) for box in corners):
            continue
        patch = image[y+9:y+118, x+34:x+117]
        matches = [name for name, poses in actors.items()
                   if any(_actor_matches(patch, pose, name) for pose in poses)]
        stone_visible = _relic_fragment(sample, body, mask, (111,16,139,64))
        # Pecorine can obscure the inner four pixels of the right stone.
        # Require tighter agreement at all four edges and a paired pose.
        if 'pecorine' in actors and (not stone_visible or 'pecorine' not in matches):
            visible = (*corners, (115,16,139,64))
            if all(_relic_fragment(sample, body, mask, box, .90) for box in visible):
                paired = (any(_paired_pose_matches(patch, pose, *_PECORINE_STANDING)
                              for pose in actors['pecorine'])
                          or (pecorine_sword_pose is not None
                              and _paired_pose_matches(patch, pecorine_sword_pose, *_PECORINE_EXTENDED)))
                if paired and 'pecorine' not in matches:
                    matches.append('pecorine')
                stone_visible = stone_visible or paired
        if not stone_visible:
            continue
        if len(matches) > 1:
            return None
        if matches:
            candidates.append((matches[0], [x, y+5, 149, 166]))
            if len(candidates) > 1:
                return None
    return candidates[0] if candidates else None


def _connected(mask, source, target, *, boss_y=None, occlusion=0):
    """An illuminated rail must cover the whole exposed gap between adjacent platforms."""
    sx, sy, sw, sh = source
    tx, ty, tw, th = target
    dx = tx + tw/2 - (sx + sw/2)
    if not 260 <= dx <= 450:
        return False
    xs = np.arange(sx+sw+2, tx-2-occlusion)
    if len(xs) < 85:
        return False
    t = (xs - (sx+sw/2)) / dx
    # Diagonals attach to the side of each oval platform. Extrapolating the
    # visible bridge to its centre shifts the intercept by up to 25 px.
    destinations = range(ty+102, ty+167, 3) if boss_y is None else range(boss_y-6, boss_y+7, 3)
    for dest_y in destinations:
        for start_y in range(sy+107, sy+158, 3):
            ys = np.rint(start_y + t*(dest_y-start_y)).astype(int)
            if ys.min() < 83 or ys.max() >= 637:
                continue
            hits = mask[ys[None,:] + np.arange(-3,4)[:,None], xs].sum(axis=0) >= 2
            if hits.mean() < .90 or hits[:12].sum() < 9 or hits[-12:].sum() < 9:
                continue
            positive = np.flatnonzero(np.r_[True,hits,True])
            if np.diff(positive).max() <= 10:
                return True
    return False


class ScreenMapAnchor:
    def __init__(self):
        self.actors = {
            'pecorine': (_art('actor_pecorine.png'),),
            'hiyori': (_art('actor_hiyori.png'), _art('actor_hiyori_area4.png')),
            'saren': (_art('actor_saren.png'),),
            'jun': (_art('actor_jun.png'),),
            'labyrista': (_art('actor_labyrista.png'),),
        }
        self.pecorine_sword_pose = _art('actor_pecorine_sword_extended.png')
        self.front = _art('occupied_platform_front.png')
        self.pixels = NodePixels()
        # NodePixels may recognise the same active glyph by its full body or
        # by the shipped top-only alias. Both use the same origin and width.
        full = {name: body.shape[:2] for name, _, body, *_ in self.pixels.templates}
        self.crop_pairs = set()
        for name, kind, cropped, *_ in self.pixels.templates:
            if name.endswith('_active_bottom.png'):
                height, width = full.get(name.replace('_bottom.png', '.png'), (0, 0))
                if width == cropped.shape[1] and 0 < cropped.shape[0] < height:
                    self.crop_pairs.add((_KINDS[kind], width, cropped.shape[0], height))

    def install(self, resource):
        pipeline = area_pipeline()
        pipeline[_PREVIEW] = dict(recognition='And', all_of=_PREVIEW_PARTS, action='DoNothing',
                                  next=[], timeout=1200, pre_delay=0, post_delay=0)
        if not resource.override_pipeline(pipeline):
            raise RuntimeError('screen_map_area_install_failed')
        return self

    def read_relic_preview_frame(self, context, image):
        if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.shape != (720, 1280, 3):
            return None
        result = context.run_recognition(_PREVIEW, image)
        if result is None or result.hit is not True:
            return None
        try:
            parts = _rows(result.raw_detail, _PREVIEW_PARTS, {_PREVIEW})
            if any(re.fullmatch(word, _word(parts[name], roi)) is None
                   for name, (roi, word) in _PREVIEW_WORDS.items()):
                return None
            current = _word(parts['LabyAreaCurrent'], CURRENT_ROI, strict_all=True)
            total = _word(parts['LabyAreaTotal'], TOTAL_ROI, strict_all=True)
        except BatchStopped:
            return None
        if current not in ('1','2','3','4','5') or total not in ('/1','/2','/3','/4','/5') or current > total[1]:
            return None
        title = context.run_recognition('LabyHomeTitle', image)
        if title is not None and title.hit:
            return None
        from .screen_inventory_gold import read_map_status
        status = read_map_status(context, image)
        if 'gold' in status or not {'unit_count', 'relic_count'} <= status.keys():
            return None
        occupied = _relic_occupied(image, self.actors, self.pixels.templates,
                                   pecorine_sword_pose=self.pecorine_sword_pose)
        if occupied is None:
            return None
        graph = self._graph(image, int(current), occupied, current_kind=6)
        graph.update(status, total_areas=int(total[1]))
        return self._details(image, graph)

    def read_frame(self, context, image, *, details=True):
        # Native And/OCR checks the stable map page and verifies the area number
        # on the exact frame that supplies the character, platforms and rail.
        try:
            region, total, _ = _area(context.run_recognition('LabyAreaObserved', image))
        except (PartialMapFailure, BatchStopped):
            return None
        frame = self.read_pixels(image, region)
        if frame is None:
            return None
        if total is not None:
            frame['total_areas'] = total
        if details:
            from .screen_inventory_gold import read_map_status
            frame.update(read_map_status(context, image))
            self._details(image, frame)
        return frame

    @staticmethod
    def _details(image, graph):
        from .screen_map_rails import observe_rails
        from .screen_map_survey import survey
        graph['survey'] = survey(image, graph)
        graph['rails'] = observe_rails(image, graph)
        return graph

    def read_pixels(self, image, region):
        if (not isinstance(image, np.ndarray) or image.shape != (720,1280,3)
                or image.dtype != np.uint8 or type(region) is not int or not 1 <= region <= 5):
            return None
        occupied = _occupied(image, self.actors, self.front, pecorine_sword_pose=self.pecorine_sword_pose)
        if occupied is None:
            return None
        return self._graph(image, region, occupied)

    def _graph(self, image, region, occupied, *, current_kind=None):
        actor_template, source = occupied
        detected = [n for col in self.pixels.collect(image) for n in col]
        for col in self.pixels.final_boss(image):
            for boss in col:
                detected.append(dict(boss,active=boss['template']=='boss_nameplate.png'))
        # A cleared platform can retain a partially visible underlying glyph.
        # Never emit it as a second node or use it as a target.
        def center(row):
            x,y,w,h = row['box']
            return x+w/2,y+h*.80
        current = dict(box=source,block_type=current_kind,active=current_kind is not None)
        cx,cy = center(current)
        rows = [n for n in detected if abs(center(n)[0]-cx)>50 or abs(center(n)[1]-cy)>55]
        rows.append(current)
        # Keep frame-local IDs independent of minor x-jitter within a column.
        columns = []
        for row in sorted(rows,key=center):
            if not columns or center(row)[0]-center(columns[-1][0])[0] > 90:
                columns.append([])
            columns[-1].append(row)
        rows = [r for c in columns for r in sorted(c,key=lambda n:center(n)[1])]
        nodes = [dict(id=i,box=list(r['box']),kind=_KINDS.get(r['block_type']),
                      active=bool(r['active'])) for i,r in enumerate(rows)]
        actor_id = next(i for i,r in enumerate(rows) if r is current)
        _, highlighted = _masks(image)
        edges = []
        for node in nodes:
            if not node['active']:
                continue
            boss_y = platform_center(node)[1] if node['kind'] == 'boss' else None
            if _connected(highlighted, source, node['box'], boss_y=boss_y,
                          occlusion=boss_foot_occlusion(image, node, source)):
                edges.append([actor_id, node['id']])
        return dict(region=region,current=actor_id,nodes=nodes,edges=edges,actor_template=actor_template,
                    frame_sha256=frame_pixel_sha256(image))
