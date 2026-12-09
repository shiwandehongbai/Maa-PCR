import os
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest

from pcr_maa import native
from pcr_maa.labyrinth import screen_account as account
from pcr_maa.labyrinth.batch import BatchStopped
from pcr_maa.labyrinth.game_session import game_session_pipeline, logged_navigation_pipeline
from pcr_maa.replay import SavedImages


def test_logged_navigation_does_not_require_an_expected_uid_or_install_login():
    nodes = logged_navigation_pipeline()
    known_account = game_session_pipeline(123456789)
    assert 'LabyClientTitleStartOnce' not in nodes
    assert 'LabyClientResumeHomeDepartOnce' not in nodes
    for name, node in nodes.items():
        assert known_account[name] == node


def test_open_main_menu_uses_the_crystal_only_on_the_guarded_adventure_page(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail('saved-frame navigation may not connect to a device or network')

    monkeypatch.setattr(socket.socket, 'connect', deny)
    monkeypatch.setattr(native, 'RUNTIME', tmp_path/'native')
    root = Path(__file__).resolve().parents[1]
    sample = root/'assets/resource/clan-battle-calibrations/cn-bilibili-202610141448/samples/adventure.png'
    normal = native.read_image(sample)
    hidden_label = normal.copy()
    hidden_label[650:720, 1130:1280] = 245
    missing_crystal = hidden_label.copy()
    missing_crystal[628:653, 1162:1201] = 245
    other_page = hidden_label.copy()
    other_page[240:420, 600:1180] = 245
    resource = native.load_resource(cpu_only=True)
    assert resource.override_pipeline(logged_navigation_pipeline())
    target = 'LabyClientOpenMainMenuOnce'
    for frame, expected, uses_crystal in (
        (normal, True, False),
        (hidden_label, True, True),
        (missing_crystal, False, False),
        (other_page, False, True),
    ):
        controller = SavedImages([[frame]])
        tasker = native.bind(resource, controller)
        try:
            if uses_crystal:
                assert not native.run(tasker, 'LabyClientMainMenuButtonText')['native_ok']
                assert native.run(tasker, 'LabyClientMainMenuButtonCrystal')['native_ok']
            receipt = native.run(tasker, target, reset_hits=(target,))
            assert receipt['native_ok'] is expected and not controller.swipes
            if expected:
                (x, y), = controller.clicks
                if uses_crystal:
                    assert 1165 <= x < 1198 and 631 <= y < 650
                else:
                    assert 1130 <= x < 1280 and 650 <= y < 720
            else:
                assert not controller.clicks
        finally:
            native.stop_tasker(tasker)


@pytest.mark.parametrize(('page', 'first_steps'), [
    ('client_home', ['LabyClientHomeToAdventure', 'LabyClientOpenMainMenuOnce', 'LabyClientOpenProfileOnce']),
    ('adventure', ['LabyClientOpenMainMenuOnce', 'LabyClientOpenProfileOnce']),
    ('labyrinth_home', [account._HOME_BACK, 'LabyClientOpenMainMenuOnce', 'LabyClientOpenProfileOnce']),
    ('menu', ['LabyClientOpenProfileOnce']),
    ('profile', []),
])
def test_read_live_profile_and_restore_adventure(monkeypatch, page, first_steps):
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda: False)
    inputs, reads = [], []
    monkeypatch.setattr(account, '_install', lambda tasker: None)
    monkeypatch.setattr(account, '_page', lambda port: page)
    monkeypatch.setattr(account, '_click', lambda port, node: inputs.append(node))
    monkeypatch.setattr(account, '_wait', lambda port, node: reads.append(node))
    monkeypatch.setattr(account, 'observe_profile', lambda tasker, stopped: {'own-profile': True})
    monkeypatch.setattr(account, 'profile_player_id', lambda receipt: 137 if receipt['own-profile'] else None)
    assert account.read_account_id(port) == 137
    assert inputs == [*first_steps, 'LabyClientProfileBackOnce', 'LabyClientMenuToAdventureOnce']
    assert reads[-2:] == ['LabyClientMainMenuObserved', 'LabyClientAdventureObserved']


