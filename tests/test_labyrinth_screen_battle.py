from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from pcr_maa.labyrinth import screen_battle as battle
from pcr_maa.labyrinth.batch import BatchStopped


def observe(kind, *, controls=(), anchors=(), progress=None, **payload):
    calls = []
    scene = SimpleNamespace(kind=kind, payload={
        'controls': dict.fromkeys(controls, {}), 'anchors': dict.fromkeys(anchors, {}), **payload,
    })
    runtime = SimpleNamespace(perform=lambda source, operation: calls.append((source.kind, operation)))
    port = SimpleNamespace(progress=progress or {}, last_scene=scene, runtime=runtime)
    return port, battle.observe(port, scene), calls


@pytest.mark.parametrize('kind,mode', [
    ('normal_challenge', 'battle'), ('ex_challenge', 'battle'), ('boss_challenge', 'boss'),
])
def test_challenge_requires_recognized_button_and_matching_team(kind, mode, monkeypatch):
    port, before, calls = observe(kind, controls=['BATTLE_CHALLENGE_BUTTON'])
    monkeypatch.setattr(battle, '_enter_normal_challenge',
                        lambda owner, page: calls.append((page.kind, 'challenge')))
    action = battle.choose(port, before, port.progress, None)
    battle.dispatch(port, action, before)
    assert calls == [(kind, 'challenge')]
    assert battle.reconcile(action, before, {'scene': 'team', 'team_mode': mode})
    for after in ({'scene': 'team'}, {'scene': 'team', 'team_mode': 'unreadable'}, before):
        assert not battle.reconcile(action, before, after)
    port.last_scene = SimpleNamespace(kind='map')
    with pytest.raises(BatchStopped, match='screen_battle_action_changed'):
        battle.dispatch(port, action, before)
    assert calls == [(kind, 'challenge')]
    port, before, _ = observe(kind)
    assert battle.choose(port, before, port.progress, None) is None


@pytest.mark.parametrize('outcome', ['clicked', 'recognition_miss', 'input_started', 'other_entry'])
def test_normal_challenge_uses_current_text_bounds_and_paired_native_proof(monkeypatch, outcome):
    from pcr_maa import native

    port, before, _ = observe('normal_challenge', controls=['BATTLE_CHALLENGE_BUTTON'])
    nodes, runs = {}, []
    def install(pipeline):
        nodes.update(pipeline)
        return True

    port.tasker = SimpleNamespace(resource=SimpleNamespace(override_pipeline=install))
    port.runtime.timings = SimpleNamespace(measure=lambda _: nullcontext())
    entry = 'LabySceneActionOnce'
    proof = dict(source='native_task_events', complete=True, task_id=12, started=True, finished=True,
                 recognition_failed=True, action_started=outcome == 'input_started', non_input_actions=[],
                 entry=entry if outcome != 'other_entry' else 'OtherAction')
    actions = ([dict(name=entry, completed=True, action=dict(name=entry, success=True))]
               if outcome == 'clicked' else [])
    receipt = dict(native_ok=outcome == 'clicked', tasker_inited=True, task_id=12,
                   native_evidence=proof, nodes=actions)

    def run(owner, name, *, reset_hits, require_input):
        assert owner is port.tasker and reset_hits == (entry,) and require_input
        runs.append(name)
        return native.require_native_input(receipt, (name,), proof_entry=name)

    monkeypatch.setattr(native, 'run', run)
    action = battle.choose(port, before, port.progress, None)
    if outcome == 'clicked':
        assert battle.dispatch(port, action, before) is receipt
    elif outcome == 'recognition_miss':
        with pytest.raises(native.NativeInputNotSent) as rejected:
            battle.dispatch(port, action, before)
        assert rejected.value.receipt is receipt and receipt['input_execution'] == 'not_sent'
    else:
        with pytest.raises(RuntimeError, match='outcome unknown'):
            battle.dispatch(port, action, before)
        assert 'input_execution' not in receipt
    assert runs == [entry]
    node = nodes[entry]
    assert node['all_of'][node['box_index']] == 'LabyNormalChallengeButton'
    assert node['action'] == 'Click' and node['max_hit'] == 1
    assert all(nodes[key]['action'] == 'DoNothing' for key in node['all_of'][1:])
    assert nodes['LabyScreenChallengePage']['custom_recognition_param']['kind'] == 'normal_challenge'


