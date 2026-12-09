"""Visible single-run choices. Only the acquired-item/companion page proves inventory."""
from .. import native
from . import screen_event_choice, screen_free_roles, screen_link_choice, screen_relic_choice
from .batch import BatchStopped
from .character_recognition import canonical_id, game_unit_id
from .game_session import _root
from .rewards import portrait_offers, portrait_selection
from .roles import Context, configured_optimizer, strategy_value


_CHOICE_HANDLERS = (screen_event_choice, screen_free_roles, screen_link_choice, screen_relic_choice)
_NORMALIZED = {
    'event': screen_event_choice, 'event_animation': screen_event_choice, 'event_obtained': screen_event_choice,
    'item_reward': screen_event_choice,
    'event_gold_obtained': screen_event_choice,
    'free_role_reward': screen_free_roles, 'ticket_choice': screen_link_choice,
    'link_obtained': screen_link_choice, 'relic_choice': screen_relic_choice,
    'relic_obtained': screen_relic_choice,
}
SCENES = frozenset({'role_reward', 'joined', 'character_animation'}).union(
    *(module.SCENES for module in _CHOICE_HANDLERS))
_EVENT_11122 = dict(type='event_select', event_id=1112, choice_id=11122)


def event_11122_initial(progress, pending):
    """Match the original event and its fixed recruit."""
    from .screen_event_recovery import direct_event_join

    return progress.get('last_action') == _EVENT_11122 and direct_event_join(progress, pending) == [104701]


def _event_join_page(page, expected):
    return (page.get('scene') == 'joined' and page.get('added_unit_ids') == expected
            and page.get('candidate_actions') == [dict(type='close_joined', unit_ids=expected)])


def event_11122_followup(progress, pending, first, second):
    """Prove a single successor dialog using its visible rows, never a whole roster."""
    from .screen_move_resume import _digest

    if not event_11122_initial(progress, pending) or not all(isinstance(page, dict) for page in (first, second)):
        return None
    ids = second.get('added_unit_ids')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 3
            or any(type(uid) is not int or uid <= 0 or uid == 104701 for uid in ids)
            or len(set(ids)) != len(ids)):
        return None
    initial = pending['before']
    reads = [page.get('joined_read_id') for page in (first, second)]
    frames = [page.get('frame') for page in (first, second)]
    if (any(type(read) is not int or read <= 0 for read in reads)
            or reads[0] == reads[1] or any(not _digest(f) for f in frames)
            or any(page.get('handler') != 'encounters' or not _event_join_page(page, ids)
                   for page in (first, second))):
        return None
    return dict(operation_id=pending['id'], offer_frame=progress['last_before']['frame'],
                initial_joined_frame=initial['frame'], visible_unit_ids=list(ids),
                read_ids=reads, frames=frames)


def prepare(port):
    from .screen_inventory_gold import install
    from .scene import runtime_resource
    install(runtime_resource(port.tasker))


def _role_offers(port):
    reading, _ = port.characters.run('Read', {'mode': 'read', 'page': 'reward'})
    offers = portrait_offers(reading, configured_optimizer(port.settings.strategy))
    return offers, reading['remaining']


def _unit_actions(offers):
    return [dict(type='select_unit', choice_num=offer.slot + 1, unit_id=game_unit_id(offer.character_id))
            for offer in offers]