def test_unknown_in_run_does_not_exit_or_reuse_account(monkeypatch):
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda: False,
                           progress={'account_id': 137})
    monkeypatch.setattr(account, '_install', lambda tasker: None)
    monkeypatch.setattr(account, '_page', lambda port: 'unknown')
    monkeypatch.setattr(account, '_click', lambda *args: pytest.fail('unexpected input'))
    with pytest.raises(BatchStopped, match='screen_account_requires_logged_menu'):
        account.read_account_id(port)


@pytest.mark.parametrize('pending_start', [False, True])
@pytest.mark.parametrize('result', ['ordinary', 'unclassified_defeat', 'revival', 'ongoing', 'victory'])
def test_cold_start_readback_does_not_claim_account_from_ordinary_defeat(tmp_path, pending_start, result):
    from pcr_maa.labyrinth.config import Settings
    from pcr_maa.labyrinth.screen_port import ScreenGamePort, _handler
    from pcr_maa.labyrinth.screen_run_store import ScreenRunStore

    binding = dict(server='cn', device='test-device', account_id=123)
    settings = Settings.parse(dict(version=1, difficulty=5, goals=[dict(guild_id=1, clears=1)]))
    store = ScreenRunStore(tmp_path, binding, settings.payload())
    action = dict(type='start_battle', page='boss', tables=[['1001'], ['1002'], ['1003']])
    before = dict(scene='team', handler='battle', page='boss', team_mode='boss', tab=3,
                  selected=['1003'], frame='a' * 64)
    state = dict(run_id=store.run_id, challenge_kind='boss_challenge', battle_started=not pending_start)
    if not pending_start:
        state.update(last_action=action, last_before=before,
                     last_after=dict(scene='battle', handler='battle', frame='b' * 64))
    store.update(state)
    if pending_start:
        store.begin(action, before)
    raw = store.path.read_bytes()
    view = dict(scene='battle_defeat', handler='battle', frame='e' * 64)
    if result == 'ordinary':
        view.update(ordinary_retry_verified=True, revival_result=False)
    elif result == 'revival':
        view['revival_result'] = True
    elif result == 'ongoing':
        view['scene'] = 'battle'
    elif result == 'victory':
        view['scene'] = 'battle_victory'

    class Port:
        tasker = None
        stop = staticmethod(lambda: False)
        _prepare = staticmethod(_handler)
        set_progress = ScreenGamePort.set_progress
        reconcile = ScreenGamePort.reconcile
        progress = {}

        def observe(self):
            return view

        def dispatch(self, *args):
            pytest.fail('cold account proof must send no input')

    port = Port()
    if result in ('ordinary', 'unclassified_defeat'):
        with pytest.raises(BatchStopped, match='^screen_old_run_resume_unknown$'):
            account.read_formation_continuation(port, tmp_path, tmp_path, 'cn', 'test-device')
    else:
        continuation = account.read_formation_continuation(port, tmp_path, tmp_path, 'cn', 'test-device')
        assert continuation['observed'] == view and continuation['binding'] == binding
    assert not port.progress
    assert store.path.read_bytes() == raw


def test_stopped_before_navigation(monkeypatch):
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda: True)
    monkeypatch.setattr(account, '_install', lambda *args: pytest.fail('unexpected installation'))
    with pytest.raises(BatchStopped, match='stopped'):
        account.read_account_id(port)