def test_unowned_or_ongoing_battle_waits_without_input():
    for kind in ('battle', 'battle_defeat', 'battle_victory', 'boss_summary'):
        port, before, calls = observe(kind, controls=['next'])
        assert battle.choose(port, before, port.progress, None) is None
        assert not calls
    port, before, _ = observe('battle', progress={'battle_started': True})
    assert battle.choose(port, before, port.progress, None) is None


def test_ex_identity_is_bound_to_the_challenge_that_displayed_the_enemy(monkeypatch):
    from pcr_maa.labyrinth import screen_quest
    seen = []

    def read_quest(port, scene, region):
        seen.append((scene.kind, region))
        return 770312201

    monkeypatch.setattr(screen_quest, 'observe_quest_id', read_quest)
    port, _, _ = observe('ex_challenge', controls=['BATTLE_CHALLENGE_BUTTON'],
                         progress={'region': 3, 'actual_difficulty': 5})
    assert not seen
    port.decision_enabled = True
    port._single_ex_quests = {(3, '幽灵领主'): {770312201}}
    before = battle.observe(port, port.last_scene)
    assert seen == [('ex_challenge', 3)]
    action = battle.choose(port, before, port.progress, None)
    assert action['quest_id'] == before['quest_id'] == 770312201
    assert (action['encounter_id'], action['target_count']) == ('ghost_lord', 1)
    assert battle.reconcile(action, before, {'scene': 'team', 'team_mode': 'battle'})
    assert not battle.reconcile(dict(action, quest_id=770312202), before, {'scene': 'team', 'team_mode': 'battle'})
    assert not battle.reconcile(dict(action, target_count=5), before, {'scene': 'team', 'team_mode': 'battle'})
    port.progress['actual_difficulty'] = 4
    assert 'quest_id' not in battle.observe(port, port.last_scene)
    assert len(seen) == 1


def test_victory_next_requires_new_stage_on_same_page():
    progress = {'battle_started': True}
    port, win, calls = observe('battle_victory', controls=['next'], anchors=['WIN'], progress=progress)
    action = battle.choose(port, win, progress, None)
    battle.dispatch(port, action, win)
    assert calls == [('battle_victory', 'settlement_next')]
    assert not battle.reconcile(action, win, win)
    _, items, _ = observe('battle_victory', controls=['next'], anchors=['BATTLE_RESULT_REWARD_BANNER'])
    assert battle.reconcile(action, win, items)
    assert not battle.reconcile({'type': 'battle_next', 'stage': 'items'}, items, win)
    assert battle.reconcile(action, win, {'scene': 'item_reward'})
    assert not battle.reconcile(action, win, {'scene': 'labyrinth_home'})


def test_revival_only_advances_verified_result_to_its_rewards():
    progress = {'battle_started': True}
    port, before, calls = observe('battle_defeat', controls=['REVIVE_NEXT'], progress=progress,
                                  battle_failure_layout='two_button')
    action = battle.choose(port, before, progress, None)
    battle.dispatch(port, action, before)
    assert calls == [('battle_defeat', 'advance_revived_battle')]
    assert battle.reconcile(action, before, {'scene': 'item_reward'})
    assert not battle.reconcile(action, before, {'scene': 'map'})
    for layout, controls in (('two_button', ['RETRY']), ('ordinary', ['REVIVE_NEXT'])):
        port, before, calls = observe('battle_defeat', controls=controls, progress=progress,
                                      battle_failure_layout=layout)
        with pytest.raises(BatchStopped, match='screen_battle_defeated'):
            battle.choose(port, before, progress, None)
        assert not calls


def _owned_boss():
    graph = dict(region=3, frame_sha256='a' * 64, current=0, edges=[[0, 1]], nodes=[
        dict(id=0, box=[215, 260, 149, 166], kind=None),
        dict(id=1, box=[538, 370, 200, 140], kind='boss'),
    ])
    return dict(actual_guild_id=1, target_guild_id=1, battle_started=True,
                challenge_kind='boss_challenge', region=3, challenge_region=3,
                move_target=dict(kind='boss', target=1, map=graph,
                                 encounter=dict(kind='boss', scene='boss_challenge', frame='b' * 64)),
                last_action=dict(type='start_battle', page='boss', tables=[['1001'], ['1002'], ['1003']]),
                last_before=dict(scene='team', handler='battle', team_mode='boss'),
                last_after=dict(scene='battle', handler='battle'))


