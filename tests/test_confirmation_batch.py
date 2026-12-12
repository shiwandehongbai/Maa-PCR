"""A composite can replace transport but never infer an unread confirmation field."""
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pcr_maa import preset_confirmation as confirmation
from pcr_maa.frame_recognition import _FrameContext
from test_r39_recognition import PIPELINE, args, confirmation_context, found


GROUPS = {
    'ExecSummaryGroup': list(confirmation.SUMMARY.values()),
    'ExecRowGroup': list(confirmation.ROW_FIELDS),
    'ExecDeepRowGroup': list(confirmation.ROW_FIELDS[1:]),
}


class Grouped(_FrameContext):
    """Emulate an ordered native And, including its first failing child."""
    def __init__(self, source, mutate=None):
        self.source = source
        self.get_node_data = source.get_node_data
        self.mutate = mutate
        self.requests = []

    def run_recognition(self, name, image, override=None):
        self.requests.append(name)
        if name not in GROUPS:
            return self.source.run_recognition(name, image, override)
        rows = []
        for field in PIPELINE[name]['all_of']:
            child = self.source.run_recognition(field, image, {field: override[field]} if override else None)
            best = child.raw_detail['best']
            rows.append(dict(name=field, algorithm='OCR', reco_id=10 + len(rows),
                             box=best['box'] if child.hit else None, detail=child.raw_detail))
            if not child.hit:
                break
        group = SimpleNamespace(algorithm='And', reco_id=1, hit=child.hit, raw_detail=rows)
        return self.mutate(name, group) if self.mutate else group


def source(rows=1, **results):
    ctx = confirmation_context(rows)
    ctx.results.update(results)
    for name in set(GROUPS['ExecSummaryGroup'] + GROUPS['ExecRowGroup']):
        raw = ctx.results[name].raw_detail
        raw.update(all=raw['filtered'], best=next(iter(raw['filtered']), None))
    return ctx


def compare(ctx, **options):
    old = deepcopy(ctx)
    grouped = Grouped(ctx)
    frame = args()
    expected = confirmation.ConfirmationPage(**options).analyze(old, frame)
    actual = confirmation.ConfirmationPage(**options).analyze(grouped, frame)
    assert actual and expected and actual.detail == expected.detail
    # Compare all executed node names and the exact per-row overrides.
    assert [(n, o) for n, _, o in ctx.calls] == [(n, o) for n, _, o in old.calls]
    assert all(image is frame.image for _, image, _ in ctx.calls)
    return actual.detail, grouped.requests


def test_batch_pipeline_is_read_only_and_uses_original_nodes_in_order():
    for entry, names in GROUPS.items():
        assert PIPELINE[entry] == dict(recognition='And', all_of=names, action='DoNothing',
                                      next=[], pre_delay=0, post_delay=0)
        assert all(PIPELINE[name]['recognition'] == 'OCR' for name in names)


@pytest.mark.parametrize('deep', [False, True])
def test_summary_and_each_dynamic_row_reuse_exact_original_evidence(deep):
    ctx = source(3, ExecRowCategory=found('深域关卡' if deep else '主线关卡'))
    detail, requests = compare(ctx)
    assert requests.count('ExecSummaryGroup') == 1
    assert requests.count('ExecDeepRowGroup' if deep else 'ExecRowGroup') == 3
    assert not set(requests).intersection(GROUPS['ExecSummaryGroup'] + GROUPS['ExecRowGroup'])
    assert all(('ExecRowDifficulty' in row['field_evidence']) != deep for row in detail['rows'])


def test_missing_ticket_count_reads_alternate_then_only_unexecuted_suffix():
    ctx = source(ExecConfirmTickets=found(hit=False), NormalTickets=found('3'))
    detail, requests = compare(ctx)
    assert detail['summary']['tickets_cost'] == 3
    start = requests.index('ExecSummaryGroup')
    assert requests[start:start+5] == ['ExecSummaryGroup', 'NormalTickets', 'ExecOwnedStamina',
                                      'ExecStageTotal', 'ExecTimesTotal']
    assert Counter(n for n, _, _ in ctx.calls)['ExecConfirmTickets'] == 1


