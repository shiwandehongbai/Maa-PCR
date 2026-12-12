"""Synthetic contracts for grouped recognition and cheap preset layout vetoes."""
import json
from types import SimpleNamespace

import pytest

from pcr_maa import frame_recognition, home_guard, native, preset_scan
from test_r39_recognition import Context, args, found


class GroupReader(frame_recognition._FrameContext):
    """Record a single grouped request without a native controller or image buffer."""
    def __init__(self, method, hit, rows):
        self.group = SimpleNamespace(algorithm=method, hit=hit, raw_detail=rows, reco_id=99)
        self.calls = []

    def run_recognition(self, name, image, override=None):
        self.calls.append((name, image, override))
        return self.group


def ocr(name, rid, hit):
    word = dict(box=[10, 20, 30, 40], text='3', score=.99)
    return dict(name=name, algorithm='OCR', reco_id=rid, box=word['box'] if hit else None,
                detail=dict(all=[word], filtered=[word] if hit else [], best=word if hit else None))


FIELDS = [('First', 'OCR'), ('Second', 'OCR')]


@pytest.mark.parametrize('method,hits,accepted', [
    ('And', [False], False), ('And', [True, False], False), ('And', [True, True], True),
    ('Or', [True], True), ('Or', [False, True], True), ('Or', [False, False], False),
])
def test_group_returns_exactly_the_executed_prefix(method, hits, accepted):
    rows = [ocr(FIELDS[i][0], i + 1, hit) for i, hit in enumerate(hits)]
    ctx = GroupReader(method, accepted, rows)
    frame, override = object(), {'Second': {'roi': [1, 2, 3, 4]}}
    result = frame_recognition.composite_results(ctx, 'Probe', frame, method, FIELDS, override)
    assert ctx.calls == [('Probe', frame, override)]
    assert list(result) == [row['name'] for row in rows]
    for row, child in zip(rows, result.values()):
        assert child.reco_id == row['reco_id'] and child.algorithm == 'OCR'
        assert child.hit == (row['box'] is not None) and (child.box is not None) == child.hit
        assert child.raw_detail == row['detail']


def test_unsupported_group_reader_does_not_send_a_request():
    ctx = Context()
    assert frame_recognition.composite_results(ctx, 'Probe', object(), 'Or', FIELDS) is None
    assert not ctx.calls


@pytest.mark.parametrize('method,hits,group_hit', [
    ('And', [], True), ('And', [True], True), ('Or', [False], False),
    ('And', [False, True], False), ('Or', [True, False], True),
    ('And', [True, True], False), ('Or', [False, False], True),
])
def test_group_rejects_missing_extra_or_contradictory_results(method, hits, group_hit):
    rows = [ocr(FIELDS[i][0], i + 1, hit) for i, hit in enumerate(hits)]
    ctx = GroupReader(method, group_hit, rows)
    with pytest.raises(ValueError):
        frame_recognition.composite_results(ctx, 'Probe', object(), method, FIELDS)
    assert len(ctx.calls) == 1


@pytest.mark.parametrize('fault', [
    dict(name='First'), dict(algorithm='ColorMatch'), dict(reco_id=1), dict(reco_id=99),
    dict(reco_id=True), dict(reco_id=0), dict(box=[1, 2, False, 4]), dict(box=[1, 2]),
    dict(box=None), dict(box=[1, 2, 3, 4]), dict(detail=None), dict(detail={}),
])
def test_group_rejects_wrong_child_identity_or_geometry(fault):
    rows = [ocr('First', 1, True), ocr('Second', 2, True)]
    rows[1].update(fault)
    with pytest.raises(ValueError):
        frame_recognition.composite_results(GroupReader('And', True, rows), 'Probe', object(), 'And', FIELDS)


@pytest.mark.parametrize('fault', [
    dict(all=None), dict(all=[None]), dict(filtered=None), dict(filtered=[1]),
    dict(filtered=[]), dict(best=None), dict(best=dict(box=[10, 20, 30, 40], text='4')),
])
def test_ocr_hit_requires_consistent_filtered_and_best_evidence(fault):
    row = ocr('First', 1, True)
    row['detail'].update(fault)
    with pytest.raises(ValueError):
        frame_recognition.composite_results(GroupReader('Or', True, [row]), 'Probe', object(), 'Or', FIELDS)


def home_misses():
    tabs = [ocr('HomeNoticeUpdatesText', 4, False), ocr('HomeNoticeCalendarText', 5, False)]
    busy = ocr('HomeDataConnection', 3, False)
    busy['detail']['all'][0].update(box=[980, 15, 285, 65], text='', score=0.)
    return [dict(name='HomeKnownLargePanel', algorithm='And', reco_id=1, box=None, detail=[]),
            dict(name='HomeNoticeTabs', algorithm='Or', reco_id=2, box=None, detail=tabs), busy]