def _owned_encounter(kind):
    progress = _owned_boss()
    if kind != 'boss':
        challenge = f'{kind}_challenge'
        progress['challenge_kind'] = challenge
        move = progress['move_target']
        move.update(kind=kind, encounter=dict(kind=kind, scene=challenge, frame='b'*64))
        move['map']['nodes'][1]['kind'] = kind
        roster = ['1001', '1002', '1003']
        progress['last_action'].update(page='battle', tables=[['1001']], roster=roster)
        progress['last_before'].update(page='battle', team_mode='battle', roster=roster, selected=['1001'])
    return progress


def _retry_page(progress, *, verified=True, reroll=False):
    port, before, calls = observe('battle_defeat', controls=['RETRY', 'END'], progress=progress,
                                  ordinary_retry_verified=verified, same_frame=True)
    port.settings = SimpleNamespace(strategy=SimpleNamespace(
        boss_mode='multi', reroll_after_three_battle_failures=reroll))
    return port, before, calls


def test_owned_boss_retry_waits_for_its_new_formation_and_keeps_retry_budget():
    from pcr_maa.labyrinth.screen_run import _advance

    progress = _owned_boss()
    port, before, calls = _retry_page(progress)
    action = battle.choose(port, before, progress, None)
    assert action == {'type': 'retry_battle', 'retry': 1, 'failed_teams': [['1001'], ['1002'], ['1003']]}
    battle.dispatch(port, action, before)
    assert calls == [('battle_defeat', 'retry_owned_boss')]
    team = dict(scene='team', handler='battle', team_mode='boss')
    assert battle.reconcile(action, before, team)
    assert battle.reconcile(action, before, dict(scene='boss_challenge', handler='battle', can_challenge=True))
    for page in (before, dict(scene='boss_challenge', handler='battle', can_challenge=False),
                 dict(scene='team', handler='battle', team_mode='battle'), dict(scene='battle'),
                 dict(scene='map'), dict(scene='item_reward')):
        assert not battle.reconcile(action, before, page)
    assert not battle.reconcile(action, dict(before, ordinary_retry_verified=False), team)

    updated = _advance(progress, action, before, team)
    assert updated['battle_started'] is False and updated['move_target']['boss_retry_count'] == 1
    assert updated['move_target']['boss_retry_failed_teams'] == action['failed_teams']
    assert 'boss_retry_count' not in progress['move_target']
    different_action = dict(progress['last_action'], tables=[['1004'], ['1005'], ['1006']])
    restarted = _advance(updated, different_action, progress['last_before'], progress['last_after'])
    assert restarted['battle_started'] is True and restarted['move_target']['boss_retry_count'] == 1
    port, before, _ = _retry_page(restarted)
    with pytest.raises(BatchStopped, match='^screen_battle_defeated$'):
        battle.choose(port, before, restarted, None)
    port, before, _ = _retry_page(restarted, reroll=True)
    assert battle.choose(port, before, restarted, None) == {
        'type': 'retry_battle', 'retry': 2, 'failed_teams': [['1001'], ['1002'], ['1003'], ['1004'], ['1005'], ['1006']]}
    limit = dict(restarted, move_target=dict(restarted['move_target'], boss_retry_count=2))
    port, before, _ = _retry_page(limit, reroll=True)
    with pytest.raises(BatchStopped, match='^screen_battle_defeated$'):
        battle.choose(port, before, limit, None)


@pytest.mark.parametrize('case', ['unknown_defeat', 'foreign_encounter', 'pending', 'external_run',
                                  'changed_native_scene', 'single_boss'])
def test_owned_boss_retry_rejects_uncertain_or_different_results(case):
    progress = _owned_boss()
    if case == 'foreign_encounter':
        progress['move_target']['map']['region'] = 2
    elif case == 'pending':
        progress['pending_action'] = {'type': 'retry_battle'}
    elif case == 'external_run':
        progress['external_run'] = True
    port, before, calls = _retry_page(progress, verified=case != 'unknown_defeat')
    if case == 'single_boss':
        port.settings.strategy.boss_mode = 'single'
    if case == 'changed_native_scene':
        action = battle.choose(port, before, progress, None)
        port.last_scene.payload['ordinary_retry_verified'] = False
        with pytest.raises(BatchStopped, match='^screen_battle_action_changed$'):
            battle.dispatch(port, action, before)
    else:
        with pytest.raises(BatchStopped, match='^screen_battle_defeated$'):
            battle.choose(port, before, progress, None)
    assert not calls


