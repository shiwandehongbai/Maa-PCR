from types import SimpleNamespace
import pytest

from pcr_maa.labyrinth import screen_formation as f
from pcr_maa.labyrinth import screen_battle, screen_run
from pcr_maa.labyrinth.batch import BatchStopped


def view(roster, members=(), *, boss=False, tab=None, visible=None):
    return dict(scene='team', page='boss' if boss else 'battle', difficulty=5, selected=sorted(members),
                roster=sorted(roster), tab=tab, list_filter='ALL', list_signature='f',
                visible=list(roster if visible is None else visible), scroll_position=.5, scrollable=True)


def agent(parties):
    return SimpleNamespace(settings=SimpleNamespace(strategy=None),
                           suggest=lambda *args: dict(action='team', parties=parties))


def challenge(*, boss=False):
    before = dict(scene='boss_challenge' if boss else 'ex_challenge',
                  can_challenge=True, quest_id=770331601 if boss else 770312201)
    after = dict(scene='team', team_mode='boss' if boss else 'battle')
    action = screen_battle.choose(None, before, {}, None)
    assert screen_battle.reconcile(action, before, after)
    return screen_run._advance(dict(actual_difficulty=5), action, before, after)


def test_single_member_start_needs_actual_reconcile():
    before = view(['1001'])
    port = agent([[100101]])
    progress = challenge()
    action = f.choose(port, before, progress, None)
    assert action['type'] == 'formation_toggle' and action['adding']
    assert not f.reconcile(action, before, before)
    selected = dict(before, selected=['1001'])
    assert f.reconcile(action, before, selected)
    start = f.choose(port, selected, dict(progress, last_action=action), None)
    assert start['type'] == 'start_battle'
    assert not f.reconcile(start, selected, dict(scene='map'))
    assert f.reconcile(start, selected, dict(scene='battle'))


def test_post_start_party_frame_waits_for_battle_without_reading_members():
    before = view(['1001'], members=['1001'], boss=True, tab=3)
    action = dict(type='start_battle', page='boss', roster=['1001'], tables=[[], [], ['1001']])
    port = SimpleNamespace(progress=dict(pending_action=action))
    assert f.observe(port, SimpleNamespace(kind='team', payload=dict(team_mode='boss'))) is None
    assert not f.reconcile(action, before, before)
    assert f.reconcile(action, before, dict(scene='battle'))
    assert f.reconcile(action, before, dict(scene='boss_summary'))


def test_three_tab_transfer_and_final_all_tab_inspection():
    roster = ['1001', '1002', '1003']
    port = agent([[100101], [100201], [100301]])
    teams = [['1002'], ['1003'], ['1001']]
    tab = 1
    progress = challenge(boss=True)
    actions = []
    for _ in range(30):
        before = view(roster, teams[tab - 1], boss=True, tab=tab,
                      visible=[r for r in roster if not any(r in t for t in teams)])
        a = f.choose(port, before, progress, None)
        actions.append(a)
        if a['type'] == 'start_battle':
            break
        if a['type'] == 'formation_toggle':
            if a['adding']:
                assert not any(a['role'] in t for t in teams)
            teams[tab - 1] = sorted(set(teams[tab - 1]) ^ {a['role']})
        elif a['type'] == 'formation_tab':
            tab = a['target_tab']
        else:
            pytest.fail(str(a))
        after = view(roster, teams[tab - 1], boss=True, tab=tab)
        assert f.reconcile(a, before, after)
        progress['last_action'] = a
    assert actions[-1]['type'] == 'start_battle'
    assert [a['target_tab'] for a in actions[-4:-1]] == [1, 2, 3]
    assert teams == [['1001'], ['1002'], ['1003']]


@pytest.mark.parametrize('parties', [[[100102]], [[999901]], [[100101], [100101]], [[]]])
def test_external_advice_must_name_actual_owned_forms(parties):
    with pytest.raises(BatchStopped, match='suggestion_invalid'):
        f.choose(agent(parties), view(['1001'], boss=True, tab=1), challenge(boss=True), None)


