"""Drive ordinary Labyrinth play from verified game screens, under the GUI owner's lease."""
from hashlib import sha256
from time import monotonic, sleep as wait

from .batch import BatchStopped
from .screen_battle import owns_battle_start
from .screen_map_checkpoint import update_map_checkpoint


def store_directory(area, server, serial):
    return area / 'screen-runs' / server / sha256(serial.encode('utf-8')).hexdigest()


def check_protocol_journal(journal):
    """A pending protocol-side action cannot be reconciled by switching modes."""
    try:
        paired, tail = journal.paired_tail('operation', 'operation_id', 'binding')
    except (OSError, ValueError) as error:
        raise BatchStopped('restart_records_invalid') from error
    if not paired:
        raise BatchStopped('restart_records_invalid')
    if tail and tail.get('state') == 'in_flight':
        raise BatchStopped('blocked_in_flight')


def _observe(port, saved, pending, account_id):
    port.set_progress(dict(saved, pending=pending, pending_action=pending['action'] if pending else None))
    seen = port.observe()
    if not isinstance(seen, dict) or not seen.get('scene') or not seen.get('frame'):
        raise BatchStopped('screen_observation_invalid')
    if seen.get('account_id') is not None and seen['account_id'] != account_id:
        raise BatchStopped('screen_account_changed')
    return seen


def _keep_facts(saved, seen):
    from .screen_relic_policy import remember_view
    remember_view(saved, seen)
    for count, field, known in (('unit_count', 'owned_unit_ids', 'known_unit_ids'),
                                ('relic_count', 'owned_relic_ids', 'known_relic_ids')):
        total = seen.get(count)
        if type(total) is not int or total < 0:
            continue
        if field in saved and len(saved[field]) != total:
            saved.pop(field)
            saved.pop(known, None)
        if field not in saved and len(saved.get(known, ())) == total:
            saved[field] = list(saved.get(known, ()))
    for name in ('gold', 'owned_unit_ids', 'owned_relic_ids', 'position', 'region', 'block_id', 'total_areas',
                 'actual_guild_id', 'opening_selected'):
        if seen.get(name) is not None:
            saved[name] = seen[name]
    if seen['scene'] == 'guild' and type(seen.get('difficulty')) is int and 1 <= seen['difficulty'] <= 5:
        saved['actual_difficulty'] = seen['difficulty']
    if seen['scene'] == 'area_transition':
        saved.pop('last_boss_victory', None)
    if seen.get('boss_victory_verified') is True:
        saved['last_boss_victory'] = True
    if seen.get('final_boss_victory') is True:
        saved['final_boss_victory'] = True
    if ((saved.get('last_boss_victory') or saved.get('final_boss_victory'))
            and seen.get('clear_verified') is True
            and 'final_clear' in (seen.get('raw_scene'), seen.get('scene'))):
        saved['final_boss_victory'] = True
        saved['clear_seen'] = True
    if seen['scene'] == 'map':
        saved['opening_active'] = False


def _settle_shelf_debit(saved, seen):
    due = saved['shop_balance_due']
    if seen.get('shop_state') != 'shop' or seen.get('gold') != due['before'] - due['price']:
        return False
    if due.get('kind') == 'relic':
        from .screen_relic_policy import record_acquisition
        record_acquisition(saved, due.get('relic_award'))
        if type(due.get('catalog_id')) is int and due['catalog_id'] > 0:
            field = 'owned_relic_ids' if 'owned_relic_ids' in saved else 'known_relic_ids'
            saved[field] = [*saved.get(field, []), due['catalog_id']]
        else:
            saved.pop('owned_relic_ids', None)
    del saved['shop_balance_due']
    return True


def _ready_to_plan(saved, seen, resuming_map, previous_map=None, *, same_binding=False):
    grant = (saved.get('last_after') or {}).get('link_grant')
    if grant and len(grant['unit_ids']) < grant['count'] and seen['scene'] not in (
            'joined', 'character_animation', 'event_animation'):
        return False
    if not update_map_checkpoint(saved, seen, resuming=resuming_map, previous_map=previous_map,
                                 same_binding=same_binding):
        return False
    if ((saved.get('last_after') or {}).get('awaiting_join_ids')
            and seen['scene'] not in ('unit_choice', 'free_role_reward', 'joined', 'character_animation',
                                      'event_animation')):
        return False
    due = saved.get('shop_balance_due')
    if due and seen.get('shop_state') != 'shop':
        # A purchased imprint opens the join flow before returning to the shelf.
        # Nothing else can settle this price or authorize moving on.
        if not (seen.get('shop_state') == 'complete' or
                due.get('kind') == 'role_imprint' and seen['scene'] in {
                    'unit_choice', 'free_role_reward', 'joined', 'event_animation', 'character_animation'}):
            return False
    if due and seen.get('shop_state') == 'shop':
        return _settle_shelf_debit(saved, seen)
    return True


