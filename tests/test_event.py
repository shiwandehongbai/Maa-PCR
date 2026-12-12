"""Business counterexamples use explicitly synthetic ports, never device I/O."""
from copy import deepcopy
import pytest
from pcr_maa.preset_execution import Journal


@pytest.fixture(autouse=True)
def frozen_game_clock(monkeypatch):
    from pcr_maa import event, game_day
    from test_game_day_policy import freeze
    freeze(monkeypatch, event, '2026-09-23T14:00:00+08:00')
    freeze(monkeypatch, game_day, '2026-09-23T14:00:00+08:00')


def reading(remaining=3):
    return dict(native_ok=True, event_verified=True, list_complete=True, view='checked',
                incomplete_reason=None, rows=[dict(title=f'示例活动1-{i}', category='活动',
                difficulty='困难', limit=3, remaining=remaining, checked=True, title_score=.99)
                for i in range(1, 6)])


class Port:
    def __init__(self):
        self.calls = []
        self.before = reading()
        self.after = reading(0)
        self.sent = False
        self.result_ok = True
        self.counts = [3]*5

    def read(self):
        self.calls.append('read')
        return deepcopy(self.after if self.sent else self.before)

    def quote(self, r):
        from pcr_maa.preset_scan import key
        return dict(verified=True, identity_verified=True, scope='event-hard',
                    identities=[list(key(x)) for x in r['rows']], counts=self.counts,
                    stamina_before=200, stamina_after=68)

    def confirm(self, *args):
        self.calls.append('confirm')
        return dict(verified=True)

    def cancel_confirmation(self):
        self.calls.append('cancel')
        return True

    def submit(self, q):
        assert self.journal.events()[-1]['state'] == 'in_flight'
        self.calls.append('submit')
        self.sent = True
        return dict(consumption_dispatched=True, result_verified=self.result_ok,
                    preset_return_verified=True, result_images=[{'source': 'synthetic'}])

    def home(self):
        self.calls.append('home')
        return True


def invoke(tmp_path, port, **kwargs):
    from pcr_maa.event import execute_event
    port.journal = Journal(tmp_path)
    return execute_event(port, port.journal, context='user-reported-unreset',
                         game_day='2026-09-23', **kwargs)


def test_default_observe_and_explicit_preview(tmp_path):
    p = Port()
    assert invoke(tmp_path, p)['outcome'] == 'ready_not_executed'
    assert p.calls == ['read']
    assert invoke(tmp_path, p, preview=True)['outcome'] == 'preview_complete'
    assert p.calls[-3:] == ['confirm', 'cancel', 'home']
    assert not p.journal.events()


@pytest.mark.parametrize('observed,confidence,expected', [
    ('一日店长的轨迹1-3', .98, '一日店长的轨迹1-3'),
    ('一日店长的轨迹1-2', .99, '日店长的轨迹1-3'),
    ('一日店长的轨迹1-3', .7, '日店长的轨迹1-3'),
    ('日店长的轨迹1-3', .99, '日店长的轨迹1-3'),
])
@pytest.mark.parametrize('prefix', ['', '-'])
def test_event_stage_requires_complete_same_frame_title(observed, confidence, expected, prefix):
    from types import SimpleNamespace
    from pcr_maa.event import read_map_stage_word
    word = dict(text=prefix+'日店长的轨迹1-3', score=.99, box=[80,259,196,21] if prefix else [102,259,174,21])
    def recognize(node, overrides):
        roi = overrides[node]['roi']
        assert roi[0] < 81 and roi[0] + roi[2] > 276 and overrides[node]['only_rec']
        return SimpleNamespace(hit=True, raw_detail={'filtered':[dict(text=observed,score=confidence)]})
    result = read_map_stage_word(word, '一日店长的轨迹', recognize, 'EventRowsOCR')
    assert result['text'] == (expected if expected.startswith('一') else prefix+expected) and result['box'] == word['box']


@pytest.mark.parametrize('title,scan_reason,expected', [
    (None, 'slot_view_or_position_unverified', 'slot_view_or_position_unverified'),
    ('其他活动1-1', 'deferred_row_missing_or_conflicting', 'deferred_row_missing_or_conflicting'),
    ('其他活动1-1', None, 'event_map_title_mismatch'),
    ('示例活动1-1', None, None),
])
def test_native_event_preserves_the_list_scan_failure(title, scan_reason, expected, monkeypatch):
    from pcr_maa import native
    from pcr_maa.event_native import NativeEvent

    port = NativeEvent(None, start='event')
    port.entered = True
    port.navigation = {}
    port.map_name = '示例活动'
    rows = [{'title': title}] if title else []
    monkeypatch.setattr(port, 'read_list', lambda: dict(rows=rows, event_verified=bool(rows),
        list_complete=scan_reason is None, incomplete_reason=scan_reason))
    monkeypatch.setattr(native, 'save_receipt', lambda *args: 'test-event-reading.json')

    observed = port.read()
    assert observed['incomplete_reason'] == expected
    assert observed['list_complete'] is (expected is None)