def test_normal_count_and_infinity_evidence_survive_short_circuit():
    ctx = source(ExecRowDifficulty=found('普通'), ExecRowCount=found(hit=False),
                 NormalRowCount=found('3'), ExecRowRemaining=found(hit=False),
                 NormalInfinity=found(words=[dict(box=[600, 180, 20, 10])]), NormalInfinityHole=found())
    detail, requests = compare(ctx)
    assert detail['rows'][0]['unlimited']
    assert requests.count('NormalInfinityHole') == 2
    assert requests[-1] == 'ExecRowSkipLabel'


def test_event_map_count_alternate_still_uses_the_row_anchor():
    ctx = source(ExecRowCategory=found('活动'), ExecRowDifficulty=found('困难'),
                 ExecRowCount=found(hit=False), NormalRowCount=found('3'))
    detail, requests = compare(ctx, event=True, map_name='测试')
    assert detail['rows'][0]['count'] == 3
    assert requests[-4:] == ['ExecRowGroup', 'NormalRowCount', 'ExecRowRemaining', 'ExecRowSkipLabel']


@pytest.mark.parametrize('stop', ['ExecUnsafeStop', 'ExecConfirmHeader', 'ExecConfirmStamina'])
def test_veto_or_unreadable_amount_never_starts_reading_rows(stop):
    ctx = Grouped(source(**{stop: found(hit=stop == 'ExecUnsafeStop')}))
    assert confirmation.ConfirmationPage().analyze(ctx, args()) is None
    assert ('ExecSummaryGroup' in ctx.requests) == (stop == 'ExecConfirmStamina')
    assert 'ExecRowsOCR' not in ctx.requests


@pytest.mark.parametrize('veto', [None, found('购买', hit=False)])
def test_missing_or_contradictory_veto_never_clears_the_guard(veto):
    ctx = Grouped(source(ExecUnsafeStop=veto))
    assert confirmation.ConfirmationPage().analyze(ctx, args()) is None
    assert ctx.requests[-1] == 'ExecUnsafeStop'


@pytest.mark.parametrize('fault', ['missing', 'reorder', 'truncated', 'duplicate_id',
                                   'missing_detail', 'false_hit', 'wrong_box'])
def test_invalid_batch_never_retried_or_accepted(fault):
    def mutate(name, group):
        if name != 'ExecRowGroup':
            return group
        if fault == 'missing':
            return None
        if fault == 'reorder':
            group.raw_detail.reverse()
        elif fault == 'truncated':
            group.raw_detail.pop()
        elif fault == 'duplicate_id':
            group.raw_detail[1]['reco_id'] = group.raw_detail[0]['reco_id']
        elif fault == 'missing_detail':
            del group.raw_detail[1]['detail']['all']
        elif fault == 'false_hit':
            group.raw_detail[1]['detail']['filtered'] = []
        else:
            group.raw_detail[1]['box'] = [5, 1, 20, 20]
        return group
    ctx = Grouped(source(), mutate)
    assert confirmation.ConfirmationPage().analyze(ctx, args()) is None
    assert ctx.requests[-1] == 'ExecRowGroup'


def test_expired_group_clears_stability_and_stops_before_next_request(monkeypatch):
    clock = [0]
    monkeypatch.setattr(confirmation.time, 'monotonic', lambda: clock[0])
    def expire(name, result):
        clock[0] = 10
        return result
    page = confirmation.ConfirmationPage(stable_short=True)
    page.short_deadline = 10
    assert page.analyze(Grouped(source()), args()) is None and page._short_signature
    ctx = Grouped(source(), expire)
    assert page.analyze(ctx, args()) is None and page._short_signature is None
    assert ctx.requests[-1] == 'ExecSummaryGroup'
