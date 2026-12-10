"""Pair decisions in the unobscured band between two observed map columns."""
from hashlib import sha256
import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from pcr_maa.labyrinth.screen_map_rails import observe_rails


def _graph(image, nodes):
    return dict(nodes=nodes, frame_sha256=sha256(image.tobytes()).hexdigest())


def _scene():
    # Geometry and colors match a single horizontal grey ribbon. No raster
    # template or expected graph is supplied to the observer.
    image = np.full((720, 1280, 3), (176, 40, 26), dtype=np.uint8)
    image[..., 0] += (np.arange(1280) % 32).astype(np.uint8)
    image[214:234, 280:645] = (130, 62, 69)
    image[219:229, 280:645] = (130, 115, 119)
    nodes = [dict(id=7, box=[215,90,148,162]),
             dict(id=21, box=[565,90,148,162]),
             dict(id=93, box=[565,265,148,162])]
    return image, nodes


def _states(image, nodes):
    report = observe_rails(image, _graph(image, nodes))
    return {(p['source'], p['target']): p['state'] for p in report['pairs']}


def test_visible_bridge_and_background_between_another_pair():
    image, nodes = _scene()
    assert _states(image, nodes) == {(7,21): 'connected', (7,93): 'disconnected'}


def test_obscured_bridge_cannot_be_used_to_establish_absence():
    image, nodes = _scene()
    image[:,440:476] = 0
    states = _states(image, nodes)
    assert states[(7,21)] == states[(7,93)] == 'unknown'


def test_blank_or_different_frame_never_proves_absence():
    image, nodes = _scene()
    stale = _graph(image, nodes)
    image[:] = 0
    assert not observe_rails(image, stale)['pairs']
    assert set(_states(image, nodes).values()) == {'unknown'}


def test_blank_band_under_a_visible_bridge_is_unknown():
    image, nodes = _scene()
    image[242:510] = 0
    states = _states(image, nodes)
    assert states[(7,21)] == 'connected'
    assert states[(7,93)] == 'unknown'


@pytest.mark.parametrize('case', ['bright', 'grey', 'unverified_start', 'clipped_active'])
def test_clipped_glyph_cannot_hide_independently_visible_start_ribbons(case):
    image, (source, target, _) = _scene()
    source.update(kind=None, active=False)
    target.update(kind='event', active=True)
    clipped = dict(id=1, kind='ex', active=case == 'clipped_active', box=[339,493,150,171])
    if case != 'grey':
        image[214:234, 280:645] = (208, 60, 139)
        image[219:229, 280:645] = (250, 227, 211)
    graph = _graph(image, [source, clipped, target])
    graph.update(region=2, current=7, edges=[[7,21]],
                 survey=dict(start=None if case == 'unverified_start' else 7,
                             frame_sha256=graph['frame_sha256'], columns=[[7], [21]]))
    expected = [dict(source=7, target=21, evidence='bright_ribbon', state='connected')] if case == 'bright' else []
    assert observe_rails(image, graph)['pairs'] == expected


@pytest.mark.parametrize('filename,region,active,occlusion', [
    ('labyrinth-boss-active-20261104.png', 3, True, 0),
    ('labyrinth-boss-dragon-20261104-1.png', 5, True, 27),
    ('labyrinth-boss-dragon-20261104-2.png', 5, True, 27),
    ('labyrinth-boss-locked-20261104.png', 5, False, 0),
])
def test_boss_bridge_in_the_nameplate_frame(filename, region, active, occlusion):
    from pcr_maa.labyrinth.screen_map_anchor import ScreenMapAnchor, _connected
    from pcr_maa.labyrinth.screen_map_rails import boss_foot_occlusion
    from pcr_maa.labyrinth.visible_edges import _masks
    file = Path(__file__).parent / 'data' / filename
    image = cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)
    graph = ScreenMapAnchor().read_pixels(image, region)
    boss, = [n for n in graph['nodes'] if n['kind'] == 'boss']
    assert boss['active'] is active and boss_foot_occlusion(image, boss) == occlusion
    rails = [p for p in observe_rails(image, graph)['pairs'] if p['target'] == boss['id']]
    if not active:
        assert all(edge[1] != boss['id'] for edge in graph['edges'])
        assert any(p['state'] == 'connected' and p['evidence'] == 'grey_ribbon' for p in rails)
        return
    assert [graph['current'], boss['id']] in graph['edges']
    assert any(p['source'] == graph['current'] and p['state'] == 'connected' for p in rails)
    # The same wrapping box at the ordinary node offset points below the actual
    # bridge. A missing bridge or dragon claw alone is insufficient for a move.
    source = next(n['box'] for n in graph['nodes'] if n['id'] == graph['current'])
    lit = _masks(image)[1]
    assert not _connected(lit, source, boss['box'])
    lit[:, 425:465] = False
    assert not _connected(lit, source, boss['box'], boss_y=395, occlusion=occlusion)