@pytest.mark.parametrize('kind', ['normal', 'ex'])
def test_single_battle_retry_requires_original_team_and_keeps_two_retries(kind):
    from pcr_maa.labyrinth.screen_run import _advance

    progress = _owned_encounter(kind)
    port, before, calls = _retry_page(progress)
    port.settings.strategy.boss_mode = 'single'
    challenge = f'{kind}_challenge'
    action = battle.choose(port, before, progress, None)
    assert action == dict(type='retry_battle', challenge_kind=challenge, retry=1, failed_teams=[['1001']])
    battle.dispatch(port, action, before)
    assert calls == [('battle_defeat', 'retry_owned_boss')]
    team = dict(scene='team', handler='battle', team_mode='battle')
    assert battle.reconcile(action, before, team)
    assert battle.reconcile(action, before, dict(scene=challenge, handler='battle', can_challenge=True))
    assert not battle.reconcile(action, before, dict(scene='boss_challenge', handler='battle', can_challenge=True))
    assert not battle.reconcile(action, before, dict(team, team_mode='boss'))
    updated = _advance(progress, action, before, team)
    assert updated['battle_started'] is False and updated['move_target']['battle_retry_count'] == 1
    assert updated['move_target']['battle_retry_failed_teams'] == [['1001']]

    team2 = dict(progress['last_before'], selected=['1002'])
    start = dict(progress['last_action'], tables=[['1002']])
    restarted = _advance(updated, start, team2, progress['last_after'])
    assert battle.retry_action(before, restarted, port.settings.strategy) == dict(
        action, retry=2, failed_teams=[['1001'], ['1002']])
    for mismatch in (dict(restarted, last_before=dict(team2, selected=['1003'])),
                     dict(restarted, move_target=dict(restarted['move_target'], battle_retry_count=2)),
                     dict(restarted, last_action=progress['last_action'], last_before=progress['last_before'])):
        assert battle.retry_action(before, mismatch, port.settings.strategy) is None


