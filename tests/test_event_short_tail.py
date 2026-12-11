"""Short event-list boundary checks through Maa, with no device or game input."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.event_native import EventPage
from test_pixel_free_resources import native_probe
from test_r39_recognition import Context, found


TAIL = [60, 448, 1140, 49]


@pytest.mark.parametrize('pixels,expected', [(297, True), (289, False)])
def test_dimmed_hard_badge_accepts_small_color_variation(pixels, expected):
    image = np.full((720, 1280, 3), 247, dtype=np.uint8)
    badge = np.full((320, 3), 247, dtype=np.uint8)
    badge[:pixels] = [123, 95, 149]
    image[242:252, 239:271] = badge.reshape((10, 32, 3))

    def observe(context, argv):
        result = context.run_recognition('EventExhaustedHardDimBadge', argv.image)
        return bool(result and result.hit)

    assert native_probe(image, observe, f'event-exhausted-hard-badge-{pixels}') is expected


@pytest.mark.parametrize('gray', [240, 244, 247, 250])
def test_complete_neutral_short_tail(gray):
    image = np.full((720, 1280, 3), gray, dtype=np.uint8)
    assert tail_hit(image, f'neutral-{gray}')


def tail_hit(image, label):
    def observe(context, argv):
        result = context.run_recognition('EventShortBlankTail', argv.image, {
            'EventShortBlankTail': {'roi': TAIL, 'count': TAIL[2] * TAIL[3]}})
        return bool(result and result.hit)
    return native_probe(image, observe, 'event-short-tail-' + label)


@pytest.mark.parametrize('fault', ['dark', 'below_range', 'above_range', 'white',
                                   'tinted', 'extra_row', 'one_dark_pixel', 'one_white_pixel'])
def test_short_tail_requires_the_entire_blank_surface(fault):
    image = np.full((720, 1280, 3), 247, dtype=np.uint8)
    if fault in ('dark', 'below_range', 'above_range', 'white'):
        image[:] = {'dark': 0, 'below_range': 239, 'above_range': 251, 'white': 255}[fault]
    elif fault == 'tinted':
        image[:] = [240, 240, 255]
    elif fault == 'extra_row':
        image[455:490, 60:1200] = 255
    else:
        image[490, 1000] = 0 if fault == 'one_dark_pixel' else 255
    assert not tail_hit(image, fault)


@pytest.mark.parametrize('map_name,tail_blank,exhausted,expected', [
    ('缪斯镇', True, False, True),
    ('缪斯镇', True, True, True),
    ('其他地图', True, False, False),
    (None, True, False, False),
    ('缪斯镇', False, False, False),
])
def test_short_map_list_requires_matching_titles_and_blank_tail(map_name, tail_blank, exhausted, expected):
    pipeline = json.loads((native.RESOURCE / 'pipeline/event.json').read_text(encoding='utf-8'))
    titles = ['缪斯镇1-5', '缪斯镇1-3', '缪斯镇1-1']
    title_positions = [200, 286, 372]

    class MapList(Context):
        def get_node_data(self, name):
            return pipeline[name]

    def checked(name, override):
        x, y, _, _ = override[name]['roi']
        part = dict(box=[x + 10, y + 10, 56, 40], count=1000)
        return SimpleNamespace(hit=True, raw_detail=dict(best=part, filtered=[part]))

    def exhausted_badge(_, override):
        first_row = title_positions[0]
        text_top = override['EventExhaustedHardText']['roi'][1]
        badge_top = override['EventExhaustedHardDimBadge']['roi'][1]
        return found(hit=text_top > first_row + 41 and badge_top > first_row + 43)

    counter = '0/3' if exhausted else '3/3'
    context = MapList(dict(
        EventListGuard=found(), EventCheckedLabel=found(), EventRowCategory=found('活动'),
        EventRowDifficulty=found('困难', hit=not exhausted), EventRowRemaining=found(counter),
        EventRowExhausted=found('已无剩余挑战次数'), EventExhaustedHard=exhausted_badge,
        ScanCheckGlyph=checked,
        EventRowsOCR=found(words=[dict(text=title, box=[80, y, 115, 24], score=.98)
                                 for title, y in zip(titles, title_positions)]),
        EventCountersOCR=found(words=[dict(text=counter, box=[605, y + 35, 29, 21], score=.98)
                                     for y in title_positions]),
        EventShortBlankTail=found(hit=tail_blank)))
    page = EventPage(map_name=map_name).read(context, SimpleNamespace(
        custom_recognition_param=json.dumps('short'), image=None))
    if not expected:
        assert page is None
    else:
        assert page is not None and not page.detail['gaps']
        assert [row['title'] for row in page.detail['rows']] == titles
        assert all(row['checked'] and row['difficulty'] == '困难' and row['limit'] == 3
                   and row['remaining'] == (0 if exhausted else 3) for row in page.detail['rows'])


@pytest.mark.private_replay
@pytest.mark.parametrize('case', ['original', 'gray_240', 'gray_244', 'gray_250',
                                  'extra_row', 'clipped_tail', 'missing_title',
                                  'missing_counter', 'unchecked', 'missing_identity'])
def test_saved_story_list_keeps_row_and_boundary_guards(case):
    project = Path(os.environ.get('PCR_FEEDBACK_PROJECT', str(native.ROOT)))
    path = project / '.runtime/pilot-readiness-20261002/live-event-preview-20261002/05-checked-list/after.png'
    if not path.is_file():
        pytest.skip('Private original frame unavailable; no device fallback')
    image = native.read_image(path)
    if case.startswith('gray_'):
        image[448:497, 60:1200] = int(case.split('_')[1])
    elif case == 'extra_row':
        image[455:490, 60:1200] = 255
    elif case == 'clipped_tail':
        image[495:497, 60:1200] = 0
    elif case == 'missing_title':
        image[195:228, 65:530] = 255
    elif case == 'missing_counter':
        image[230:263, 585:650] = 255
    elif case == 'unchecked':
        image[193:269, 1098:1178] = 255
    # This synthetic identity only selects the story reader, not a live event.
    identity = dict(layout='story_event_h', period='举办时间：10/0112:00~10/0704:59')
    reader = EventPage(None if case == 'missing_identity' else identity)

    def observe(context, argv):
        argv.custom_recognition_param = json.dumps('short')
        page = reader.analyze(context, argv)
        if page is None:
            return None
        return json.loads(page.detail) if isinstance(page.detail, str) else page.detail

    page = native_probe(image, observe, 'event-short-list-' + case)
    if case == 'original' or case.startswith('gray_'):
        assert page is not None and not page['gaps']
        assert [row['title'] for row in page['rows']] == [
            '活动关卡H-3', '活动关卡H-2', '活动关卡H-1']
        assert all(row['checked'] and row['remaining'] == row['limit'] == 3
                   and row['category'] == '活动' and row['difficulty'] == '困难'
                   for row in page['rows'])
        assert page['evidence']['EventShortBlankTail']['hit']
    else:
        assert page is None


@pytest.mark.private_replay
@pytest.mark.parametrize('gray', [247, 244])
def test_saved_short_list_completes_without_input(gray):
    from pcr_maa.event_native import NativeEvent
    from pcr_maa.replay import SavedImages

    project = Path(os.environ.get('PCR_FEEDBACK_PROJECT', str(native.ROOT)))
    path = project / '.runtime/pilot-readiness-20261002/live-event-preview-20261002/05-checked-list/after.png'
    if not path.is_file():
        pytest.skip('Private original frame unavailable; no device fallback')
    image = native.read_image(path)
    image[448:497, 60:1200] = gray

    class NoInput(SavedImages):
        def forbidden(self, *args):
            pytest.fail('Short checked list reading must not send input')
        click = swipe = forbidden

    controller = NoInput([[image]])
    port = NativeEvent(native.bind(native.load_resource(), controller), start='event')
    port.event_identity = dict(layout='story_event_h', period='举办时间：10/0112:00~10/0704:59')
    result = port.read_list()
    assert result['native_ok'] and result['event_verified'] and result['list_complete']
    assert result['incomplete_reason'] is None and result['view'] == 'checked'
    assert len(result['rows']) == 3 and len(result['pages']) == 1
    assert result['pages'][0]['kind'] == 'short'
    assert not controller.clicks and not controller.swipes
