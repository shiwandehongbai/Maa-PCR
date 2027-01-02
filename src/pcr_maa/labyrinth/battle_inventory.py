"""Bounded, journalled visit to the current map's held relics.

Only an independently verified complete inventory may supply model features.
This adapter never edits the run's reward ledger or the map cursor.
"""
import re
from time import monotonic

import cv2
from maa.custom_recognition import CustomRecognition

from .. import native
from ..frame_recognition import frame_pixel_sha256, same_frame_context
from . import score_assets
from .area import _inside, area_pipeline
from .batch import BatchStopped
from .battle_relics import IncompleteRelics, MAX_PAGES, RelicScan
from .partial_map import PartialMapFailure, _area
from .readback import single_task_node
from .relic_recognition import load_catalog
from .roster import _PAGE, roster_pipeline
from .scene import _primitive, runtime_resource
from .inventory_view import status_tab_selected
from .inventory_view import RELIC_TAB_ANCHOR as _ANCHOR


_NAME = 'LabyModelRelics'
_MAP, _OPEN, _PANEL, _SCROLL, _CLOSE = (_NAME + n for n in ('Map', 'Open', 'Read', 'Scroll', 'Close'))
_INPUTS = {_OPEN: 'model_relic_open', _SCROLL: 'model_relic_scroll', _CLOSE: 'model_relic_close'}
_LABELS = ('Title', 'RoleTab', 'RelicTab', 'Close')


def _nodes():
    nodes = area_pipeline()
    roster = roster_pipeline()
    nodes.update({_NAME + 'Label' + key: roster['LabyRoster' + key] for key in _LABELS})
    common = dict(recognition='Custom', custom_recognition=_NAME, next=[], timeout=2500,
                  rate_limit=200, pre_delay=0, post_delay=0)
    for entry in (_MAP, _PANEL):
        nodes[entry] = dict(common, action='DoNothing')
    for entry in (_OPEN, _CLOSE):
        nodes[entry] = dict(common, action='Click', target=True, max_hit=1)
    # One row, within the text column and away from each card's info button.
    nodes[_SCROLL] = dict(common, action='Swipe', begin=[676, 502, 1, 1], end=[676, 322, 1, 1],
                          duration=450, end_hold=220, max_hit=1)
    return nodes


