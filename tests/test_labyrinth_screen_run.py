"""Screen-only runs exercise the real owner dispatch and recover a paid input only by readback."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from pcr_maa.labyrinth.batch import BatchStopped
from pcr_maa.labyrinth.config import Goal, Settings
from pcr_maa.labyrinth.owned_runtime import ConfigurationError, parse_request
from pcr_maa.labyrinth.routes import Policy
from pcr_maa.labyrinth.screen_run_store import ScreenRunStore
from pcr_maa.preset_execution import Journal


def ordinary_settings():
    return Settings((Goal(1, 1),), policy=Policy(area3_bosses=(), area5_bosses=()), reroll=False)


def request_body(tmp_path):
    adb = tmp_path / 'adb.exe'
    adb.write_bytes(b'test-only; not executed')
    return dict(version=1, access_mode='screen', connection=dict(
        adb_path=str(adb), serial='127.0.0.1:65530'), settings=ordinary_settings().payload())


def test_screen_request_requires_neither_viewer_id_nor_credentials(tmp_path):
    value = parse_request(request_body(tmp_path))
    assert value.access_mode == 'screen' and value.account_id is None
    assert value.keep_old_run is True
    assert value.username == value.password == ''


def test_credentials_cannot_be_smuggled_into_screen_request(tmp_path):
    body = request_body(tmp_path)
    secrets = {'username': 'fixture', 'password': 'fixture'}
    with pytest.raises(ConfigurationError):
        parse_request(dict(body, credentials=secrets))
    assert secrets == {}
    with pytest.raises(ConfigurationError):
        parse_request(dict(body, settings=Settings((Goal(1, 1),)).payload()))


@pytest.mark.parametrize('field', ['null_credentials', 'reroll', 'discard_run'])
def test_screen_request_rejects_conflicting_options(tmp_path, field):
    body = request_body(tmp_path)
    if field == 'null_credentials':
        body['credentials'] = None
    elif field == 'discard_run':
        body['keep_old_run'] = False
    else:
        body['settings']['reroll'] = True
    with pytest.raises(ConfigurationError):
        parse_request(body)


@pytest.mark.parametrize('wrong_account', [False, True])
def test_owner_reaches_screen_run_without_authentication_or_forcing_game_restart(tmp_path, monkeypatch, wrong_account):
    import maa.controller
    from test_labyrinth_owned_startup import runtime
    from pcr_maa import sdk_session_store
    from pcr_maa.device import fixed_config
    from pcr_maa.labyrinth import protocol, screen_display, screen_port
    from pcr_maa.labyrinth.decision_client import ScreenDecisionClient
    owner, events, calls = runtime(tmp_path, monkeypatch)
    body = request_body(tmp_path)
    if wrong_account:
        body['account_id'] = 456
    owner.request = parse_request(body)
    game = Screen()

    def forbidden(*args, **kwargs):
        pytest.fail('screen start entered the credential, protocol or client-restart path')

    class ScreenController(maa.controller.AdbController):
        def __init__(self, *args, config):
            assert config == fixed_config(2, physical, preset_list=True)
            calls.append('controller')

    def screen_for(tasker, settings, server, stop, *, timings):
        assert timings is owner.timings and tasker is owner.tasker and stop is owner.stop
        return game

    physical = '4619827767814508545'
    monkeypatch.setattr(screen_display, 'discover_display', lambda connection, server: (2, physical))
    monkeypatch.setattr(maa.controller, 'AdbController', ScreenController)
    monkeypatch.setattr(protocol, 'LabyrinthClient', forbidden)
    monkeypatch.setattr(sdk_session_store, 'SdkSessionStore', forbidden)
    for method in ('_authenticate', '_prepare_restart', '_prepare_animation_setting', '_run_batch'):
        monkeypatch.setattr(owner, method, forbidden)
    monkeypatch.setattr(screen_port, 'ScreenGamePort', screen_for)
    monkeypatch.setattr(ScreenDecisionClient, 'for_repository', lambda *args, **kwargs: nullcontext(None))
    result = owner.run()
    if wrong_account:
        assert result['outcome'] == 'screen_account_unverified'
        assert game.identity_steps == ['read'] and game.shop_inputs == 0
    else:
        assert result == dict(outcome='complete', batch_complete=True, completed={'1': 1})
        assert game.identity_steps == ['read', 'restore'] and game.clear_readbacks == 1
    assert 'authenticating' not in [event.get('stage') for event in events]
    assert 'native_stop' in calls


@pytest.mark.parametrize('case,reason', [
    ('settled', None),
    ('operation', 'restart_records_invalid'),
    ('operation_id', 'restart_records_invalid'),
    ('binding', 'restart_records_invalid'),
    ('pending', 'blocked_in_flight'),
])
def test_screen_protocol_preflight_validates_pairs_without_caching_history(tmp_path, case, reason):
    from pcr_maa.labyrinth.screen_run import check_protocol_journal
    journal = Journal(tmp_path)
    intent = dict(state='in_flight', operation='purchase', operation_id='a' * 32,
                  binding=dict(account_id=123, device_id='synthetic'))
    result = dict(intent, state='settled')
    if case in ('operation', 'operation_id', 'binding'):
        result[case] = 'mismatch'
    # A later valid pair must not mask a broken one.
    last = dict(intent, operation_id='b' * 32)
    rows = [intent, result, last, dict(last, state='settled')]
    if case == 'pending':
        rows.append(dict(intent, operation_id='c' * 32))
    original = b''.join((json.dumps(row) + '\r\n').encode() for row in rows)
    journal.path.write_bytes(original)
    with journal.locked():
        with pytest.raises(BatchStopped, match=f'^{reason}$') if reason else nullcontext():
            check_protocol_journal(journal)
        assert journal._cached_events is None
    assert journal.path.read_bytes() == original


@pytest.mark.parametrize('recovery', [False, True])
def test_unsettled_legacy_action_blocks_screen_start_without_altering_original(tmp_path, monkeypatch, recovery):
    from test_labyrinth_owned_startup import runtime
    from test_labyrinth_restart_policy import pending
    owner, _, calls = runtime(tmp_path, monkeypatch)
    owner.request = parse_request(request_body(tmp_path))
    directory = tmp_path / '.runtime/labyrinth-work/ledger'
    journal = Journal(directory / 'restart' if recovery else directory)
    pending(journal, 'restart_retire' if recovery else 'purchase',
            binding=dict(account_id=123, device_id=owner.request.connection['serial']))
    original = journal.path.read_bytes()
    result = owner.run()
    assert result['batch_complete'] is False
    assert result['outcome'] == 'blocked_in_flight'
    assert 'client' not in calls and 'controller' not in calls
    assert journal.path.read_bytes() == original


def test_protocol_start_preserves_unread_screen_balance_and_skips_login(tmp_path, monkeypatch):
    from test_labyrinth_owned_startup import runtime
    from pcr_maa.labyrinth.screen_run import store_directory
    owner, _, calls = runtime(tmp_path, monkeypatch)
    serial = owner.request.connection['serial']
    area = tmp_path / '.runtime/labyrinth-work'
    ledger = ScreenRunStore(store_directory(area, 'cn-bilibili', serial),
                            dict(server='cn-bilibili', device=serial, account_id=123),
                            ordinary_settings().payload())
    ledger.update(dict(shop_balance_due={'before': 800, 'price': 600}))
    original = ledger.path.read_bytes()
    assert owner.run()['outcome'] == 'screen_pending_readback_unknown'
    assert 'client' not in calls and 'controller' not in calls
    assert ledger.path.read_bytes() == original


class Screen:
    def __init__(self, *, started='shop', after_click=None, known_final_boss=True, shows_clear=True):
        self.page = started
        self.known_final_boss = known_final_boss
        self.after_victory = 'clear_reward_animation' if shows_clear else 'labyrinth_home'
        self.account_id = 123
        self.identity_steps = []
        self.gold = 800
        self.shop_inputs = 0
        self.clear_readbacks = 0
        self.after_click = after_click
        self.progress = {}

    def read_account_id(self):
        self.identity_steps.append('read')
        return self.account_id

    def restore_after_identity(self, state, pending):
        assert self.identity_steps == ['read']
        self.identity_steps.append('restore')

    def set_progress(self, value):
        self.progress = deepcopy(value)

    def observe(self):
        value = dict(scene=self.page, actual_guild_id=1, account_id=self.account_id)
        if self.page in ('shop', 'shop_after_purchase'):
            value.update(shop_state='shop', gold=self.gold)
        elif self.page == 'shop_receipt':
            value['shop_state'] = 'complete'
        elif self.page == 'battle_victory':
            value['boss_victory_verified'] = True
            if self.known_final_boss:
                value['final_boss_victory'] = True
        elif self.page == 'clear_reward_animation':
            value['settlement_control'] = 'advance'
        elif self.page == 'final_clear':
            value.update(clear_verified=True, settlement_control='next')
        elif self.page == 'labyrinth_home':
            value.update(ticket_count=2, run_active=False)
        value['frame'] = sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        return value

    def choose_action(self, observation, progress, decision):
        from pcr_maa.labyrinth import screen_settlement
        if self.page == 'shop':
            return dict(type='shop_buy_confirm', quote=dict(gold=800, price=600))
        if self.page == 'shop_receipt':
            return dict(type='shop_buy_close')
        if self.page == 'shop_after_purchase':
            assert not progress.get('shop_balance_due')
            return dict(type='shop_exit')
        if self.page == 'battle_victory':
            return dict(type='advance_victory')
        return screen_settlement.choose(self, observation, progress, decision)

    def dispatch(self, action, before):
        if action['type'] == 'shop_buy_confirm':
            self.shop_inputs += 1
            if self.after_click != 'unchanged':
                self.gold -= action['quote']['price']
                self.page = 'shop_receipt'
            if self.after_click == 'crash':
                raise BatchStopped('stopped')
        elif action['type'] in ('settle_clear', 'settle_external_clear'):
            assert self.page == 'labyrinth_home'
            self.clear_readbacks += 1
        elif action['type'] == 'advance_clear_screen':
            self.page = 'final_clear' if before['scene'] == 'clear_reward_animation' else 'labyrinth_home'
        else:
            self.page = {'shop_buy_close': 'shop_after_purchase', 'shop_exit': 'battle_victory',
                         'advance_victory': self.after_victory}[action['type']]

    def reconcile(self, action, before, after):
        from pcr_maa.labyrinth import screen_settlement
        if action['type'] in ('advance_clear_screen', 'settle_clear', 'settle_external_clear'):
            return screen_settlement.reconcile(action, before, after)
        return after['scene'] == {'shop_buy_confirm': 'shop_receipt', 'shop_buy_close': 'shop_after_purchase',
                                  'shop_exit': 'battle_victory', 'advance_victory': self.after_victory}[action['type']]


def store(path):
    return ScreenRunStore(path, dict(server='cn-bilibili', device='offline', account_id=123),
                          ordinary_settings().payload())


def play(port, ledger):
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    now = [0.0]
    def sleep(seconds):
        now[0] += seconds
    return run_screen_batch(port, None, ledger, ordinary_settings(), account_id=123,
                            checkpoint=lambda: None, clock=lambda: now[0], sleep=sleep)


def test_paid_click_is_reconciled_after_new_owner_then_clear_count_advances_once(tmp_path):
    game = Screen(after_click='crash')
    with pytest.raises(BatchStopped):
        play(game, store(tmp_path))
    reopened = store(tmp_path)
    assert reopened.pending is not None and game.gold == 200
    result = play(game, reopened)
    assert result['batch_complete'] and reopened.finished and reopened.completed == {'1': 1}
    assert reopened.pending is None and game.shop_inputs == game.clear_readbacks == 1


def test_unchanged_purchase_is_preserved_across_restart_without_retry(tmp_path):
    game = Screen(after_click='unchanged')
    for _ in range(2):
        with pytest.raises(BatchStopped):
            play(game, store(tmp_path))
        reopened = store(tmp_path)
        assert reopened.pending is not None and reopened.completed == {'1': 0}
    assert game.shop_inputs == 1 and game.gold == 800


def test_unknown_balance_after_receipt_blocks_later_steps(tmp_path):
    game = Screen(after_click='crash')
    with pytest.raises(BatchStopped, match='stopped'):
        play(game, store(tmp_path))
    game.gold = 201
    with pytest.raises(BatchStopped, match='unknown'):
        play(game, store(tmp_path))
    reopened = store(tmp_path)
    assert reopened.state['shop_balance_due'] == {'before': 800, 'price': 600}
    assert reopened.completed == {'1': 0} and game.shop_inputs == 1 and game.clear_readbacks == 0


def test_unread_shop_balance_cannot_be_settled_by_leaving_for_a_recognizable_map(tmp_path):
    class ChangedPage(Screen):
        def choose_action(self, observation, progress, decision):
            if self.page == 'shop_receipt':
                raise BatchStopped('stopped')
            if self.page == 'map':
                pytest.fail('asked to move before reading the balance on the shelf')
            return super().choose_action(observation, progress, decision)

        def observe(self):
            value = super().observe()
            if self.page == 'map':
                value.update(gold=200, map=dict(region=2, current=1, edges=[[1, 2]], nodes=[
                    dict(id=1, kind='normal', box=[100, 150, 110, 72]),
                    dict(id=2, kind='shop', box=[420, 150, 110, 72])]))
            return value

    game = ChangedPage()
    with pytest.raises(BatchStopped, match='stopped'):
        play(game, store(tmp_path))
    ledger = store(tmp_path)
    expected = ledger.state['shop_balance_due']
    assert game.shop_inputs == 1 and game.gold == 200 and ledger.pending is None
    game.page = 'map'
    with pytest.raises(BatchStopped, match='screen_observation_unknown'):
        play(game, ledger)
    assert ledger.state['shop_balance_due'] == expected and ledger.completed == {'1': 0}


def test_clear_screen_without_final_boss_victory_does_not_count(tmp_path):
    game = Screen(started='final_clear')
    with pytest.raises(BatchStopped, match='unknown'):
        play(game, store(tmp_path))
    ledger = store(tmp_path)
    assert ledger.completed == {'1': 0} and ledger.pending is None and game.clear_readbacks == 0


def test_clear_after_verified_boss_does_not_require_a_previously_seen_total_area_count(tmp_path):
    game = Screen(started='battle_victory', known_final_boss=False)
    ledger = store(tmp_path)
    result = play(game, ledger)
    assert result['batch_complete'] and ledger.completed == {'1': 1} and game.clear_readbacks == 1


def test_return_after_boss_without_clear_does_not_finish_goal(tmp_path):
    game = Screen(started='battle_victory', known_final_boss=False, shows_clear=False)
    ledger = store(tmp_path)
    with pytest.raises(BatchStopped, match='unknown'):
        play(game, ledger)
    assert ledger.completed == {'1': 0} and not ledger.finished and game.clear_readbacks == 0


def test_player_started_game_settles_with_no_tickets_and_unknown_guild(tmp_path):
    class ExternalGame(Screen):
        def __init__(self):
            super().__init__(started='labyrinth_home', known_final_boss=False)
            self.continued = False

        def observe(self):
            value = super().observe()
            del value['actual_guild_id']
            if self.page == 'labyrinth_home':
                value.update(ticket_count=0, run_active=not self.continued)
            return value

        def choose_action(self, observation, progress, decision):
            if observation.get('run_active') is True:
                return dict(type='continue_labyrinth')
            return super().choose_action(observation, progress, decision)

        def dispatch(self, action, before):
            if action['type'] == 'continue_labyrinth':
                self.continued = True
                self.page = 'battle_victory'
            else:
                super().dispatch(action, before)

        def reconcile(self, action, before, after):
            if action['type'] == 'continue_labyrinth':
                return before.get('run_active') is True and after['scene'] == 'battle_victory'
            return super().reconcile(action, before, after)

    ledger = store(tmp_path)
    game = ExternalGame()
    assert play(game, ledger) == dict(outcome='screen_external_clear', batch_complete=False, completed={'1': 0})
    assert ledger.state['external_clear'] == {'final_boss_victory': True, 'clear_seen': True}
    assert ledger.pending is None and game.clear_readbacks == 1


def test_unknown_outcome_on_idle_home_never_consumes_a_second_entry_ticket(tmp_path):
    class IdleScreen(Screen):
        def observe(self):
            return dict(scene='labyrinth_home', frame='home', account_id=123, ticket_count=2, run_active=False)

        def choose_action(self, *args):
            pytest.fail('attempted to open a new run before confirming the previous result')

    ledger = store(tmp_path)
    ledger.update(dict(actual_guild_id=1, entry_tickets=3, opening_active=True))
    with pytest.raises(BatchStopped, match='screen_old_run_result_unknown'):
        play(IdleScreen(), ledger)
    assert ledger.state['entry_tickets'] == 3 and ledger.pending is None
    assert ledger.completed == {'1': 0} and not ledger.finished


def test_partial_inventory_only_becomes_complete_when_screen_counts_match(tmp_path):
    class InventoryScreen(Screen):
        def observe(self):
            return dict(super().observe(), unit_count=2, relic_count=3)

        def choose_action(self, *args):
            return None

    ledger = store(tmp_path)
    ledger.update(dict(known_unit_ids=[100101, 100201], known_relic_ids=[101, 102]))
    with pytest.raises(BatchStopped, match='screen_observation_unknown'):
        play(InventoryScreen(), ledger)
    assert ledger.state['owned_unit_ids'] == [100101, 100201]
    assert 'owned_relic_ids' not in ledger.state and ledger.state['known_relic_ids'] == [101, 102]


def test_different_screen_account_cannot_resolve_paid_action(tmp_path):
    game = Screen(after_click='crash')
    with pytest.raises(BatchStopped, match='stopped'):
        play(game, store(tmp_path))
    ledger = store(tmp_path)
    pending = ledger.pending
    game.account_id = 456
    with pytest.raises(BatchStopped, match='screen_account_changed'):
        play(game, ledger)
    assert ledger.pending == pending and not ledger.finished and game.shop_inputs == 1


def test_stop_between_quote_and_click_preserves_balance(tmp_path):
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    ledger = store(tmp_path)
    selected = []

    class StopAfterQuote(Screen):
        def choose_action(self, observation, progress, decision):
            action = super().choose_action(observation, progress, decision)
            selected.append(action['type'])
            return action

    game = StopAfterQuote()

    def checkpoint():
        if selected:
            raise BatchStopped('stopped')

    with pytest.raises(BatchStopped, match='stopped'):
        run_screen_batch(game, None, ledger, ordinary_settings(), account_id=123, checkpoint=checkpoint)
    assert selected == ['shop_buy_confirm'] and game.gold == 800
    assert game.shop_inputs == 0 and ledger.pending is None


def test_regular_game_can_outlast_the_opening_reroll_budget(tmp_path):
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    now = [0.0]

    class LongGame(Screen):
        def __init__(self):
            super().__init__(started='team', known_final_boss=False)
            self.fights = 0
            self.battle_started_at = None

        def observe(self):
            if self.page == 'battle' and now[0] - self.battle_started_at >= 270:
                self.page = 'battle_victory'
            return super().observe()

        def choose_action(self, observation, progress, decision):
            if self.page == 'team':
                return dict(type='start_battle')
            if self.page == 'battle':
                return None
            if self.page == 'battle_victory' and self.fights < 8:
                return dict(type='advance_to_next_encounter')
            return super().choose_action(observation, progress, decision)

        def dispatch(self, action, before):
            if action['type'] == 'start_battle':
                self.page = 'battle'
                self.fights += 1
                self.battle_started_at = now[0]
            elif action['type'] == 'advance_to_next_encounter':
                self.page = 'team'
            else:
                super().dispatch(action, before)

        def reconcile(self, action, before, after):
            if action['type'] == 'start_battle':
                return after['scene'] == 'battle'
            if action['type'] == 'advance_to_next_encounter':
                return after['scene'] == 'team'
            return super().reconcile(action, before, after)

    def next_observation(_):
        now[0] += 15

    game = LongGame()
    ledger = store(tmp_path)
    result = run_screen_batch(game, None, ledger, ordinary_settings(), account_id=123,
                              checkpoint=lambda: None, clock=lambda: now[0], sleep=next_observation)
    assert now[0] == 2160 and now[0] > ordinary_settings().max_seconds
    assert result['batch_complete'] and ledger.completed == {'1': 1} and game.fights == 8


@pytest.mark.parametrize('scene,reason', [('unknown', 'screen_observation_unknown'),
                                          ('shop', 'screen_pending_readback_unknown')])
def test_menu_with_no_confirmed_progress_still_stops_after_35_seconds(tmp_path, scene, reason):
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    now = [0.0]
    ledger = store(tmp_path)
    game = Screen(started=scene, after_click='unchanged')

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(BatchStopped, match=reason):
        run_screen_batch(game, None, ledger, ordinary_settings(), account_id=123, checkpoint=lambda: None,
                         clock=lambda: now[0], sleep=sleep)
    assert 35 <= now[0] < 36
    assert (ledger.pending is not None) == (scene == 'shop')
    assert game.shop_inputs == int(scene == 'shop')


@pytest.mark.parametrize('panel,count_key,known_key,known', [
    ('inventory_roles', 'unit_count', 'known_unit_ids', [100101, 100201]),
    ('inventory_relics', 'relic_count', 'known_relic_ids', [40005, 21001]),
])
def test_incomplete_inventory_closes_and_the_run_can_move_with_partial_ids(tmp_path, panel, count_key, known_key, known):
    from pcr_maa.labyrinth import screen_inventory
    from pcr_maa.labyrinth.screen_port import ScreenGamePort, _handler
    from pcr_maa.labyrinth.screen_run import run_screen_batch
    from test_labyrinth_move_resume import fork

    now = [0.0]
    frames = []
    inputs = []
    ledger = store(tmp_path)
    opened = {'type': panel + '_open', 'region': 1, count_key: 3}
    ledger.update({'last_action': opened, known_key: known})

    class IncompletePanel(Screen):
        _checkpoint = staticmethod(lambda: None)
        _prepare = staticmethod(_handler)
        choose_action = ScreenGamePort.choose_action
        reconcile = ScreenGamePort.reconcile

        def observe(self):
            if not frames:
                view = dict(scene='unknown', frame='1' * 64)
            elif self.page == panel:
                view = dict(scene=panel, handler='inventory', frame='2' * 64, region=1, **{count_key: 3})
                if panel == 'inventory_roles':
                    view.update(seen_ids=known, position_in_list=None)
                else:
                    view['relic_tab_selected'] = True
            else:
                view = fork('3' * 64)
                view[count_key] = view['map'][count_key] = 3
                view = screen_inventory.map_facts(self, view)
            self._latest = view
            return view

        def dispatch(self, action, before):
            inputs.append(action['type'])
            assert ledger.pending['action'] == action
            if self.page == panel:
                assert action['type'] == panel + '_close' and action['inventory_complete'] is False
                self.page = 'map'
            else:
                assert before['scene'] == 'map' and action['kind'] == 'normal' and action['target'] in before['choices']
                raise BatchStopped('inspected_next_move')

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(BatchStopped, match='inspected_next_move'):
        run_screen_batch(IncompletePanel(started=panel), None, ledger, ordinary_settings(), account_id=123,
                         checkpoint=lambda: None, clock=lambda: now[0], sleep=sleep,
                         observe_frame=frames.append)
    assert inputs == [panel + '_close', 'move']
    assert frames[0]['scene'] == 'unknown' and frames[0]['observing_action'] == opened['type']
    assert any(view['scene'] == panel for view in frames)
    assert frames[-1]['scene'] == 'map' and ledger.pending['action']['type'] == 'move'
    state = store(tmp_path).state
    assert state['last_action']['inventory_complete'] is False and state[known_key] == known
    assert known_key.replace('known_', 'owned_') not in state and not state.get('inventory_attempts')


def test_archives_inventory_panels_move_prompt_and_only_related_unknown_frames(tmp_path):
    from types import SimpleNamespace
    import numpy as np
    from pcr_maa.labyrinth.screen_frames import ScreenFrames

    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    digest = sha256(image.tobytes()).hexdigest()
    recorder = ScreenFrames(tmp_path, SimpleNamespace(cached_image=image), pytest.fail)
    recorder.observe(dict(scene='unknown', frame=digest, observing_action='move'))
    assert not (tmp_path / 'frames.jsonl').exists()
    for scene in ('inventory_roles', 'inventory_relics', 'move_confirmation'):
        recorder.observe(dict(scene=scene, frame=digest))
    for _ in range(2):
        recorder.observe(dict(scene='unknown', raw_scene='unknown', frame=digest, observing_action='inventory_roles_open'))
    rows = [json.loads(line) for line in (tmp_path / 'frames.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [row['scene'] for row in rows] == ['inventory_roles', 'inventory_relics', 'move_confirmation',
                                              'inventory-unrecognized']
    assert all(row['raw_sha256'] == digest and sha256((tmp_path / row['file']).read_bytes()).hexdigest() == row['png_sha256']
               for row in rows)


@pytest.mark.parametrize('complete', [False, True])
def test_restarting_with_a_legacy_panel_close_records_only_a_complete_inventory(tmp_path, complete):
    from test_labyrinth_move_resume import fork
    ledger = store(tmp_path)
    before = dict(scene='inventory_roles', frame='e' * 64)
    ledger.begin(dict(type='inventory_roles_close', inventory_complete=complete), before)

    class AfterClose(Screen):
        def observe(self):
            return dict(fork('a' * 64), unit_count=3)

        def reconcile(self, action, before, after):
            return before['scene'] == 'inventory_roles' and after['scene'] == 'map'

        def choose_action(self, seen, progress, decision):
            raise BatchStopped('inspected_panel_close')

    with pytest.raises(BatchStopped, match='inspected_panel_close'):
        play(AfterClose(), store(tmp_path))
    reopened = store(tmp_path)
    assert reopened.pending is None
    assert reopened.state.get('inventory_attempts', {}) == ({'unit_count': 3} if complete else {})