@pytest.mark.parametrize(('saved', 'kind', 'handler', 'active', 'resumed', 'expected'), [
    ({}, None, None, True, None, []),
    ({}, 'open_adventure', 'entry', True, None, []),
    ({}, 'open_labyrinth', 'entry', True, None, ['open_labyrinth']),
    ({'clear_seen':True}, 'settle_clear', 'settlement', True, None, ['open_labyrinth']),
    ({'actual_guild_id':5}, None, None, False, None, ['open_labyrinth']),
    ({}, 'shop_buy_confirm', 'shop', True, 'shop', ['open_labyrinth','continue_labyrinth']),
    ({'last_after':{'handler':'map'}}, None, None, True, 'map', ['open_labyrinth','continue_labyrinth']),
])
def test_restore_only_an_existing_run(monkeypatch, saved, kind, handler, active, resumed, expected):
    from pcr_maa.labyrinth import screen_entry

    frames = iter([{'scene':'adventure'}, {'scene':'labyrinth_home', 'run_active':active},
                   {'scene':resumed, 'handler':'shop' if resumed == 'shop' else None}])
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, observe=lambda:next(frames),
                           set_progress=lambda saved:None)
    inputs = []
    monkeypatch.setattr(screen_entry, 'dispatch', lambda port, action, before:inputs.append(action['type']))
    monkeypatch.setattr(account, '_wait', lambda *args:None)
    pending = {'action':{'type':kind}, 'before':{'handler':handler}} if kind else None
    account.restore_after_identity(port, saved, pending)
    assert inputs == expected


def test_ambiguous_departure_card_never_resends(monkeypatch):
    from pcr_maa.labyrinth import screen_entry

    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, set_progress=lambda saved:None,
                           observe=lambda:{'scene':'labyrinth_home', 'run_active':None})
    monkeypatch.setattr(screen_entry, 'dispatch', lambda *args:pytest.fail('unknown card was clicked'))
    with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
        account.restore_after_identity(port, {'actual_guild_id':5}, None)


@pytest.mark.parametrize('difference', ['missing_price', 'missing_before_count', 'idle', 'same_tickets', None])
def test_restore_paid_departure_requires_original_quote_active_card_and_deduction(monkeypatch, difference):
    from pcr_maa.labyrinth import screen_entry

    progress = {'entry_tickets':43, 'target_guild_id':3}
    quote = {'scene':'guild_confirmation', 'handler':'entry', 'quoted_guild_id':3, 'ticket_price':1, 'frame':'q'}
    home = {'scene':'labyrinth_home', 'handler':'entry', 'run_active':True, 'ticket_count':42, 'frame':'h'}
    if difference == 'missing_price':
        del quote['ticket_price']
    if difference == 'missing_before_count':
        del progress['entry_tickets']
    if difference == 'idle':
        home['run_active'] = False
    if difference == 'same_tickets':
        home['ticket_count'] = 43
    frames = iter([home, {'scene':'opening'}])
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, set_progress=lambda saved:None,
                           observe=lambda:next(frames))
    inputs = []
    monkeypatch.setattr(screen_entry, 'dispatch', lambda port, action, before:inputs.append(action['type']))
    pending = {'action':{'type':'confirm_departure', 'guild_id':3}, 'before':quote}
    if difference is not None:
        with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
            account.restore_after_identity(port, progress, pending)
        assert inputs == []
    else:
        assert account.restore_after_identity(port, progress, pending) == {'paid_departure_home':home}
        assert inputs == ['continue_labyrinth']


def test_unproven_departure_rewards_preserve_the_popup(monkeypatch):
    from pcr_maa.labyrinth import screen_guild_entry

    monkeypatch.setattr(screen_guild_entry, 'probe', lambda port:{'opening_step':'departure_reward',
        'guild_id':3, 'actual_guild_id':3, 'departure_rewards':{'mark':1}})
    monkeypatch.setattr(screen_guild_entry, 'dispatch', lambda *args:pytest.fail('unverified close'))
    with pytest.raises(BatchStopped, match='screen_account_requires_logged_menu'):
        account._leave_opening_or_map(object(), 'departure_reward')