@pytest.mark.parametrize('kind', ['boss', 'normal', 'ex'])
@pytest.mark.parametrize('successor', [
    'formation', 'ambiguous', 'guard_miss', 'foreign_account', 'cold_ongoing', 'cold_pending', 'unverified_start',
])
def test_retry_requires_a_start_sent_and_observed_by_this_worker(tmp_path, successor, kind):
    from pcr_maa.native import NativeInputNotSent
    from pcr_maa.labyrinth import screen_account
    from pcr_maa.labyrinth.config import Settings
    from pcr_maa.labyrinth.screen_port import ScreenGamePort, _handler
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    from pcr_maa.labyrinth.screen_run_store import ScreenRunStore

    binding = dict(server='cn', device='test-device', account_id=123)
    settings = Settings.parse(dict(version=1, difficulty=5, goals=[dict(guild_id=1, clears=1)]))
    store = ScreenRunStore(tmp_path, binding, settings.payload())
    progress = _owned_encounter(kind)
    start_action = progress['last_action']
    page = start_action['page']
    retry_scope = 'boss' if kind == 'boss' else 'battle'
    initial = progress if successor == 'cold_ongoing' else dict(
        progress, battle_started=False, last_action=dict(type='enter_challenge', challenge_kind=f'{kind}_challenge'))
    store.update(dict(initial, run_id=store.run_id))
    if successor == 'cold_pending':
        store.begin(progress['last_action'], dict(progress['last_before'], page=page, tab=3,
                        selected=progress['last_action']['tables'][-1], frame='d' * 64))
    original = store.state
    starts, attempts = [], []
    elapsed = [0]

    class Port:
        tasker = None
        stop = staticmethod(lambda: False)
        _prepare = staticmethod(_handler)
        set_progress = ScreenGamePort.set_progress
        reconcile = ScreenGamePort.reconcile
        characters = SimpleNamespace(namespace='LabyCharacters' + 'a' * 32)

        def __init__(self):
            self.settings = settings
            self.progress = {}
            self.runtime = SimpleNamespace(perform=self.perform)
            self.reads = 0

        def observe(self):
            self.reads += 1
            if successor in ('cold_ongoing', 'cold_pending') and self.reads <= (2 if successor == 'cold_pending' else 1):
                return dict(scene='battle', handler='battle', frame='c' * 64)
            if successor not in ('cold_ongoing', 'cold_pending') and not starts:
                return dict(progress['last_before'], frame='d' * 64)
            if attempts and successor == 'formation':
                return dict(scene='team', handler='battle', team_mode=page, frame='f' * 64)
            self.last_scene = SimpleNamespace(kind='battle_defeat', payload=dict(
                same_frame=True, ordinary_retry_verified=True, controls={'END': {}, 'RETRY': {}}))
            return dict(battle.observe(self, self.last_scene), handler='battle', frame='e' * 64)

        def choose_action(self, before, progress, decision):
            assert not attempts
            if before['scene'] == 'team':
                return start_action
            return battle.choose(self, before, progress, decision)

        def dispatch(self, action, before):
            assert store.pending['action'] == action and store.pending['before'] == before
            assert f'{retry_scope}_retry_count' not in store.state['move_target']
            if action['type'] == 'start_battle':
                starts.append(action)
                entry = self.characters.namespace + 'StartOnce'
                return dict(tasker_inited=True, native_ok=True, task_id=202, nodes=[
                    dict(name=entry, completed=True, action=dict(name=entry, success=successor != 'unverified_start'))])
            return battle.dispatch(self, action, before)

        def perform(self, scene, operation):
            assert scene is self.last_scene
            attempts.append(operation)
            if successor == 'guard_miss':
                task_id = 12345
                proof = dict(source='native_task_events', complete=True, entry='LabySceneActionOnce',
                             task_id=task_id, started=True, finished=True, recognition_failed=True,
                             action_started=False, non_input_actions=[], failed=True)
                raise NativeInputNotSent(dict(task_id=task_id, tasker_inited=True, native_ok=False,
                                              nodes=[], input_execution='not_sent', native_evidence=proof))

    def checkpoint():
        if attempts and store.pending is None:
            raise BatchStopped('inspected_retry_settlement')

    port = Port()
    if successor in ('cold_ongoing', 'cold_pending'):
        continuation = screen_account.read_formation_continuation(port, tmp_path, tmp_path, 'cn', 'test-device')
        if successor == 'cold_pending' and kind != 'boss':
            assert continuation is None and not attempts
        else:
            assert continuation['binding'] == binding and continuation['run_id'] == store.run_id
            assert continuation['observed']['scene'] == 'battle' and not attempts
    active = dict(binding, account_id=456) if successor == 'foreign_account' else binding
    with pytest.raises(BatchStopped) as stopped:
        run_screen_batch(port, None, store, settings, account_id=active['account_id'],
                         current_binding=active, checkpoint=checkpoint, clock=lambda: elapsed[0],
                         sleep=lambda delay: elapsed.__setitem__(0, elapsed[0] + 10))
    if successor == 'foreign_account':
        assert str(stopped.value) == 'screen_account_changed' and not attempts and store.pending is None
        return
    if successor in ('cold_ongoing', 'cold_pending', 'unverified_start'):
        assert str(stopped.value) == 'screen_battle_defeated'
        assert len(starts) == int(successor == 'unverified_start') and not attempts
        assert store.pending is None and store.state['move_target'] == original['move_target']
        return
    assert len(starts) == 1
    assert attempts == ['retry_owned_boss'], stopped.value
    assert not store.completed['1']
    if successor == 'formation':
        assert str(stopped.value) == 'inspected_retry_settlement'
        assert store.pending is None and store.state['battle_started'] is False
        assert store.state['move_target'][f'{retry_scope}_retry_count'] == 1
        assert store.state['move_target'][f'{retry_scope}_retry_failed_teams'] == starts[0]['tables']
    elif successor == 'ambiguous':
        assert str(stopped.value) == 'screen_pending_readback_unknown'
        assert store.pending['action']['type'] == 'retry_battle'
        assert store.state['move_target'] == original['move_target']
    else:
        assert str(stopped.value) == 'inspected_retry_settlement'
        assert store.pending is None and store.state['move_target'] == original['move_target']
        guard_miss, = store._row['guard_miss_receipts'].values()
        assert guard_miss['evidence']['native']['input_execution'] == 'not_sent'
    if successor in ('formation', 'ambiguous'):
        # A cold restart with the retry settled or still pending waits for a
        # separately verified account path. It does not reissue the retry.
        assert screen_account.read_formation_continuation(port, tmp_path, tmp_path, 'cn', 'test-device') is None
        assert attempts == ['retry_owned_boss']