def test_home_group_preserves_individual_readbacks_and_uses_only_the_callback_frame():
    rows, frame = home_misses(), args()
    pipeline = json.loads((native.RESOURCE / 'pipeline/presets.json').read_text(encoding='utf-8'))
    assert pipeline['HomeObstructions'] == dict(recognition='Or', any_of=[r['name'] for r in rows],
                                                action='DoNothing', next=[])
    legacy = Context({r['name']: SimpleNamespace(algorithm=r['algorithm'], hit=False,
                       raw_detail=r['detail'], reco_id=r['reco_id']) for r in rows})
    guard = home_guard.HomeNoKnownLargePanel()
    expected = guard.analyze(legacy, frame)
    ctx = GroupReader('Or', False, rows)
    actual = guard.analyze(ctx, frame)
    assert expected and actual and actual.detail == expected.detail and actual.box == expected.box
    assert [name for name, _, _ in legacy.calls] == [row['name'] for row in rows]
    assert ctx.calls == [('HomeObstructions', frame.image, None)]


@pytest.mark.parametrize('fault', ['panel', 'notice', 'busy', 'missing', 'malformed', 'one_tab', 'bad_roi'])
def test_home_obstruction_or_invalid_evidence_never_falls_back_to_individual_reads(fault):
    rows, frame = home_misses(), args()
    if fault in ('panel', 'notice'):
        rows = rows[:1 if fault == 'panel' else 2]
        rows[-1]['box'] = [10, 20, 30, 40]
    elif fault == 'busy':
        rows[-1] = ocr('HomeDataConnection', 3, True)
    elif fault == 'malformed':
        rows[0]['detail'] = [None]
    elif fault == 'one_tab':
        rows[1]['detail'].pop()
    elif fault == 'bad_roi':
        rows[2]['detail']['all'][0]['box'][0] += 1
    ctx = GroupReader('Or', fault in ('panel', 'notice', 'busy'), rows)
    if fault == 'missing':
        ctx.group = None
    assert home_guard.HomeNoKnownLargePanel().analyze(ctx, frame) is None
    assert ctx.calls == [('HomeObstructions', frame.image, None)]


@pytest.mark.parametrize('kind,passed,expected', [
    ('short', [], ['ScanNoRail']),
    ('bottom', [], ['ScanGrayTop']),
    ('bottom', ['ScanGrayTop'], ['ScanGrayTop', 'ScanBlueBottom']),
])
def test_failed_preset_layout_skips_slot_and_ocr(kind, passed, expected):
    ctx = Context({name: found() for name in passed})
    assert preset_scan.Page().analyze(ctx, args(kind)) is None
    assert [name for name, _, _ in ctx.calls] == expected


@pytest.mark.parametrize('kind,layout', [
    ('short', ['ScanNoRail']),
    ('bottom', ['ScanGrayTop', 'ScanBlueBottom', 'ScanRailBlue', 'ScanRailGray']),
])
def test_preset_layout_hit_still_requires_slot_and_keeps_original_evidence(kind, layout):
    frame = args(kind)
    ctx = Context({name: found(name) for name in layout})
    page = preset_scan.Page()
    assert page.analyze(ctx, frame) is None
    assert ctx.calls[-1][0] == 'ScanSlotGuard'
    ctx.calls.clear()
    words = [dict(text=text, score=.98, box=[x, y, 50, 18]) for text, x, y in (
        ('测试1-1', 80, 240), ('主线关卡', 90, 270), ('困难', 245, 270), ('3/3', 590, 270))]
    glyph = dict(box=[1108, 242, 56, 40], count=1000)
    ctx.results.update(ScanSlotGuard=found(), ScanCheckedLabel=found(), ScanOCR=found(words=words),
                       ScanCheckGlyph=SimpleNamespace(hit=True, raw_detail=dict(best=glyph, filtered=[glyph])))
    detail = page.analyze(ctx, frame).detail
    assert detail['kind'] == kind and not detail['gaps'] and detail[kind]
    assert len(detail['rows']) == 1 and detail['rows'][0]['checked'] and detail['rows'][0]['remaining'] == 3
    calls = [name for name, _, _ in ctx.calls]
    assert all(image is frame.image for _, image, _ in ctx.calls)
    for name in [*layout, 'ScanSlotGuard', 'ScanCheckedLabel', 'ScanOCR', 'ScanCheckGlyph']:
        assert calls.count(name) == 1
        assert detail['evidence'][name] == dict(hit=True, raw=ctx.results[name].raw_detail)