def _advance(saved, action, before, after):
    updated = dict(saved, last_action=action, last_before=before, last_after=after)
    updated.pop('inventory_role_seed', None)
    kind = action['type']
    if kind == 'continue_labyrinth' and not saved.get('actual_guild_id'):
        updated['external_run'] = True
    if kind == 'confirm_departure' or kind == 'select_guild' and after['scene'] == 'opening':
        updated['opening_active'] = True
        updated['actual_guild_id'] = action.get('guild_id', after.get('actual_guild_id'))
        if (after.get('opening_step') == 'departure_reward' and
                after.get('actual_guild_id') == updated['actual_guild_id'] and after.get('added_relic_ids')):
            updated['known_relic_ids'] = list(after['added_relic_ids'])
    if kind == 'move':
        # Battle evidence belongs to the previously visited node until a
        # new, independently reconciled movement begins.
        for key in ('battle_started', 'challenge_kind', 'challenge_region', 'challenge_total_areas', 'quest_id'):
            updated.pop(key, None)
        updated['move_target'] = dict(map=before['map'], target=action['target'], kind=action.get('kind'))
        prior_units = saved.get('owned_unit_ids', saved.get('known_unit_ids'))
        if isinstance(prior_units, list):
            updated['move_target']['source_known_unit_ids'] = list(prior_units)
    if kind in ('move', 'confirm_move') and after['scene'] not in ('move_confirmation', 'map'):
        move = updated.get('move_target')
        # The screen port already reconciled this click with the typed
        # encounter. Keep that proof until we locate the actor on the map.
        if move and move.get('kind') == action.get('kind'):
            updated['move_target'] = dict(move, encounter=dict(
                kind=action['kind'], scene=after['scene'], frame=after['frame']))
    challenge = action.get('challenge_kind') if kind == 'enter_challenge' else None
    if kind in ('move', 'confirm_move') and after['scene'] == 'team':
        node_kind = action.get('kind')
        if node_kind == 'boss' and after.get('team_mode') == 'boss':
            challenge = 'boss_challenge'
        elif node_kind in ('normal', 'ex') and after.get('team_mode') == 'battle':
            challenge = f'{node_kind}_challenge'
    if challenge:
        updated.update(challenge_kind=challenge, challenge_region=saved.get('region'),
                       challenge_total_areas=saved.get('total_areas'), battle_started=False)
        updated.pop('quest_id', None)
        if type(action.get('quest_id')) is int and action['quest_id'] > 0:
            updated['quest_id'] = action['quest_id']
    elif kind in ('move', 'confirm_move') and after['scene'] == 'team':
        updated.pop('quest_id', None)
        updated.pop('challenge_kind', None)
    if (kind in ('inventory_roles_close', 'inventory_relics_close') and after['scene'] == 'map'
            and action.get('inventory_complete') is True):
        field = 'unit_count' if kind == 'inventory_roles_close' else 'relic_count'
        if type(after.get(field)) is int:
            updated['inventory_attempts'] = dict(updated.get('inventory_attempts', {}), **{field: after[field]})
    if kind == 'start_battle':
        updated['battle_started'] = True
        updated.pop('last_boss_victory', None)
    if kind == 'retry_battle':
        updated['battle_started'] = False
        prefix = 'battle' if action.get('challenge_kind') in ('normal_challenge', 'ex_challenge') else 'boss'
        updated['move_target'] = dict(saved['move_target'], **{
            f'{prefix}_retry_count': action['retry'], f'{prefix}_retry_failed_teams': action['failed_teams']})
    move = updated.get('move_target') or {}
    if (kind == 'battle_next' and action.get('stage') == 'win' and before.get('handler') == 'battle'
            and before.get('scene') == 'battle_victory' and before.get('can_advance') is True
            and before.get('battle_result_stage') == 'win' and saved.get('battle_started') is True
            and move.get('kind') in ('normal', 'ex') and saved.get('challenge_kind') == move['kind'] + '_challenge'):
        updated['move_target'] = dict(move, recruit_win=dict(
            frame=before['frame'], origin_frame=move['map'].get('frame_sha256'), target=move['target']))
    if kind.startswith('opening_'):
        if after.get('opening_selected') is None and action.get('expected_after') is not None:
            updated['opening_selected'] = action['expected_after']
    acquired = after.get('added_unit_ids') or after.get('joined_ids')
    if not acquired and kind == 'opening_joined_close':
        acquired = action.get('joined_ids')
    if (not acquired and kind == 'close_joined' and before.get('added_unit_ids')
            and before['added_unit_ids'] == action.get('unit_ids')):
        acquired = before['added_unit_ids']
    if acquired:
        field = 'owned_unit_ids' if 'owned_unit_ids' in updated else 'known_unit_ids'
        updated[field] = list(dict.fromkeys([*updated.get(field, []), *acquired]))
    if kind == 'select_relic' and action.get('relic_id') in after.get('added_relic_ids', ()):
        from .screen_relic_policy import record_acquisition
        award = before.get('relic_awards', {}).get(str(action.get('choice_num', 0) - 1))
        record_acquisition(updated, award)
        field = 'owned_relic_ids' if 'owned_relic_ids' in updated else 'known_relic_ids'
        updated[field] = [*updated.get(field, []), action['relic_id']]
    if (kind == 'opening_item_close' and before.get('opening_step') == 'item_reward'
            and after['scene'] == 'map' and before.get('added_relic_ids')):
        field = 'owned_relic_ids' if 'owned_relic_ids' in updated else 'known_relic_ids'
        updated[field] = [*updated.get(field, []), *before['added_relic_ids']]
    if kind == 'move' or (kind in ('shop_leave', 'shop_leave_confirm') and after['scene'] == 'map'):
        updated.pop('shop_refresh_count', None)
    if kind in ('shop_refresh_quote', 'shop_refresh_confirm') and after.get('shop_state') == 'shop':
        quote = action['quote']
        if after.get('gold') == quote['gold'] - quote['price']:
            updated['shop_refresh_count'] = saved.get('shop_refresh_count', 0) + 1
    if kind == 'shop_buy_confirm':
        quote = action['quote']
        updated['shop_balance_due'] = dict(before=quote['gold'], price=quote['price'])
        if quote.get('kind') == 'relic':
            updated['shop_balance_due'].update(kind='relic', catalog_id=quote.get('catalog_id'))
            award = (saved.get('last_before') or {}).get('relic_awards', {}).get(str(quote.get('slot')))
            if award and (award['mark'], award['bonus']) == (quote.get('mark'), quote.get('bonus')):
                updated['shop_balance_due']['relic_award'] = award
        if quote.get('kind') == 'role_imprint':
            updated['shop_balance_due']['kind'] = 'role_imprint'
    if kind == 'shop_buy_close' and updated.get('shop_balance_due') and after.get('shop_state') == 'shop':
        _settle_shelf_debit(updated, after)
    _keep_facts(updated, after)
    if (updated.get('move_target') or {}).get('kind') == 'event':
        from .screen_event_battle import track_event_battle
        track_event_battle(saved, action, before, after, updated)
    elif (updated.get('move_target') or {}).get('kind') == 'boss':
        from .screen_boss_area_transfer import track_boss_rewards
        track_boss_rewards(saved, action, before, after, updated)
    if kind == 'close_relic' and updated.get('move_target'):
        from .screen_area_transfer import terminal_relic_close
        move = updated['move_target']
        closing = terminal_relic_close(move, action, before)
        if closing:
            updated['move_target'] = dict(move, terminal_relic_close=closing)
    return updated


