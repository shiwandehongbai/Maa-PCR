"""Pixel controls for recognizing a player and a traversable map edge."""
from types import SimpleNamespace
from pathlib import Path
import json

import cv2
import numpy as np
import pytest

from pcr_maa.labyrinth.screen_map_anchor import ScreenMapAnchor, _actor_matches, _connected, _occupied


@pytest.fixture(scope="module")
def anchor():
    return ScreenMapAnchor()


def test_anchor_requires_actor_and_separate_platform_on_same_frame(anchor):
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[278:363, 257:324] = anchor.actors['pecorine'][0]
    assert _occupied(frame, anchor.actors, anchor.front) is None
    frame[394:431, 222:357] = anchor.front
    assert _occupied(frame, anchor.actors, anchor.front) == ('pecorine', [215, 262, 149, 166])
    poses = anchor.actors['pecorine']
    assert _occupied(frame, {'pecorine': poses * 2}, anchor.front)[0] == 'pecorine'
    assert _occupied(frame, {'pecorine': poses, 'saren': poses}, anchor.front) is None
    frame[278:363, 647:714] = anchor.actors['hiyori'][0]
    frame[394:431, 612:747] = anchor.front
    assert _occupied(frame, anchor.actors, anchor.front) is None


def test_jun_requires_one_occupied_platform(anchor):
    frame = np.zeros((720, 1280, 3), np.uint8)
    pose = anchor.actors['jun'][0]
    frame[274:359, 257:324] = pose
    assert _occupied(frame, anchor.actors, anchor.front) is None
    frame[394:431, 222:357] = anchor.front
    assert _occupied(frame, anchor.actors, anchor.front) == ('jun', [215, 262, 149, 166])
    frame[274:359, 647:714] = pose
    frame[394:431, 612:747] = anchor.front
    assert _occupied(frame, anchor.actors, anchor.front) is None


@pytest.mark.parametrize('foreground', ['aligned', 'helmet', 'armour', 'misaligned'])
def test_jun_on_cleared_platform_requires_aligned_foreground(anchor, foreground):
    frame = np.zeros((720, 1280, 3), np.uint8)
    patch = frame[166:275, 249:332]
    patch[:] = np.random.default_rng(41).integers(0, 256, size=patch.shape, dtype=np.uint8)
    pose = anchor.actors['jun'][0]
    if foreground in ('aligned', 'helmet', 'misaligned'):
        patch[14:42, 34:62] = pose[9:37, 26:54]
    if foreground in ('aligned', 'armour'):
        patch[44:60, 38:62] = pose[39:55, 30:54]
    if foreground == 'misaligned':
        patch[46:62, 39:63] = pose[39:55, 30:54]
    assert not _actor_matches(patch, pose, 'jun')
    assert _occupied(frame, anchor.actors, anchor.front) is None
    frame[294:331, 222:357] = anchor.front
    expected = ('jun', [215, 162, 149, 166]) if foreground == 'aligned' else None
    assert _occupied(frame, anchor.actors, anchor.front) == expected


@pytest.mark.parametrize('foreground', ['aligned', 'face', 'sword', 'misaligned'])
def test_pecorine_on_changed_backdrop_requires_aligned_foreground_and_platform(anchor, foreground):
    frame = np.zeros((720, 1280, 3), np.uint8)
    patch = frame[266:375, 249:332]
    patch[:] = np.random.default_rng(4).integers(0, 256, size=patch.shape, dtype=np.uint8)
    pose = anchor.actors['pecorine'][0]
    actor = patch[14:99, 8:75]
    face = np.s_[3:54, 20:61]
    sword = np.s_[24:85, 13:57]
    if foreground in ('aligned', 'face'):
        actor[face] = pose[face]
    if foreground in ('aligned', 'sword'):
        actor[sword] = pose[sword]
    if foreground == 'misaligned':
        patch[24:109, :67][sword] = pose[sword]
        patch[:85, 16:83][face] = pose[face]
        # Either fragment independently passes, but their pose origins differ.
        assert cv2.matchTemplate(patch, pose[face], cv2.TM_CCOEFF_NORMED).max() >= .90
        assert cv2.matchTemplate(patch, pose[sword], cv2.TM_CCOEFF_NORMED).max() >= .85

    assert not _actor_matches(patch, pose, 'pecorine')
    assert _occupied(frame, anchor.actors, anchor.front) is None
    frame[394:431, 222:357] = anchor.front
    expected = ('pecorine', [215, 262, 149, 166]) if foreground == 'aligned' else None
    assert _occupied(frame, anchor.actors, anchor.front) == expected


