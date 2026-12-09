"""Shop dialog title anchors must tolerate small live-layout shifts.

A live capture (2026-12-01) showed the `购买完毕` banner matching only 3px below the
1920x1080 derived crop. The anchor ROI was exactly template-sized, so MaaFramework
could only match at the ROI origin (score ~0.25 instead of ~0.80) and the scene
classifier reported the receipt as `shop`. The anchor is a search window now; it
keeps the same template and threshold but lets TemplateMatch slide inside it.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.labyrinth import scene
from pcr_maa.replay import SavedImages
from test_labyrinth_recognition_perf_r50 import SceneContext
from test_labyrinth_screen_port import port

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'assets/resource/image'
ANCHORS = json.loads(
    (ROOT / 'assets/resource/image/labyrinth/scene-anchors.json').read_text(encoding='utf-8'))


def _template(key):
    """Read a shipped template the same way production reads it."""
    raw = (ASSETS / ANCHORS[key]['template']).read_bytes()
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


def _frame():
    return np.zeros((720, 1280, 3), np.uint8)


def _paste(frame, key, *, index=0, dx=0, dy=0):
    """Paste the template at its reference position plus an explicit shift.

    A search window is larger than its template; the derived reference position is
    the centred template origin inside the window (margin 0 for exact-size anchors).
    """
    template = _template(key)
    x, y, width, height = ANCHORS[key]['rois'][index]
    template_height, template_width = template.shape[:2]
    x += (width - template_width) // 2 + dx
    y += (height - template_height) // 2 + dy
    assert 0 <= x and 0 <= y and x + template_width <= 1280 and y + template_height <= 720
    frame[y:y + template_height, x:x + template_width] = template
    return x, y


def _recognise(frame, probe=('shop_complete', 'shop')):
    resource = native.load_resource()
    tasker = native.bind(resource, SavedImages([[frame], [frame], [frame], [frame]]))
    try:
        return scene.MaaSceneRuntime(tasker).observe(probe_kinds=probe).kind
    finally:
        native.stop_tasker(tasker)


def test_purchase_complete_title_anchor_is_a_search_window():
    template = _template('SHOP_PURCHASE_COMPLETE_TITLE')
    height, width = template.shape[:2]
    for _, _, roi_width, roi_height in ANCHORS['SHOP_PURCHASE_COMPLETE_TITLE']['rois']:
        assert roi_width > width and roi_height > height


@pytest.mark.parametrize('dx,dy', [(0, 3), (3, 3), (-3, 3), (0, -3)])
def test_shifted_purchase_complete_title_is_recognised(dx, dy):
    frame = _frame()
    _paste(frame, 'SHOP_TITLE')
    _paste(frame, 'SHOP_PURCHASE_COMPLETE_TITLE', dx=dx, dy=dy)
    assert _recognise(frame) == 'shop_complete'


def test_exact_size_roi_could_not_match_the_same_shift():
    """Keeps the original defect reproducible: the search window is what fixes it."""
    frame = _frame()
    _paste(frame, 'SHOP_TITLE')
    _paste(frame, 'SHOP_PURCHASE_COMPLETE_TITLE', dy=3)
    resource = native.load_resource()
    tasker = native.bind(resource, SavedImages([[frame], [frame], [frame], [frame]]))
    try:
        runtime = scene.MaaSceneRuntime(tasker)
        assert resource.override_pipeline({'LabySceneTemplate_SHOP_PURCHASE_COMPLETE_TITLE_0':
            dict(roi=[500, 163, 280, 50])})
        assert runtime.observe(probe_kinds=('shop_complete',)).kind != 'shop_complete'
    finally:
        native.stop_tasker(tasker)


def test_shop_page_anchors_do_not_claim_a_purchase_receipt():
    frame = _frame()
    for key in ('SHOP_TITLE', 'SHOP_INSTRUCTION', 'SHOP_CLOSE'):
        _paste(frame, key)
    assert _recognise(frame) == 'shop'


# Real frames already shipped for the shop identity tests; the receipt frame is the
# same live layout that exposed the 3px drift, so no extra screenshot is needed.
DATA = ROOT / 'tests/data'
SHOP_FRAMES = {
    'shop': 'labyrinth-shop-relics-20261108.png',
    'shop_confirmation': 'labyrinth-shop-relics-confirm-20261108.png',
    'shop_complete': 'labyrinth-shop-relics-complete-20261108.png',
}


@pytest.mark.parametrize('kind,filename', sorted(SHOP_FRAMES.items()))
def test_committed_shop_frames_keep_their_scene_kind(kind, filename):
    frame = cv2.imread(str(DATA / filename))
    assert frame is not None and frame.shape == (720, 1280, 3)
    assert _recognise(frame, probe=('shop', 'shop_confirmation', 'shop_complete')) == kind


def test_committed_receipt_frame_needs_the_search_window():
    frame = cv2.imread(str(DATA / SHOP_FRAMES['shop_complete']))
    resource = native.load_resource()
    tasker = native.bind(resource, SavedImages([[frame], [frame], [frame], [frame]]))
    try:
        runtime = scene.MaaSceneRuntime(tasker)
        assert resource.override_pipeline({'LabySceneTemplate_SHOP_PURCHASE_COMPLETE_TITLE_0':
            dict(roi=[500, 163, 280, 50])})
        assert runtime.observe(probe_kinds=('shop_complete',)).kind != 'shop_complete'
    finally:
        native.stop_tasker(tasker)


@pytest.mark.parametrize('kind,filename', sorted(SHOP_FRAMES.items()))
def test_shop_modal_probe_matches_full_observation_on_committed_frames(kind, filename):
    frame = cv2.imread(str(DATA / filename))
    resource = native.load_resource()
    controller = SavedImages([[frame], [frame]])
    tasker = native.bind(resource, controller)
    try:
        runtime = scene.MaaSceneRuntime(tasker)
        full = runtime.observe(probe_kinds=tuple(scene._RULES))
        probe = runtime.observe(probe_kinds=tuple(scene._RULES), expect_shop_modal=(
            kind if kind in scene._SHOP_MODALS else 'shop_complete'))
        assert probe.kind == full.kind == kind
        for key in ('score', 'frame_pixel_sha256', 'same_frame', 'probe_kinds'):
            assert probe.payload[key] == full.payload[key]
        if kind in scene._SHOP_MODALS:
            assert probe.payload['recognition_scope'] == 'shop_modal'
            assert not probe.payload['global_scene_complete']
            assert len(probe.payload['scanned_anchor_keys']) < len(full.payload['scanned_anchor_keys'])
        else:
            assert probe.payload['global_scene_complete']
            assert probe.payload['scanned_anchor_keys'] == full.payload['scanned_anchor_keys']
        assert not controller.clicks
    finally:
        native.stop_tasker(tasker)


@pytest.mark.parametrize('overlay', ['DATE', 'DISCONNECT', 'MOVE_TITLE', 'CLEAR',
                                     'SHOP_PURCHASE_CONFIRMATION_TITLE', None])
def test_shop_modal_probe_preserves_higher_priority_overlay(overlay):
    image = _frame()

    def recognize(expect_shop_modal):
        keys = {'SHOP_TITLE', 'SHOP_PURCHASE_COMPLETE_TITLE'}
        if overlay is not None:
            keys.add(overlay)
        context = SceneContext(keys)
        return context.observer.analyze(context, SimpleNamespace(image=image,
            custom_recognition_param=dict(probe_kinds=list(scene._RULES),
                                         expect_shop_modal=expect_shop_modal))).detail

    full = recognize(None)
    probe = recognize('shop_complete')
    assert (probe['kind'], probe['payload']['score']) == (full['kind'], full['payload']['score'])
    assert probe['payload']['global_scene_complete'] is (overlay is not None)


def test_shop_modal_probe_is_not_used_by_action_guard():
    context = SceneContext({'SHOP_TITLE', 'SHOP_PURCHASE_COMPLETE_TITLE'})
    result = context.observer.analyze(context, SimpleNamespace(image=_frame(),
        custom_recognition_param=dict(probe_kinds=list(scene._RULES),
                                     expect_shop_modal='shop_complete', kind='shop_complete')))
    assert result.detail['kind'] == 'shop_complete'
    assert result.detail['payload']['global_scene_complete']
    assert 'LabySceneWord_REST' in context.calls


@pytest.mark.parametrize(('pending', 'last', 'hint'), [
    ('shop_buy_quote', None, 'shop_confirmation'),
    ('shop_buy_confirm', 'shop_buy_quote', 'shop_complete'),
    (None, 'shop_leave', 'shop_exit_confirmation'),
    ('shop_buy_close', 'shop_buy_confirm', None),
    ('shop_refresh_quote', None, None),
])
def test_screen_owner_hints_from_its_shop_action(port, pending, last, hint):
    owner, writes, current, _ = port
    calls = []

    def observe(**options):
        calls.append(options)
        return current

    owner.runtime.observe = observe
    owner.set_progress(dict(pending_action={'type': pending} if pending else None,
                            last_action={'type': last} if last else None))
    owner.observe()
    assert len(calls) == 1 and calls[0].get('expect_shop_modal') == hint
    assert set(calls[0]['probe_kinds']) == set(scene._RULES)
    assert writes == []
