"""Fixed-slot labyrinth target positioning on real 1280x720 frames; no device."""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.labyrinth import autoplay, direct_positioning, map_layout, screen_map_survey, scene
from pcr_maa.labyrinth.autoplay import MaaNodeNavigator, NodePixels
from pcr_maa.labyrinth.routes import Node, Route
from pcr_maa.labyrinth.scene import MaaSceneRuntime
from pcr_maa.replay import SavedImages
from test_labyrinth_character_port import offline
from test_labyrinth_node_pixels import map_route
from test_labyrinth_recognition_perf_r50 import SceneContext
from types import SimpleNamespace as NS


DATA = Path(__file__).with_name('data')


def frame(name):
    image = cv2.imdecode(np.frombuffer((DATA / name).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == (720, 1280, 3)
    return image


def two_node_same_type_replay():
    """Reviewer replay frame: an upper dark and a lower bright normal battle.

    The committed EX frame's next column is cleared and the upper inactive and
    lower active normal-battle bodies are pasted into the measured two-node
    slots (platform y 295/495 -> box top 161/361). Both protocol nodes are type
    2, so only the protocol column could prove which row matched.
    """
    source = frame('labyrinth-map-ex-20261022-target.png')
    image = source.copy()
    image[60:640, 540:740] = image[60:640, 540:740].mean(axis=(0, 1)).astype(np.uint8)
    image[161:161 + 168, 565:565 + 144] = source[86:86 + 168, 565:565 + 144]
    image[361:361 + 187, 564:564 + 150] = source[433:433 + 187, 564:564 + 150]
    return image


def node(block_id, area, column, row, kind, next_ids=()):
    return Node(block_id, area, column, row, kind, tuple(next_ids))


def route(current, target, column):
    return Route(7, (current, target), (current, *column), 'protocol')


def click_point(box):
    x, y, w, h = box
    return x+w//2, y+min(h-1, int(h*.32+.5))


@pytest.fixture(scope='module')
def pixels():
    return NodePixels()


@pytest.fixture(scope='module')
def full_scan(pixels):
    """Cached collect() per frame: the independent evidence a slot must repeat."""
    cache = {}

    def nodes(name):
        if name not in cache:
            cache[name] = [node for column in pixels.collect(frame(name)) for node in column]
        return cache[name]

    return nodes


class _SlotPixels:
    """Minimal pixel API: a fixed-slot candidate or None; ``collect`` is separate."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def verify_slot(self, image, kind, left, top, margin):
        self.calls.append((left, top))
        return self.result(kind, left, top) if callable(self.result) else None


# (label, frame, current, target, column nodes, expected box)
SLOTS = [
    ('ex-middle-active', 'labyrinth-map-ex-20261022-target.png',
     (20401, 2, 4, 1, 7, (20503, 20502, 20501)), (20502, 2, 5, 2, 3),
     [(20503, 2, 5, 3, 2), (20502, 2, 5, 2, 3), (20501, 2, 5, 1, 2)], [566, 260, 149, 167]),
    ('ex-bottom-active', 'labyrinth-map-ex-20261022-target.png',
     (20401, 2, 4, 1, 7, (20503, 20502, 20501)), (20501, 2, 5, 1, 2),
     [(20503, 2, 5, 3, 2), (20502, 2, 5, 2, 3), (20501, 2, 5, 1, 2)], [564, 433, 150, 187]),
    ('two-node-shop', 'labyrinth-map-2node-area2-20261126.png',
     (30401, 2, 3, 1, 2, (30502, 30501)), (30502, 2, 4, 2, 7),
     [(30502, 2, 4, 2, 7), (30501, 2, 4, 1, 6)], [567, 154, 147, 172]),
    ('two-node-relic', 'labyrinth-map-2node-area2-20261126.png',
     (30401, 2, 3, 1, 2, (30502, 30501)), (30501, 2, 4, 1, 6),
     [(30502, 2, 4, 2, 7), (30501, 2, 4, 1, 6)], [565, 357, 150, 174]),
    ('two-node-link', 'labyrinth-map-2node-area4-20261126.png',
     (40401, 4, 6, 1, 2, (40702, 40701)), (40702, 4, 7, 2, 4),
     [(40702, 4, 7, 2, 4), (40701, 4, 7, 1, 6)], [566, 153, 148, 172]),
    ('two-node-relic-four', 'labyrinth-map-2node-area4-20261126.png',
     (40401, 4, 6, 1, 2, (40702, 40701)), (40701, 4, 7, 1, 6),
     [(40702, 4, 7, 2, 4), (40701, 4, 7, 1, 6)], [565, 357, 150, 174]),
    ('one-node-shop-start', 'labyrinth-map-portal-20261102.png',
     (50101, 4, 1, 1, 1, (50201,)), (50201, 4, 2, 1, 7),
     [(50201, 4, 2, 1, 7)], [567, 254, 147, 172]),
    ('one-node-shop-end', 'labyrinth-map-area4-end-20261126.png',
     (50601, 4, 7, 1, 6, (50801,)), (50801, 4, 8, 1, 7),
     [(50801, 4, 8, 1, 7)], [567, 254, 147, 172]),
    ('three-node-top', 'labyrinth-map-area3-start-20261126.png',
     (60101, 3, 1, 1, 1, (60203, 60202, 60201)), (60203, 3, 2, 3, 2),
     [(60203, 3, 2, 3, 2), (60202, 3, 2, 2, 2), (60201, 3, 2, 1, 2)], [564, 83, 150, 146]),
    ('three-node-middle', 'labyrinth-map-area3-start-20261126.png',
     (60101, 3, 1, 1, 1, (60203, 60202, 60201)), (60202, 3, 2, 2, 2),
     [(60203, 3, 2, 3, 2), (60202, 3, 2, 2, 2), (60201, 3, 2, 1, 2)], [564, 258, 150, 146]),
    ('three-node-bottom', 'labyrinth-map-area3-start-20261126.png',
     (60101, 3, 1, 1, 1, (60203, 60202, 60201)), (60201, 3, 2, 1, 2),
     [(60203, 3, 2, 3, 2), (60202, 3, 2, 2, 2), (60201, 3, 2, 1, 2)], [564, 433, 150, 187]),
    ('three-node-ex-bottom', 'labyrinth-map-area5-deep-20261126.png',
     (70501, 5, 5, 1, 1, (70603, 70602, 70601)), (70601, 5, 6, 1, 3),
     [(70603, 5, 6, 3, 2), (70602, 5, 6, 2, 2), (70601, 5, 6, 1, 3)], [566, 435, 149, 167]),
    ('three-node-active-top', 'labyrinth-map-area5-toprow-20261126.png',
     (70301, 5, 3, 1, 6, (70403, 70402, 70401)), (70403, 5, 4, 3, 2),
     [(70403, 5, 4, 3, 2), (70402, 5, 4, 2, 2), (70401, 5, 4, 1, 3)], [564, 83, 150, 146]),
    ('boss-nameplate', 'labyrinth-boss-active-20261104.png',
     (70601, 3, 6, 1, 6, (70701,)), (70701, 3, 7, 1, 8),
     [(70701, 3, 7, 1, 8)], list(map_layout.BOSS_PLATFORM_BOX)),
    ('boss-nameplate-dragon', 'labyrinth-boss-dragon-20261104-2.png',
     (80701, 5, 7, 1, 6, (80801,)), (80801, 5, 8, 1, 8),
     [(80801, 5, 8, 1, 8)], list(map_layout.BOSS_PLATFORM_BOX)),
]

CLICKS = [(640, 313), (639, 493), (640, 209), (640, 413), (640, 208), (640, 413),
          (640, 309), (640, 309), (639, 130), (639, 305), (639, 493), (640, 488),
          (639, 130), (640, 411), (640, 411)]


@pytest.mark.parametrize('case', SLOTS, ids=[case[0] for case in SLOTS])
def test_measured_next_column_slots_are_accepted(pixels, case):
    _, frame_name, current, target, column, expected = case
    current, target = node(*current), node(*target)
    result = direct_positioning.locate_fixed(pixels, route(current, target, [node(*n) for n in column]),
                                             current, frame(frame_name))
    assert result is not None and result['box'] == expected
    assert click_point(result['box']) == CLICKS[SLOTS.index(case)]


@pytest.mark.parametrize('case', [case for case in SLOTS if case[3][4] != 8],
                         ids=[case[0] for case in SLOTS if case[3][4] != 8])
def test_fixed_slot_only_repeats_the_full_scan_evidence(pixels, full_scan, case):
    """A fixed slot may never accept a crop the full scan does not also emit.

    The full scan can pick a different body alias for the same node (the box
    height follows the winning template), so the shared evidence is the active
    type at the measured box top-left.
    """
    label, frame_name, current, target, column, expected = case
    current, target = node(*current), node(*target)
    result = direct_positioning.locate_fixed(pixels, route(current, target, [node(*n) for n in column]),
                                             current, frame(frame_name))
    assert result is not None
    kind = target.block_type
    matches = [node_ for node_ in full_scan(frame_name)
               if node_['active'] and node_['block_type'] == kind
               and abs(node_['box'][0] - expected[0]) <= 2
               and abs(node_['box'][1] - expected[1]) <= 2]
    assert matches, f'{label}: fixed slot accepted without full-scan evidence'
    assert matches[0]['box'][:2] == result['box'][:2]


def test_inactive_next_node_is_never_accepted_from_its_slot(pixels):
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20503, 2, 5, 3, 2)
    column = [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3), node(20501, 2, 5, 1, 2)]
    assert direct_positioning.locate_fixed(pixels, route(current, target, column), current,
        frame('labyrinth-map-ex-20261022-target.png')) is None


def test_expected_row_uses_the_master_platform_rows():
    assert [map_layout.slot_box_top(3, row) for row in (3, 2, 1)] == [86, 261, 436]
    assert [map_layout.slot_box_top(2, row) for row in (2, 1)] == [161, 361]
    assert map_layout.slot_box_top(1, 1) == 261 and map_layout.slot_box_top(5, 1) is None
    assert screen_map_survey._ROW_Y is map_layout.ROW_Y
    assert screen_map_survey.LAYOUT_VERSION == map_layout.LAYOUT_VERSION == '202611131613'


@pytest.mark.parametrize('row,expected_top', [(3, 86), (2, 261), (1, 436)])
def test_three_node_column_checks_only_the_expected_slot(row, expected_top):
    current = node(60201, 3, 1, 1, 1, (60303, 60302, 60301))
    target = node({3: 60303, 2: 60302, 1: 60301}[row], 3, 2, row, 2)
    column = [node(60303, 3, 2, 3, 2), node(60302, 3, 2, 2, 2), node(60301, 3, 2, 1, 2)]
    pixels = _SlotPixels()
    assert direct_positioning.locate_fixed(pixels, route(current, target, column), current,
        np.zeros((720, 1280, 3), np.uint8)) is None
    assert pixels.calls == [(map_layout.NEXT_COLUMN_LEFT, expected_top)]


def test_two_node_same_type_column_falls_back_before_any_slot_probe():
    """A same-type pair is ambiguous from the protocol graph alone.

    Whichever row happens to pass the pixel recheck cannot prove the target's
    row identity, so the fixed slot must not probe or bind either row.
    """
    current = node(30401, 2, 3, 1, 2, (30502, 30501))
    target = node(30502, 2, 4, 2, 2)
    column = [node(30502, 2, 4, 2, 2), node(30501, 2, 4, 1, 2)]
    pixels = _SlotPixels(lambda kind, left, top: dict(box=[0, 0, 144, 168], block_type=kind,
        active=True, score=.9, color_score=.9, template='fake'))
    assert direct_positioning.locate_fixed(pixels, route(current, target, column), current,
        np.zeros((720, 1280, 3), np.uint8)) is None
    assert pixels.calls == []


def test_two_node_column_probes_only_the_expected_row():
    """A different row passing the local recheck must not become the target."""
    current = node(30401, 2, 3, 1, 2, (30502, 30501))
    target = node(30502, 2, 4, 2, 7)
    column = [node(30502, 2, 4, 2, 7), node(30501, 2, 4, 1, 6)]
    lower_top = map_layout.slot_box_top(2, 1)
    pixels = _SlotPixels(lambda kind, left, top: dict(box=[0, 0, 144, 168], block_type=kind,
        active=True, score=.9, color_score=.9, template='fake') if top == lower_top else None)
    assert direct_positioning.locate_fixed(pixels, route(current, target, column), current,
        np.zeros((720, 1280, 3), np.uint8)) is None
    assert pixels.calls == [(map_layout.NEXT_COLUMN_LEFT, map_layout.slot_box_top(2, 2))]


def test_review_replay_same_type_two_node_column_binds_no_slot(pixels):
    """Reviewer replay: the lower slot matches, but the upper-row target does not."""
    image = two_node_same_type_replay()
    current = node(20401, 2, 4, 1, 7, (20502, 20501))
    target = node(20502, 2, 5, 2, 2)
    column = [node(20502, 2, 5, 2, 2), node(20501, 2, 5, 1, 2)]
    lower = pixels.verify_slot(image, 2, map_layout.NEXT_COLUMN_LEFT,
                               map_layout.slot_box_top(2, 1))
    assert lower is not None and lower['block_type'] == 2
    assert direct_positioning.locate_fixed(pixels, route(current, target, column),
                                           current, image) is None


def test_review_replay_preview_falls_back_to_the_full_scan(pixels):
    """The click frame keeps the full guard and the full-scan topology."""
    image = two_node_same_type_replay()
    current = node(20401, 2, 4, 1, 7, (20502, 20501))
    target = node(20502, 2, 5, 2, 2)
    column = [node(20502, 2, 5, 2, 2), node(20501, 2, 5, 1, 2)]
    callback = autoplay.RouteTargetRecognition(pixels)
    callback.route, callback.current = route(current, target, column), current
    context = SceneContext(set(scene._RULES['map'][0]) | {'AREA'})
    context.texts['AREA'] = '2'
    read = callback.analyze(context, NS(image=image,
        custom_recognition_param=json.dumps(dict(mode='read'))))
    assert read.detail['scan'] == 'full_scan'
    assert read.detail['status'] == 'target_not_visible' and read.detail['target'] is None
    assert read.box == [0, 0, 1, 1]
    preview = callback.analyze(context, NS(image=image,
        custom_recognition_param=json.dumps(dict(mode='preview'))))
    assert preview.detail['scan'] == 'full_scan'
    assert preview.detail['target'] is None and preview.box is None


def test_failed_slot_check_falls_back_to_the_full_scan():
    collected = []
    pixels = _SlotPixels()
    pixels.collect = lambda image: (collected.append(image),
        [[dict(block_type=2, active=True, box=[400, 400, 100, 100])]])[1]
    route_value = map_route()
    callback = autoplay.RouteTargetRecognition(pixels)
    callback.route, callback.current = route_value, route_value.nodes[0]
    context = SceneContext(set(scene._RULES['map'][0]) | {'AREA'})
    context.texts['AREA'] = str(route_value.nodes[0].area)
    result = callback.analyze(context, type('Args', (), dict(
        image=np.zeros((720, 1280, 3), np.uint8),
        custom_recognition_param=json.dumps(dict(mode='read'))))())
    assert result.detail['scan'] == 'full_scan' and collected


def test_fixed_slot_scan_skips_the_full_classifier(pixels, monkeypatch):
    collected = []
    monkeypatch.setattr(NodePixels, 'collect', lambda self, image: collected.append(image))
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20502, 2, 5, 2, 3)
    column = [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3), node(20501, 2, 5, 1, 2)]
    result = direct_positioning.locate_fixed(pixels, route(current, target, column), current,
        frame('labyrinth-map-ex-20261022-target.png'))
    assert result is not None and collected == []


def test_native_read_and_click_reuse_the_fixed_slot(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-map-ex-20261022-target.png')
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20502, 2, 5, 2, 3)
    route_value = route(current, target, [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3),
        node(20501, 2, 5, 1, 2)])
    pixels = NodePixels()
    pixels.collect = lambda image: pytest.fail('the fixed slot must not need a full scan')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=pixels)
        detail, receipt = navigator.locate(route_value, current)
        assert detail['status'] == 'target_observed' and detail['scan'] == 'fixed_slot'
        assert detail['target']['box'] == [566, 260, 149, 167]
        assert receipt['nodes'][0]['name'] == autoplay._TARGET
        assert not controller.clicks and not controller.swipes
        navigator.preview(route_value, current)
        assert controller.clicks == [[640, 313]]
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_boss_read_and_click_use_the_fixed_platform_slot(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-boss-active-20261104.png')
    current = node(70601, 3, 6, 1, 6, (70701,))
    target = node(70701, 3, 7, 1, 8)
    route_value = route(current, target, [node(70701, 3, 7, 1, 8)])
    pixels = NodePixels()
    pixels.final_boss = lambda image: pytest.fail('the fixed boss slot must not need the band scan')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=pixels)
        detail, _ = navigator.locate(route_value, current)
        assert detail['status'] == 'target_observed' and detail['scan'] == 'fixed_slot'
        assert detail['target']['box'] == [539, 366, 203, 141]
        navigator.preview(route_value, current)
        assert controller.clicks == [[640, 411]]
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_non_map_page_never_sends_a_click(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-shop-relics-20261108.png')
    current = node(20401, 2, 4, 1, 7, (20503,))
    target = node(20503, 2, 5, 3, 2)
    route_value = route(current, target, [node(20503, 2, 5, 3, 2)])
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=NodePixels())
        detail, _ = navigator.locate(route_value, current)
        assert detail['status'] == 'scene_changed'
        assert not controller.clicks and not controller.swipes
        with pytest.raises(autoplay.BatchStopped):
            navigator.preview(route_value, current)
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_marks_read_still_runs_on_the_fixed_slot_frame(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-map-ex-20261022-target.png')
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20502, 2, 5, 2, 3)
    route_value = route(current, target, [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3),
        node(20501, 2, 5, 1, 2)])
    pixels = NodePixels()
    pixels.collect = lambda image: pytest.fail('the marks read must not need a full scan')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=pixels)
        detail, receipt = navigator.locate(route_value, current, read_marks=True)
        assert detail['status'] == 'target_observed' and detail['scan'] == 'fixed_slot'
        assert receipt['nodes'][0]['name'] == autoplay._TARGET_MARKS
        marks = detail['map_marks']
        assert type(marks['values']) is dict and marks['values']
        assert all(type(value) is int and 0 <= value <= 30 for value in marks['values'].values())
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_changed_click_frame_never_reuses_the_fixed_slot(tmp_path, monkeypatch, offline):
    map_image = frame('labyrinth-map-ex-20261022-target.png')
    changed = frame('labyrinth-shop-relics-20261108.png')
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20502, 2, 5, 2, 3)
    route_value = route(current, target, [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3),
        node(20501, 2, 5, 1, 2)])
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[map_image, changed]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=NodePixels())
        detail, _ = navigator.locate(route_value, current)
        assert detail['status'] == 'target_observed' and detail['scan'] == 'fixed_slot'
        assert not controller.clicks
        with pytest.raises(autoplay.BatchStopped):
            navigator.preview(route_value, current)
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_review_replay_never_clicks_the_other_row(tmp_path, monkeypatch, offline):
    """Both rows are normal battles; only a full scan may decide, and it cannot."""
    image = two_node_same_type_replay()
    current = node(20401, 2, 4, 1, 7, (20502, 20501))
    target = node(20502, 2, 5, 2, 2)
    route_value = route(current, target, [node(20502, 2, 5, 2, 2), node(20501, 2, 5, 1, 2)])
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=NodePixels())
        detail, _ = navigator.locate(route_value, current)
        assert detail['scan'] == 'full_scan'
        assert detail['status'] == 'target_not_visible' and detail['target'] is None
        assert not controller.clicks and not controller.swipes
        with pytest.raises(autoplay.BatchStopped):
            navigator.preview(route_value, current)
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_read_uses_the_narrow_map_guard_and_stops_after_a_slot_hit():
    route_value = map_route()
    pixels = _SlotPixels(lambda kind, left, top: dict(box=[left, top, 144, 168], block_type=kind,
        active=True, score=.9, color_score=.9, template='fake'))
    callback = autoplay.RouteTargetRecognition(pixels)
    callback.route, callback.current = route_value, route_value.nodes[0]
    context = SceneContext(set(scene._RULES['map'][0]) | {'AREA'})
    context.texts['AREA'] = str(route_value.nodes[0].area)
    result = callback.analyze(context, NS(image=np.zeros((720, 1280, 3), np.uint8),
        custom_recognition_param=json.dumps(dict(mode='read'))))
    assert result.detail['status'] == 'target_observed'
    assert result.detail['scan'] == 'fixed_slot'
    assert context.scopes == [dict(probe_kinds=('map',))]


def test_read_falls_back_to_the_full_page_guard_after_a_slot_miss():
    route_value = map_route()
    pixels = _SlotPixels()
    collected = []
    pixels.collect = lambda image: (collected.append(image),
        [[dict(block_type=2, active=True, box=[400, 400, 100, 100])]])[1]
    callback = autoplay.RouteTargetRecognition(pixels)
    callback.route, callback.current = route_value, route_value.nodes[0]
    context = SceneContext(set(scene._RULES['map'][0]) | {'AREA'})
    context.texts['AREA'] = str(route_value.nodes[0].area)
    callback.analyze(context, NS(image=np.zeros((720, 1280, 3), np.uint8),
        custom_recognition_param=json.dumps(dict(mode='read'))))
    assert context.scopes[0] == dict(probe_kinds=('map',))
    assert context.scopes[1]['probe_kinds'] == sorted(scene._RULES)
    assert collected


def test_move_confirmation_over_map_is_detected_by_the_narrow_guard(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-map-move-confirm-20261205.png')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        runtime = MaaSceneRuntime(tasker)
        narrow = runtime.observe(probe_kinds=('map',))
        full = runtime.observe(probe_kinds=sorted(scene._RULES))
        assert narrow.kind == full.kind == 'move_confirmation'
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded


def test_native_move_confirmation_over_map_never_moves_or_clicks(tmp_path, monkeypatch, offline):
    image = frame('labyrinth-map-move-confirm-20261205.png')
    current = node(20401, 2, 4, 1, 7, (20503, 20502, 20501))
    target = node(20502, 2, 5, 2, 3)
    route_value = route(current, target, [node(20503, 2, 5, 3, 2), node(20502, 2, 5, 2, 3),
        node(20501, 2, 5, 1, 2)])
    pixels = NodePixels()
    pixels.collect = lambda image: pytest.fail('a move-confirmation page must not scan the map')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        MaaSceneRuntime(tasker)
        navigator = MaaNodeNavigator(tasker, pixels=pixels)
        detail, _ = navigator.locate(route_value, current)
        assert detail['status'] == 'scene_changed'
        assert detail['scene']['kind'] == 'move_confirmation'
        assert not controller.clicks and not controller.swipes
        with pytest.raises(autoplay.BatchStopped):
            navigator.preview(route_value, current)
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.wait_job(tasker.post_stop(), seconds=10).succeeded

