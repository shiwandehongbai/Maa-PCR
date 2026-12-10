from pathlib import Path
import re
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pytest

from maa.custom_recognition import CustomRecognition

from pcr_maa import native
from pcr_maa.labyrinth import screen_inventory_gold as hud
from pcr_maa.replay import SavedImages


DATA = Path(__file__).parent / 'data'


class MapCounterProbe(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.result = None

    def analyze(self, context, argv):
        started = perf_counter()
        self.result = hud.read_map_status(context, argv.image)
        print('map counters', self.result, f'{perf_counter() - started:.3f}s', flush=True)
        return self.AnalyzeResult(box=[0, 0, 1, 1], detail=self.result)


def test_map_counters_on_game_frames():
    starting = {'unit_count': 3, 'relic_count': 1, 'gold': 2000}
    after_arena = {'unit_count': 10, 'relic_count': 1, 'gold': 4580}
    frames = {
        DATA / 'labyrinth-map-portal-20261102.png': {'unit_count': 31, 'relic_count': 14, 'gold': 4220},
        DATA / 'labyrinth-map-ex-20261022-target.png': {'unit_count': 14, 'relic_count': 3, 'gold': 4290},
        DATA / 'labyrinth-shop-relics-20261108.png': {},
        DATA / 'labyrinth-shop-relics-confirm-20261108.png': {},
        # Unchanged HUD pixels from the first complete map after cancelling the R29 move preview.
        DATA / 'labyrinth-map-hud-20261128.png': starting,
        DATA / 'labyrinth-map-gold-r104.png': after_arena,
        DATA / 'labyrinth-map-inventory-r190.png': dict(gold=6380, unit_count=17, relic_count=3),
        DATA / 'labyrinth-map-inventory-r511.png': dict(gold=5960, unit_count=36, relic_count=11),
    }
    local = DATA.parents[1] / '.runtime/clan-nov28/lab-onsite/frames/normalized'
    for path in local.glob('guild5-region5-natural-start-*.png'):
        frames[path] = dict(gold=5960, unit_count=36, relic_count=11)
    for name in ('guild3-map-cancel-preview.png', 'guild3-active-map-to-labhome-before.png'):
        if (local / name).is_file():
            frames[local / name] = starting
    gui = DATA.parents[1] / '.runtime/clan-nov28/integration/lab/app/.runtime/labyrinth-work/runs'
    for path in (gui / '3e1474cef1464377a438936ae867f012/screen-frames/01-map-86290c394a97.png',
                 local / 'guild3-after-physical-inventory.png'):
        if path.is_file():
            frames[path] = starting
    for name, gold, units in (('guild3-first-win-map-live.png', 2770, 4),
                              ('guild5-second-battle-reward.png', 3570, 9),
                              ('guild5-r86-return-centered.png', 3570, 9),
                              ('guild5-event-200-recovered-map.png', 4580, 10)):
        if (local / name).is_file():
            frames[local / name] = dict(gold=gold, unit_count=units, relic_count=1)
    for path in local.glob('guild5-r104-gold-stable-*.png'):
        frames[path] = after_arena
    for path in (*local.glob('guild5-r190-map-count17-*.png'),
                 local / 'guild5-r190-centered-source.png', local / 'guild5-r190-event-map-initial.png'):
        if path.is_file():
            frames[path] = dict(gold=6380, unit_count=17, relic_count=3)
    replay = SavedImages([[native.read_image(path)] for path in frames])
    holder = MapCounterProbe()
    resource = native.load_resource(cpu_only=True)
    hud.install(resource)
    assert resource.register_custom_recognition('ScreenCountProbe', holder)
    assert resource.override_pipeline({'CountProbe': dict(recognition='Custom',
        custom_recognition='ScreenCountProbe', action='DoNothing', next=[], timeout=0)})
    tasker = native.bind(resource, replay)
    try:
        actual = {}
        for index, name in enumerate(frames):
            replay.stage = index
            assert native.run(tasker, 'CountProbe')['native_ok']
            actual[name] = holder.result
        assert actual == frames
        assert replay.clicks == [] and replay.swipes == []
    finally:
        native.stop_tasker(tasker)


def test_map_gold_is_an_integer_with_consistent_three_digit_groups():
    assert all(re.fullmatch(hud._AMOUNT, s) for s in ('0', '2000', '2.000', '4,290', '12.345.000'))
    assert not any(re.fullmatch(hud._AMOUNT, s) for s in ('2.00', '2.000,123', '0.200', '.000', '2.'))


def test_coin_ink_uses_whole_label_and_excludes_the_neighboring_chest_count():
    image = native.read_image(DATA / 'labyrinth-map-gold-r104.png')
    roi = hud._FIELDS['gold'][2]
    tight, layout = hud._coin_ink_layout(image, roi)
    assert tight == [1103, 22, 56, 23] and layout == '#,###'
    image[18:46, 1020:1164] = 255
    assert image[20:44, 910:961].any()  # The neighboring chest still shows 2.
    assert hud._coin_ink_layout(image, roi) is None


def test_weak_digit_requires_a_single_matching_glyph_and_exact_native_box():
    roi = hud._FIELDS['relic_count'][2]
    one = native.read_image(DATA / 'labyrinth-map-hud-20261128.png')
    fourteen = native.read_image(DATA / 'labyrinth-map-portal-20261102.png')
    word = dict(box=roi, score=.232282, text='1')
    def observation(candidate):
        return SimpleNamespace(raw_detail={'all': [candidate], 'filtered': []})
    assert hud._corroborated_badge(observation(word), one, roi) == word
    assert hud._corroborated_badge(observation(dict(word, text='2')), one, roi) is None
    assert hud._corroborated_badge(observation(dict(word, box=[173, 654, 25, 22])), one, roi) is None
    assert hud._corroborated_badge(observation(word), fourteen, roi) is None


@pytest.mark.parametrize('candidate,mask_word,colour_word,other_digit,partial_roi,expected', [
    ('7', '7', '7', False, False, 7),
    ('7', '7', '1', False, False, None),
    ('1', '7', '7', False, False, None),
    ('HP', '7', '7', False, False, None),
    ('7', '7', '7', True, False, None),
    ('7', '7', '7', False, True, None),
])
def test_badge_rim_bridge_requires_a_complete_corroborated_digit(candidate, mask_word, colour_word,
                                                                 other_digit, partial_roi, expected):
    roi = hud._FIELDS['unit_count'][2]
    x, y = roi[:2]
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    crop = image[y - 1:y + 23, x - 16:x + 26]
    crop[:, 12:25] = 245
    crop[6, 25:28] = 150
    crop[6:8, 28:36] = 220
    for row in range(8, 19):
        left = 34 - (row - 8) // 2
        crop[row, left:left + 2] = 220
    if other_digit:
        crop[6:19, 26] = 220

    def result(word, box):
        item = dict(text=word, box=box, score=.9)
        return SimpleNamespace(hit=True, raw_detail={'all': [item], 'filtered': [item]}, reco_id=1)

    expected_node = hud._PREFIX + 'Units'
    crops = iter((mask_word, colour_word))

    def recognize(node, source, override):
        assert node == expected_node
        box = override[node]['roi']
        assert box == [0, 0, source.shape[1], source.shape[0]]
        return result(next(crops), box)

    context = SimpleNamespace(run_recognition=recognize)
    first_box = [*roi[:2], roi[2] - 1, roi[3]] if partial_roi else roi
    assert hud._read_badge(context, image, 'unit_count', result(candidate, first_box)) == expected


@pytest.mark.parametrize('colour_word,expected', [('12', 12), ('13', None)])
def test_weak_multiple_badge_digits_use_tight_corroborating_crops(monkeypatch, colour_word, expected):
    roi = hud._FIELDS['relic_count'][2]
    x, y = roi[:2]
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    crop = image[y - 1:y + 23, x - 16:x + 26]
    crop[6:19, 20:24] = 240
    crop[6:19, 27:36] = 240
    nominal = SimpleNamespace(hit=False, raw_detail={'all': [dict(text='12', box=roi, score=.75)], 'filtered': []})
    monkeypatch.setattr(hud, '_matches_badge_templates', lambda *args: False)
    readings = iter(('12', colour_word))

    def recognize(node, source, override):
        assert node == hud._PREFIX + 'Relics'
        box = [0, 0, 60, 57]
        assert source.shape == (57, 60, 3) and override[node]['roi'] == box
        word = dict(text=next(readings), box=box, score=.93)
        return SimpleNamespace(hit=True, raw_detail={'all': [word], 'filtered': [word]}, reco_id=1)

    context = SimpleNamespace(run_recognition=recognize)
    assert hud._read_badge(context, image, 'relic_count', nominal) == expected
