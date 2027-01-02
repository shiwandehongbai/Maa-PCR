"""Read held relic names on the inventory page opened from the current map."""

from functools import lru_cache
import json
import re

from maa.custom_recognition import CustomRecognition

from .. import native, ocr_texts
from ..frame_recognition import same_frame_context
from .batch import BatchStopped
from .game_session import _root
from .relic_recognition import CATALOG
from .relics import _inside
from .roster import _PAGE
from .scene import _primitive, runtime_resource


_NAME = 'LabyScreenHeldRelics'
_READ = _NAME + 'Read'
_OPEN = _NAME + 'Open'
_CLOSE = _NAME + 'Close'
_TEXT = _NAME + 'Words'
_FIRST_NAME = _NAME + 'FirstName'
_FIRST_NAME_ROI = (97, 169, 282, 28)
_ANCHOR = 'LabySceneTemplate_NODE_RELICS_STANDARD_0'
_TITLES = {'遗物', '持有遗物', '持有的遗物', '遗物一览', '遗物列表'}
_TITLE_ROI = (285, 20, 710, 170)
_CLOSE_ROI = (220, 473, 840, 232)
_BODY_ROI = (60, 120, 1160, 495)


@lru_cache(maxsize=1)
def _names():
    result = {}
    for item in json.loads(CATALOG.read_text(encoding='utf-8'))['relics']:
        name = item['name']
        result[name] = None if name in result else item['id']
    return result


def _words_in(words, roi):
    for word in words:
        if not isinstance(word, dict):
            continue
        text, box, score = (word.get(key) for key in ('text', 'box', 'score'))
        if (type(text) is str and type(score) in (int, float) and .90 <= score <= 1
                and _inside(box, roi)):
            yield ''.join(text.split()), list(box)


def _relic_tab_selected(image):
    if getattr(image, 'shape', None) != (720, 1280, 3):
        return False
    # The space left of each tab's lettering is a uniform fill in the
    # 1280x720 status window, clear of its text, gradient edges and divider.
    relic = image[105:122, 458:498].astype('int16')
    role = image[105:122, 102:142].astype('int16')
    blue, green, red = (relic[:, :, index] for index in range(3))
    active = (blue >= 165) & (blue - red >= 64) & (green - red >= 15)
    inactive = (role.min(axis=2) >= 188) & (role.max(axis=2) - role.min(axis=2) <= 39)
    return bool(active.mean() >= .90 and inactive.mean() >= .90)


def _card_name(text, box, words, names):
    if text in names:
        return text
    # The CN model reads this complete guild name as 联恋救济院 on both the
    # entry screen and its relic. Require the printed effect on this very card.
    if text != '联恋救济院誓约':
        return None
    from .screen_guild_entry import _GUILD_IDS, _NAMES
    guild = _GUILD_IDS.get(text[:-2])
    if guild is None:
        return None
    canonical = _NAMES[guild - 1] + '誓约'
    if type(names.get(canonical)) is not int:
        return None
    effects = [found for word, found in _words_in(words, _BODY_ROI)
               if word.replace('−', '-').replace('－', '-').replace('％', '%') == ocr_texts.plain('labyrinth.shop.price_discount_label')
               and 65 <= found[0] - box[0] <= 135 and 22 <= found[1] - box[1] <= 61]
    return canonical if len(effects) == 1 else None


def _panel(words, count, names, *, relic_tab_selected=False):
    if type(count) is not int or count <= 0 or type(words) is not list:
        return None
    titles = [box for text, box in _words_in(words, _TITLE_ROI) if text in _TITLES]
    closers = [box for text, box in _words_in(words, _CLOSE_ROI) if text == ocr_texts.plain('common.close')]
    # Both buttons can open tabs of the same "现在的状况" window. The tab
    # labels themselves are always present, even with the role tab selected.
    shared = {}
    for key in ('Title', 'RoleTab', 'RelicTab', 'Close'):
        roi, pattern = _PAGE[key]
        hits = [box for text, box in _words_in(words, roi)
                if re.fullmatch(pattern, text) is not None]
        if len(hits) == 1:
            shared[key] = hits[0]
    if len(shared) == 4:
        detail = dict(scene='inventory_relics', relic_count=count, close_box=shared['Close'],
                      relic_tab_selected=relic_tab_selected)
        if not relic_tab_selected:
            return detail
        titles, closers = [shared['RelicTab']], [shared['Close']]
    elif len(titles) != 1 or len(closers) != 1:
        return None
    else:
        detail = dict(scene='inventory_relics', relic_count=count, close_box=closers[0])
    seen = []
    for text, box in _words_in(words, _BODY_ROI):
        if box[1] <= titles[0][1] + titles[0][3] or box[1] + box[3] >= closers[0][1]:
            continue
        name = _card_name(text, box, words, names)
        if name is not None:
            seen.append(names[name])
    if (len(seen) == count and all(type(item) is int and item > 0 for item in seen)
            and len(set(seen)) == count):
        detail['owned_relic_ids'] = sorted(seen)
    return detail


def _origin(progress):
    for name in ('pending_action', 'last_action'):
        action = progress.get(name)
        if action is not None:
            if type(action) is dict and action.get('type') in ('inventory_relics_open', 'inventory_relics_close'):
                return action
            return {}
    return {}