@pytest.mark.parametrize('foreground', ['aligned', 'head', 'armour', 'misaligned'])
def test_pecorine_extended_sword_requires_head_and_armour_at_one_platform(anchor, foreground):
    frame = np.zeros((720, 1280, 3), np.uint8)
    patch = frame[266:375, 249:332]
    patch[:] = np.random.default_rng(4).integers(0, 256, size=patch.shape, dtype=np.uint8)
    actor = patch[13:98, 8:75]
    pose = anchor.pecorine_sword_pose
    head = np.s_[3:40, 21:60]
    armour = np.s_[46:80, 18:53]
    if foreground in ('aligned', 'head', 'misaligned'):
        actor[head] = pose[head]
    if foreground in ('aligned', 'armour'):
        actor[armour] = pose[armour]
    if foreground == 'misaligned':
        patch[16:101, 12:79][armour] = pose[armour]
        assert cv2.matchTemplate(patch, pose[head], cv2.TM_CCOEFF_NORMED).max() >= .93
        assert cv2.matchTemplate(patch, pose[armour], cv2.TM_CCOEFF_NORMED).max() >= .93

    params = dict(pecorine_sword_pose=pose)
    assert _occupied(frame, anchor.actors, anchor.front, **params) is None
    frame[394:431, 222:357] = anchor.front
    assert _occupied(frame, anchor.actors, anchor.front) is None
    expected = ('pecorine', [215, 262, 149, 166]) if foreground == 'aligned' else None
    assert _occupied(frame, anchor.actors, anchor.front, **params) == expected


def test_edge_needs_contiguous_illumination_within_adjacent_gap():
    source, target = [215, 262, 149, 166], [565, 262, 149, 166]
    rail = np.zeros((720, 1280), np.uint8)
    cv2.line(rail, (289, 394), (639, 394), 1, 5)
    assert _connected(rail, source, target)
    rail[:, 435:470] = 0
    assert not _connected(rail, source, target)
    assert not _connected(rail, source, [915, 262, 149, 166])


def test_unrecognized_pages_never_supply_location(anchor):
    frame = np.zeros((720, 1280, 3), np.uint8)
    assert anchor.read_pixels(frame, 0) is None
    assert anchor.read_pixels(frame, 2) is None
    assert anchor.read_frame(SimpleNamespace(run_recognition=lambda *args: None), frame) is None


def test_ocr_resource_installation_reports_failure(anchor):
    with pytest.raises(RuntimeError, match='screen_map_area_install_failed'):
        anchor.install(SimpleNamespace(override_pipeline=lambda patch: False))


def test_area_four_character_and_only_illuminated_shop_edge(anchor):
    path = Path(__file__).parent / 'data/labyrinth-map-portal-20261102.png'
    frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    graph = anchor.read_pixels(frame, 4)
    assert graph is not None
    assert graph['actor_template'] == 'hiyori'
    targets = {b for a, b in graph['edges'] if a == graph['current']}
    assert len(targets) == 1
    assert next(n['kind'] for n in graph['nodes'] if n['id'] in targets) == 'shop'


@pytest.mark.parametrize(('scene', 'actor_origin', 'expected_kinds'), [
    ('dark-fork', (565, 262), []),
    ('lit-fork', (215, 262), ['normal', 'normal']),
    pytest.param('after-battle-event', (215, 162), ['event'], marks=pytest.mark.private_replay),
    pytest.param('centered-after-battle', (565, 162), ['event'], marks=pytest.mark.private_replay),
])
def test_held_out_saren_fork(anchor, scene, actor_origin, expected_kinds):
    _assert_held_out_map(anchor, 'saren', scene, actor_origin, expected_kinds)


@pytest.mark.private_replay
def test_held_out_labyrista_fork(anchor):
    _assert_held_out_map(anchor, 'labyrista', 'lit-fork', (215, 262), ['normal', 'normal'])


@pytest.mark.private_replay
def test_held_out_labyrista_on_centered_cleared_platform(anchor):
    frame = _fixture_frame('labyrista', 'centered-after-battle')
    assert _occupied(frame, anchor.actors, anchor.front) == ('labyrista', [565, 162, 149, 166])


@pytest.mark.private_replay
@pytest.mark.parametrize(('x', 'y'), [(249, 166), (599, 91)], ids=['saren', 'lit-event'])
def test_labyrista_inner_does_not_match_another_actor_or_a_lit_event(anchor, x, y):
    frame = _fixture_frame('saren', 'after-battle-event')
    search = frame[y:y + 109, x:x + 83]
    assert not _actor_matches(search, anchor.actors['labyrista'][0], 'labyrista')


def _fixture_frame(actor_name, scene):
    fixture = Path(__file__).parent / f'data/labyrinth-{actor_name}-{scene}-20261128.json'
    data = json.loads(fixture.read_text(encoding='utf-8'))
    pixels = (fixture.parent / data['file']).read_bytes()
    crop = cv2.imdecode(np.frombuffer(pixels, np.uint8), cv2.IMREAD_COLOR)
    x, y, width, height = data['crop']
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[y:y + height, x:x + width] = crop
    return frame


def _assert_held_out_map(anchor, actor_name, scene, actor_origin, expected_kinds):
    graph = anchor.read_pixels(_fixture_frame(actor_name, scene), 1)
    assert graph is not None
    assert graph['actor_template'] == actor_name
    actor = next(node for node in graph['nodes'] if node['id'] == graph['current'])
    assert all(abs(value - expected) <= 2 for value, expected in zip(actor['box'][:2], actor_origin))
    targets = {b for a, b in graph['edges'] if a == actor['id']}
    assert len(graph['edges']) == len(targets) == len(expected_kinds)
    reachable = [node for node in graph['nodes'] if node['id'] in targets]
    assert [node['kind'] for node in reachable] == expected_kinds
    assert all(node['active'] for node in reachable)
    if expected_kinds == ['event']:
        assert reachable[0]['box'][1] < actor['box'][1]
