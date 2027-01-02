"""Synthetic preset and confirmation receipts, no device inputs."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pcr_maa import daily, native, supported_daily
from pcr_maa.preset_confirmation import check_confirmation
from pcr_maa.preset_execution import Journal, execute_one
from pcr_maa.preset_execution_native import NativePreset
from test_gui_adb_schedule import config
from test_preset_count_fit import FitPort
from test_preset_execution import frozen_game_clock, quote_for
from test_r53_readback_reuse import Resource
from test_result_checkpoint import anchors, consumer, frame


class MixedPort(FitPort):
    def __init__(self, remaining=(3, 5), limits=(3, 5), kind='hard'):
        super().__init__()
        rows = []
        for i, (left, limit) in enumerate(zip(remaining, limits, strict=True)):
            category = '深域关卡' if kind == 'deep' else '外传' if limit == 5 else '主线关卡'
            difficulty = dict(hard='困难', very_hard='高难', deep=None)[kind]
            rows.append(dict(title=f'测试1-{i+1}', category=category, difficulty=difficulty,
                             checked=True, limit=limit, remaining=left))
        self.before['rows'] = rows
        self.after['rows'] = [dict(row, remaining=0) for row in rows]
        self.q = quote_for(self.before)
        self.modal = [dict(row, count=row['remaining'], fields_verified=True, title_score=.99)
                      for row in rows if row['remaining']]
        self.kind = kind

    def confirm(self, reading, quote):
        self.calls.append('confirm')
        result = self.confirmation()
        result['verified'] = check_confirmation(result, reading, quote)
        return result

    def confirmation(self):
        total = sum(r['count'] for r in self.modal)
        return dict(rows=self.modal, list_complete=True, native_ok=True,
                    summary=dict(stages=len(self.modal), times=total, tickets_cost=total,
                                 stamina_owned=200, stamina_cost=60))


def run(path, port, *, full=True, target=0, preview=False, **options):
    port.journal = Journal(path)
    preset = dict(kind=port.kind, slot=2, target_per_stage=target, sweep_to_limit=full, **options)
    return execute_one(port, preset, 'gui-current-state', port.journal, game_day='2026-09-23',
                       fit_remaining=True, execute=not preview, preview=preview)


@pytest.mark.parametrize('kind,limits,left', [
    ('hard', (3, 5), (3, 5)), ('hard', (6, 5), (6, 5)), ('hard', (5, 3), (4, 1)),
    ('hard', (3, 5, 3), (0, 2, 1)), ('hard', (3, 5), (2, 0)),
    ('very_hard', (3,), (1,)), ('very_hard', (6,), (6,)),
    ('deep', (10, 10), (10, 2)), ('deep', (15, 15), (11, 15)),
])
def test_daily_limit_fits_footer_and_settles_each_stage(tmp_path, kind, limits, left):
    port = MixedPort(left, limits, kind)
    report = run(tmp_path, port)
    assert report['outcome'] == 'executed' and report['settlement_verified'], report
    assert [row['target'] for row in report['goal']['rows']] == list(limits)
    assert report['count_fit']['target'] == max(left)
    assert port.count == 3 and port.calls.count('submit') == 1
    intent, settled = port.journal.events()
    assert intent['quote']['counts'] == list(left) and intent['quote']['footer_count'] == max(left)
    assert settled['remaining'] == [0] * len(left)
    again = MixedPort([0] * len(left), limits, kind)
    assert run(tmp_path, again)['outcome'] == 'skipped_goal_met'
    assert again.calls == ['read', 'home']


@pytest.mark.parametrize('fault', ['all_five', 'swapped', 'missing', 'changed_limit', 'unverified', 'extra'])
def test_mixed_confirmation_must_match_every_stage(tmp_path, fault):
    port = MixedPort()
    if fault == 'all_five':
        port.modal[0]['count'] = 5
    if fault == 'swapped':
        port.modal[0]['count'], port.modal[1]['count'] = 5, 3
    if fault == 'missing':
        port.modal.pop()
    if fault == 'changed_limit':
        port.modal[0]['limit'] = 6
    if fault == 'unverified':
        port.modal[1]['fields_verified'] = False
    if fault == 'extra':
        port.modal.append(deepcopy(port.modal[1]))
    result = run(tmp_path, port)
    assert result['outcome'] == 'confirmation_unverified_or_return_failed'
    assert 'cancel' in port.calls and 'submit' not in port.calls and port.count == 3
    assert not port.journal.events()


def test_native_open_guard_reads_footer_not_first_row(monkeypatch):
    port = MixedPort()
    resource = Resource()
    adapter = NativePreset(SimpleNamespace(resource=resource))
    monkeypatch.setattr(native, 'run', lambda *_: dict(native_ok=True, nodes=[
        dict(name='ExecConfirmHeader', completed=True)]))
    monkeypatch.setattr(adapter, 'read_confirmation', port.confirmation)
    quote = dict(port.q, counts=[3, 5], footer_count=5)
    assert adapter.confirm(port.before, quote)['verified']
    assert resource.overrides[0]['ExecCount']['expected'] == '^5$'


def test_fixed_target_and_budget_are_preserved(tmp_path):
    port = MixedPort()
    assert run(tmp_path, port, full=False)['outcome'] == 'skipped_disabled'
    assert not port.calls
    port.modal[1]['count'] = 3
    port.after['rows'][1]['remaining'] = 2
    result = run(tmp_path, port, full=False, target=3)
    assert result['outcome'] == 'executed' and result['quote']['counts'] == [3, 3]
    port = MixedPort((0, 2))
    assert run(tmp_path, port, max_stamina=59)['outcome'] == 'stamina_budget_exceeded'
    assert 'confirm' not in port.calls and port.count == 3


def test_preview_and_changed_footer_cannot_dispatch(tmp_path):
    port = MixedPort()
    assert run(tmp_path, port, preview=True)['outcome'] == 'preview_complete'
    assert 'submit' not in port.calls and port.count == 3
    port.quote = lambda reading: dict(port.q, counts=[3, 3])
    assert run(tmp_path, port)['outcome'] == 'count_fit_quote_mismatch'
    assert port.calls.count('confirm') == 1 and not port.journal.events()


def test_post_counts_and_unknown_restart(tmp_path):
    port = MixedPort()
    port.after['rows'][1]['remaining'] = 1
    assert run(tmp_path, port)['outcome'] == 'unknown_post_counts'
    assert run(tmp_path, MixedPort())['outcome'] == 'blocked_in_flight'


def test_exhausted_stage_survives_checkpoint_recovery(tmp_path):
    port = MixedPort((0, 4))
    port.bind_result_checkpoint = lambda cb: setattr(port, 'callback', cb)

    def interrupted(quote):
        port.callback(consumer(), frame(tmp_path), anchors())
        raise KeyboardInterrupt()

    port.submit = interrupted
    assert run(tmp_path, port)['outcome'] == 'result_verified_followup_incomplete'
    again = MixedPort((0, 0))
    again.count = 4
    assert run(tmp_path, again)['outcome'] == 'skipped_goal_met'
    assert 'submit' not in again.calls and again.count == 3


@pytest.mark.parametrize('kind,sequence', [
    ('deep', [(10,), (15,), (10,)]),
    ('very_hard', [(3,), (6,), (3,)]),
    ('hard', [(3, 5), (6, 5), (3, 5)]),
])
def test_each_new_day_uses_current_limits_with_unchanged_settings(tmp_path, monkeypatch, kind, sequence):
    from pcr_maa import game_day, preset_execution
    from test_game_day_policy import freeze

    preset = dict(slot=2, kind=kind, target_per_stage=2, sweep_to_limit=True)
    for day, limits in zip(('2026-12-20', '2026-12-21', '2026-12-26'), sequence):
        for module in (game_day, preset_execution):
            freeze(monkeypatch, module, day + 'T12:00:00+08:00')
        port = MixedPort(limits, limits, kind)
        port.journal = Journal(tmp_path)
        result = execute_one(port, preset, 'gui-current-state', port.journal,
                             game_day=day, execute=True, fit_remaining=True)
        assert result['outcome'] == 'executed'
        assert result['quote']['counts'] == list(limits)
        assert preset['target_per_stage'] == 2


def test_same_day_counter_reset_and_invalid_category_never_adjust(tmp_path):
    assert run(tmp_path, MixedPort())['outcome'] == 'executed'
    again = MixedPort((6, 5), (6, 5))
    assert run(tmp_path, again)['outcome'] == 'counter_reset_or_identity_change'
    assert again.calls == ['read']
    invalid = MixedPort()
    invalid.before['rows'][1]['category'] = '主线关卡'
    assert run(tmp_path / 'invalid', invalid)['outcome'] == 'identity_mismatch'
    assert invalid.calls == ['read']


def test_exhausted_row_may_be_explicit_only_with_zero_count(tmp_path):
    port = MixedPort((0, 5))
    port.modal.insert(0, dict(port.before['rows'][0], count=0, fields_verified=True, title_score=.99))
    assert run(tmp_path, port, preview=True)['outcome'] == 'preview_complete'
    port.modal[0]['count'] = 1
    assert run(tmp_path, port)['outcome'] == 'confirmation_unverified_or_return_failed'
    assert 'submit' not in port.calls and not port.journal.events()


def test_limit_enabled_even_when_fixed_target_zero(tmp_path):
    cfg = config(tmp_path)
    hard = next(p for p in cfg['presets'] if p['kind'] == 'hard')
    hard.update(slot=2, sweep_to_limit=True)
    checked = daily.validate_config(cfg)
    assert supported_daily._needs_sweep_context(['hard'], checked)
    assert supported_daily._preset_exit_page(['deep', 'hard'], 0, checked) == 'preset'
    for patch in (dict(slot=None), dict(sweep_to_limit=1), dict(sweep_to_limit='false')):
        invalid = deepcopy(cfg)
        next(p for p in invalid['presets'] if p['kind'] == 'hard').update(patch)
        with pytest.raises(ValueError):
            daily.validate_config(invalid)
    cfg['presets'][-1].update(slot=3, sweep_to_limit=True)
    with pytest.raises(ValueError):
        daily.validate_config(cfg)