def test_unidentified_dark_end_of_a_boss_bridge_is_not_treated_as_a_claw():
    from pcr_maa.labyrinth.screen_map_anchor import ScreenMapAnchor
    file = Path(__file__).parent / 'data/labyrinth-boss-active-20261104.png'
    image = cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)
    # Leave the nameplate and deck intact, remove only the last part of the rail.
    image[378:413, 511:538] = 0
    graph = ScreenMapAnchor().read_pixels(image, 3)
    boss, = [n for n in graph['nodes'] if n['kind'] == 'boss']
    assert boss['active'] and [graph['current'], boss['id']] not in graph['edges']


@pytest.mark.parametrize('pose', ['boss_green_dragon_jaw.png', 'boss_green_dragon_jaw_open.png'])
@pytest.mark.parametrize('fault', [None, 'gap', 'wrong_row', 'shifted_pose'])
def test_green_dragon_jaw_keeps_only_the_measured_exposed_bridge(pose, fault):
    from pcr_maa.labyrinth.screen_map_anchor import _connected
    from pcr_maa.labyrinth.screen_map_rails import boss_foot_occlusion
    from pcr_maa.labyrinth.screen_map_survey import _art
    from pcr_maa.labyrinth.visible_edges import _masks

    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    source = dict(id=0, kind=None, active=False, box=[215, 262, 149, 166])
    target = dict(id=1, kind='boss', active=True, box=[539, 366, 203, 141])
    image[384:407, 365:461] = (208, 60, 139)
    image[390:401, 365:461] = (250, 227, 211)
    jaw_x = 473 if fault == 'shifted_pose' else 461
    image[354:387, jaw_x:jaw_x+40] = _art('map_anchor/' + pose)
    if fault == 'gap':
        image[376:413, 406:433] = 0
    elif fault == 'wrong_row':
        source['box'][1] += 20
    covered = boss_foot_occlusion(image, target, source)
    lit = _masks(image)[1]
    assert not _connected(lit, source['box'], target['box'], boss_y=395)
    assert covered == (78 if fault in (None, 'gap') else 0)
    assert _connected(lit, source['box'], target['box'], boss_y=395, occlusion=covered) is (fault is None)
    pair, = observe_rails(image, _graph(image, [source, target]))['pairs']
    assert (pair['evidence'], pair['state']) == (('bright_ribbon', 'connected') if fault is None
                                                else ('ambiguous_corridor', 'unknown'))


# Five strips from CN boss 306604, captured November 29 at area 3. Each strip
# is (360, 376, 188, 48) in its original frame: bridge and monster artwork only.
_FOREGROUND_SOURCE_SHA256 = (
    '4402711601b3256abd6ce0ebb89494d378da0ef65822adb937520d4e494ff395',
    '05a5eb8da7bb780ef2ba133917a1e90dcfe3a4f29b9dc774bedceaf442aec33e',
    'c49c1a7f2231c3eb2c0daa4f8bb02a286f58651074c164d6d86675d09c8a321b',
    '6af640b286f0fe9eb2a14aabbab1c7948e13d921bc123552bb2c08aa855c79ce',
    '7ad34944dc4d4b2f98d70692adc158f081f8c7fb9e86d80399a6ffeef5528cf8',
)


def _foreground_fixture(phase):
    data = (Path(__file__).parent / 'data/labyrinth-boss-foreground-rail-20261129.png').read_bytes()
    assert sha256(data).hexdigest() == '4bcf7cda41923b5fb128a95a4dc89a49a48334dfcf86ce4afb685646caaba49c'
    strips = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    image = np.zeros((720,1280,3), dtype=np.uint8)
    image[376:424,360:548] = strips[phase*48:(phase+1)*48]
    source = dict(id=0, kind=None, active=False, box=[215,262,149,166])
    target = dict(id=1, kind='boss', active=True, box=[539,366,203,141])
    return image, source, target