def test_single_team_boss_submits_three_slots_and_keeps_local_single_team(monkeypatch):
    port = agent([])
    port.settings.strategy = dict(boss_mode='single')
    requests = []
    def suggest(decision, kind, payload, before, progress):
        requests.append(payload)
        return dict(action='team', parties=[[100101], [100201]])
    port.suggest = suggest
    monkeypatch.setattr(f, 'configured_optimizer', lambda _: SimpleNamespace(profiles={'1001', '1002'}))
    def local(optimizer, roster, context, *, requested, excluded):
        assert requested == 1 and not excluded
        return SimpleNamespace(teams=[SimpleNamespace(members=['1002'])], safe_count=1)
    monkeypatch.setattr(f, 'boss_plan', local)
    a = f.choose(port, view(['1001','1002'], boss=True, tab=1), challenge(boss=True), None)
    assert requests[0]['party_count'] == 3 and a['tables'] == [['1002'], [], []]
    assert '本地' in a['plan_note'] and '单队' in a['plan_note']


@pytest.mark.parametrize('available', [True, False])
def test_boss_retry_excludes_failed_tables_from_upstream_and_local_plans(monkeypatch, available):
    port = agent([[100201, 100101]])
    progress = challenge(boss=True)
    progress['move_target'] = dict(kind='boss', boss_retry_failed_teams=[['1001', '1002']])
    roster = ['1001', '1002', '1003']
    before = view(roster, boss=True, tab=1)
    monkeypatch.setattr(f, 'configured_optimizer', lambda _: SimpleNamespace(profiles=set(roster)))

    def local(optimizer, seen, context, *, requested, excluded):
        assert requested == 3 and excluded == (('1001', '1002'),)
        assert seen == roster
        teams = [SimpleNamespace(members=['1002', '1003'])] if available else []
        return SimpleNamespace(teams=teams, safe_count=int(available))

    monkeypatch.setattr(f, 'boss_plan', local)
    if available:
        tables, _, _, note = f._tables(port, before, progress, None)
        assert tables == [['1002', '1003'], [], []]
        assert '已战败' in note
    else:
        with pytest.raises(BatchStopped, match='^battle_retry_team_exhausted$'):
            f._tables(port, before, progress, None)


@pytest.mark.parametrize('replacement', [['1002', '1003'], ['1001', '1002'], None])
def test_ex_retry_avoids_failed_table_in_both_upstream_and_local_plans(monkeypatch, replacement):
    port = agent([[100201, 100101]])
    progress = challenge()
    progress['move_target'] = dict(kind='ex', battle_retry_failed_teams=[['1001', '1002']])
    roster = ['1001', '1002', '1003']
    before = view(roster)

    def local(seen, context, *, failed_teams, last_failed_team, retry_number):
        assert seen == roster and context.prefer_single and not context.boss
        assert failed_teams == (('1001', '1002'),) and last_failed_team == ('1001', '1002') and retry_number == 1
        return SimpleNamespace(members=replacement) if replacement else None

    monkeypatch.setattr(f, 'configured_optimizer', lambda _: SimpleNamespace(profiles=set(roster), retry_best=local))
    if replacement == ['1002', '1003']:
        tables, _, _, note = f._tables(port, before, progress, None)
        assert tables == [replacement] and '已战败' in note
    else:
        with pytest.raises(BatchStopped, match='^battle_retry_team_exhausted$'):
            f._tables(port, before, progress, None)


def test_unrelated_previous_quest_does_not_reach_decision_service(monkeypatch):
    port = agent([])
    port.suggest = lambda *a: pytest.fail('stale quest was used')
    monkeypatch.setattr(f, 'configured_optimizer', lambda _: SimpleNamespace(
        profiles={'1001'}, best=lambda *a, **kw: SimpleNamespace(members=['1001'])))
    progress = dict(actual_difficulty=5, quest_id=770312201, last_action=dict(type='move'))
    result = f.choose(port, dict(view(['1001']), quest_id=770312201), progress, None)
    assert '关卡编号' in result['plan_note']


