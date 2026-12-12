"""Player-screen observation and one-shot inputs for an ordinary labyrinth run."""

from copy import deepcopy
from importlib import import_module

from ..frame_recognition import frame_pixel_sha256
from .batch import BatchStopped
from .config import valid_guild_id
from .scene import MaaSceneRuntime, _RULES
from . import screen_opening_invite


_HANDLERS = ('entry', 'map', 'encounters', 'shop', 'battle', 'settlement', 'inventory')
_COMMON = ('enter_id', 'region', 'block_id', 'difficulty', 'gold',
           'owned_unit_ids', 'owned_relic_ids')
_NATIVE_HISTORY_OBSERVATIONS = 32
_NATIVE_HISTORY_TEAM_OBSERVATIONS = 16
_SHOP_MODAL_AFTER = {
    'shop_buy_quote': 'shop_confirmation',
    'shop_buy_confirm': 'shop_complete',
    'shop_leave': 'shop_exit_confirmation',
}


def _handler(name):
    if name not in _HANDLERS:
        raise BatchStopped('screen_action_handler_unknown')
    return import_module('.screen_' + name, __package__)


def _expect_settlement_home(progress):
    if progress.get('final_boss_victory') is not True or progress.get('clear_seen') is not True:
        return False
    pending = progress.get('pending') or {}
    if progress.get('pending_action') and progress['pending_action'] != pending.get('action'):
        return False
    action = pending.get('action') or {}
    before = pending.get('before') or {}
    guild = progress.get('actual_guild_id')
    external = progress.get('external_run') is True and guild is None
    if not external and (not valid_guild_id(guild) or guild != progress.get('guild_id')):
        return False
    if not pending or action.get('type') in ('settle_clear', 'settle_external_clear'):
        # The final local settlement performs its own fresh read. Its prior
        # item-close receipt must still lead to the same idle home.
        home = progress.get('last_after') or {}
        if (home.get('scene') != 'labyrinth_home' or home.get('run_active') is not False
                or type(home.get('ticket_count')) is not int):
            return False
        if pending:
            expected = 'settle_external_clear' if external else 'settle_clear'
            if (action.get('type') != expected or action.get('guild_id') != guild
                    or before.get('ticket_count') != home['ticket_count']
                    or action.get('ticket_count') != home['ticket_count']):
                return False
        action = progress.get('last_action') or {}
        before = progress.get('last_before') or {}
    return (action.get('type') == 'advance_clear_screen' and action.get('page') == 'item_reward'
            and action.get('guild_id') == guild and before.get('handler') == 'settlement'
            and before.get('scene') == 'item_reward'
            and action.get('control') in ('ITEM_CLOSE', 'ITEM_REWARD_CLOSE', 'RELIC_EFFECT_RESULT_CLOSE', 'CONFIRM')
            and action['control'] == before.get('settlement_control'))