@pytest.mark.parametrize('fault', ['normal', 'boss', 'limit', 'over_target', 'missing_page', 'stamina'])
def test_synthetic_bad_scope_or_quote_never_submits(tmp_path, fault):
    p = Port()
    if fault == 'normal': p.before['rows'][0]['difficulty'] = '普通'
    if fault == 'boss': p.before['rows'][0]['title'] = '首领1-1'
    if fault == 'limit': p.before['rows'][0]['limit'] = 5
    if fault == 'over_target': p.counts = [4]*5
    if fault == 'missing_page': p.before['list_complete'] = False
    if fault == 'stamina':
        old = p.quote
        p.quote = lambda r: dict(old(r), stamina_after=201)
    r = invoke(tmp_path, p, execute=True)
    assert not r['consumption_sent'] and 'submit' not in p.calls
    assert not r['daily_complete'] and not p.journal.events()


def test_unknown_no_retry_and_zero_goal(tmp_path):
    p = Port()
    p.result_ok = False
    assert invoke(tmp_path, p, execute=True)['outcome'] == 'unknown_settlement'
    assert p.calls[-1] == 'submit'
    again = Port()
    assert invoke(tmp_path, again, execute=True)['outcome'] == 'blocked_in_flight'
    assert again.calls == []


def test_event_targets_keep_separate_counters_and_share_unresolved_intents(tmp_path):
    for target in ('current', 'revival'):
        port = Port()
        port.target = target
        assert invoke(tmp_path, port, execute=True)['outcome'] == 'executed'
        assert [e['event_target'] for e in port.journal.events()[-2:]] == [target, target]
    again = Port()
    again.target = 'current'
    assert invoke(tmp_path, again, execute=True)['outcome'] == 'counter_reset_or_identity_change'
    again.before.update(rows=[], empty_selection_verified=True)
    assert invoke(tmp_path, again, execute=True)['outcome'] == 'skipped_no_selection'
    pending = Port()
    pending.target, pending.result_ok = 'current', False
    assert invoke(tmp_path/'pending', pending, execute=True)['outcome'] == 'unknown_settlement'
    again.target = 'revival'
    assert invoke(tmp_path/'pending', again, execute=True)['outcome'] == 'blocked_in_flight'


@pytest.mark.parametrize('verified,expected', [(True, 'skipped_no_selection'), (False, 'reading_unknown')])
def test_empty_checked_list_requires_game_notice(tmp_path, verified, expected):
    from pcr_maa.supported_daily import _status
    p = Port()
    p.before.update(rows=[], empty_selection_verified=verified)
    result = invoke(tmp_path, p, execute=True)
    assert result['outcome'] == expected
    assert result['home_verified'] == verified
    assert _status('event', result) == (expected if verified else 'stopped')
    assert not result['goal_complete'] and not result['consumption_sent'] and not p.journal.events()
    assert p.calls == (['read', 'home'] if verified else ['read'])


def test_empty_notice_cannot_validate_an_unknown_story_period():
    from pcr_maa.event import assess_event
    value = dict(reading(), rows=[], empty_selection_verified=True, event_identity={'period': '?'})
    assert assess_event(value, 'gui-current-state') == 'identity_mismatch'


def test_synthetic_settlement_and_goal_skip(tmp_path):
    p = Port()
    r = invoke(tmp_path, p, execute=True)
    assert r['settlement_verified'] and not r['daily_complete']
    assert r['outcome'] == 'executed'
    assert invoke(tmp_path, p, execute=True)['outcome'] == 'skipped_goal_met'
    assert p.calls.count('submit') == 1


@pytest.mark.parametrize('fault', ['post_missing', 'post_wrong', 'exception', 'mixed_gap',
                                   'unconfirmed', 'shortage', 'ticket_shortage'])