def _goal(settings, completed):
    return next((g for g in settings.goals if completed.get(str(g.guild_id), 0) < g.clears), None)


def _planning_view(port, seen, *, landed=False, entered=False):
    """Hand the last verified frame to one planner. Dispatch still reads a new frame."""
    if not (landed and seen.get('scene') == 'map' and seen.get('handler') == 'map'
            or entered and seen.get('scene') == 'normal_challenge' and seen.get('handler') == 'battle'
            and seen.get('can_challenge') is True):
        return None
    current = getattr(port, 'is_current_observation', None)
    return seen if current is not None and current(seen) else None


def run_screen_batch(port, decision, store, settings, *, account_id, checkpoint,
                     clock=monotonic, sleep=wait, progress=lambda _: None, log=lambda _: None,
                     observe_frame=None, paid_departure_home=None, restored_move_home=None,
                     current_binding=None, restored_joined_home=None, restored_grant_home=None,
                     link_navigation=None, restored_link_home=None, event_navigation=None,
                     restored_event_home=None, restored_relic_home=None, restored_shop_exit_home=None,
                     relic_navigation=None, restored_relic_reward_home=None,
                     restored_inventory_home=None, unissued_move_trace=None, reconcile_only=False, initial_map=None,
                     event_join_followup=None):
    """Persist before dispatch. Resume a pending input by observing its result only."""
    started = clock()
    interval = settings.strategy.response_interval_ms / 1000
    last_activity = clock()
    last_stage = None
    last_plan_note = None
    last_grant_observation = None
    last_map = initial_map if initial_map and initial_map.get('scene') == 'map' else None
    planning_view = None
    trim_history = getattr(port, 'trim_native_history', None)
    moved_at = None
    first_source = None
    previous_event_join = None
    saved = store.state
    pending = store.pending
    # A recovered start can explain a result but cannot authorize a new retry.
    dispatched_battle_start = None
    owns_battle_retry = False
    if event_join_followup is not None and (not isinstance(event_join_followup, dict)
            or event_join_followup.get('operation_id') != (pending or {}).get('id')
            or event_join_followup.get('run_id') != store.run_id
            or event_join_followup.get('revision') != store.revision
            or event_join_followup.get('binding') != current_binding):
        raise BatchStopped('screen_old_run_resume_unknown')
    first_map = last_map if not pending else None
    if first_map is not None:
        # A closed encounter already recorded its return frame. The new read
        # may be the second observation needed to register its destination.
        last_map = saved.get('last_after') if saved.get('move_target') else None
    if reconcile_only and (pending is None or pending['action'].get('type') != 'close_joined'):
        raise BatchStopped('screen_other_goal_active')
    resuming_map = bool(saved.get('map_anchor') or saved.get('position'))
    # A crash after writing the final clearance but before finish is a completed
    # batch on resume. Only an independently finished batch starts a new one.
    if store.finished:
        first = _observe(port, saved, pending, account_id)
        if first['scene'] not in ('home', 'client_home', 'adventure', 'labyrinth_home'):
            raise BatchStopped('screen_new_run_not_verified')
        store.start_next()
        saved = store.state
        resuming_map = False
    log(f'黎明界本局存档编号：{store.run_id}，开始时修订号：{store.revision}。')
    while (goal := _goal(settings, store.completed)) is not None or pending is not None:
        checkpoint()
        now = clock()
        if goal is not None:
            saved.update(guild_id=goal.guild_id, target_guild_id=goal.guild_id,
                         difficulty=settings.difficulty, completed=store.completed, run_id=store.run_id)
            if saved.get('actual_guild_id') == goal.guild_id or saved.get('external_run') is True:
                # This positive identifier correlates local decisions within this game.
                # It never represents a protocol-issued account or game identifier.
                game = f"{store.run_id}:{goal.guild_id}:{store.completed.get(str(goal.guild_id), 0)}"
                saved['decision_run_id'] = int(sha256(game.encode('ascii')).hexdigest()[:7], 16) + 1
        reused = planning_view is not None
        fresh = first_map is None and not reused
        if first_map is not None:
            # The owner already matched this on-screen tile to the settled run.
            # Plan from that frame; dispatch still checks the live target.
            seen, first_map, resuming_map = first_map, None, False
        else:
            seen = planning_view if reused else _observe(port, saved, pending, account_id)
        planning_view = None
        if not reused and observe_frame is not None:
            context = pending['action'] if pending else saved.get('last_action') or {}
            observe_frame(dict(seen, observing_action=context.get('type')))
        stage = seen['scene']
        if stage not in ('battle', 'battle_defeat', 'unknown'):
            owns_battle_retry = False
        watching_battle = owns_battle_start(saved, pending['action'] if pending else None)
        previous_map = None if reused else last_map
        if stage == 'map':
            last_map = seen
        elif stage != 'unknown' or seen.get('raw_scene') != 'map':
            last_map = None
        if seen.get('opening_map_visible') is True:
            last_grant_observation = seen
        if stage != last_stage:
            progress(dict(stage=stage, completed=store.completed))
            # max_seconds belongs to opening rerolls. A normal game may span hours.
            # After a long natural fight, allow time to read the genuine result.
            if (last_stage == 'battle' or watching_battle and last_stage == 'unknown') and stage in (
                    'battle_victory', 'boss_summary', 'battle_defeat'):
                last_activity = now
            last_stage = stage
            if stage not in ('team', 'unknown'):
                last_plan_note = None
        # Full-screen skills can hide the HUD while the same battle is playing.
        # They share the battle deadline; alternating frames never extend it.
        idle_limit = 300 if stage == 'battle' or watching_battle and stage == 'unknown' else 35
        can_trim = (trim_history is not None and fresh and pending is None
                    and (stage != 'map' or not resuming_map)
                    and (stage not in ('battle', 'unknown') or watching_battle)
                    and now - last_activity < idle_limit)
        if pending:
            action, before = pending['action'], pending['before']
            if restored_inventory_home is not None:
                from .screen_inventory_resume import inventory_scan_receipt
                proof = inventory_scan_receipt(saved, pending, restored_inventory_home, previous_map, seen,
                                               saved_binding=store.binding, current_binding=current_binding)
                if proof:
                    store.retire_inventory_scan(proof)
                    log('已回到原格并核对背包数量，将沿用已识别的伙伴继续任务。')
                    saved, pending = store.state, None
                    restored_inventory_home = None
                    resuming_map = False
                    last_activity = now
                    continue
                matched = False
            elif relic_navigation is not None:
                from .screen_relic_reward_recovery import recover_relic_on_map
                if recover_relic_on_map(port, store, relic_navigation, restored_relic_reward_home,
                                        current_binding, previous_map, seen):
                    log(f'已核对获得的遗物「{action["name"]}」和地图位置，现持有 {seen["relic_count"]} 件遗物。')
                    saved = store.state
                    pending = relic_navigation = restored_relic_reward_home = None
                    resuming_map = False
                    last_activity = now
                    planning_view = _planning_view(port, seen, landed=True)
                    continue
                matched = False
            elif event_navigation is not None:
                from .screen_event_recovery import recover_event_on_map
                if recover_event_on_map(port, store, event_navigation, restored_event_home,
                                        current_binding, previous_map, seen):
                    log(f'已核对事件获得的伙伴、额外金币和落点，现有 {seen["unit_count"]} 名伙伴、{seen["gold"]} 金币。')
                    saved = store.state
                    pending = event_navigation = restored_event_home = None
                    resuming_map = False
                    last_activity = now
                    planning_view = _planning_view(port, seen, landed=True)
                    continue
                matched = False
            elif link_navigation is not None:
                from .screen_link_recovery import recover_link_on_map
                if recover_link_on_map(port, store, link_navigation, restored_link_home,
                                       current_binding, previous_map, seen):
                    log(f'印记加入名单和 LINK 落点已核对，现有 {seen["unit_count"]} 名伙伴、{seen["gold"]} 金币。')
                    saved = store.state
                    pending = link_navigation = restored_link_home = None
                    resuming_map = False
                    last_activity = now
                    planning_view = _planning_view(port, seen, landed=True)
                    continue
                matched = False
            else:
                matched = port.reconcile(action, before, seen)
            if matched and action['type'] == 'retry_battle':
                from .screen_battle import retry_action

                matched = (bool(current_binding) and current_binding == store.binding
                           and action == retry_action(before, saved, settings.strategy))
            if unissued_move_trace is not None and action['type'] == 'move':
                # A closed native task with no input cannot explain an arrival on another tile.
                matched = False
            if not matched and restored_move_home is not None and action['type'] == 'move':
                if stage != 'map':
                    first_source = None
                elif first_source is None:
                    first_source = (now, seen)
                elif now - first_source[0] >= .5:
                    if unissued_move_trace is not None:
                        from .screen_move_resume import unissued_move_receipt
                        proof = unissued_move_receipt(saved, pending, restored_move_home,
                            first_source[1], seen, saved_binding=store.binding, current_binding=current_binding,
                            native_trace=unissued_move_trace)
                        first_source = (now, seen)
                        if proof:
                            store.settle_unissued_move(proof)
                            log('已从上次运行核实没有发送移动点击，两次读图均在原格，将重新选路。')
                            saved, pending = store.state, None
                            unissued_move_trace = restored_move_home = first_source = None
                            resuming_map = False
                            last_activity = now
                            continue
                    else:
                        from .screen_move_resume import move_source_receipt
                        original = move_source_receipt(saved, pending, restored_move_home, first_source[1], seen,
                                                       saved_binding=store.binding, current_binding=current_binding)
                        first_source = (now, seen)
                        if original:
                            saved['move_source_receipt'] = original
                            # Returning to the same verified node preserves the original holdings.
                            _keep_facts(saved, seen)
                            resuming_map = False
                            store.settle_move_source(saved, original)
                            log('重进原局后已两次核对原格和可达分叉，当前位置未变，将按当前地图重新选路。')
                            restored_move_home = pending = first_source = None
                            last_activity = now
                            continue
            receipt = None
            joined_receipt = None
            grant_receipt = None
            link_receipt = None
            event_join = event_receipt = None
            event_11122_join = None
            area_receipt = None
            shop_exit = None
            move = saved.get('move_target') or {}
            if action['type'] == 'close_joined' and move.get('kind') == 'event':
                from .screen_encounters import event_11122_followup, event_11122_initial
                if (stage == 'joined' or event_join_followup is not None) and event_11122_initial(saved, pending):
                    matched = False
                    first_join = (previous_event_join[1] if previous_event_join
                                  and previous_event_join[0] == pending['id'] else None)
                    previous_event_join = (pending['id'], seen) if stage == 'joined' else None
                    if not reconcile_only and bool(current_binding) and current_binding == store.binding:
                        event_11122_join = event_11122_followup(saved, pending, first_join, seen)
                        if event_11122_join and event_join_followup is not None and any(
                                event_join_followup.get(key) != event_11122_join[key] for key in
                                ('operation_id', 'offer_frame', 'initial_joined_frame', 'visible_unit_ids')):
                            raise BatchStopped('screen_pending_readback_unknown')
                        matched = event_11122_join is not None
            if matched and stage == 'map' and (action['type'], move.get('kind')) in (
                    ('close_relic', 'relic'), ('shop_leave_confirm', 'shop')):
                origin_region = (move.get('map') or {}).get('region')
                same_owner = bool(current_binding) and current_binding == getattr(store, 'binding', None)
                if action['type'] == 'shop_leave_confirm':
                    from .screen_area_transfer import visible_terminal_target
                    from .screen_shop_area_transfer import (
                        selected_shop_exit, shop_area_receipt, validate_shop_exit_home)
                    # The shelf and its balance are still in the pre-settlement record.
                    shop_exit = selected_shop_exit(saved, pending)
                    if seen.get('region') == origin_region and visible_terminal_target(move, 4, 'shop'):
                        matched = bool(shop_exit and same_owner and type(seen.get('gold')) is int
                            and seen['gold'] == shop_exit['exit_gold']
                            and (restored_shop_exit_home is None
                                 or validate_shop_exit_home(saved, pending, restored_shop_exit_home)))
                if seen.get('region') != origin_region:
                    if action['type'] == 'close_relic':
                        from .screen_area_transfer import relic_area_receipt
                        area_receipt = relic_area_receipt(saved, pending, previous_map, seen,
                            same_binding=same_owner, home=restored_relic_home)
                    else:
                        area_receipt = shop_area_receipt(saved, pending, previous_map, seen,
                            same_binding=same_owner, home=restored_shop_exit_home)
                    matched = area_receipt is not None
            if (matched and action['type'] == 'close_joined' and move.get('kind') == 'event'
                    and stage == 'event_gold_obtained'):
                from .screen_event_recovery import capture_event_join
                event_join = capture_event_join(saved, pending)
                matched = event_join is not None
            if matched and action['type'] == 'close_event_gold' and stage == 'map':
                from .screen_event_recovery import event_map_receipt
                event_receipt = event_map_receipt(saved, pending, before, move.get('event_battle'),
                    previous_map, seen, store=store, current_binding=current_binding, home=restored_event_home)
                matched = event_receipt is not None
            if matched and restored_grant_home is not None:
                from .screen_departure_resume import grant_map_receipt, validate_grant_home
                if current_binding != store.binding or not validate_grant_home(saved, pending, restored_grant_home):
                    raise BatchStopped('screen_old_run_resume_unknown')
                if stage == 'map':
                    grant_receipt = grant_map_receipt(saved, pending, restored_grant_home, seen)
                    matched = grant_receipt is not None
                else:
                    # A real delayed relic dialog still belongs to this opening.
                    matched = stage == 'opening' and seen.get('opening_step') == 'item_reward'
            if action['type'] == 'close_joined' and (stage == 'map' or reconcile_only or restored_joined_home):
                from .screen_event_battle import requires_event_bonus
                from .screen_joined_resume import battle_join, joined_destination_verified, joined_map_receipt
                if before.get('link_grant') and stage == 'map' and matched:
                    from .screen_link_recovery import link_map_receipt
                    link_receipt = link_map_receipt(saved, before['link_grant'], previous_map, seen)
                    matched = link_receipt is not None
                elif move.get('kind') == 'event' and stage == 'map' and requires_event_bonus(saved, pending):
                    # The recruitment notice is followed by the event's separate
                    # reward. A bare map cannot prove what that reward contained.
                    matched = False
                elif reconcile_only or restored_joined_home or battle_join(saved, pending):
                    if matched:
                        if joined_destination_verified(saved, pending, seen, store, current_binding,
                                                       restored_joined_home, previous_map=previous_map):
                            from .screen_joined_inventory import read_joined_inventory
                            seen = read_joined_inventory(port, saved, pending, seen, checkpoint=checkpoint,
                                clock=clock, sleep=sleep, interval=interval)
                        joined_receipt = joined_map_receipt(saved, pending, seen, store,
                            current_binding, restored_joined_home, previous_map=previous_map)
                    matched = joined_receipt is not None
            if matched and paid_departure_home is not None:
                from .screen_departure_resume import paid_departure_receipt
                receipt = paid_departure_receipt(saved, pending, paid_departure_home, seen)
                matched = receipt is not None
            if matched:
                restored_move_home = first_source = None
                updated = _advance(saved, action, before, seen)
                if event_11122_join:
                    # Keep visible portraits as known members until the normal map flow verifies the roster.
                    owned = updated.pop('owned_unit_ids', None)
                    if owned is not None:
                        updated['known_unit_ids'] = owned
                    updated['move_target'] = dict(move, event_11122_join=event_11122_join)
                    event_join_followup = previous_event_join = None
                if event_join:
                    updated['move_target'] = dict(updated['move_target'], event_join=event_join)
                if event_receipt:
                    updated.pop('move_target', None)
                    updated.update(map_anchor=event_receipt['map_anchor'], event_reward_receipt=event_receipt)
                    resuming_map = False
                    restored_event_home = None
                if area_receipt:
                    updated.pop('move_target', None)
                    updated.update(map_anchor=area_receipt['map_anchor'], area_transfer_receipt=area_receipt)
                    resuming_map = False
                    activity = '商店离开后的余额' if shop_exit else '遗物'
                    log(f'已核对区域 {area_receipt["from_region"]} 的{activity}，'
                        f'当前位于区域 {area_receipt["to_region"]} 的起点。')
                elif shop_exit:
                    updated['move_target'] = dict(updated['move_target'], terminal_shop_exit=shop_exit)
                if action['type'] == 'close_relic':
                    restored_relic_home = None
                elif action['type'] == 'shop_leave_confirm':
                    restored_shop_exit_home = None
                if link_receipt:
                    updated.pop('move_target', None)
                    updated.update(map_anchor=link_receipt['map_anchor'], link_reward_receipt=link_receipt)
                    resuming_map = False
                if restored_grant_home is not None:
                    restored_grant_home = None
                    if grant_receipt:
                        updated['opening_grant_receipt'] = grant_receipt
                        resuming_map = False
                if joined_receipt:
                    updated.pop('move_target', None)
                    updated['map_anchor'] = joined_receipt['map_anchor']
                    updated['joined_receipt'] = joined_receipt
                    if joined_receipt.get('roster_change') and 'owned_unit_ids' not in updated:
                        updated['known_unit_ids'] = joined_receipt['known_unit_ids']
                    resuming_map = False
                    restored_joined_home = None
                if receipt:
                    updated['departure_receipt'] = receipt
                    paid_departure_home = None
                guild = None
                if action['type'] == 'settle_clear':
                    guild = action.get('guild_id')
                    if (goal is None or type(guild) is not int or guild != goal.guild_id
                            or guild != saved.get('actual_guild_id') or not saved.get('clear_seen')
                            or not saved.get('final_boss_victory') or saved.get('shop_balance_due')):
                        raise BatchStopped('screen_clear_unknown')
                    updated = dict(last_action=action, last_before=before, last_after=seen)
                    log(f'公会 {guild} 已核对通关和剩余通行证，本次进程运行 {now - started:.1f} 秒。')
                elif action['type'] == 'settle_external_clear':
                    if (saved.get('external_run') is not True or saved.get('actual_guild_id') is not None
                            or not saved.get('clear_seen') or not saved.get('final_boss_victory')
                            or saved.get('shop_balance_due')):
                        raise BatchStopped('screen_clear_unknown')
                    updated = dict(last_action=action, last_before=before, last_after=seen,
                                   external_clear=dict(clear_seen=True, final_boss_victory=True))
                    store.settle(updated)
                    return dict(outcome='screen_external_clear', batch_complete=False, completed=store.completed)
                if joined_receipt:
                    store.settle(updated, joined_receipt=joined_receipt)
                    log(f'已核对战后加入角色、落点及余额，现有 {seen["unit_count"]} 名伙伴、{seen["gold"]} 金币。')
                    if reconcile_only:
                        return dict(outcome='screen_previous_step_settled', batch_complete=False,
                                    completed=store.completed)
                else:
                    store.settle(updated, completed_guild=guild, departure_receipt=receipt)
                owns_battle_retry = action['type'] == 'start_battle' and pending['id'] == dispatched_battle_start
                dispatched_battle_start = None
                saved, pending = updated, None
                last_activity = now
                planning_view = _planning_view(port, seen, landed=bool(joined_receipt or link_receipt or event_receipt),
                                               entered=action['type'] in ('move', 'confirm_move'))
                continue
        elif stage != 'unknown':
            previous = saved.copy()
            ready = _ready_to_plan(saved, seen, resuming_map, previous_map,
                                  same_binding=bool(current_binding) and current_binding == getattr(store, 'binding', None))
            if ready:
                returned = saved.get('shop_return_receipt')
                if (returned and returned != previous.get('shop_return_receipt')
                        and returned.get('owned_unit_ids') == saved.get('owned_unit_ids')
                        and returned.get('owned_relic_ids') == saved.get('owned_relic_ids')):
                    # The recorded exit and two reads now agree on the occupied
                    # tile, balance and both complete inventory counts.
                    resuming_map = False
                    saved.pop('resume_map_inventory', None)
                    log(f'已核对离店落点及余额 {returned["exit_map_gold"]}，'
                        f'仍持有 {returned["unit_count"]} 名伙伴和 {returned["relic_count"]} 件遗物。')
                if previous.get('move_target') and not saved.get('move_target') and moved_at is not None:
                    log(f'已核对第 {seen["region"]} 区落点，从移动到回图确认用时 {now - moved_at:.1f} 秒。')
                    moved_at = None
                _keep_facts(saved, seen)
                if stage == 'map':
                    resuming_map = False
                    saved.pop('resume_map_inventory', None)
            if stage == 'labyrinth_home' and not saved.get('opening_active') and seen.get('run_active') is False:
                if 'entry_tickets' not in saved and type(seen.get('ticket_count')) is int:
                    saved['entry_tickets'] = seen['ticket_count']
                if 'entry_clear_count' not in saved and type(seen.get('clear_count')) is int:
                    saved['entry_clear_count'] = seen['clear_count']
            if saved != previous:
                store.update(saved)
            if (stage == 'labyrinth_home' and seen.get('run_active') is False
                    and (saved.get('actual_guild_id') or saved.get('external_run')) and not saved.get('clear_seen')):
                raise BatchStopped('screen_old_run_result_unknown')
            if (stage == 'labyrinth_home' and seen.get('run_active') is False
                    and type(seen.get('ticket_count')) is int and seen['ticket_count'] == 0
                    and not saved.get('actual_guild_id') and not saved.get('external_run')):
                raise BatchStopped('screen_no_tickets')
            action = None
            if ready:
                port.set_progress(dict(saved, pending=None, pending_action=None))
                # Clearing the cache discards this planning frame. Read again
                # through the ordinary wait path and keep its existing deadline.
                if not (can_trim and trim_history()):
                    action = port.choose_action(seen, saved, decision)
            if action is not None and (not isinstance(action, dict) or not isinstance(action.get('type'), str)):
                raise BatchStopped('screen_action_invalid')
            if reused and (not action or action.get('type') !=
                           ('move' if stage == 'map' else 'enter_challenge')):
                # Inventory, dialogs and all other operations take a new observation.
                continue
            if action is not None:
                if action['type'] == 'retry_battle':
                    if current_binding != store.binding:
                        raise BatchStopped('screen_account_changed')
                    if not owns_battle_retry:
                        raise BatchStopped('screen_battle_defeated')
                if action.get('plan_note') and action['plan_note'] != last_plan_note:
                    last_plan_note = action['plan_note']
                    log(last_plan_note)
                checkpoint()
                store.begin(action, seen)
                pending = store.pending
                if (action['type'] == 'close_joined' and (saved.get('move_target') or {}).get('kind') == 'normal'
                        and current_binding == store.binding):
                    port.set_progress(dict(saved, pending=pending, pending_action=action))
                if action['type'] == 'move':
                    moved_at = clock()
                last_map = None
                from ..native import NativeInputNotSent
                from .screen_formation import FormationRoleNotVisibleBeforeInput
                try:
                    native_receipt = port.dispatch(action, seen)
                except (NativeInputNotSent, FormationRoleNotVisibleBeforeInput) as error:
                    bound = dict(run_id=store.run_id, operation_id=pending['id'], binding=current_binding)
                    if isinstance(error, FormationRoleNotVisibleBeforeInput):
                        settled = store.settle_formation_preflight_rejection(dict(
                            bound, reason='formation_role_not_visible_before_input', preflight=error.preflight))
                    else:
                        settled = store.settle_guard_miss(dict(bound, native=error.receipt))
                    if not settled:
                        raise
                    log('点击前的画面校验未通过，已核实没有发送操作，将重新识别。')
                    pending = None
                    moved_at = None
                    if clock() - last_activity >= 35:
                        raise BatchStopped('screen_observation_unknown')
                    sleep(interval)
                    continue
                if (action['type'] == 'start_battle' and action.get('page') in ('boss', 'battle')
                        and current_binding == store.binding and isinstance(native_receipt, dict)
                        and native_receipt.get('native_ok') is True):
                    from ..result_checkpoint import action_completed

                    entry = port.characters.namespace + 'StartOnce'
                    task_id = native_receipt.get('task_id')
                    if type(task_id) is int and task_id > 0 and action_completed(native_receipt, entry):
                        dispatched_battle_start = pending['id']
                last_activity = clock()
                continue
        if now - last_activity >= idle_limit:
            if last_grant_observation is not None and pending and pending['action'].get('await_reward') == 'relic_or_map':
                facts = last_grant_observation
                missing = ('仍在等待第二次稳定的起点读数' if facts.get('opening_start_visible')
                           else '本帧未识别到起点标记')
                log(f'已回到第 {facts["region"]} 区，画面显示 {facts["unit_count"]} 名伙伴、'
                    f'{facts["gold"]} 金币、{facts["relic_count"]} 件遗物。{missing}，赠角记录已保留。')
            reason = 'screen_pending_readback_unknown' if pending else 'screen_observation_unknown'
            log(f'当前画面为 {stage}，未能确认下一步，已保留现场。')
            raise BatchStopped(reason)
        if stage == 'unknown' and can_trim:
            trim_history()
        sleep(interval)
    store.finish()
    return dict(outcome='complete', batch_complete=True, completed=store.completed)