def test_verified_king_guild_reward_leaves_through_the_empty_opening_once(monkeypatch):
    from pcr_maa.labyrinth import screen_guild_entry

    reward = dict(scene='opening', opening_step='departure_reward', guild_id=4, actual_guild_id=4,
                  departure_rewards={'mark': 1, 'relic': 1}, added_relic_ids=[40004])
    monkeypatch.setattr(screen_guild_entry, 'probe', lambda _: reward)
    steps = []
    monkeypatch.setattr(screen_guild_entry, 'dispatch', lambda _, action, before: steps.append(action))
    monkeypatch.setattr(account, '_click', lambda _, node: steps.append(('click', node)))
    monkeypatch.setattr(account, '_wait', lambda _, node: steps.append(('observe', node)))
    assert account._leave_opening_or_map(object(), 'departure_reward') == 'labyrinth_home'
    assert steps == [dict(type='opening_departure_reward_close', guild_id=4), ('observe', account._OPENING),
                     ('click', account._OPENING_MAP), ('observe', account._MAP),
                     ('click', account._MAP_BACK), ('observe', 'LabyClientResumeHomeObserved')]


@pytest.mark.parametrize('reward_change', [dict(added_relic_ids=[40005]), dict(added_relic_ids=[]),
                                          dict(guild_id=3), dict(departure_rewards={'mark': 1})])
def test_unproven_king_guild_reward_never_closes(monkeypatch, reward_change):
    from pcr_maa.labyrinth import screen_guild_entry

    reward = dict(scene='opening', opening_step='departure_reward', guild_id=4, actual_guild_id=4,
                  departure_rewards={'mark': 1, 'relic': 1}, added_relic_ids=[40004])
    monkeypatch.setattr(screen_guild_entry, 'probe', lambda _: dict(reward, **reward_change))
    monkeypatch.setattr(screen_guild_entry, 'dispatch', lambda *_: pytest.fail('unverified close'))
    with pytest.raises(BatchStopped, match='screen_account_requires_logged_menu'):
        account._leave_opening_or_map(object(), 'departure_reward')


@pytest.mark.parametrize('mismatch', [None, 'idle', 'other_ticket', 'other_guild', 'missing_entry'])
def test_granted_opening_character_resumes_only_with_original_paid_ticket(monkeypatch, mismatch):
    from pcr_maa.labyrinth import screen_entry

    joined = dict(handler='entry', scene='opening', guild_id=5, opening_step='joined', joined_ids=[106801],
                  frame='a' * 64)
    chosen = [101101, 109101, 117101]
    previous = dict(type='opening_joined_close', guild_id=5, joined_ids=chosen, await_reward='grant')
    progress = dict(run_id='run', guild_id=5, target_guild_id=5, actual_guild_id=5, difficulty=3,
                    actual_difficulty=3, entry_tickets=43, opening_active=True,
                    opening_selected=['1011', '1091', '1171'], known_unit_ids=chosen + [106801],
                    last_action=previous, last_before=dict(joined, joined_ids=chosen, frame='b' * 64),
                    last_after=dict(joined, frame='c' * 64))
    pending = dict(id='grant', before=joined, action=dict(type='opening_joined_close', guild_id=5,
                                                          await_reward='relic_or_map', joined_ids=[106801]))
    home = dict(handler='entry', scene='labyrinth_home', run_active=mismatch != 'idle', frame='d' * 64,
                ticket_count=41 if mismatch == 'other_ticket' else 42)
    if mismatch == 'other_guild':
        progress['actual_guild_id'] = 3
    if mismatch == 'missing_entry':
        del progress['entry_tickets']
    centered_map = dict(scene='unknown', raw_scene='map', opening_wait='grant_map_stability',
                        opening_map_visible=True, opening_map_read_id=208, region=1, unit_count=4,
                        gold=2000, relic_count=1, frame='e' * 64)
    pages = iter([home, centered_map])
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, set_progress=lambda p:None,
                           observe=lambda:next(pages))
    actions = []
    monkeypatch.setattr(screen_entry, 'dispatch', lambda port, action, before:actions.append(action['type']))
    if mismatch:
        with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
            account.restore_after_identity(port, progress, pending)
        assert not actions
    else:
        assert account.restore_after_identity(port, progress, pending) == {'grant_home':home}
        assert actions == ['continue_labyrinth']