def test_scroll_needs_same_members_and_position_change():
    before = view(['1001', '1002'], visible=['1002'])
    port = agent([[100101]])
    a = f.choose(port, before, challenge(), None)
    assert (a['type'], a['direction']) == ('formation_scroll', 'down')
    assert not f.reconcile(a, before, dict(before, list_signature='changed'))
    assert not f.reconcile(a, before, dict(before, scroll_position=.7, selected=['1002']))
    assert f.reconcile(a, before, dict(before, scroll_position=.7))
    bottom = dict(before, scroll_position=1)
    back = f.choose(port, bottom, dict(last_action=a), None)
    assert back['direction'] == 'up'
    with pytest.raises(BatchStopped, match='not_visible'):
        f.choose(port, dict(before, scroll_position=0), dict(last_action=back), None)


def test_dispatch_refuses_changed_party_and_uses_full_native_guard(monkeypatch):
    before = view(['1001', '1002'], members=['1001'])
    port = agent([[100101, 100201]])
    a = f.choose(port, before, challenge(), None)
    monkeypatch.setattr(f, '_read', lambda *args: dict(before, selected=['1002']))
    with pytest.raises(BatchStopped, match='changed_before_input'):
        f.dispatch(port, a, before)
    calls = []
    def run(name, params, *, input):
        calls.append((name, params, input))
        return None, dict(native_ok=True)
    monkeypatch.setattr(f, '_read', lambda *args: before)
    port.characters = SimpleNamespace(run=run)
    assert f.dispatch(port, a, before) == dict(native_ok=True)
    assert len(calls) == 1
    assert calls[0] == ('ToggleOnce', dict(page='battle', roster=['1001', '1002'],
        mode='toggle', role_id='1002', expected_selected=['1001']), True)


