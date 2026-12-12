"""A pending reward can narrow the background scan, never the receipt or action guard."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.labyrinth import scene
from pcr_maa.replay import SavedImages
from test_labyrinth_recognition_perf_r50 import SceneContext
from test_labyrinth_screen_port import port


def classify(keys, **options):
    context = SceneContext(keys)
    params = dict(probe_kinds=tuple(scene._RULES), **options)
    args = SimpleNamespace(image=np.zeros((720, 1280, 3), np.uint8), custom_recognition_param=params)
    return context.observer.analyze(context, args).detail, context.calls


@pytest.mark.parametrize('terms', scene._RULES['item_reward'])
def test_reward_wins_over_the_map_with_the_same_close_button(terms):
    keys = set(terms) | set(scene._RULES['map'][0])
    full, baseline = classify(keys)
    probe, calls = classify(keys, expect_item_reward=True)
    assert probe['kind'] == full['kind'] == 'item_reward'
    assert probe['payload']['controls']['close'] == full['payload']['controls']['close']
    assert probe['payload']['recognition_scope'] == 'item_reward_modal'
    assert not probe['payload']['global_scene_complete']
    assert len(calls) < len(baseline)


@pytest.mark.parametrize('overlay', [
    'date_changed', 'disconnected', *scene._MODAL_PRIORITY[:scene._MODAL_PRIORITY.index('item_reward')],
])
def test_higher_priority_overlay_still_preempts_reward(overlay):
    keys = set(scene._RULES['item_reward'][0])
    if overlay in ('date_changed', 'disconnected'):
        keys.add('DATE' if overlay == 'date_changed' else 'DISCONNECT')
    else:
        keys.update(scene._RULES[overlay][0])
    full, _ = classify(keys)
    probe, _ = classify(keys, expect_item_reward=True)
    assert probe == full
    assert probe['kind'] == overlay


@pytest.mark.parametrize('keys', [[], ['ITEM_TITLE'], scene._RULES['map'][0], scene._RULES['team'][0]])
def test_miss_reads_every_original_candidate_once_on_the_same_frame(keys):
    full, baseline = classify(keys)
    probe, calls = classify(keys, expect_item_reward=True)
    assert probe == full and sorted(calls) == sorted(baseline)


def test_reward_hint_does_not_shorten_action_guard():
    terms = scene._RULES['item_reward'][0]
    expected, baseline = classify(terms, kind='item_reward')
    actual, calls = classify(terms, kind='item_reward', expect_item_reward=True)
    assert actual == expected and calls == baseline
    assert actual['payload']['global_scene_complete']


@pytest.mark.parametrize(('pending', 'hint'), [
    ({'type': 'select_relic'}, True),
    ({'type': 'select_ticket'}, True),
    ({'type': 'opening_joined_close', 'await_reward': 'item'}, True),
    ({'type': 'opening_joined_close', 'await_reward': 'selection'}, False),
    ({'type': 'close_relic'}, False),
    ({'type': 'advance_clear_screen'}, False),
    (None, False),
])
def test_only_pending_selections_hint_their_receipt(port, pending, hint):
    owner, writes, current, _ = port
    calls = []

    def observe(**kwargs):
        calls.append(kwargs)
        return current

    owner.runtime.observe = observe
    owner.set_progress(dict(pending_action=pending, last_action={'type': 'select_ticket'}))
    owner.observe()
    assert len(calls) == 1 and bool(calls[0].get('expect_item_reward')) is hint
    assert set(calls[0]['probe_kinds']) == set(scene._RULES)
    assert not writes


@pytest.mark.parametrize('frame', [
    'labyrinth-opening-item-reward-20261115.png', 'labyrinth-relic-obtained-20261108.png',
])
def test_actual_reward_observations_keep_same_button_and_restore_full_probe(frame):
    image = native.read_image(Path(__file__).parent / 'data' / frame)
    controller = SavedImages([[image]])
    resource = native.load_resource()
    tasker = native.bind(resource, controller)
    try:
        runtime = scene.MaaSceneRuntime(tasker)
        probe = runtime.observe(probe_kinds=tuple(scene._RULES), expect_item_reward=True)
        full = runtime.observe(probe_kinds=tuple(scene._RULES))
        assert probe.kind == full.kind == 'item_reward'
        assert full.payload['global_scene_complete'] and not probe.payload['global_scene_complete']
        assert len(probe.payload['scanned_anchor_keys']) < len(full.payload['scanned_anchor_keys'])
        for key in ('score', 'frame_pixel_sha256', 'same_frame', 'probe_kinds'):
            assert probe.payload[key] == full.payload[key]
        close = probe.payload['controls']['close']
        for key in ('anchor', 'box', 'score', 'text'):
            assert close[key] == full.payload['controls']['close'][key]
        assert not controller.clicks and not controller.swipes
    finally:
        native.stop_tasker(tasker)