@pytest.mark.parametrize('challenge,area,total,started,win,expected', [
    ('boss_challenge', 3, 3, True, True, True), ('boss_challenge', 5, 5, True, True, True),
    ('boss_challenge', 3, 5, True, True, False), ('normal_challenge', 3, 3, True, True, False),
    ('boss_challenge', 3, 3, False, True, False), ('boss_challenge', 3, 3, True, False, False),
    ('boss_challenge', None, None, True, True, False),
])
def test_final_boss_needs_known_area_owned_challenge_and_win(challenge, area, total, started, win, expected):
    progress = {'challenge_kind': challenge, 'challenge_region': area, 'challenge_total_areas': total,
                'battle_started': started}
    _, observed, _ = observe('battle_victory', progress=progress,
                             anchors=['WIN'] if win else ['BATTLE_RESULT_REWARD_BANNER'])
    assert observed.get('final_boss_victory', False) is expected
    assert observed.get('boss_victory_verified', False) is (challenge == 'boss_challenge' and started and win)


def test_missing_boss_title_requires_owned_start_and_native_button():
    from pcr_maa.labyrinth.scene import Scene

    key = 'BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON'
    button = dict(anchor=key, box=[900, 610, 120, 50], score=.94)
    scene = Scene('unknown', {}, dict(source='maa', same_frame=True, clear_verified=False,
                                      anchors={key: button}, controls={'next': button}))
    progress = dict(challenge_region=3, challenge_total_areas=3, challenge_kind='boss_challenge',
                    last_action={'type': 'start_battle'}, battle_started=True)
    calls = []
    port = SimpleNamespace(progress=progress, last_scene=scene,
                           tasker=SimpleNamespace(controller=SimpleNamespace(cached_image=None)),
                           runtime=SimpleNamespace(perform=lambda s, op: calls.append((s.kind, op))))
    before = battle.observe(port, scene)
    assert before['scene'] == 'boss_summary' and before['final_boss_victory']
    action = battle.choose(port, before, progress, None)
    battle.dispatch(port, action, before)
    assert calls == [('boss_summary', 'settlement_next')]
    port.progress = dict(progress, last_action={'type': 'close_reward'})
    assert battle.observe(port, scene) is None
    port.progress = dict(progress, challenge_kind='normal_challenge')
    assert battle.observe(port, scene) is None
    port.progress = dict(progress, last_action={}, battle_started=False, pending_action={'type': 'start_battle'})
    pending = battle.observe(port, scene)
    assert pending['scene'] == 'boss_summary' and 'final_boss_victory' not in pending


def test_native_normal_challenge_click_then_same_intent_guard_on_team_frame(tmp_path, monkeypatch):
    """Recheck a reused normal-challenge observation against the actual click frame."""
    from hashlib import sha256
    from pathlib import Path
    from pcr_maa import native
    from pcr_maa.labyrinth.config import Goal, Settings
    from pcr_maa.labyrinth.screen_port import ScreenGamePort
    from pcr_maa.replay import SavedImages

    root = Path(__file__).resolve().parents[1]
    old = Path('.runtime/limingjie-integration-20261003/candidate-r28-source/.runtime/labyrinth-work/'
               'runs/2d46ab5973cf40939df7243cfc63bf8e/acceptance-ending/screen.png')
    normal = next((base / old for base in (root, Path.home() / 'Projects/pcr-agent-maa')
                   if (base / old).is_file()), None)
    team = root / ('.runtime/clan-nov28/integration/lab/app/.runtime/labyrinth-work/runs/'
                   'db8c7dc68b664ddea558edfc54ac20ea/screen-frames/05-team-49215bf4d9e4.png')
    if normal is None or not team.is_file():
        pytest.skip('private October normal challenge and November guild 5 team frames required')
    assert sha256(normal.read_bytes()).hexdigest() == 'e9e6020fadba3047643c347fdbb19c7b0b04d30064b4945ef750860629f1f7ea'
    assert sha256(team.read_bytes()).hexdigest() == '992dfbaeb8ab78b89deeb25761be0df83946183b0bdac75d7f7360fa617a1760'
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[native.read_image(normal)], [native.read_image(team)]])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, controller)
    try:
        port = ScreenGamePort(tasker, Settings((Goal(5, 1),)), 'cn-bilibili', lambda: False)
        observed = port.observe()
        assert observed['scene'] == 'normal_challenge' and observed['can_challenge']
        action = port.choose_action(observed, port.progress, None)
        sent = port.dispatch(action, observed)
        assert sent['native_ok'] and len(controller.clicks) == 1
        x, y = controller.clicks[0]
        assert 1028 <= x <= 1143 and 580 <= y <= 641
        # Emulate the single use of a prior planning observation when the page
        # has already become the actual guild 5 team selection. No device I/O.
        assert controller.stage == 1
        controller.stage = 0
        controller.frame = 0
        observed = port.observe()
        assert observed['scene'] == 'normal_challenge'
        controller.stage = 1
        controller.frame = 0
        action = port.choose_action(observed, port.progress, None)
        with pytest.raises(native.NativeInputNotSent) as miss:
            port.dispatch(action, observed)
        raw = miss.value.receipt
        proof = raw.get('paired_native_evidence') or raw['native_evidence']
        assert raw['input_execution'] == 'not_sent'
        assert proof['entry'] == 'LabySceneActionOnce' and proof['task_id'] == raw['task_id'] > 0
        assert proof['complete'] and proof['recognition_failed'] and not proof['action_started']
        assert len(controller.clicks) == 1 and not controller.swipes
    finally:
        assert native.stop_tasker(tasker)['idle']