def test_synthetic_additional_fail_closed_cases(tmp_path, fault):
    p = Port()
    if fault == 'post_missing': p.after['list_complete'] = False
    if fault == 'post_wrong': p.after['rows'][0]['remaining'] = 1
    if fault == 'exception':
        def fail(q):
            raise RuntimeError('synthetic interrupted submit')
        p.submit = fail
    if fault == 'mixed_gap': p.before['rows'][0]['remaining'] = 2
    if fault in ('shortage', 'ticket_shortage'):
        old = p.quote
        p.quote = lambda r: dict(old(r), insufficient='tickets' if fault == 'ticket_shortage'
                                  else 'stamina', verified=False)
    if fault == 'unconfirmed':
        from pcr_maa.event import execute_event
        r = execute_event(p, Journal(tmp_path), game_day='2026-09-23', execute=True)
        assert r['outcome'] == 'reading_unknown' and p.calls == ['read']
        return
    r = invoke(tmp_path, p, execute=True)
    if fault in ('post_missing', 'post_wrong', 'exception'):
        assert not r['settlement_verified'] and p.journal.events()[-1]['state'] == 'in_flight'
        assert 'home' not in p.calls
    else:
        assert not r['consumption_sent'] and not p.journal.events()
    if fault == 'shortage': assert r['outcome'] == 'skipped_insufficient_stamina'
    if fault == 'ticket_shortage': assert r['outcome'] == 'skipped_insufficient_tickets'


def test_cli_modes_without_device(monkeypatch):
    from pcr_maa import cli, device
    seen = []
    def navigate(*args, **kwargs):
        seen.append(kwargs['event'])
        return dict(outcome='ready_not_executed', daily_complete=False)
    monkeypatch.setattr(device, 'navigate', navigate)
    args = ['event-hard', '--start', 'event', '--input-display', '2', '--screenshot-display', '123',
            '--game-day', '2026-09-23', '--count-context', 'user-reported-unreset']
    assert cli.main(args) == 0 and not seen[-1]['execute'] and not seen[-1]['preview']
    assert cli.main(args+['--preview-confirm']) == 0 and seen[-1]['preview']
    assert cli.main(args+['--execute']) == 0 and seen[-1]['execute']
    with pytest.raises(SystemExit): cli.main(args+['--execute','--preview-confirm'])
    assert cli.main([*args[:args.index('--game-day')], '--game-day', 'invalid']) != 0
    assert len(seen) == 3


def test_device_event_conflicts_rejected_before_controller():
    from pcr_maa.device import navigate
    valid = dict(start='event', game_day='2026-09-23', context='user-reported-unreset', execute=False, preview=False)
    with pytest.raises(ValueError): navigate(2, '123', event=valid, slot=1)
    with pytest.raises(ValueError): navigate(2, '123', event=dict(valid, execute=True, preview=True))
    with pytest.raises(ValueError): navigate(2, '123', event=dict(valid, reset=True))


def test_home_exception_preserves_verified_settlement(tmp_path):
    p = Port()
    def fail():
        raise RuntimeError('synthetic home failure')
    p.home = fail
    r = invoke(tmp_path, p, execute=True)
    assert r['outcome'] == 'executed_home_failed' and r['settlement_verified']
    assert p.journal.events()[-1]['state'] == 'settled'


def test_partial_quote_settles_exact_counts_and_can_resume(tmp_path):
    p = Port()
    p.counts = [1]*5  # Existing quoted count; no preset editing.
    p.after = reading(2)
    r = invoke(tmp_path, p, execute=True)
    assert r['outcome'] == 'executed' and r['settlement_verified']
    assert r['goal_complete'] is False and not r['daily_complete']
    assert p.journal.events()[-1]['remaining'] == [2]*5
    again = Port()
    again.before = reading(2)
    again.counts = [2]*5
    r = invoke(tmp_path, again, execute=True)
    assert r['outcome'] == 'executed' and r['goal_complete']


def test_completed_rows_are_excluded_without_changing_selection(tmp_path):
    p = Port()
    p.before['rows'][0]['remaining'] = 0
    p.counts = [3]*4
    original = deepcopy(p.before)
    r = invoke(tmp_path, p, execute=True)
    assert r['outcome'] == 'executed' and r['goal_complete']
    assert len(r['reading']['rows']) == 5 and len(r['quote']['identities']) == 4
    assert p.before == original


@pytest.mark.parametrize('counts', [[0]*5, [True]*5, [-1]*5, [4]*5, [1]*4])
def test_partial_invalid_counts_never_submit(tmp_path, counts):
    p = Port()
    p.counts = counts
    r = invoke(tmp_path, p, execute=True)
    assert not r['consumption_sent'] and not p.journal.events()


def test_partial_unknown_settlement_blocks_cross_day_retry(tmp_path):
    from pcr_maa.event import execute_event
    p = Port()
    p.counts = [1]*5
    p.result_ok = False
    assert invoke(tmp_path, p, execute=True)['outcome'] == 'unknown_settlement'
    again = Port()
    r = execute_event(again, Journal(tmp_path), game_day='2026-09-26',
                      context='user-reported-unreset', execute=True)
    assert r['outcome'] == 'blocked_in_flight' and again.calls == []


