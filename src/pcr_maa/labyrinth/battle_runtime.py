"""Account-mode owner of the optional battle model.

Never re-log into the account to collect a battle snapshot. The protocol has
already handed the run to the game. Bind map facts, enemy evidence, party and
each subsequent input to that same owner. No screenshots are retained here.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
import re
from time import monotonic

from .. import ocr_texts
from ..database import DATABASE_SNAPSHOT
from .batch import BatchStopped
from .battle_difficulty import valid_area, valid_difficulty
from .score_run import map_assets

_MARKS = (ocr_texts.text('labyrinth.mark.haste'), ocr_texts.text('labyrinth.mark.weaken'),
          ocr_texts.text('labyrinth.mark.crit'), ocr_texts.text('labyrinth.mark.enhance'),
          ocr_texts.text('labyrinth.mark.guard'))
_REASONS = {
    'disabled': '已关闭模型选队',
    'not_installed': '未安装完整模型包',
    'bundled_model_invalid': '内置战斗模型不完整或无法读取，请重新完整解压 Maa-PCR 程序包',
    'unreadable': '当前 Windows 用户无法读取模型文件，请用运行 Maa-PCR 的用户核验模型',
    'database': '当前游戏资料缺失或未通过模型兼容性校验',
    'runtime': '模型或推理组件未通过校验',
    'inventory': '角色、遗物、印记或金币未能核全',
    'enemy': '未能核实本场敌人的身份、等级和满血状态',
    'effective': '未能核全本场有效角色名单',
    'unsupported': '暂不支持此战斗或编队方式',
    'timeout': '模型计算超时',
    'selection': '未找到通过校验的模型方案',
}


@dataclass(frozen=True)
class Support:
    models: object = None
    fallback: str = ''
    database: object = None
    model_source: str = ''
    revision: str = ''
    recovered: bool = False

    @property
    def history_key(self):
        # Different selection policies must not share empirical clear rates.
        if self.models is None:
            return None
        # The statistics index separately includes guild and difficulty. Do
        # not pool results from different game databases or old selection code.
        digest = getattr(self.database, 'sha256', 'unverified')
        return f'r3-cn-{digest}-v3' + (f'-{self.revision}' if self.revision else '')


def _load():
    from .battle_inference import DEFAULT_ROOT, EstimationError, model_location
    from .battle_search import ModelPair
    from .battle_update import publish, read_index

    try:
        folder, source = model_location()
    except EstimationError:
        return Support(fallback='bundled_model_invalid')
    except OSError:
        return Support(fallback='unreadable')
    pins = read_index(DEFAULT_ROOT)
    if source is None and not pins:
        return Support(fallback='not_installed')
    db = DATABASE_SNAPSHOT.get()
    if not (db and db.facts and getattr(db, 'path', '')
            and isinstance(db.version, str) and re.fullmatch(r'[1-9][0-9]{11}', db.version)
            and isinstance(db.sha256, str) and re.fullmatch(r'[0-9a-f]{64}', db.sha256)):
        return Support(fallback='database')
    def recover(remaining):
        # A concurrent successful update always wins. A read-only installation
        # can still use the verified fallback for the whole batch.
        if pins and pins != remaining:
            try:
                publish(DEFAULT_ROOT, pins, remaining)
            except (OSError, ValueError):
                pass

    for index, pin in enumerate(pins or ()):
        try:
            pair = ModelPair(pin.folder(DEFAULT_ROOT), snapshot=db, pin=pin)
        except (OSError, ValueError):
            continue
        if DATABASE_SNAPSHOT.get() is not db:
            return Support(fallback='database')
        if not pair.problem and pair.catalog.version == db.version:
            recover(pins[index:])
            return Support(models=pair, database=db, model_source='updated',
                           revision=pin.revision, recovered=bool(index))
        if pair.problem == 'model_timeout':
            # The abandoned native worker may still be running.
            return Support(fallback='timeout')
    if source is None:
        return Support(fallback='not_installed')
    models = ModelPair(folder, snapshot=db)
    if models.problem:
        if source == 'bundled' and models.problem in ('model_files_missing', 'model_files_unreadable',
                                                      'model_unverified', 'invalid_bundle_path'):
            return Support(fallback='bundled_model_invalid')
        if models.problem in ('catalog_database_mismatch', 'catalog_incompatible', 'catalog_unavailable',
                              'database_version_mismatch'):
            return Support(fallback='database')
        return Support(fallback={'model_files_missing': 'not_installed',
                                 'model_files_unreadable': 'unreadable',
                                 'model_timeout': 'timeout'}.get(models.problem, 'runtime'))
    if models.catalog.version != db.version or DATABASE_SNAPSHOT.get() is not db:
        return Support(fallback='database')
    recover(())
    return Support(models=models, database=db, model_source=source, recovered=pins != ())


def support(batch):
    """Initialize at most once per batch, even across opening rerolls."""
    if getattr(batch, '_battle_support', None) is None:
        cfg = batch.settings
        if not valid_difficulty(getattr(cfg, 'difficulty', None)) or getattr(batch.port, 'game', None) is None:
            return Support(fallback='unsupported')
        if getattr(getattr(cfg, 'strategy', None), 'use_battle_model', True) is not True:
            batch._battle_support = Support(fallback='disabled')
        else:
            batch.checkpoint()
            try:
                batch._battle_support = _load()
            except (ImportError, OSError, ValueError, RuntimeError):
                batch._battle_support = Support(fallback='runtime')
            batch.checkpoint()
        status = batch._battle_support
        if status.models:
            if work := getattr(batch, 'battle_work', None):
                work.prime(status.models)
            version = getattr(status.database, 'version', '')
            source = {'bundled': '内置', 'updated': f'更新版 {status.revision[:8]} '}.get(status.model_source, '本地')
            if status.recovered:
                batch.emit_log('更新版战斗模型未通过校验，本批已回退到可用版本。')
            notice = '模型主要按难度 5 训练，当前难度的排序仅供参考。' if cfg.difficulty < 5 else ''
            batch.emit_log(f'已核验{source}战斗模型和国服角色库 {version}。难度 {cfg.difficulty} 的 EX 和 Boss '
                           f'逐场核对后选队。{notice}')
        else:
            batch.emit_log(f'战斗选队 · {_REASONS[status.fallback]}，本批使用原规则。')
    return batch._battle_support


def _controller(tasker):
    # Native taskers may expose a different borrowed wrapper around the same controller.
    controller = tasker.controller
    handle = getattr(controller, '_handle', None)
    if handle is None:
        return 'object', id(controller)
    identity = getattr(handle, 'value', handle)
    if type(identity) is not int or identity <= 0:
        raise BatchStopped('game_session_unknown')
    return 'handle', identity


def _counts(actions, route, node):
    # map_assets falls back to the known roster when the HUD is unreadable.
    # Require both original counters and a verified wallet for inference.
    observed = getattr(actions, 'score_observation', None)
    if (not observed or observed[0] != (route.enter_id, node.block_id)
            or not {'units', 'relics'}.issubset(observed[1])):
        return None
    state = map_assets(actions, route, node)
    high = getattr(getattr(actions.batch, 'score', None), 'high_water', {})
    values = tuple(state.get(k) for k in ('units', 'relics', 'gold'))
    if (state.get('inventory_verified') is True and state.get('gold_verified') is True
            and not state.get('conflict') and all(type(n) is int for n in values)
            and 5 <= values[0] <= 64 and 1 <= values[1] <= 32 and 0 <= values[2] <= 9_999_999
            and values[0] >= high.get('units', 0) and values[1] >= high.get('relics', 0)):
        return values
    return None


def _roles(actions):
    roster = tuple(actions.owned)
    if (actions.role_pending or len(set(roster)) != len(roster)
            or not all(type(uid) is str and re.fullmatch('[1-9][0-9]{3}', uid) for uid in roster)):
        return ()
    return roster


class BattlePlanner:
    """One instance for one accepted opening. No mutable state shared across runs."""
    def __init__(self, actions, status):
        self.actions = actions
        self.status = status
        self.models = status.models
        self.work = getattr(actions.batch, 'battle_work', None)
        self.previous = ()
        self.known_relics = frozenset()
        self.losses = {}
        self.used_revive = False
        self.reset()

    def reset(self):
        self.node = self.enemy = self.inventory = self.selector = None
        self.partial = None
        self.estimate = ''
        self.fallback = self.status.fallback or 'unsupported'
        self.summary = {}

    def _check(self, *, at_map=False):
        a = self.actions
        b = a.batch
        runner = self.runner
        game = b.port.game
        position = self.index + (not at_map)
        if (b.game_session(self.route) is not self.handle or self.handle.route is not self.route
                or not valid_area(self.handle.difficulty, self.node.area)
                or type(b.settings.difficulty) is not int or self.handle.difficulty != b.settings.difficulty
                or not b.settings.strategy.use_battle_model or b.settings is not self.settings
                or game.runner is not runner or runner.actions is not a or runner.route is not self.route
                or runner.started is not True or runner.cursor.pending is not None
                or runner.cursor.index != position
                or runner.confirmed_nodes != [n.block_id for n in self.route.nodes[:position + 1]]
                or runner.cursor.clear_observed or runner.cursor.final_boss_won
                or at_map and self.base.block_type != 1 and not runner.cursor.node_finished
                or not at_map and runner.cursor.node_finished
                or a.enter_id != self.route.enter_id or game.tasker is not a.tasker or game.stamp != a.stamp
                or self.controller != _controller(a.tasker) or DATABASE_SNAPSHOT.get() is not self.status.database
                or self.pause != getattr(b.stopped, 'paused_seconds', 0.)):
            raise BatchStopped('battle_model_context_changed')

    def reconcile_event_relic(self, route, node, totals, marks):
        """A named event reward needs both the inventory increment and the mark delta."""
        a = self.actions
        prior = a.score_observation
        if (not self.models or route.source != 'protocol' or node.block_type != 5 or not prior
                or prior[0][0] != route.enter_id or 'relics' not in prior[1]
                or totals.get('relics') != prior[1]['relics'] + 1):
            return
        rows = [s for enter, block, s in a.item_results_seen if (enter, block) == (route.enter_id, node.block_id)]
        if len(rows) != 1 or len(rows[0]) != 2 or not ocr_texts.fullmatches('labyrinth.obtained_title', rows[0][0]):
            return
        facts = [(rid, r) for rid, r in self.models.catalog.rows['relics'].items()
                 if rows[0][1] == r['name'] + '×1']
        if len(facts) != 1:
            return
        rid, relic = facts[0]
        slot = relic['relic_mark_id']
        if not 1 <= slot <= len(_MARKS) or rid in self.known_relics or rid in a.owned_relic_ids:
            return
        mark = _MARKS[slot - 1]
        if mark not in a.stack_conflicts and marks.get(mark) == a.stacks[mark] + relic['relic_mark_count']:
            a.owned_relic_ids.add(rid)
            a.stacks[mark] = marks[mark]
            a.stack_sources[mark] = 'acquisition'

    def _relics_valid(self, relics):
        a = self.actions
        if (type(relics) not in (list, tuple) or len(relics) != self.counts[1]
                or any(type(i) is not int or i not in self.models.catalog.rows['relics'] for i in relics)
                or len(set(relics)) != len(relics)
                or not set(a.owned_relic_ids).issubset(relics)
                or not self.known_relics.issubset(relics)):
            return False
        marks = self.models.mark_stacks_for_relics(list(relics))
        return marks == [a.stacks.get(k) for k in _MARKS] and not a.stack_conflicts

    def before_move(self, runner, route, current, target):
        """Return True if the viewport might have moved and needs a new location."""
        self.reset()
        if self.models is None or route.source != 'protocol':
            return False
        if self.work and target.block_type in (4, 5):
            from .event_context import protocol_forecast
            from .roles import configured_optimizer
            forecast = protocol_forecast(self.actions, route, target)
            if forecast.battle.get('models') and forecast.wallet is not None:
                profiles = configured_optimizer(self.actions.batch.settings.strategy).profiles
                self.work.prepare_recruits(profiles, forecast, target.block_type == 4)
        if target.block_type not in (2, 3, 8) and not (self.work and target.block_type == 5):
            return False
        from .battle_enemy import unsupported_reason
        from .battle_work import ordinary_pool
        difficulty = self.actions.batch.settings.difficulty
        self.pool = ()
        self.wave = False
        self.kind = {2:'NORMAL', 3:'EX', 8:'BOSS'}.get(target.block_type)
        if target.block_type == 2:
            if not self.work:
                return False
            self.pool = ordinary_pool(self.models, target.area)
            if not self.pool:
                return False
            if target.quest_id is not None:
                quest = self.models.catalog.rows['quests'].get(target.quest_id)
                if not quest or quest['area'] != target.area or quest['quest_type'] != 1:
                    return False
                self.pool = (target.quest_id,)
        elif target.block_type != 5:
            reason = unsupported_reason(target, self.models, difficulty)
            self.wave = bool(self.work and target.block_type == 8 and reason == 'enemy_multiple_targets')
            if reason and not self.wave:
                return False
        a = self.actions
        b = a.batch
        self.handle = b.game_session(route)
        self.runner, self.settings = runner, b.settings
        self.route, self.index = route, runner.cursor.index
        self.node, self.base = target, current
        self.pause = getattr(b.stopped, 'paused_seconds', 0.)
        self.controller = _controller(a.tasker)
        self.started = monotonic()

        def check_owner():
            self._check(at_map=True)
            if (self.base is not route.nodes[self.index] or self.node is not route.nodes[self.index + 1]
                    or self.node.area != self.base.area or self.node.block_id not in self.base.next_ids):
                raise BatchStopped('battle_model_context_changed')

        check_owner()
        self.fallback = 'inventory'
        self.counts = _counts(a, route, current)
        self.roster = _roles(a)
        if (not 5 <= len(self.roster) <= 64 or (self.counts and self.counts[0] != len(self.roster))
                or any(int(uid)*100+1 not in self.models.catalog.rows['units'] for uid in self.roster)):
            return False
        if (not self.work and target.block_type == 8 and self.settings.strategy.boss_mode == 'multi'
                and len(self.roster) < 15):
            self.fallback = 'unsupported'
            return False
        # Only monotone acquisitions can extend the previous fully observed
        # inventory. Absolute HUD counts and the five mark totals must still agree.
        relics = tuple(sorted(self.known_relics.union(a.owned_relic_ids)))
        from .battle_relics import can_scan_guild
        complete = self.counts and self._relics_valid(relics)
        visited = bool(not complete and self.counts and not a.stack_conflicts and target.block_type != 5
                       and can_scan_guild(self.models, self.handle.guild_id))
        if visited:
            from .battle_inventory import read_relics

            def inventory_guard(operation, fields):
                check_owner()
                if (operation not in ('model_relic_open', 'model_relic_scroll', 'model_relic_close')
                        or fields.get('enter_id') != route.enter_id or fields.get('block_id') != current.block_id
                        or fields.get('area') != current.area or fields.get('relic_count') != self.counts[1]):
                    raise BatchStopped('battle_model_context_changed')

            with self._before_intent(inventory_guard):
                relics = read_relics(a, route, current, self.models,
                                     expected_count=self.counts[1], check_owner=check_owner)
            check_owner()
            complete = relics and self._relics_valid(relics)
        if complete:
            self.known_relics = frozenset(relics)
            self.inventory = tuple(sorted(relics))
        elif self.work:
            self.partial = self._known_assets()
            if self.partial is None:
                return visited
            self.inventory = self.partial[0]
            self.estimate = 'inventory'
        else:
            return visited
        self.fallback = 'enemy'
        if self.work and self.kind and (self.pool or target.quest_id):
            self._prepare(target.quest_id or self.pool[len(self.pool)//2])
        return visited

    def _known_assets(self):
        """A conservative R3 input. Never promote it to a confirmed inventory."""
        a = self.actions
        state = map_assets(a, self.route, self.base)
        if state.get('units') != len(self.roster):
            return None
        ids = self.known_relics.union(a.owned_relic_ids)
        total = state.get('relics')
        if (len(ids) > 32 or type(total) is int and len(ids) > total
                or not ids <= self.models.catalog.rows['relics'].keys()):
            return None
        gold = state.get('gold') if state.get('gold_verified') and not state.get('conflict') else None
        return (tuple(sorted(ids)), gold, tuple(a.stacks.get(k) for k in _MARKS), frozenset(a.stack_conflicts),
                total, state.get('inventory_verified'))

    def _context(self, quest):
        a = self.actions
        marks = (self.models.mark_stacks_for_relics(list(self.inventory))
                 if self.partial else [a.stacks[k] for k in _MARKS])
        return dict(db_version=self.models.catalog.version, area=self.node.area, difficulty=self.handle.difficulty,
                    owned_unit_ids=sorted(int(uid)*100+1 for uid in self.roster),
                    quest_id=quest, alpha_rupee=(self.partial[1] or 0) if self.partial else self.counts[2],
                    relic_ids=list(self.inventory), mark_stacks=marks,
                    revive_available=50002 in self.inventory and not self.used_revive)

    def _match(self, ctx, requested, rejected, effective=(), current=()):
        from .battle_work import Match
        from .equipment_state import applies
        a, h, b = self.actions, self.handle, self.actions.batch
        kind = self.kind
        s = self.settings.strategy
        scope = (h.run_id, h.binding.account_id, h.creation_operation_id, h.protocol_map_sha256,
                 h.route.enter_id, self.node.block_id, h.guild_id, self.pause,
                 self.status.history_key,
                 s.special_equipment_mode, tuple(s.special_equipment_battles))
        shops = ()
        nodes = b.port.battle_enhancements(self.route.enter_id)
        if kind == 'NORMAL' and not self.estimate:
            from .event_context import protocol_boundary
            from .shop_planning import future_stops
            forecast = protocol_boundary(a, self.route, self.node)
            stops = future_stops(forecast)
            if stops:
                percent = 100 - 25 * (21 in (nodes or ())) - 10 * (h.guild_id == 3 or 40003 in self.inventory)
                shops = stops, percent, s.refresh_min_balance
        if self.estimate == 'ex_sample':
            # Only the detached R3 input uses the observed tier. Route, owner,
            # current snapshot and the real challenge stay on the original map.
            sample = self.enemy['observed_enemy']['sample_quest_id']
            ctx = dict(ctx, quest_id=sample, area=self.models.catalog.rows['quests'][sample]['area'])
        # C(12,5)=792. Below the 1024-team budget the search is exhaustive
        # and effective-role seeding cannot change any lineup or score.
        return Match(scope, ctx, kind, h.guild_id, nodes, self.settings.policy.mode, requested, rejected,
                     effective if requested == 1 and len(self.roster) > 12 else (), current, self.pool, shops,
                     getattr(b, 'formation_edit_seconds', 0.) if current else 0., applies(s, kind),
                     a.retry_numbers.get(self.node.block_id, 0), self.estimate)

    def _prepare(self, quest):
        from .battle_selection import _losses
        a = self.actions
        ctx = self._context(quest)
        node = self.node
        multi = (self.settings.strategy.boss_mode == 'multi'
                 or node.block_id in getattr(a, 'force_multi_blocks', ()))
        requested = 3 if node.block_type == 8 and multi else 1
        excluded = _losses(self.losses.get(node.block_id, ()), set(ctx['owned_unit_ids']))
        current = self.previous if self.kind == 'NORMAL' and not excluded else ()
        effective = tuple(int(u)*100+1 for u in a.effective_ids) if excluded else ()
        self.work.prepare(self.models, self._match(ctx, requested, excluded, effective, current))

    def during_battle(self, node):
        """A possible retry is useful only after this exact team loses and the enemy is re-read."""
        from dataclasses import replace
        from .autoplay import retry_plan
        from .battle_selection import _losses

        if self.node is not node or self.summary.get('selection') != 'model':
            return
        match = self.selector.active_match
        switched = node.block_id in self.actions.force_multi_blocks
        plan = retry_plan(self.settings.strategy, match.kind == 'BOSS', switched, match.retry)
        if not plan:
            return
        retry, multi = plan
        owned = set(match.context['owned_unit_ids'])
        failed = _losses([t for t in self.selector.last['teams'] if len(t) == 5], owned)
        candidate = replace(match, retry=retry, rejected=match.rejected | failed,
                            current=(), swap_seconds=0., requested=3 if multi else match.requested,
                            effective=() if multi else match.effective)
        self.work.prepare(self.models, candidate)

    def observe(self, scene, node, *, detail=None):
        if self.inventory is None or node is not self.node:
            return
        from .battle_enemy import capture_enemy
        self._check()
        self.enemy = None
        a = self.actions
        event = node.block_type == 5
        self.estimate = 'inventory' if self.partial else ''
        if event:
            from .battle_work import ordinary_pool
            self.kind = {'normal_challenge':'NORMAL', 'ex_challenge':'EX'}.get(scene.kind)
            if not self.kind:
                return
            self.pool = ordinary_pool(self.models, node.area) if self.kind == 'NORMAL' else ()
            self.estimate = 'event'
        elif scene.kind != {2:'normal_challenge', 3:'ex_challenge', 8:'boss_challenge'}[node.block_type]:
            return

        def wave(qid, identity):
            return dict(quest_id=qid, observed_enemy=dict(identity=identity, enter_id=self.route.enter_id,
                        block_id=node.block_id, server_quest_id=node.quest_id, challenge=scene.kind))

        if self.kind == 'NORMAL':
            if not self.pool:
                return
            result = wave(node.quest_id or self.pool[len(self.pool)//2],
                          'protocol_wave' if node.quest_id else 'normal_pool')
        elif self.wave:
            result = wave(node.quest_id, 'protocol_wave')
        else:
            self.pool = ()
            result = ({} if event else capture_enemy(a.tasker, a.stamp, a.batch, self.route, node, scene,
                                                       self.models, timings=a.batch.timings, detail=detail))
            if self.work and result.get('ex_sample'):
                local, sample = result['ex_sample']
                self.estimate = 'ex_sample'
                result = wave(local, 'ex_pool')
                result['observed_enemy']['sample_quest_id'] = sample
            # Missing details may still leave a matching EX guide or a protocol boss ID.
            elif self.work and (event or result.get('reason') in (
                    'enemy_panel_unreadable', 'enemy_detail_unverified', 'enemy_duplicate_frame',
                    'enemy_panel_layout', 'enemy_reader_unavailable', 'enemy_invalid_panel')):
                self.estimate = self.estimate or 'enemy'
                if self.kind == 'BOSS':
                    result = wave(node.quest_id, 'protocol_wave')
                else:
                    from .battle_enemy import ex_pool
                    self.pool = ex_pool(self.models.catalog.rows, node.area, a.encounter,
                                        a.encounter_targets, node.quest_id)
                    if self.pool:
                        result = wave(self.pool[len(self.pool)//2], 'ex_pool')
        self._check()
        if result.get('observed_enemy') and result.get('quest_id'):
            self.enemy = result
            self.retry = a.retry_numbers.get(node.block_id, 0)
            self.observed_at = monotonic()
            if self.work:
                self._prepare(result['quest_id'])

    def observe_boss_retry(self, route, node):
        """The owned retry may return directly to formation, with no challenge panel."""
        if (not self.work or self.inventory is None or self.node is not node or route is not self.route
                or node.block_type != 8 or not node.quest_id or not self.losses.get(node.block_id)):
            return
        self._check()
        self.estimate = 'inventory' if self.partial else ''
        self.enemy = dict(quest_id=node.quest_id, observed_enemy=dict(identity='protocol_retry',
                          enter_id=route.enter_id, block_id=node.block_id,
                          server_quest_id=node.quest_id, challenge='team'))
        self.retry = self.actions.retry_numbers.get(node.block_id, 0)
        self.observed_at = monotonic()
        self._prepare(node.quest_id)

    def _current(self):
        self._check()
        a, node = self.actions, self.node
        if (self.selector is not getattr(a.team, 'selector', None)
                or getattr(a, 'battle_planner', None) is not self
                or self.retry != a.retry_numbers.get(node.block_id, 0)
                or self.roster != _roles(a) or self.counts != _counts(a, self.route, self.base)
                or (self.partial != self._known_assets() if self.partial else not self._relics_valid(self.inventory))
                or not 0 <= monotonic() - self.selection_start <= 300):
            raise BatchStopped('battle_model_context_changed')
        data = self._context(self.enemy['quest_id'])
        return dict(verified=True, enter_id=self.route.enter_id, block_id=node.block_id, context=data,
                    observed_enemy=self.enemy['observed_enemy'], effective_ids=tuple(a.effective_ids),
                    enhancements=a.batch.port.battle_enhancements(self.route.enter_id) if self.work else None,
                    roster=self.roster, retry_number=self.retry, estimate=self.estimate,
                    partial_defense=a.stacks.get(ocr_texts.text('labyrinth.mark.guard')) if self.partial else None,
                    failed_teams=tuple(a.failed_teams.get(node.block_id, ())),
                    prior_losses=tuple(self.losses.get(node.block_id, ())))

    def bind(self, route, node, kind):
        self.summary = {}
        self.selector = None
        if kind not in ('NORMAL', 'EX', 'BOSS') or node is not self.node or self.enemy is None:
            return None
        if route is not self.route:
            raise BatchStopped('battle_model_context_changed')
        self._check()
        self.selection_start = monotonic()
        if self.retry != self.actions.retry_numbers.get(node.block_id, 0):
            self.fallback = 'enemy'
            return None
        # The enemy must be freshly confirmed for this attempt. The inventory
        # remains valid across confirmed losses only within the same node.
        if (not 0 <= self.selection_start - self.observed_at <= 120
                or not 0 <= self.selection_start - self.started <= (300 if self.retry else 120)):
            self.fallback = 'timeout'
            return None
        from .battle_selection import BattleSelector
        self.selector = BattleSelector(self.models, self._current)
        if self.work:
            self.selector.work, self.selector.match = self.work, self._match
        return self.selector

    @contextmanager
    def _before_intent(self, guard):
        """A pause inside defer() must not create a journal entry for a stale plan."""
        batch = self.actions.batch
        if getattr(batch, '_battle_guard', None) is not None:
            raise BatchStopped('battle_model_context_changed')
        batch._battle_guard = guard
        try:
            yield
        finally:
            batch._battle_guard = None

    @contextmanager
    def guarded(self):
        """Guard all dependent edits and start, never a pending receipt."""
        selector = self.selector
        if selector is None:
            yield
            return
        def guard(operation, fields):
            if self.selector is not selector:
                raise BatchStopped('battle_model_context_changed')
            selector.check_current()
            if selector.last.get('source') != 'model':
                return
            if (fields.get('enter_id', self.route.enter_id) != self.route.enter_id
                    or fields.get('block_id', self.node.block_id) != self.node.block_id
                    or operation == 'battle_start' and fields.get('team') != selector.last['teams'][0]):
                raise BatchStopped('battle_model_context_changed')

        with self._before_intent(guard):
            yield

    def prepared(self, node, receipt):
        if node.block_type != 8:
            team = receipt.get('team') or ()
            self.previous = tuple(sorted(int(uid)*100+1 for uid in team)) if len(team) == 5 else ()
        if node.block_type not in (3, 8) and not (self.work and node.block_type in (2, 5)):
            return
        d = self.selector.last if self.selector is not None else {}
        info = dict(selection=d.get('source', 'rules'))
        elapsed = d.get('decision_ms')
        if type(elapsed) in (float, int) and math.isfinite(elapsed) and 0 <= elapsed <= 120000:
            info['decision_ms'] = round(elapsed)
        if info['selection'] == 'model':
            teams = receipt.get('teams') or [receipt.get('team')]
            if teams != d['teams']:
                raise BatchStopped('battle_model_context_changed')
            info.update(candidates=d['candidates'], identity=d['identity'])
            source = {'normal_pool':'普通关卡按本区三组代表敌人估算', 'protocol_wave':'已核对协议波次和挑战页',
                      'protocol_retry':'战败后直接返回编队，沿用本场协议首领',
                      'ex_pool':'按本区 EX 挑战特征估算', 'panels_only':'战前画面匹配，协议无关卡编号'}.get(d['identity'], '协议与画面一致')
            if self.estimate == 'ex_sample':
                source = '按画面等级和满血值匹配同阵容 EX 样本'
            detail = f"R3 战斗模型选队，比较 {d['candidates']} 个候选，前台选队 {info['decision_ms']} 毫秒，{source}"
        else:
            reason = self.fallback
            if d:
                reason = {'model_timeout': 'timeout', 'model_busy': 'timeout'}.get(d.get('reason'), 'selection')
            # Keep the history category readable by existing clients. The live log
            # below retains the specific repair instructions for the bundled files.
            info['fallback'] = 'runtime' if reason == 'bundled_model_invalid' else reason
            size = len(receipt.get('team') or ())
            if reason == 'inventory' and 0 < size < 5 and size == len(self.actions.owned):
                detail = f'只有 {size} 名角色，全部上阵'
            else:
                detail = f'{_REASONS[reason]}，按原规则选队'
        if d.get('simulation'):
            for field in ('simulation', 'precomputed', 'simulated', 'trials', 'wins', 'samples',
                          'remaining', 'deviation', 'coins', 'gear'):
                if field in d:
                    info[field] = d[field]
            if d.get('precomputed'):
                detail += '，采用后台预计算'
            if d['simulation'] == 'partial':
                missing = {'inventory':'遗物、印记或金币未核全', 'enemy':'敌方详情未核全',
                           'event':'事件战按本区敌人估算', 'ex_sample':'本区敌方数值与画面不同'}[self.estimate]
                detail += f'，{missing}，仅用已知资料进行 R3 估算'
            elif d['simulation'] == 'adopted':
                detail += (f"，精算首队 {d['wins']}/{d['samples']} 胜，胜场平均剩 {d['remaining']} 秒"
                           f"，预计胜利金币 {d['coins']}")
                if d.get('gear'):
                    detail += f"，按自动穿戴 {d['gear']} 件五星装备估算"
            else:
                reason = {'frontline':'首队前排不合格', 'warming':'素材准备中', 'busy':'服务正忙', 'failed':'请求或输入无效', 'timeout':'等待超时',
                          'enhancements':'缺少完整强化', 'no_win':'没有模拟胜场'}.get(d['simulation'], '未启用')
                detail += f'，精算{reason}，采用 R3'
        self.summary = info
        self.actions.batch.emit_log(f'地块 {node.block_id} · {detail}。已读回编队，尚未开战。')

    def finish(self, node, result):
        if self.work and result.get('outcome') != 'defeated':
            self.work.discard()
        if result.get('outcome') == 'revived':
            self.used_revive = True
        if self.node is node:
            self.enemy = self.selector = None
            if result.get('outcome') == 'defeated':
                self.started = monotonic()
            if self.inventory:
                self.fallback = 'enemy'