def _observe_page(port, scene):
    if scene.kind == 'role_reward':
        offers, remaining = _role_offers(port)
        actions = _unit_actions(offers)
        return dict(scene='unit_choice', remaining=remaining, candidate_actions=actions,
                    choices=[dict(choice_num=a['choice_num'], unit_id=a['unit_id']) for a in actions])
    if scene.kind == 'joined':
        params = dict(mode='read', page='joined')
        progress = getattr(port, 'progress', {}) or {}
        move = progress.get('move_target') or {}
        event_11122 = move.get('kind') == 'event' and (
            progress.get('last_action') == _EVENT_11122 or progress.get('pending_action') == _EVENT_11122
            or bool(move.get('event_11122_join')))
        # Both battle and guild-recruit events can show a separate coin grant after the joined page.
        if move.get('kind') == 'event' and not event_11122:
            params['read_gold'] = True
        reading, receipt = port.characters.run('Read', params)
        members = [game_unit_id(role) for role in reading['roles_joined']]
        if not 1 <= len(members) <= 3 or len(set(members)) != len(members):
            raise BatchStopped('portrait_joined_unknown')
        page = dict(scene='joined', added_unit_ids=members, candidate_actions=[dict(type='close_joined', unit_ids=members)])
        if event_11122:
            page['joined_read_id'] = receipt['task_id']
        elif params.get('read_gold') and type(reading.get('gold')) is int:
            page.update(gold=reading['gold'], joined_read_id=receipt['task_id'])
        return page
    if scene.kind == 'character_animation':
        return dict(scene='character_animation', candidate_actions=[dict(type='advance_join_animation')])
    for module in _CHOICE_HANDLERS:
        if scene.kind in module.SCENES:
            result = module.observe(port, scene)
            if result is not None:
                return result
    return None


def observe(port, scene):
    page = _observe_page(port, scene)
    progress = getattr(port, 'progress', {}) or {}
    prior = progress.get('last_after') or {}
    if page is not None and page['scene'] == 'joined' and prior.get('link_grant'):
        if prior.get('added_unit_ids') == page['added_unit_ids']:
            page['link_grant'] = prior['link_grant']
        elif not progress.get('pending_action'):
            # A different party needs a new verified close/next-page transition.
            page['candidate_actions'] = []
    if page is not None and prior.get('awaiting_join_ids'):
        awaited = list(prior['awaiting_join_ids'])
        if (page['scene'] == 'joined' and not progress.get('pending_action')
                and prior.get('added_unit_ids') != page['added_unit_ids']):
            # The game can complete an animation between observations or while stopped.
            # Never close a changed dialog until every visible portrait matches a pending invite.
            for uid in page['added_unit_ids']:
                if uid not in awaited:
                    page['candidate_actions'] = []
                    return page
                awaited.remove(uid)
        page['awaiting_join_ids'] = awaited
    return page


def choose(port, before, progress, decision):
    scene = before['scene']
    module = _NORMALIZED.get(scene)
    if module is not None:
        return module.choose(port, before, progress, decision)
    actions = before.get('candidate_actions', ())
    followup = (progress.get('move_target') or {}).get('event_11122_join')
    if scene == 'joined' and followup and not _event_join_page(before, followup['visible_unit_ids']):
        return None
    if scene in ('joined', 'character_animation'):
        return actions[0] if len(actions) == 1 else None
    if scene != 'unit_choice' or not actions:
        return None
    if len(actions) == 3:
        reply = port.suggest(decision, 'unit_choice', {'choices': before['choices']}, before, progress)
        if reply and reply.get('action') == 'select' and type(reply.get('choice_num')) is int:
            return next((a for a in actions if a['choice_num'] == reply['choice_num']), None)
    optimizer = configured_optimizer(port.settings.strategy)
    # Alternate artwork shares a game unit. Its catalog row has no independent rating.
    keys = {game_unit_id(key): key for key in optimizer.profiles if canonical_id(key) == key}
    available = [a for a in actions if a['unit_id'] in keys]
    if not available:
        return None
    owned = progress.get('owned_unit_ids')
    if isinstance(owned, list) and all(uid in keys for uid in owned):
        ranked = optimizer.choose_role(tuple(keys[a['unit_id']] for a in available),
            tuple(keys[uid] for uid in owned), Context(),
            weights=strategy_value(port.settings.strategy, 'deployment_weights', (1, .35, .2)))
        if ranked:
            return next(a for a in available if keys[a['unit_id']] == ranked[0]['character_id'])
    # A partial inventory cannot support synergy scoring. Use visible cards' own ratings.
    rated = [a for a in available if optimizer.profiles[keys[a['unit_id']]].rating is not None]
    return max(rated, key=lambda a: optimizer.profiles[keys[a['unit_id']]].rating, default=None)


def _send(port, node):
    receipt = native.run(port.tasker, node, reset_hits=(node,))
    action = _root(receipt, node).get('action') or {}
    if action.get('name') != node or action.get('success') is not True:
        raise BatchStopped('role_reward_input_unknown')
    return receipt