def test_r326_boss_tabs_survive_empty_team_and_diamond_prefix(tmp_path, monkeypatch):
    from pathlib import Path
    from pcr_maa import native
    from pcr_maa.labyrinth import scene
    from pcr_maa.replay import SavedImages

    app = Path(__file__).resolve().parents[1] / '.runtime/clan-nov28/integration/lab/app/.runtime'
    runs = app / 'labyrinth-work/runs'
    frames = [
        (runs / 'ff30dc75b01a4dd5b43c2c9b02f1fdda/screen-frames/05-team-11dbf8a1c2a3.png', '队伍1'),
        (app / ('player-logs/labyrinth/5b1e7c0d63404f62b139e8f935f582fd/'
                'image-25b496b1b20d4f7db11340f4af55403c.png'), '队伍3'),
        (runs / 'db8c7dc68b664ddea558edfc54ac20ea/screen-frames/05-team-49215bf4d9e4.png', None),
    ]
    if any(not path.is_file() for path, _ in frames):
        pytest.skip('private R326 first/third Boss tab and ordinary team frames required')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[native.read_image(path)] for path, _ in frames])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, controller)
    try:
        runtime = scene.MaaSceneRuntime(tasker)
        for index, (_, expected_label) in enumerate(frames):
            controller.stage = index
            controller.frame = 0
            observed = runtime.observe(probe_kinds=tuple(scene._RULES))
            assert observed.kind == 'team'
            assert (observed.payload.get('team_mode') == 'boss') == (expected_label is not None)
            assert observed.payload.get('member_label') == expected_label
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.stop_tasker(tasker)['idle']