def test_partial_24_of_25_uses_visible_identity_without_claiming_inventory(monkeypatch):
    # The map showed 25 role slots, with 24 identities verified on the inventory page.
    known = [101001, 101101, 101701, 102501, 104501, 104701, 105301, 106801, 109101, 109401,
             116801, 117101, 125701, 127201, 130101, 131701, 133101, 133201, 133501, 133801,
             133901, 134601, 135101, 181001]
    port = agent([])
    port.progress = dict(challenge(), known_unit_ids=known)
    port.stop = lambda: False
    port.suggest = lambda *a: pytest.fail('partial inventory was passed to the upstream')
    cards = [dict(character_id='1010', trusted=True), dict(character_id='1001', trusted=True),
             dict(character_id='1003', trusted=False)]
    members = []
    def read(check, page, *, roster):
        assert roster is None
        return dict(cards=cards, members=members, selected=[c['character_id'] for c in members],
                    stable=True, filter='ALL', signature='01'), {}
    calls = []
    def run(suffix, params, *, input):
        assert input and params['roster'] is None
        calls.append(suffix)
        return None, {'ok': True}
    port.characters = SimpleNamespace(read=read, run=run)
    scene = SimpleNamespace(kind='team', payload={})
    initial = f.observe(port, scene)
    assert initial['roster_complete'] is False
    assert set(initial['roster']) == {str(id_ // 100) for id_ in known} | {'1001'}
    assert 'owned_unit_ids' not in initial and 'owned_unit_ids' not in port.progress
    optimizer = SimpleNamespace(profiles=set(initial['roster']),
                                best=lambda *a, **kw: SimpleNamespace(members=['1001']))
    monkeypatch.setattr(f, 'configured_optimizer', lambda _: optimizer)
    action = f.choose(port, initial, port.progress, object())
    assert action['type'] == 'formation_toggle' and action['role'] == '1001'
    assert '完整名单尚未确认' in action['plan_note']
    f.dispatch(port, action, initial)
    port.progress['pending_action'] = action
    cards[:] = [dict(character_id='1011', trusted=True)]
    members[:] = [dict(character_id='1001', trusted=False)]
    with pytest.raises(BatchStopped, match='team_readback_unknown'):
        f.observe(port, scene)
    members[0]['trusted'] = True
    selected = f.observe(port, scene)
    assert f.reconcile(action, initial, selected) and selected['roster'] == initial['roster']
    port.progress.update(pending_action=None, last_action=action)
    start = f.choose(port, selected, port.progress, object())
    f.dispatch(port, start, selected)
    assert calls == ['ToggleOnce', 'StartOnce']


@pytest.mark.parametrize('kind,area,defense,prefer,quest,guide,targets', [
    ('boss', 3, 1, False, 770300300, 'boss_frost_wolf', 3),
    ('boss', 5, 8, True, 770500300, None, 1),
    ('ex', 3, 8, False, 770312201, 'island_whale', 1),
])
def test_local_team_uses_same_known_inputs_as_protocol(kind, area, defense, prefer, quest, guide, targets, monkeypatch):
    from pcr_maa.labyrinth.autoplay import MaaRunActions
    from pcr_maa.labyrinth.encounters import BY_ID

    strategy = SimpleNamespace(prefer_pure_boss_damage_system=prefer)
    source = dict(region=area, frame_sha256='a' * 64,
                  relic_mark_counts=dict(frame_sha256='a' * 64, values={'守备': defense}))
    entry = dict(type='enter_challenge', challenge_kind=kind + '_challenge', quest_id=quest)
    if kind == 'ex':
        entry.update(encounter_id=guide, target_count=targets)
    progress = dict(challenge_kind=entry['challenge_kind'], challenge_region=area, last_action=entry,
                    move_target=dict(kind=kind, map=source))
    before = view(['1001'], boss=kind == 'boss')
    screen, missing = f._local_context(strategy, before, progress)
    legacy = SimpleNamespace(stacks={'守备': defense}, combat_kind=entry['challenge_kind'],
                             encounter=BY_ID.get(guide), encounter_targets=targets, effective_ids=(),
                             batch=SimpleNamespace(settings=SimpleNamespace(strategy=strategy)))
    old = MaaRunActions._context(legacy, SimpleNamespace(block_type=8 if kind == 'boss' else 3), combat=True)
    assert screen == old
    assert screen.prefer_single is (kind == 'ex' or prefer) and screen.defense == defense
    assert '守备层数' not in missing and '有效角色名单' in missing
    assigned = []
    team = SimpleNamespace(members=('1001',))
    def best(roster, context, *, battle):
        assigned.append(context)
        return team
    def bosses(optimizer, roster, context, *, requested, excluded):
        assert not excluded
        assigned.append(context)
        return SimpleNamespace(safe_count=1, teams=[team])
    monkeypatch.setattr(f, 'configured_optimizer', lambda _: SimpleNamespace(profiles={'1001'}, best=best))
    monkeypatch.setattr(f, 'boss_plan', bosses)
    assert f._tables(SimpleNamespace(settings=SimpleNamespace(strategy=strategy)), before, progress, None)[0][0] == ['1001']
    assert assigned == [old]


def test_context_skips_stale_evidence_and_preserves_an_existing_party_plan(monkeypatch):
    progress = dict(actual_difficulty=3, challenge_kind='boss_challenge', challenge_region=3,
                    move_target=dict(kind='boss', map=dict(region=3, frame_sha256='b' * 64,
                        relic_mark_counts=dict(frame_sha256='c' * 64, values={'守备': 8}))),
                    last_action=dict(type='move', quest_id=770300300, target_count=3))
    before = view(['1001'], boss=True, tab=2)
    context, missing = f._local_context(None, before, progress)
    assert context.defense == 0 and context.targets == 1 and context.encounter is None
    assert context.prefer_single and context.effective_ids == ()
    assert missing == ['守备层数', '目标数', '有效角色名单']
    progress['last_action'] = dict(type='formation_tab', page='boss', roster=['1001'],
                                   tables=[[], ['1001'], []], step=4, plan_note='原计划')
    monkeypatch.setattr(f, '_local_context', lambda *args: pytest.fail('existing plan was recalculated'))
    assert f._tables(agent(None), before, progress, None) == ([[], ['1001'], []], 4, None, '原计划')
