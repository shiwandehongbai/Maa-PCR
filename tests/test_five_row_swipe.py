"""Only an observed, ordered overlap can finish a five-stage scan."""
import json
from types import SimpleNamespace

import pytest

from pcr_maa.preset_confirmation import ConfirmationCollector
from pcr_maa.preset_scan import Collector, five_row_thumb, scan_readers


@pytest.mark.parametrize('fault,expected', [
    ('page', []), ('action', ['page']), ('raise_action', ['page']),
    ('restore', ['action', 'page']), ('unregister', ['action', 'page']),
])
def test_only_owned_callbacks_are_released_even_after_restore_error(fault, expected):
    released = []

    def register(name, callback):
        if fault == 'raise_action' and name == 'action':
            raise RuntimeError('registration failed')
        return name != fault

    def unregister(name):
        released.append(name)
        if fault == 'unregister' and name == 'action':
            raise RuntimeError('unregistration failed')
        return True

    resource = SimpleNamespace(register_custom_recognition=register, register_custom_action=register,
                               unregister_custom_recognition=unregister, unregister_custom_action=unregister)
    with pytest.raises(RuntimeError):
        with scan_readers(resource, 'page', object(), 'action', object()):
            if fault == 'restore':
                raise RuntimeError('failed to restore step')
    assert released == expected


SWIPES = [
    (Collector, 'ScanSwipe', [567, 280], [567, 360]),
    (ConfirmationCollector, 'ExecScanSwipe', [570, 233], [570, 313]),
]


def rail(y, height):
    component = dict(box=[1223, y, 3, height], count=3 * height)
    return dict(hit=True, raw=dict(all=[component], filtered=[component], best=component))


def page(collector, kind='top', stages=(1, 2, 3), total=5):
    rows = [dict(title=f'星域6-{stage}', category='深域关卡', difficulty=None, title_score=.99,
                 remaining=3, limit=3, checked=True, count=1, fields_verified=True,
                 ocr_box=[85, (144 if collector is ConfirmationCollector else 240) + i * 86, 110, 22])
            for i, stage in enumerate(stages)]
    data = dict(kind=kind, rows=rows, partial=[], gaps=False, evidence={})
    if collector is ConfirmationCollector:
        data['summary'] = dict(stages=total, times=total, stamina_owned=800,
                               stamina_cost=total * 10, tickets_cost=total)
    else:
        data.update(view='checked', top=kind == 'top', bottom=kind == 'bottom',
                    short=False, top_edge_counts=[])
        if kind == 'top':
            blue, gray = {4: (195, 44), 5: (157, 82), 6: (132, 107)}[total]
            data['evidence'] = dict(ScanRailBlue=rail(246, blue), ScanRailGray=rail(488 - gray, gray),
                ScanSlotGuard=dict(hit=True), ScanCheckedLabel=dict(hit=True), ScanNoRail=dict(hit=False),
                ScanBlueTop=dict(hit=True), ScanGrayBottom=dict(hit=True), ScanGrayTop=dict(hit=False))
    return data


def collect(reader, ctx, data):
    detail = json.dumps(data, ensure_ascii=False)
    return reader.run(ctx, SimpleNamespace(reco_detail=SimpleNamespace(raw_detail={'best': {'detail': detail}})))


class Context:
    def __init__(self, fail_at=None, raises=False):
        self.calls = []
        self.fail_at = fail_at
        self.raises = raises

    def override_pipeline(self, override):
        self.calls.append(override)
        if len(self.calls) == self.fail_at:
            if self.raises:
                raise RuntimeError('override unavailable')
            return False
        return True


@pytest.mark.parametrize('total', [4, 5, 6])
def test_only_five_stage_scrollbar_selects_the_long_first_swipe(total):
    data, reader, ctx = page(Collector, total=total), Collector(), Context()
    assert five_row_thumb(data) is (total == 5)
    assert collect(reader, ctx, data) and not reader.complete
    assert ctx.calls == ([{'ScanSwipe': {'end': [567, 280]}}] if total == 5 else [])


@pytest.mark.parametrize('fault', [
    'missing_rail', 'miss', 'extra_component', 'wrong_count', 'shifted', 'partial', 'all_view',
    'bottom', 'short', 'no_edge_record', 'edge_record',
])
def test_ambiguous_first_page_never_predicts_five_rows(fault):
    data = page(Collector)
    evidence = data['evidence']
    if fault == 'missing_rail':
        del evidence['ScanRailGray']
    elif fault == 'miss':
        evidence['ScanRailBlue']['hit'] = False
    elif fault == 'extra_component':
        evidence['ScanRailGray']['raw']['all'].append(dict(box=[1223, 405, 1, 1], count=1))
    elif fault == 'wrong_count':
        evidence['ScanRailBlue']['raw']['best']['count'] -= 1
    elif fault == 'shifted':
        evidence['ScanRailGray']['raw']['best']['box'][1] += 1
    elif fault == 'partial':
        data['partial'] = [dict(text='星域6-4')]
    elif fault == 'all_view':
        data['view'] = 'all'
    elif fault == 'no_edge_record':
        del data['top_edge_counts']
    elif fault == 'edge_record':
        data['top_edge_counts'] = [dict(remaining=3)]
    else:
        data[fault] = True
    assert not five_row_thumb(data)