class _Reader(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.expect = None

    def analyze(self, context, argv):
        if context.tasker.stopping or self.expect is None:
            return None
        image = argv.image
        count = self.expect['relic_count']
        if argv.node_name == _OPEN:
            from .partial_map import PartialMapFailure, _area
            from .screen_inventory_gold import read_map_status
            try:
                region, _, _ = _area(context.run_recognition('LabyAreaObserved', image))
            except (PartialMapFailure, BatchStopped):
                return None
            context = same_frame_context(context, image)
            if region != self.expect.get('region') or read_map_status(context, image).get('relic_count') != count:
                return None
            hit = _primitive(context.run_recognition(_ANCHOR, image), _ANCHOR)
            if hit:
                return self.AnalyzeResult(box=hit['box'], detail={'relic_count': count})
            return None
        context = same_frame_context(context, image)
        hit = context.run_recognition(_TEXT, image)
        if not hit or not hit.hit or not isinstance(hit.raw_detail, dict):
            return None
        words = hit.raw_detail.get('filtered')
        selected = _relic_tab_selected(image)
        panel = _panel(words, count, _names(), relic_tab_selected=selected)
        if panel is None:
            return None
        if count == 1 and panel.get('relic_tab_selected') and 'owned_relic_ids' not in panel:
            # The first relic card has a decorative flourish immediately to
            # the left of its name. Read just its name line on the same frame.
            item = context.run_recognition(_FIRST_NAME, image)
            if item and item.hit and isinstance(item.raw_detail, dict):
                detail = item.raw_detail.get('filtered')
                if isinstance(detail, list) and len(detail) == 1:
                    names = _names()
                    matches = [name for text, box in _words_in(detail, _FIRST_NAME_ROI)
                               if (name := _card_name(text, box, words, names)) is not None]
                    if len(matches) == 1:
                        # Full-frame detections can cover the same name, split
                        # it, or miss it. Other known names invalidate a single card.
                        others = [name for text, box in _words_in(words, _BODY_ROI)
                                  if (name := _card_name(text, box, words, names)) is not None and (name != matches[0] or
                                      not _inside(box, (85, 158, 301, 46)))]
                        uid = names[matches[0]]
                        if not others and type(uid) is int:
                            panel['owned_relic_ids'] = [uid]
        if argv.node_name == _CLOSE and any(panel.get(key) != self.expect.get(key)
                                             for key in ('owned_relic_ids', 'relic_tab_selected')):
            return None
        return self.AnalyzeResult(box=panel['close_box'], detail=panel)


def prepare(port):
    resource = runtime_resource(port.tasker)
    if getattr(resource, '_screen_held_relics', None) is None:
        from .area import area_pipeline
        nodes = area_pipeline()
        common = dict(roi=[0, 0, 1280, 720], next=[], timeout=1000, pre_delay=0, post_delay=0)
        nodes[_TEXT] = dict(common, recognition='OCR', expected='.+', threshold=.90,
                            action='DoNothing')
        nodes[_FIRST_NAME] = dict(nodes[_TEXT], roi=list(_FIRST_NAME_ROI), only_rec=True)
        for entry in (_READ, _OPEN, _CLOSE):
            nodes[entry] = dict(common, recognition='Custom', custom_recognition=_NAME,
                                action='DoNothing' if entry == _READ else 'Click', target=True)
            if entry != _READ:
                nodes[entry]['max_hit'] = 1
        reader = _Reader()
        if not resource.override_pipeline(nodes) or not resource.register_custom_recognition(_NAME, reader):
            raise BatchStopped('screen_relic_inventory_registration_failed')
        resource._screen_held_relics = reader
    return resource._screen_held_relics


def _run(port, entry, expect):
    reader = prepare(port)
    reader.expect = expect
    try:
        return native.run(port.tasker, entry, reset_hits=(entry,) if entry != _READ else ())
    finally:
        reader.expect = None


def observe(port, scene):
    if scene.kind not in ('unknown', 'inventory_relics', 'map'):
        return None
    origin = _origin(port.progress)
    count = origin.get('relic_count')
    if type(count) is not int or count <= 0:
        return None
    receipt = _run(port, _READ, origin)
    if receipt.get('native_ok'):
        return _root(receipt, _READ)['recognition']['best']['detail']
    return None


def choose(port, before, progress, decision):
    count = before.get('relic_count')
    if type(count) is not int or count <= 0:
        return None
    if before['scene'] == 'map':
        owned = before.get('owned_relic_ids', progress.get('owned_relic_ids'))
        if type(owned) is list and len(owned) == count:
            return None
        if type(before.get('region')) is int:
            return dict(type='inventory_relics_open', relic_count=count, region=before['region'])
    if before['scene'] == 'inventory_relics':
        origin = _origin(progress)
        if origin.get('type') == 'inventory_relics_open' and origin.get('relic_count') == count:
            action = dict(type='inventory_relics_close', relic_count=count, region=origin['region'],
                          inventory_complete='owned_relic_ids' in before)
            if 'relic_tab_selected' in before:
                action['relic_tab_selected'] = before['relic_tab_selected']
            if action['inventory_complete']:
                action['owned_relic_ids'] = list(before['owned_relic_ids'])
            return action
    return None


def dispatch(port, action, before):
    nodes = {'inventory_relics_open': _OPEN, 'inventory_relics_close': _CLOSE}
    entry = nodes[action['type']]
    receipt = _run(port, entry, action)
    if not receipt.get('native_ok') or _root(receipt, entry).get('action', {}).get('success') is not True:
        raise BatchStopped('screen_relic_inventory_input_unconfirmed')
    return receipt


def reconcile(action, before, after):
    count = action.get('relic_count')
    if type(count) is not int or count <= 0 or after.get('relic_count') != count:
        return False
    if action['type'] == 'inventory_relics_open':
        return (before['scene'] == 'map' and after['scene'] == 'inventory_relics'
                and after.get('relic_tab_selected') is not False)
    if action['type'] == 'inventory_relics_close':
        return (before['scene'] == 'inventory_relics' and after['scene'] == 'map'
                and type(action.get('region')) is int and after.get('region') == action['region'])
    return False