@pytest.mark.parametrize(('grant_home_checked', 'change'), [
    (False, {}), (True, {'opening_map_visible':False}), (True, {'opening_wait':'other'}),
    (True, {'raw_scene':'unknown'}), (True, {'opening_map_read_id':True}),
    (True, {'opening_map_read_id':0}), (True, {'region':2}), (True, {'unit_count':3}),
    (True, {'relic_count':-1}), (True, {'gold':None}), (True, {'frame':''}),
])
def test_map_wait_needs_known_grant_home_and_complete_map_readback(monkeypatch, grant_home_checked, change):
    current = dict(scene='unknown', raw_scene='map', opening_wait='grant_map_stability', opening_map_visible=True,
                   opening_map_read_id=258, region=1, unit_count=4, gold=2000, relic_count=1, frame='e' * 64)
    current.update(change)
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, observe=lambda:current)
    now = iter([0, 1, 31])
    monkeypatch.setattr(account, 'monotonic', lambda:next(now))
    monkeypatch.setattr(account, 'sleep', lambda duration:None)
    with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
        account._wait_for_resume(port, {'scene':'labyrinth_home', 'run_active':True},
                                 grant_home_checked=grant_home_checked)


def test_opening_preview_uses_upper_arrow_and_requires_active_card(monkeypatch):
    sequence = []
    monkeypatch.setattr(account, '_click', lambda port, node:sequence.append(('click',node)))
    monkeypatch.setattr(account, '_wait', lambda port, node:sequence.append(('read',node)))
    assert account._leave_opening_or_map(object(), 'empty_opening') == 'labyrinth_home'
    assert sequence == [('click',account._OPENING_MAP), ('read',account._MAP),
                        ('click',account._MAP_BACK), ('read','LabyClientResumeHomeObserved')]


@pytest.mark.parametrize('mismatch', [
    None, 'active', 'ticket', 'same_read', 'invalid_read', 'different_level', 'different_list',
    'dialog', 'wrong_dialog',
])
def test_old_open_difficulty_reopens_only_the_unpaid_guild_menu(monkeypatch, mismatch):
    from pcr_maa.labyrinth import screen_entry

    progress = dict(target_guild_id=5, actual_difficulty=2, difficulty=1, entry_tickets=43)
    old = dict(scene='guild', handler='entry', frame='before', difficulty=2, visible_guild_ids=[1,2,3])
    pending = dict(action=dict(type='open_difficulty', guild_id=5, difficulty=1), before=old)
    home = dict(scene='labyrinth_home', handler='entry', frame='home',
                run_active=mismatch == 'active', ticket_count=42 if mismatch == 'ticket' else 43)
    first = dict(old, frame='fresh', guild_read_id=20)
    second = dict(first, guild_read_id=21)
    if mismatch in ('dialog', 'wrong_dialog'):
        first = dict(scene='difficulty', handler='entry', frame='modal', guild_read_id=22,
                     levels=[1, 2, 3], selected_level=1 if mismatch == 'wrong_dialog' else 2,
                     controls={'cancel':[401, 600, 48, 20]})
    if mismatch == 'same_read':
        second['guild_read_id'] = first['guild_read_id']
    if mismatch == 'invalid_read':
        second['guild_read_id'] = True
    if mismatch == 'different_level':
        second['difficulty'] = 1
    if mismatch == 'different_list':
        second['visible_guild_ids'] = [2,3,4]
    pages = iter([home, first, second])
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, set_progress=lambda p:None,
                           observe=lambda:next(pages))
    actions = []
    monkeypatch.setattr(screen_entry, 'dispatch', lambda port, action, before:actions.append(action['type']))
    if mismatch is None:
        assert account.restore_after_identity(port, progress, pending) == {
            'difficulty_home':home, 'first_guild':first, 'second_guild':second}
    elif mismatch == 'dialog':
        assert account.restore_after_identity(port, progress, pending) is None
    else:
        with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
            account.restore_after_identity(port, progress, pending)
    assert actions == ([] if mismatch in ('active', 'ticket') else ['open_departure'])