def _center(hit):
    x, y, w, h = hit['box']
    return [x + w // 2, y + h // 2, 1, 1]


def _still(a, b):
    # Include the scrollbar and the fixed header. Exclude animated map pixels
    # outside the status window and the glow on the close button.
    diff = cv2.absdiff(a[96:577, 66:1224], b[96:577, 66:1224])
    return diff.mean() < 1 and (diff > 36).mean() < .006


class _Reader(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.request = self.frame = self.reference = None

    def _stable(self, image, previous):
        # Two distinct Maa captures at the node's polling interval. A swipe
        # can ACK while the client still shows the old page for several frames.
        if self.reference is None or not _still(self.reference, image):
            self.reference = image.copy()
            self.since = monotonic()
            return False
        if previous is not None and _still(previous, image) and monotonic() - self.since < .8:
            return False
        return True

    def analyze(self, context, argv):
        if not self.request or context.tasker.stopping:
            return None
        entry, area, count, previous = self.request
        image = argv.image
        if entry != argv.node_name or image.shape != (720, 1280, 3):
            return None
        if entry in (_MAP, _OPEN):
            try:
                region, _, _ = _area(context.run_recognition('LabyAreaObserved', image))
            except (PartialMapFailure, BatchStopped):
                return None
            ctx = same_frame_context(context, image)
            if region != area or score_assets.read_status(ctx, image).get('relic_count') != count:
                return None
            hit = _primitive(ctx.run_recognition(_ANCHOR, image), _ANCHOR)
            if not hit or context.tasker.stopping:
                return None
            return self.AnalyzeResult(_center(hit), dict(area=area, relic_count=count))
        if entry not in (_PANEL, _CLOSE, _SCROLL):
            return None
        selected = status_tab_selected(image, 'relics')
        if not selected and not status_tab_selected(image, 'roles'):
            self.reference = None
            return None
        if entry == _PANEL and not self._stable(image, previous):
            return None
        if entry in (_CLOSE, _SCROLL):
            if previous is None or status_tab_selected(previous, 'relics') != selected:
                return None
            if entry == _SCROLL and (not selected or not _still(previous, image)):
                return None
        ctx = same_frame_context(context, image)
        labels = {}
        for key in _LABELS:
            name = _NAME + 'Label' + key
            hit = _primitive(ctx.run_recognition(name, image), name)
            roi, pattern = _PAGE[key]
            if (not hit or type(hit['text']) is not str or re.fullmatch(pattern, hit['text']) is None
                    or hit['score'] < .85
                    or not _inside(hit['box'], roi) or context.tasker.stopping):
                return None
            labels[key] = hit
        if entry == _PANEL:
            self.frame = image.copy()
        return self.AnalyzeResult(_center(labels['Close']),
                                  dict(relic_tab=selected, pixels=frame_pixel_sha256(image)))


def _prepare(tasker):
    resource = runtime_resource(tasker)
    reader = getattr(resource, '_labyrinth_model_relics', None)
    if reader is None:
        if not score_assets.install(resource) or not resource.get_node_data(_ANCHOR):
            return None
        # A partially installed custom node must not be registered again on
        # this resource. Only a successful registration enables dispatch.
        resource._labyrinth_model_relics = False
        reader = _Reader()
        if not resource.override_pipeline(_nodes()) or not resource.register_custom_recognition(_NAME, reader):
            return None
        resource._labyrinth_model_relics = reader
    return reader


def _miss(error, entry):
    """Only a confirmed recognition miss before any action permits recovery."""
    if error.args != ('native_input_not_sent',) or not isinstance(error.__cause__, native.NativeInputNotSent):
        return False
    receipt = error.__cause__.receipt
    proof = receipt.get('native_evidence', {})
    return (receipt.get('input_execution') == 'not_sent' and proof.get('entry') == entry
            and proof.get('source') == 'native_task_events' and proof.get('complete') is True
            and receipt.get('tasker_inited') is True and isinstance(receipt.get('nodes'), list)
            and all(node.get('action') is None for node in receipt['nodes'])
            and type(receipt.get('task_id')) is int and receipt['task_id'] > 0
            and type(proof.get('task_id')) is int and proof['task_id'] == receipt['task_id']
            and proof.get('started') is True
            and proof.get('finished') is True and proof.get('recognition_failed') is True
            and proof.get('action_started') is False)


def read_relics(actions, route, current, models, *, expected_count, check_owner):
    """Return card IDs in display order. An unknown input or return is fatal."""
    if (route.source != 'protocol' or not any(n is current for n in route.nodes)
            or type(expected_count) is not int or not 1 <= expected_count <= 32):
        return None
    check_owner()
    scan = RelicScan(models, expected_count)
    try:
        load_catalog()  # Check before opening the dialog.
    except BatchStopped as error:
        if error.args != ('relic_resource_changed',):
            raise
        return None
    reader = _prepare(actions.tasker)
    if not reader:
        return None
    batch = actions.batch
    fields = dict(enter_id=route.enter_id, block_id=current.block_id, area=current.area,
                  relic_count=expected_count)
    previous = None

    def run(entry):
        check_owner()
        if reader.request is not None:
            raise BatchStopped('model_inventory_busy')
        reader.request = (entry, current.area, expected_count, previous)
        try:
            sending = entry in _INPUTS
            receipt = native.run(actions.tasker, entry, reset_hits=(entry,) if sending else (),
                                 require_input=sending)
            return receipt, reader.frame
        finally:
            reader.request = reader.frame = reader.reference = None

    def send(entry):
        check_owner()

        def dispatch(oid):
            receipt, _ = run(entry)
            node = single_task_node(receipt, entry)
            ack = node.get('action') if node else None
            if type(ack) is not dict or ack.get('name') != entry or ack.get('success') is not True:
                raise BatchStopped('model_inventory_input_unknown')
            return actions.stamp(source='maa', operation_id=oid, **fields, native=receipt,
                                 input_native=receipt, input_action_verified=True)
        try:
            return batch.transaction(_INPUTS[entry], fields, dispatch)['operation_id']
        except BatchStopped as error:
            if entry == _CLOSE or not _miss(error, entry):
                raise
            check_owner()
            return None

    def observe(entry, oid):
        receipt, frame = run(entry)
        check_owner()
        node = single_task_node(receipt, entry)
        raw = node.get('recognition') if node else None
        best = raw.get('best') if type(raw) is dict else None
        detail = best.get('detail') if type(best) is dict else None
        if entry == _PANEL:
            if (frame is None or type(detail) is not dict or detail.get('pixels') != frame_pixel_sha256(frame)
                    or detail.get('relic_tab') is not status_tab_selected(frame, 'relics')):
                raise BatchStopped('model_inventory_panel_unknown')
        elif detail != dict(area=current.area, relic_count=expected_count):
            if oid is None:
                return False
            raise BatchStopped('model_inventory_return_unknown')
        batch.observation(actions.stamp(source='maa', **fields, native=receipt, operation_id=oid,
                                        model_inventory_page='map' if entry == _MAP else 'status'),
                          _trace=False, **fields)
        return frame if entry == _PANEL else True

    if not observe(_MAP, None):
        return None
    opened = send(_OPEN)
    if opened is None:
        return None
    previous = observe(_PANEL, opened)
    for i in range(MAX_PAGES):
        try:
            scan.append(previous)
        except IncompleteRelics:
            # A positively identified status window can still be closed.
            break
        if scan.complete or i + 1 == MAX_PAGES:
            break
        scrolled = send(_SCROLL)
        previous = observe(_PANEL, scrolled)
        if scrolled is None:
            break  # Re-read the owned window for close only. Never retry a swipe.
    observe(_MAP, send(_CLOSE))
    return scan.result()