@pytest.mark.parametrize('total,category,event', [
    (4, '深域关卡', False), (6, '深域关卡', False), (5, '活动', False),
    (5, '主线关卡', False), (5, '深域关卡', True),
])
def test_confirmation_requires_exactly_five_deep_stages_and_no_event(total, category, event):
    data = page(ConfirmationCollector, total=total)
    if category != '深域关卡':
        data['rows'][-1].update(category=category, difficulty='困难')
    if event:
        data['event_identity'] = dict(layout='story_event_h', period='举办时间：10/0112:00~10/0704:59')
    reader, ctx = ConfirmationCollector(), Context()
    assert collect(reader, ctx, data) and not reader.complete and not ctx.calls


@pytest.mark.parametrize('collector', [Collector, ConfirmationCollector])
def test_offline_reconciliation_and_short_first_read_never_override(collector):
    assert collect(collector(), None, page(collector))
    ctx = Context()
    assert collect(collector(), ctx, page(collector, stages=(1, 2)))
    assert not ctx.calls


@pytest.mark.parametrize('collector,node,long_end,normal_end', SWIPES)
@pytest.mark.parametrize('middle', [False, True])
def test_ordered_overlap_requires_bottom_and_restores_normal_motion_on_intermediate_page(
        collector, node, long_end, normal_end, middle):
    reader, ctx = collector(), Context()
    assert collect(reader, ctx, page(collector)) and not reader.complete
    assert ctx.calls == [{node: {'end': long_end}}]
    if middle:
        assert collect(reader, ctx, page(collector, 'page', (2, 3, 4))) and not reader.complete
        assert ctx.calls == [{node: {'end': long_end}}, {node: {'end': normal_end}}]
    assert collect(reader, ctx, page(collector, 'bottom', (3, 4, 5)))
    assert reader.complete and reader.reason is None
    assert ctx.calls == [{node: {'end': long_end}}, {node: {'end': normal_end}}]
    assert reader.restore_swipe is None
    assert [row['title'] for row in reader.rows] == [f'星域6-{stage}' for stage in range(1, 6)]


@pytest.mark.parametrize('collector,node,long_end,normal_end', SWIPES)
def test_interrupted_after_first_swipe_keeps_exact_restore_for_cleanup(collector, node, long_end, normal_end):
    reader, ctx, resource = collector(), Context(), Context()
    assert reader.first_swipe(page(collector)) == (node, long_end, normal_end)
    assert collect(reader, ctx, page(collector))
    assert reader.restore_swipe == {node: {'end': normal_end}}
    assert reader.restore_step(resource) and reader.restore_step(resource)
    assert resource.calls == [{node: {'end': normal_end}}]
    assert reader.restore_swipe is None and not reader.complete


def test_confirmation_rejected_before_collect_still_restores_during_cleanup():
    reader, ctx = ConfirmationCollector(), Context()
    assert collect(reader, ctx, page(ConfirmationCollector))
    assert not collect(reader, ctx, page(ConfirmationCollector, 'bottom', (3, 4, 5), total=6))
    assert reader.reason == 'summary_changed' and not reader.complete
    assert reader.restore_step(ctx)
    assert ctx.calls == [{'ExecScanSwipe': {'end': [570, 233]}}, {'ExecScanSwipe': {'end': [570, 313]}}]


@pytest.mark.parametrize('collector', [Collector, ConfirmationCollector])
def test_sixth_row_aborts_without_another_swipe(collector):
    reader, ctx = collector(), Context()
    assert collect(reader, ctx, page(collector))
    assert collect(reader, ctx, page(collector, 'page', (3, 4, 5)))
    assert not collect(reader, ctx, page(collector, 'page', (5, 6)))
    assert not reader.complete and reader.reason == 'incomplete_five_row_scan'


@pytest.mark.parametrize('collector', [Collector, ConfirmationCollector])
def test_old_row_cannot_reappear_after_an_ordered_seam(collector):
    reader, ctx = collector(), Context()
    assert collect(reader, ctx, page(collector))
    assert collect(reader, ctx, page(collector, 'page', (2, 3, 4)))
    assert not collect(reader, ctx, page(collector, 'bottom', (4, 1, 5)))
    assert not reader.complete and reader.reason == 'incomplete_five_row_scan'


@pytest.mark.parametrize('collector', [Collector, ConfirmationCollector])
@pytest.mark.parametrize('tail', [(4, 5), (2, 4, 5), (4, 3, 5), (3, 4), (3, 2, 4)])
def test_no_overlap_out_of_order_or_missing_last_stage_cannot_complete(collector, tail):
    reader, ctx = collector(), Context()
    assert collect(reader, ctx, page(collector))
    assert not collect(reader, ctx, page(collector, 'bottom', tail))
    assert not reader.complete and reader.reason


@pytest.mark.parametrize('collector,node,long_end,normal_end', SWIPES)
@pytest.mark.parametrize('fail_at', [1, 2])
@pytest.mark.parametrize('raises', [False, True])
def test_failed_override_or_restore_stops_the_callback(collector, node, long_end, normal_end, fail_at, raises):
    reader, ctx = collector(), Context(fail_at=fail_at, raises=raises)
    if fail_at == 2:
        assert collect(reader, ctx, page(collector))
        data = page(collector, 'page', (2, 3, 4))
    else:
        data = page(collector)
    assert not collect(reader, ctx, data)
    assert len(ctx.calls) == fail_at and not reader.complete and reader.reason
    assert ctx.calls[0] == {node: {'end': long_end}}
    resource = Context()
    assert reader.restore_step(resource)
    assert resource.calls == [{node: {'end': normal_end}}]