@pytest.mark.parametrize(('kind', 'tickets', 'target'), [
    ('move', 42, 'previous_move'), ('move', 0, 'previous_move'),
    ('move', -1, 'active_run'), ('move', True, 'active_run'), ('move', None, 'active_run'),
    ('confirm_move', 42, 'active_run'), ('shop_buy_confirm', 42, 'active_run')])
def test_only_unconfirmed_preview_uses_the_saved_home_receipt(kind, tickets, target):
    saved = {'actual_guild_id':3, 'departure_receipt':{'home_tickets':tickets}}
    pending = {'action':{'type':kind}, 'before':{'handler':'map'}}
    assert account._restore_page(saved, pending) == target


@pytest.mark.parametrize(('kind', 'departure', 'target'), [
    ('move', None, 'move_after_area_transfer'), ('move', {'home_tickets': 42}, 'previous_move'),
    ('confirm_move', None, 'active_run')])
def test_move_after_area_transfer_chooses_its_admission_evidence(kind, departure, target):
    saved = dict(actual_guild_id=5, opening_grant_receipt={'guild_id': 5, 'home_tickets': 42},
                 area_transfer_receipt={'from_region': 2, 'to_region': 3}, departure_receipt=departure)
    pending = dict(action={'type': kind}, before={'handler': 'map'})
    assert account._restore_page(saved, pending) == target


@pytest.mark.parametrize('current_count', [41, 42])
def test_restore_move_stops_before_continuing_if_tickets_changed(monkeypatch, current_count):
    from pcr_maa.labyrinth import screen_entry

    departure = dict(guild_id=3, entry_tickets=43, home_tickets=42, ticket_price=1, operation_id='depart',
                     quote_frame='a'*64, opening_frame='b'*64, home_frame='c'*64)
    saved = dict(actual_guild_id=3, target_guild_id=3, entry_tickets=43, departure_receipt=departure)
    pending = dict(id='move', action={'type':'move'}, before={'handler':'map'})
    home = dict(scene='labyrinth_home', handler='entry', run_active=True, frame='d'*64, ticket_count=current_count)
    frames = iter([home, {'scene':'map'}])
    port = SimpleNamespace(tasker=SimpleNamespace(), stop=lambda:False, set_progress=lambda saved:None,
                           observe=lambda:next(frames))
    inputs = []
    monkeypatch.setattr(screen_entry, 'dispatch', lambda port, action, before:inputs.append(action['type']))
    if current_count != 42:
        with pytest.raises(BatchStopped, match='screen_old_run_resume_unknown'):
            account.restore_after_identity(port, saved, pending)
        assert not inputs
    else:
        assert account.restore_after_identity(port, saved, pending) == {'restored_move_home':home}
        assert inputs == ['continue_labyrinth']


def test_saved_departure_reward_to_active_home_without_selecting_or_retiring():
    from pcr_maa import native
    from pcr_maa.replay import SavedImages
    from pcr_maa.labyrinth import screen_entry
    from pcr_maa.labyrinth.scene import Scene

    location = os.environ.get('PCR_LABYRINTH_ACCOUNT_RECOVERY_FRAMES')
    if not location:
        pytest.skip('private CN opening and navigation frames not distributed')
    folder = Path(location)
    names = ('guild3-opening-after-departure', 'dismiss-confirmed-guild3-reward',
             'guild3-first-map-stable', 'guild3-first-map-top-left-back')
    ctrl = SavedImages([[native.read_image(folder / (name + '.png'))] for name in names])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, ctrl)
    tasker._resource_holder = resource
    port = SimpleNamespace(tasker=tasker, stop=lambda:False, progress={})
    try:
        account._install(tasker)
        assert account._page(port) == 'departure_reward'
        assert account._leave_opening_or_map(port, 'departure_reward') == 'labyrinth_home'
        assert len(ctrl.clicks) == 3 and not ctrl.swipes
        for (x,y), (left,top,right,bottom) in zip(ctrl.clicks, (
                (487,584,794,678), (52,600,128,680), (5,12,78,72))):
            assert left <= x < right and top <= y < bottom
        screen_entry.prepare(port)
        card = screen_entry.observe(port, Scene('home', {}, {}))
        assert card['run_active'] is True and card['ticket_count'] == 42
        # The same arrow on a later map is navigable. A purchase confirmation
        # above the map must never send the player away from an unresolved bill.
        for name, expected in (('labyrinth-map-ex-20261022-target.png', 'map'),
                               ('labyrinth-shop-relics-confirm-20261108.png', 'unknown')):
            ctrl.stages = [[native.read_image(native.ROOT / 'tests/data' / name)]]
            ctrl.stage = ctrl.frame = 0
            assert account._page(port) == expected
        assert len(ctrl.clicks) == 3
    finally:
        stopped = native.stop_tasker(tasker)
        assert stopped['idle'] and stopped['stop_completed']