@pytest.mark.parametrize('fault', ['wrong_partial_delta', 'completed_row_changed', 'missing_after', 'crash'])
def test_partial_post_failure_keeps_intent_and_does_not_navigate(tmp_path, fault):
    p = Port()
    p.counts = [1]*5
    p.after = reading(2)
    if fault == 'wrong_partial_delta': p.after['rows'][0]['remaining'] = 1
    if fault == 'completed_row_changed':
        p.before['rows'][0]['remaining'] = 0
        p.counts = [1]*4
    if fault == 'missing_after': p.after['list_complete'] = False
    if fault == 'crash':
        def crash(q): raise RuntimeError('synthetic post-intent crash')
        p.submit = crash
    r = invoke(tmp_path, p, execute=True)
    assert r['outcome'] in ('unknown_settlement', 'unknown_post_counts')
    assert not r['settlement_verified'] and not r['goal_complete']
    assert p.journal.events()[-1]['state'] == 'in_flight' and 'home' not in p.calls
    again = Port()
    assert invoke(tmp_path, again, execute=True)['outcome'] == 'blocked_in_flight'
    assert not again.calls


@pytest.mark.parametrize('fault', ['tickets_missing', 'tickets_wrong', 'count_wrong', 'stamina_short'])
def test_partial_confirmation_requires_current_tickets_counts_and_stamina(fault):
    from pcr_maa.preset_confirmation import check_confirmation
    p = Port()
    p.counts = [1]*5
    q = p.quote(p.before)
    rows = [dict(r, count=1, fields_verified=True) for r in p.before['rows']]
    summary = dict(stages=5, times=5, tickets_cost=5, stamina_cost=132, stamina_owned=200)
    c = dict(native_ok=True, list_complete=True, rows=rows, summary=summary)
    assert check_confirmation(c, p.before, q)
    if fault == 'tickets_missing': summary['tickets_cost'] = None
    if fault == 'tickets_wrong': summary['tickets_cost'] = 4
    if fault == 'count_wrong': rows[0]['count'] = 3
    if fault == 'stamina_short': summary['stamina_owned'] = 100
    assert not check_confirmation(c, p.before, q)


@pytest.mark.parametrize('remaining,counts,expected', [(0,3,'skipped_goal_met'), (2,3,'count_does_not_match_full_goal'), (3,3,'executed')])
def test_gui_current_state_event_uses_observed_remaining(tmp_path, remaining, counts, expected):
    from pcr_maa.event import execute_event
    port = Port()
    port.before = reading(remaining)
    port.counts = [counts]*5
    port.journal = Journal(tmp_path)
    report = execute_event(port, port.journal, context='gui-current-state', game_day='2026-09-23', execute=True)
    assert report['outcome'] == expected
    assert report['count_context_source'] == 'current-game-observation'
    assert ('submit' in port.calls) == (expected == 'executed')


@pytest.mark.parametrize('frame_verified,home_verified,expected,calls', [
    (True, True, 'skipped_event_hard_locked', ['read', 'home']),
    (True, False, 'hard_locked_home_unverified', ['read', 'home']),
    (False, True, 'reading_unknown', ['read']),
])
def test_locked_difficulty_has_its_own_skip_and_never_consumes(
        tmp_path, frame_verified, home_verified, expected, calls):
    from pcr_maa.supported_daily import _status

    port = Port()
    port.target = 'revival'
    port.before = dict(native_ok=True, event_verified=False, list_complete=False, rows=[],
                       availability='hard_locked', hard_locked_verified=frame_verified,
                       hard_locked_map='示例地图')

    def home():
        port.calls.append('home')
        return home_verified

    port.home = home
    result = invoke(tmp_path, port, execute=True)
    assert result['outcome'] == expected
    assert _status('event_revival', result) == (expected if expected.startswith('skipped_') else 'stopped')
    assert not result['consumption_sent'] and not port.journal.events()
    assert port.calls == calls


def test_locked_difficulty_conflicts_with_previously_settled_same_day_event(tmp_path):
    original = Port()
    original.target = 'revival'
    assert invoke(tmp_path, original, execute=True)['outcome'] == 'executed'
    before = original.journal.events()

    locked = Port()
    locked.target = original.target
    locked.before = dict(native_ok=True, event_verified=False, list_complete=False, rows=[],
                         availability='hard_locked', hard_locked_verified=True, hard_locked_map='示例地图')
    result = invoke(tmp_path, locked, execute=True)
    assert result['outcome'] == 'counter_reset_or_identity_change'
    assert not result['consumption_sent'] and locked.calls == ['read']
    assert locked.journal.events() == before