def test_r382_pending_start_reads_real_boss_battle_and_area_three_victory(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from pcr_maa import native
    from pcr_maa.labyrinth.config import Settings
    from pcr_maa.labyrinth.screen_port import ScreenGamePort
    from pcr_maa.labyrinth.screen_run import _advance, _observe
    from pcr_maa.replay import SavedImages

    archive = Path(__file__).resolve().parents[1] / '.runtime/clan-nov28/lab-onsite'
    journal = archive / 'audit/guild5-start_battle-r382-private.json'
    frames = [archive / 'frames/normalized' / ('guild5-r382-' + name + '.png')
              for name in ('boss-after-start', 'live-boss-in-fight', 'boss-next-observation', 'boss-result')]
    if not all(p.is_file() for p in (journal, *frames)):
        pytest.skip('private R382 guild 5 start receipt, animation, Boss HUD and result frames required')
    row = json.loads(journal.read_text(encoding='utf-8-sig'))
    saved, pending = row['state'], row['pending']
    assert row['revision'] == 382 and pending['action']['type'] == 'start_battle'
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    resource = native.load_resource(cpu_only=True)
    controller = SavedImages([[native.read_image(p)] for p in frames])
    tasker = native.bind(resource, controller)
    try:
        port = ScreenGamePort(tasker, Settings.parse(row['settings']), 'cn-bilibili', lambda: False)
        read = lambda: _observe(port, saved, pending, row['binding']['account_id'])
        assert read()['scene'] == 'unknown'
        controller.stage, controller.frame = 1, 0
        battle = read()
        assert (battle['scene'], battle['boss_hp'], battle['boss_max_hp']) == ('battle', 49540648, 65000000)
        assert port.reconcile(pending['action'], pending['before'], battle)
        saved = _advance(saved, pending['action'], pending['before'], battle)
        pending = None
        controller.stage, controller.frame = 2, 0
        battle = read()
        assert (battle['scene'], battle['boss_hp'], battle['timer']) == ('battle', 3833759, '0:42')
        controller.stage, controller.frame = 3, 0
        result = read()
        assert result['scene'] == 'boss_summary' and result['boss_victory_verified']
        assert not result.get('final_boss_victory')
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.stop_tasker(tasker)['idle']


def test_r426_owned_ex_combat_and_single_party_win(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from pcr_maa import native
    from pcr_maa.labyrinth.config import Settings
    from pcr_maa.labyrinth.screen_port import ScreenGamePort
    from pcr_maa.labyrinth.screen_run import _observe
    from pcr_maa.replay import SavedImages

    archive = Path(__file__).resolve().parents[1] / '.runtime/clan-nov28'
    source = archive / ('integration/lab/app/.runtime/player-logs/labyrinth/'
                        '7e0178425ebf4b4d92e789613677e859/image-c4408f01e385452da1b6eb9bfe4b3e5a.png')
    second = archive / 'lab-onsite/frames/normalized/guild5-r426-region-four-battle.png'
    victory = archive / 'lab-onsite/frames/normalized/guild5-r426-normal-result-original.png'
    journal = archive / 'lab-onsite/audit/guild5-none-r426-private.json'
    if not all(p.is_file() for p in (source, second, victory, journal)):
        pytest.skip('private R426 island whale combat, single-party win and journal required')
    row = json.loads(journal.read_text(encoding='utf-8-sig'))
    saved = row['state']
    assert row['revision'] == 426 and saved['challenge_kind'] == 'ex_challenge'
    assert saved['last_action']['type'] == 'start_battle' and saved['battle_started'] is True
    frame = native.read_image(source)
    next_frame = native.read_image(second)
    no_health = next_frame.copy()
    no_health[52:84, 688:927] = 0
    no_controls = no_health.copy()
    no_controls[514:596, 1170:1275] = 0
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[f] for f in (frame, next_frame, no_health,
                                            no_controls, native.read_image(victory))])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, controller)
    try:
        port = ScreenGamePort(tasker, Settings.parse(row['settings']), 'cn-bilibili', lambda: False)

        def read(index, state=saved):
            from hashlib import sha256
            controller.stage, controller.frame = index, 0
            view = _observe(port, state, None, row['binding']['account_id'])
            original = {0: ('battle', source), 1: ('battle-next', second), 4: ('victory', victory)}.get(index)
            if state is saved and original:
                label, path = original
                receipt = dict(producer='ScreenGamePort/SavedImages', view=view, raw_scene=port.last_scene.kind,
                               input_sha256=sha256(path.read_bytes()).hexdigest(),
                               native_task_id=port.last_scene.native.get('task_id'), clicks=controller.clicks)
                (tmp_path / (label + '.json')).write_text(json.dumps(receipt, ensure_ascii=False), encoding='utf-8')
            return view

        views = [read(0)]
        assert views[0]['scene'] == 'battle'
        # This brighter frame also matches the existing combat menu template.
        hud = battle._battle_hud(port, port.last_scene)
        assert (hud['timer'], hud['boss_hp'], hud['boss_max_hp']) == ('1:11', 35937167, 45000000)
        views.extend(read(i) for i in range(1, 5))
        assert (views[1]['scene'], views[1]['timer'], views[1]['boss_hp'], views[1]['boss_max_hp']) == (
            'battle', '1:02', 20179666, 45000000)
        assert views[2]['scene'] == 'battle' and views[2]['auto_control_visible']
        assert views[3]['scene'] == 'unknown'
        assert views[4]['scene'] == 'battle_victory' and 'boss_victory_verified' not in views[4]
        action = port.choose_action(views[4], saved, None)
        assert action == {'type': 'battle_next', 'stage': 'win'}
        assert read(1, dict(saved, last_action={}, battle_started=False))['scene'] == 'unknown'
        (tmp_path / 'r426-views.json').write_text(json.dumps(views, ensure_ascii=False), encoding='utf-8')
        assert not controller.clicks and not controller.swipes
    finally:
        assert native.stop_tasker(tasker)['idle']