def test_saved_role_bag_closes_to_map_but_relic_bag_stays_open():
    from pcr_maa import native
    from pcr_maa.replay import SavedImages

    location = os.environ.get('PCR_LABYRINTH_ACCOUNT_RECOVERY_FRAMES')
    if not location:
        pytest.skip('private CN role and relic status panels not distributed')
    folder = Path(location)
    ctrl = SavedImages([[native.read_image(folder / name)] for name in (
        'guild3-role-panel-physical.png', 'guild3-after-physical-inventory.png',
        'guild3-inventory-to-active-home.png')])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, ctrl)
    tasker._resource_holder = resource
    port = SimpleNamespace(tasker=tasker, stop=lambda:False, progress={})
    try:
        account._install(tasker)
        assert account._page(port) == 'role_bag'
        assert account._leave_opening_or_map(port, 'role_bag') == 'labyrinth_home'
        close, back = ctrl.clicks
        assert 500 <= close[0] < 780 and 604 <= close[1] < 684
        assert 5 <= back[0] < 78 and 12 <= back[1] < 72
        ctrl.stages = [[native.read_image(folder / 'guild3-relic-panel-physical.png')]]
        ctrl.stage = ctrl.frame = 0
        assert account._page(port) == 'unknown'
        assert len(ctrl.clicks) == 2 and not ctrl.swipes
    finally:
        stopped = native.stop_tasker(tasker)
        assert stopped['idle'] and stopped['stop_completed']


def test_saved_difficulty_cancel_and_guild_back_preserve_idle_tickets():
    from pcr_maa import native
    from pcr_maa.replay import SavedImages
    from pcr_maa.labyrinth import screen_entry
    from pcr_maa.labyrinth.scene import Scene

    location = os.environ.get('PCR_LABYRINTH_ACCOUNT_RECOVERY_FRAMES')
    if not location:
        pytest.skip('private CN pre-departure return sequence not distributed')
    folder = Path(location)
    ctrl = SavedImages([[native.read_image(folder / name)] for name in (
        'difficulty-cancel-before.png', 'lab-home-return-before.png', 'lab-home-return.png')])
    resource = native.load_resource(cpu_only=True)
    tasker = native.bind(resource, ctrl)
    tasker._resource_holder = resource
    port = SimpleNamespace(tasker=tasker, stop=lambda:False, progress={})
    try:
        account._install(tasker)
        assert account._page(port) == 'difficulty'
        assert resource.override_pipeline({account._GUILD_LIST:{'timeout':0}})
        assert not native.run(tasker, account._GUILD_LIST)['native_ok']
        assert account._leave_opening_or_map(port, 'difficulty') == 'labyrinth_home'
        cancel, back = ctrl.clicks
        assert 335 <= cancel[0] < 648 and 577 <= cancel[1] < 684
        assert 5 <= back[0] < 78 and 12 <= back[1] < 72
        assert not ctrl.swipes
        card = screen_entry.observe(port, Scene('home', {}, {}))
        assert card['run_active'] is False and card['ticket_count'] == 43
        ctrl.stage = 1
        ctrl.frame = 0
        assert account._page(port) == 'guild' and len(ctrl.clicks) == 2
    finally:
        stopped = native.stop_tasker(tasker)
        assert stopped['idle'] and stopped['stop_completed']