def dispatch(port, action, before):
    module = _NORMALIZED.get(before['scene'])
    if module is not None:
        return module.dispatch(port, action, before)
    if action not in before.get('candidate_actions', ()):
        raise BatchStopped('role_reward_offer_changed')
    if before['scene'] == 'unit_choice' and action['type'] == 'select_unit':
        offers, remaining = _role_offers(port)
        if remaining != before['remaining'] or _unit_actions(offers) != before['candidate_actions']:
            raise BatchStopped('role_reward_offer_changed')
        with portrait_selection(port.tasker, port.characters, offers, action['choice_num'] - 1):
            return _send(port, 'LabyRoleRewardSelectOnce')
    if before['scene'] == 'joined' and action['type'] == 'close_joined':
        fresh = observe(port, port.last_scene)
        if fresh is None or fresh.get('added_unit_ids') != action['unit_ids']:
            raise BatchStopped('portrait_joined_unknown')
        from .screen_opening_invite import close_joined_once
        from .screen_stopped_join_trace import stopped_join_units

        progress = getattr(port, 'progress', {})
        pending = progress.get('pending')
        if (pending and pending['action'] == action and pending['before'] == before
                and stopped_join_units(progress, pending)):
            return close_joined_once(port, action['unit_ids'], operation_id=pending['id'])
        return close_joined_once(port, action['unit_ids'])
    if before['scene'] == 'character_animation' and action['type'] == 'advance_join_animation':
        return port.runtime.perform(port.last_scene, 'advance_character_animation')
    raise BatchStopped('role_reward_input_unknown')


def _page_advanced(action, before, after):
    module = _NORMALIZED.get(before['scene'])
    if module is not None:
        return module.reconcile(action, before, after)
    if action not in before.get('candidate_actions', ()):
        return False
    following = after.get('scene')
    if action['type'] == 'select_unit':
        if following == 'joined':
            return bool(after.get('added_unit_ids'))
        if following == 'unit_choice':
            return after.get('remaining') == before['remaining'] - 1
        return following in ('character_animation', 'event_animation')
    if action['type'] == 'advance_join_animation':
        return following in ('joined', 'unit_choice', 'free_role_reward', 'event_animation')
    if action['type'] == 'close_joined':
        if (not before.get('added_unit_ids') or before['added_unit_ids'] != action.get('unit_ids')):
            return False
        if following == 'event_gold_obtained':
            gold = before.get('gold')
            return (not before.get('link_grant') and screen_event_choice.verified_gold_page(after)
                    and (gold is None or type(gold) is int and after['gold'] == gold + after['amount']))
        if before.get('link_grant'):
            return screen_link_choice.reconcile_joined_close(action, before, after)
        if following == 'joined':
            return (bool(before.get('awaiting_join_ids')) and bool(after.get('added_unit_ids'))
                    and set(before['added_unit_ids']) != set(after['added_unit_ids']))
        return following in ('map', 'unit_choice', 'free_role_reward', 'relic_choice', 'ticket_choice',
                             'event', 'event_animation', 'item_reward', 'chest', 'area_transition', 'shop',
                             'final_clear', 'score_result', 'clear_congratulations', 'clear_character_summary',
                             'clear_reward_animation', 'clear_chest_animation', 'labyrinth_home')
    return False


def reconcile(action, before, after):
    if not _page_advanced(action, before, after):
        return False
    # Sequential tickets may lead to one combined dialog or several separate dialogs.
    # Keep each chosen character pending until its independently identified portrait appears.
    awaited = list(before.get('awaiting_join_ids', ()))
    if action['type'] == 'select_unit':
        awaited.append(action['unit_id'])
    elif action['type'] == 'free_role_invite':
        awaited.extend(action['unit_ids'])
    if not awaited:
        return True
    following = after.get('scene')
    if following == 'joined':
        actual = after.get('added_unit_ids')
        if not actual or any(uid not in awaited for uid in actual):
            return False
        for uid in actual:
            awaited.remove(uid)
    elif following not in ('unit_choice', 'free_role_reward', 'character_animation', 'event_animation'):
        return False
    after['awaiting_join_ids'] = awaited
    return True