@pytest.mark.parametrize('phase', range(5), ids=[s[:8] for s in _FOREGROUND_SOURCE_SHA256])
def test_measured_boss_foreground_preserves_the_observed_bridge(phase):
    from pcr_maa.labyrinth.screen_map_anchor import _connected
    from pcr_maa.labyrinth.screen_map_rails import boss_foot_occlusion
    from pcr_maa.labyrinth.visible_edges import _masks
    image, source, target = _foreground_fixture(phase)
    covered = boss_foot_occlusion(image, target, source)
    assert covered == 70
    lit = _masks(image)[1]
    assert not _connected(lit, source['box'], target['box'], boss_y=395)
    assert _connected(lit, source['box'], target['box'], boss_y=395, occlusion=covered)
    pair, = observe_rails(image, _graph(image, [source,target]))['pairs']
    assert (pair['state'], pair['evidence']) == ('connected', 'bright_ribbon')


@pytest.mark.parametrize('fault', ['dark_bridge', 'gap', 'floating_blob', 'missing_blue_rim', 'wrong_row'])
def test_boss_foreground_binds_both_ends_and_the_exposed_span(fault):
    from pcr_maa.labyrinth.screen_map_anchor import _connected
    from pcr_maa.labyrinth.screen_map_rails import boss_foot_occlusion
    from pcr_maa.labyrinth.visible_edges import _masks
    image, source, target = _foreground_fixture(0)
    if fault == 'dark_bridge':
        image[376:410,366:462] //= 2
    elif fault == 'gap':
        image[376:410,428:449] = 0
    elif fault == 'floating_blob':
        image[378:406,470:544] = 0
        image[385:400,475:515] = (208,70,185)
    elif fault == 'missing_blue_rim':
        image[398:406,483:498] = 0
    else:
        source['box'][1] -= 90
    covered = boss_foot_occlusion(image, target, source)
    if fault in {'floating_blob', 'missing_blue_rim', 'wrong_row'}:
        assert covered == 0
    assert not _connected(_masks(image)[1], source['box'], target['box'],
                          boss_y=395, occlusion=covered)
    pair, = observe_rails(image, _graph(image, [source,target]))['pairs']
    assert pair['state'] != 'connected'


def test_area_two_actual_rails_between_three_event_and_three_battle_platforms(record_testsuite_property):
    # Both archived frames show the same platforms at different animation phases.
    folder = os.environ.get('PCR_LABYRINTH_MAP_EVIDENCE')
    if not folder:
        pytest.skip('requires archived CN area two map screenshots')
    from pcr_maa.labyrinth.screen_map_anchor import ScreenMapAnchor
    reader = ScreenMapAnchor()
    connected = {(1,4), (2,4), (2,5), (3,5), (3,6)}
    # The upper event -> bottom battle corridor crosses other rendered bridges.
    # The native replay of the link preview explicitly returned ambiguous there.
    captures = {
        'area-transition-live-01/after.png':
            'ccc5809293ffa7eb159d9bf76e5daa85ac24bb5d3fc1f1c92c59c2504514cf7c',
        'link-node-live-01/preview-before.png':
            'b383b7d0c005c4b47f67b2202809fcdf18c297bafa99312327fa3598a67d6a59',
    }
    reports = {}
    mismatches = []
    for name, digest in captures.items():
        file = Path(folder)/name
        image = cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)
        graph = reader.read_pixels(image, 2)
        report = observe_rails(image, graph)
        assert report['frame_sha256'] == digest, name
        rows = [p for p in report['pairs'] if p['source'] in (1,2,3)]
        record_testsuite_property('map_rails/' + name, json.dumps(rows, sort_keys=True))
        matrix = {(p['source'], p['target']): (p['state'], p['evidence']) for p in rows}
        reports[name] = {'frame': report['frame_sha256'], 'pairs': matrix}
        if len(rows) != 9 or len(matrix) != 9:
            mismatches.append((name, 'expected nine distinct pairs', len(rows), len(matrix)))
        for source in (1,2,3):
            for target in (4,5,6):
                pair = (source, target)
                expected = {'connected'} if pair in connected else {'disconnected'}
                if pair == (1,6):
                    if name == 'link-node-live-01/preview-before.png':
                        expected = {'unknown'}
                    else:
                        # This frame has no per-pair native receipt yet. This
                        # crossing must never produce a connection in either frame.
                        expected = {'unknown', 'disconnected'}
                observed = matrix.get(pair, ('missing', 'missing_pair'))
                if observed[0] not in expected:
                    mismatches.append((name, pair, expected, observed))
    assert not mismatches, (mismatches, reports)