class ScreenGamePort:
    def __init__(self, tasker, settings, server, stop, *, timings=None):
        self.tasker, self.settings, self.server, self.stop = tasker, settings, server, stop
        self.runtime = MaaSceneRuntime(tasker, stopped=stop, timings=timings)
        self.last_scene = None
        self.progress = {}
        self.decision_enabled = False
        self._latest = self._issued = self._characters = None
        self._prepared = set()
        self._observations_since_history_trim = 0

    def _prepare(self, name):
        module = _handler(name)
        if name not in self._prepared:
            prepare = getattr(module, 'prepare', None)
            if prepare:
                prepare(self)
            self._prepared.add(name)
        return module

    @property
    def characters(self):
        if self._characters is None:
            from .team_execution import resource_characters
            self._characters = resource_characters(self.tasker, self.runtime.timings)
        return self._characters

    def set_progress(self, progress):
        self.progress = progress

    def restore_map_history(self, app_root, store, checkpoint):
        """Recover a missing physical column from the original, account-bound screen receipts."""
        self._historical_column_source = None
        self._historical_column_scope = None
        state = store.state
        source = (state.get('move_target') or {}).get('map') or {}
        transfer = state.get('area_transfer_receipt') or {}
        if (source.get('region') != 2 or state.get('region') != 2
                or not store.pending or state.get('external_run') or state.get('run_id') != store.run_id
                or source.get('route_column') or (state.get('position') or {}).get('route_column')
                or transfer.get('to_region') != 2 or transfer.get('run_id') != store.run_id):
            return
        from .screen_map_history import read_area_map_history
        history = read_area_map_history(app_root, store, checkpoint=checkpoint)
        if history:
            self._historical_column_source = history['graph']
            self._historical_column_scope = state.get('decision_run_id')

    def read_account_id(self):
        self._checkpoint()
        account = self._prepare('entry').read_account_id(self)
        if type(account) is not int or not 0 < account < 2**63:
            raise BatchStopped('screen_account_unverified')
        return account

    def restore_after_identity(self, progress, pending, *, stopped_move=False):
        self._checkpoint()
        return self._prepare('entry').restore_after_identity(self, progress, pending, stopped_move=stopped_move)

    def _checkpoint(self):
        if self.stop() or getattr(self.tasker, 'stopping', False):
            raise BatchStopped('stopped')

    def _digest(self):
        image = self.tasker.controller.cached_image
        if image is None or image.shape != (720, 1280, 3):
            raise BatchStopped('screen_frame_unknown')
        return frame_pixel_sha256(image)

    def _observers(self, kind):
        # The generic scene classifier does not classify the refresh quote. A
        # shop transaction can recognize that specific dialog independently.
        action = self.progress.get('pending_action') or self.progress.get('last_action') or {}
        operation = action.get('type', '')
        first = None
        if kind == 'unknown' and getattr(self, '_read_preview_relic_marks', False):
            first = 'map'
        elif kind in ('unknown', 'map') and operation.startswith('inventory_'):
            first = 'inventory'
        elif kind == 'unknown' and operation.startswith('shop_'):
            first = 'shop'
        if first is not None:
            yield first
        for name in _HANDLERS:
            if name != first and kind in _handler(name).SCENES:
                yield name

    def _classify(self, *, expect_joined=False, expect_idle_home=False, expect_shop_modal=None,
                  expect_item_reward=False):
        self._checkpoint()
        options = {'expect_joined': True} if expect_joined else {}
        if expect_idle_home:
            self._prepare('entry')
            options['expect_idle_home'] = True
        if expect_shop_modal:
            options['expect_shop_modal'] = expect_shop_modal
        if expect_item_reward:
            options['expect_item_reward'] = True
        scene = self.runtime.observe(probe_kinds=tuple(_RULES), **options)
        self._checkpoint()
        self.last_scene = scene
        if scene.kind in ('date_changed', 'disconnected'):
            raise BatchStopped(scene.kind)
        return scene

    def observe(self, *, shop_quote_preview=False):
        self._issued = self._latest = None
        pending = self.progress.get('pending_action') or {}
        last = self.progress.get('last_action') or {}
        last_page = self.progress.get('last_after') or {}
        expect_joined = (pending.get('type') == 'select_unit' or not pending
                         and last.get('type') == 'select_unit' and last_page.get('scene') == 'joined')
        # These selections each have a dedicated reader for the acquired item.
        # A generic reward dialog alone cannot establish what was received.
        expect_item_reward = (pending.get('type') in ('select_relic', 'select_ticket')
                              or pending.get('type') == 'opening_joined_close' and pending.get('await_reward') == 'item')
        scene = self._classify(expect_joined=expect_joined,
                               expect_item_reward=expect_item_reward,
                               expect_idle_home=_expect_settlement_home(self.progress),
                               expect_shop_modal=_SHOP_MODAL_AFTER.get((pending or last).get('type')))
        # A coarse page classification alone cannot prove its specific facts
        # (map position, shop balance, or action). Re-observe before acting.
        observation = dict(scene='unknown', raw_scene=scene.kind)
        for name in self._observers(scene.kind):
            if name == 'map' and (scene.kind == 'map' or getattr(self, '_read_preview_relic_marks', False)):
                self._prepare('inventory')
            handler = self._prepare(name)
            try:
                if name == 'shop' and shop_quote_preview:
                    value = handler.observe(self, scene, quote_preview=True)
                else:
                    value = handler.observe(self, scene)
            except BatchStopped as error:
                if str(error) not in ('game_session_readback_unknown', 'link_result_unknown',
                                      'screen_detail_readback_unknown', 'character_stability_unknown',
                                      'character_readback_unknown'):
                    raise
                # A dialog can finish closing between the classifier and the
                # detailed read. A new page needs its own complete observation.
                current = self._classify()
                if current.kind == scene.kind:
                    raise
                observation = dict(scene='unknown', raw_scene=current.kind, previous_scene=scene.kind)
                break
            if value is None:
                continue
            if type(value) is not dict or not isinstance(value.get('scene'), str):
                raise BatchStopped('screen_observation_invalid')
            if name == 'map' and value['scene'] == 'map':
                value = self._prepare('inventory').map_facts(self, value)
            observation = dict(value, handler=name)
            break
        observation['frame'] = self._digest()
        observation = screen_opening_invite.guard_map_after_grant(self, observation)
        self._checkpoint()
        self._latest = deepcopy(observation)
        self._observations_since_history_trim += 1
        return observation

    def trim_native_history(self):
        """Clear finished SDK tasks between detached screen reads."""
        if (self.progress.get('pending') or self.progress.get('pending_action')
                or self._issued is not None or self._latest is None):
            return False
        # One formation observation can accumulate several native reads.
        interval = (_NATIVE_HISTORY_TEAM_OBSERVATIONS if self._latest['scene'] == 'team'
                    else _NATIVE_HISTORY_OBSERVATIONS)
        if self._observations_since_history_trim < interval:
            return False
        self._checkpoint()
        from ..native import tasker_blocked
        clear = getattr(self.tasker, 'clear_cache', None)
        if clear is None or getattr(self.tasker, 'running', None) is not False or tasker_blocked(self.tasker):
            return False
        self._observations_since_history_trim = 0
        if not clear():
            return False
        self._latest = None
        return True

    def choose_action(self, observation, progress, decision):
        self._checkpoint()
        if observation != self._latest:
            raise BatchStopped('screen_observation_stale')
        begin = getattr(decision, 'begin_frame', None)
        if begin is not None:
            begin(observation.get('frame'))
        self._decision_selection = getattr(decision, 'record_selection', None)
        self.decision_enabled = decision is not None
        self._issued = None
        name = observation.get('handler')
        if name is None or observation['scene'] == 'unknown':
            return None
        if (observation['scene'] == 'labyrinth_home' and
                progress.get('final_boss_victory') and progress.get('clear_seen')):
            name = 'settlement'
        action = None
        if name == 'map' and observation['scene'] == 'map' and progress.get('verify_joined_inventory'):
            action = self._prepare('inventory').choose_map(self, observation, progress)
            if action:
                name = 'inventory'
        if action is None:
            from .roles import Optimizer
            try:
                action = self._prepare(name).choose(self, observation, progress, decision)
            finally:
                # Keep reuse within the search, then release the scored teams.
                Optimizer.score.cache_clear()
        if self._decision_selection is not None:
            self._decision_selection(observation, action)
        if action is None:
            return None
        if type(action) is not dict or not isinstance(action.get('type'), str):
            raise BatchStopped('screen_action_unknown')
        self._issued = (name, deepcopy(action))
        return action

    def is_current_observation(self, observation):
        return self._latest is not None and self._issued is None and observation == self._latest

    def dispatch(self, action, observation):
        self._checkpoint()
        issued, self._issued = self._issued, None
        if issued is None or issued[1] != action or observation != self._latest:
            raise BatchStopped('screen_action_stale')
        self._latest = None
        result = self._prepare(issued[0]).dispatch(self, action, observation)
        selection = getattr(self, '_decision_selection', None)
        if selection is not None:
            selection(observation, action, dispatched=True)
        return result

    def reconcile(self, action, before, observed):
        # Recovery checks the existing intent. It must never resend it.
        name = before.get('handler')
        if action['type'] in ('settle_clear', 'settle_external_clear'):
            name = 'settlement'
        elif action['type'].startswith('inventory_'):
            name = 'inventory'
        if name not in _HANDLERS:
            return False
        return self._prepare(name).reconcile(action, before, observed) is True

    def suggest(self, decision, kind, observed, current, progress):
        if decision is None:
            return None
        common = {key: current.get(key, progress.get(key)) for key in _COMMON}
        common['difficulty'] = current.get('actual_difficulty') or progress.get('actual_difficulty')
        if kind == 'path' and not (type(current.get('block_id')) is int and current['block_id'] > 0):
            record = getattr(decision, 'missing_state', None)
            if record is not None:
                record(kind, ['block_id'])
            return None
        if common['enter_id'] is None:
            # The decision service uses a run correlation ID. This locally
            # bound ID is never a server session ID or proof of game state.
            common['enter_id'] = progress.get('decision_run_id')
        position_optional = (kind in {'select_ticket', 'unit_choice', 'relic_choice',
                                      'ticket_choice', 'event', 'shop'}
                             or (kind == 'team' and observed.get('past_attempts') == []))
        if common['block_id'] is None and position_optional:
            # These operations identify an on-screen offer, not a map block.
            common['block_id'] = 0
        missing = [key for key, value in common.items() if value is None]
        if missing:
            record = getattr(decision, 'missing_state', None)
            if record is not None:
                record(kind, missing)
            return None
        from .decision_client import DecisionUnavailable
        from .decision_payload import DecisionPayloadError
        try:
            with self.runtime.timings.measure('strategy'):
                answer = decision.decide(kind, common, observed)
        except (DecisionUnavailable, DecisionPayloadError):
            return None
        if not isinstance(answer, dict) or answer.get('action') in (None, 'noop'):
            return None
        if answer.get('action') == 'manual' and kind != 'team':
            return None
        return answer
