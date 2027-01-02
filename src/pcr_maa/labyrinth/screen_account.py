"""Read the signed-in player's own profile using the ordinary game menus."""
from time import monotonic, sleep

from .. import native, ocr_texts
from .batch import BatchStopped
from .config import valid_guild_id
from .game_session import _box, _clean_wait_miss, _root, logged_navigation_pipeline
from .ocr_evidence import remember as _remember_evidence
from .profile import PROFILE_NODE, observe_profile, profile_player_id


_PAGE = 'LabyScreenAccountPage'
_UNKNOWN = 'LabyScreenAccountUnknown'
_HOME_BACK = 'LabyScreenAccountHomeBack'
_OPENING = 'LabyScreenAccountEmptyOpening'
_MAP = 'LabyScreenAccountResumeMap'
_OPENING_MAP = 'LabyScreenAccountOpeningMap'
_MAP_BACK = 'LabyScreenAccountMapBack'
_ROLE_BAG = 'LabyScreenResumeRoleBag'
_GUILD_LIST = 'LabyScreenAccountGuildList'
_GUILD_BACK = 'LabyScreenAccountGuildBack'
_DIFFICULTY = 'LabyScreenAccountDifficulty'
_PAGES = {
    'LabyDateChangedObserved': 'date_changed',
    'LabyDisconnect6002Observed': 'disconnected',
    PROFILE_NODE: 'profile',
    'LabyClientMainMenuObserved': 'menu',
    'LabyClientGameHomeObserved': 'client_home',
    'LabyClientAdventureObserved': 'adventure',
    _DIFFICULTY: 'difficulty',
    _GUILD_LIST: 'guild',
    'LabyHomeObserved': 'labyrinth_home',
    'LabyDepartureRewardTitle': 'departure_reward',
    _ROLE_BAG: 'role_bag',
    _OPENING: 'empty_opening',
    _MAP: 'map',
    _UNKNOWN: 'unknown',
}


def _checkpoint(port):
    if port.stop() or getattr(port.tasker, 'stopping', False):
        raise BatchStopped('stopped')


def _install(tasker):
    from .screen_joined_inventory import install_resume_panel

    install_resume_panel(tasker)
    nodes = logged_navigation_pipeline()
    for node, asset, roi in (
            ('LabyScreenAccountMapIcon', 'opening_map', [52, 600, 76, 80]),
            ('LabyScreenAccountMapArrow', 'map_back_arrow', [5, 12, 73, 60]),
            ('LabyScreenAccountMenuIcon', 'map_menu', [1185, 18, 70, 65]),
            ('LabyScreenAccountFirstArea', 'first_area', [418, 12, 83, 76])):
        nodes[node] = dict(recognition='TemplateMatch', template=f'labyrinth/screen_account/{asset}.png',
                           roi=roi, threshold=.92, method=5, action='DoNothing', next=[])
    nodes['LabyScreenAccountMapTitle'] = dict(recognition='And', all_of=['LabyHomeTitle', 'LabyMapRegionLabel'],
                                             action='DoNothing', next=[])
    nodes['LabyScreenAccountMapHeader'] = dict(recognition='Or',
        any_of=['LabyScreenAccountFirstArea', 'LabyScreenAccountMapTitle'], action='DoNothing', next=[])
    nodes['LabyScreenAccountMapMenu'] = dict(recognition='Or',
        any_of=['LabyScreenAccountMenuIcon', 'LabyMapMenu'], action='DoNothing', next=[])
    nodes['LabyScreenAccountArrowBright'] = dict(recognition='ColorMatch', method=40,
        roi=[12, 22, 49, 36], lower=[0, 0, 235], upper=[179, 60, 255],
        count=550, connected=False, action='DoNothing', next=[])
    for node, word, roi in (
            ('LabyScreenAccountDifficultyTitle', ocr_texts.text('labyrinth.guild_difficulty_change'), [460, 15, 365, 78]),
            ('LabyScreenAccountDifficultyCancel', ocr_texts.text('labyrinth.guild_difficulty_cancel'), [335, 577, 313, 107])):
        nodes[node] = dict(recognition='OCR', expected=word, roi=roi,
                           threshold=.85, action='DoNothing', next=[])
    _remember_evidence('LabyScreenAccountDifficultyTitle','labyrinth.guild_difficulty_change')
    _remember_evidence('LabyScreenAccountDifficultyCancel','labyrinth.guild_difficulty_cancel')
    nodes[_DIFFICULTY] = dict(recognition='And',
        all_of=['LabyScreenAccountDifficultyTitle', 'LabyScreenAccountDifficultyCancel'],
        action='DoNothing', next=[])
    for observe, click, required in (
            (_GUILD_LIST, _GUILD_BACK, ['LabyScreenAccountMapArrow', 'LabyScreenAccountArrowBright',
                                      'LabyGuildObserved']),
            (_OPENING, _OPENING_MAP, ['LabyScreenAccountMapIcon', 'LabyOpeningEmptyObserved']),
            (_MAP, _MAP_BACK, ['LabyScreenAccountMapArrow', 'LabyScreenAccountMapHeader',
                              'LabyScreenAccountMapMenu', 'LabyMapRetreatLabel', 'LabyMapReturnLabel',
                              'LabyMapFooterBright'])):
        nodes[observe] = dict(recognition='And', all_of=required, action='DoNothing', next=[],
                              timeout=5000, rate_limit=250, pre_delay=0, post_delay=0)
        # Maa targets the first matching child: the map icon or upper-left arrow.
        nodes[click] = dict(nodes[observe], action='Click', target=True, max_hit=1)
    nodes[_UNKNOWN] = dict(recognition='DirectHit', action='DoNothing', next=[], pre_delay=0, post_delay=0)
    nodes[_PAGE] = dict(recognition='Or', any_of=list(_PAGES), action='DoNothing', next=[],
                        timeout=5000, pre_delay=0, post_delay=0)
    # The blue return arrow on the Labyrinth front page takes the player to Adventure.
    # In particular this node cannot match the map's '撤退' or a run-end prompt.
    nodes[_HOME_BACK] = dict(recognition='And', all_of=['LabyHomeTitle','LabyHomeDepart','LabyHomeTasks'],
                             action='Click', target=[20,25,37,32], max_hit=1, next=[],
                             timeout=3000, pre_delay=0, post_delay=0)
    if not tasker.resource.override_pipeline(nodes):
        raise BatchStopped('screen_account_navigation_unavailable')


def _page(port):
    _checkpoint(port)
    raw = _root(native.run(port.tasker, _PAGE), _PAGE).get('recognition')
    _checkpoint(port)
    if not isinstance(raw, list) or not raw or len(raw) > len(_PAGES):
        raise BatchStopped('game_account_unknown')
    for i, (row, name) in enumerate(zip(raw, _PAGES)):
        if not isinstance(row, dict) or row.get('name') != name:
            raise BatchStopped('game_account_unknown')
        if i < len(raw) - 1 and row.get('box') is not None:
            raise BatchStopped('game_account_unknown')
    name = raw[-1]['name']
    if name != _UNKNOWN and not _box(raw[-1].get('box')):
        raise BatchStopped('game_account_unknown')
    page = _PAGES[name]
    if page in ('date_changed', 'disconnected'):
        raise BatchStopped(page)
    return page


def _click(port, node):
    _checkpoint(port)
    receipt = native.run(port.tasker, node, reset_hits=(node,))
    native.require_native_input(receipt, (node,))
    _checkpoint(port)


def _wait(port, node):
    from .scene import OBSERVATION_TIMEOUT_SECONDS

    _checkpoint(port)
    if node not in ('LabyHomeObserved', 'LabyClientResumeHomeObserved'):
        _root(native.run(port.tasker, node), node)
        _checkpoint(port)
        return

    # The home card can remain behind a loading page or the preview exit fade.
    deadline = min(native.RUN_DEADLINE.get(), native.active_now() + OBSERVATION_TIMEOUT_SECONDS)
    token = native.RUN_DEADLINE.set(deadline)
    try:
        while native.active_now() < deadline:
            receipt = native.run(port.tasker, node)
            _checkpoint(port)
            if _clean_wait_miss(receipt) and receipt['native_evidence'].get('entry') == node:
                continue
            _root(receipt, node)
            return
        raise BatchStopped('game_session_readback_unknown')
    finally:
        native.RUN_DEADLINE.reset(token)


def _leave_guild_menu(port, page):
    from . import screen_entry, screen_guild_entry
    from .scene import Scene

    if page == 'difficulty':
        view = screen_guild_entry.probe(port) or {}
        selected = view.get('selected_level')
        if (view.get('scene') != 'difficulty' or type(selected) is not int
                or selected not in (view.get('levels') or []) or not (view.get('controls') or {}).get('cancel')):
            raise BatchStopped('screen_account_requires_logged_menu')
        screen_guild_entry.dispatch(port, {'type': 'keep_difficulty', 'difficulty': selected}, view)
        _wait(port, _GUILD_LIST)
    _click(port, _GUILD_BACK)
    _wait(port, 'LabyHomeObserved')
    screen_entry.prepare(port)
    home = screen_entry.observe(port, Scene('home', {}, {})) or {}
    if (home.get('scene') != 'labyrinth_home' or home.get('run_active') is not False
            or type(home.get('ticket_count')) is not int):
        raise BatchStopped('screen_account_requires_logged_menu')
    return 'labyrinth_home'


def _leave_opening_or_map(port, page):
    if page in ('guild', 'difficulty'):
        return _leave_guild_menu(port, page)
    if page == 'role_bag':
        _click(port, _ROLE_BAG + 'Close')
        _wait(port, _MAP)
        page = 'map'
    if page == 'departure_reward':
        from . import screen_guild_entry

        reward = screen_guild_entry.probe(port) or {}
        guild = reward.get('actual_guild_id')
        if (reward.get('opening_step') != 'departure_reward' or not valid_guild_id(guild)
                or reward.get('guild_id') != guild):
            raise BatchStopped('screen_account_requires_logged_menu')
        grants = reward.get('departure_rewards')
        if guild == 3:
            verified = grants == {'mark': 1, 'oath': 1}
        else:
            verified = grants == {'mark': 1, 'relic': 1} and reward.get('added_relic_ids') == [40000 + guild]
        if not verified:
            raise BatchStopped('screen_account_requires_logged_menu')
        screen_guild_entry.dispatch(port, {'type': 'opening_departure_reward_close', 'guild_id': guild}, reward)
        _wait(port, _OPENING)
        page = 'empty_opening'
    if page == 'empty_opening':
        _click(port, _OPENING_MAP)
        _wait(port, _MAP)
        page = 'map'
    if page == 'map':
        _click(port, _MAP_BACK)
        _wait(port, 'LabyClientResumeHomeObserved')
        return 'labyrinth_home'
    return page


def same_settled_map(state, seen, *, returned_from_encounter=False):
    """Match the saved tile or its stationary fork on a previously bound run."""
    from .screen_map import _corresponding_target, _options
    from .screen_map_registration import _nodes, same_position

    old_view = state.get('last_after') or {}
    if (seen.get('handler') != 'map' or seen.get('scene') != 'map'
            or seen.get('region') != old_view.get('region')):
        return False
    hud = ('gold', 'unit_count', 'relic_count')
    if any(old_view.get(key) is not None and seen.get(key) is not None
           and old_view[key] != seen[key] for key in hud):
        return False
    fresh = seen.get('map')
    old = old_view.get('map') or {}
    anchor = old if returned_from_encounter else state.get('map_anchor')
    if not fresh or (old.get('actor_template') and fresh.get('actor_template') != old['actor_template']):
        return False
    if same_position(anchor, fresh):
        return True
    if (not anchor or anchor.get('region') != old.get('region') or not old.get('actor_template')
            or not old.get('edges') or not fresh.get('edges')
            or any(type(old_view.get(key)) is not int or old_view[key] != seen.get(key) for key in hud)):
        return False
    actor_boxes = []
    for graph in (anchor, old, fresh):
        actor = _nodes(graph).get(graph.get('current'))
        if not actor:
            return False
        actor_boxes.append(actor[3])
    if any(max(axis) - min(axis) > 6 for axis in zip(*actor_boxes)):
        return False
    previous_exits = _options(old)
    return bool(previous_exits and len(previous_exits) == len(_options(fresh))
                and all(_corresponding_target(old, target, fresh) for target in previous_exits))


def _closed_encounter(port, move, action, before, returned):
    from .screen_map import _ARRIVAL
    from .screen_move_resume import _digest

    encounter = move.get('encounter') or {}
    kind = move.get('kind')
    if (encounter.get('kind') != kind or encounter.get('scene') not in _ARRIVAL.get(kind, ())
            or not _digest(encounter.get('frame')) or not _digest(before.get('frame'))):
        return False
    typ = action.get('type', '')
    if not ((before.get('handler') == 'encounters' and typ.startswith('close_'))
            or (before.get('handler') == 'shop' and kind == 'shop' and typ in ('shop_leave', 'shop_leave_confirm'))
            or (before.get('handler') == 'battle' and typ == 'battle_next')):
        return False
    if 'event_source' in action and (action['event_source'] != before.get('event_source')
                                     or action.get('signature') != before.get('signature')):
        return False
    return port.reconcile(action, before, returned)


def result_continuation(state, pending):
    """Choose one verified successor for an interrupted animation or Boss summary."""
    action = pending['action'].get('type')
    if action == 'battle_next':
        from .screen_battle import pending_boss_summary, verified_boss_items
        if pending_boss_summary(state, pending):
            return verified_boss_items
    elif action == 'advance_clear_screen':
        from .screen_settlement import pending_chest_animation, verified_chest_result
        if pending_chest_animation(state, pending):
            return verified_chest_result
    return None


def read_formation_continuation(port, app_root, directory, server, serial):
    """Recognize an existing run's verified map position, battle or pending action."""
    from .screen_formation import formation_continuation_context
    from .screen_joined_resume import _observed_acquisition, battle_join, recruit_count_change
    from .screen_run_store import existing_screen_context

    row = existing_screen_context(directory, server, serial)
    if row is None:
        return None
    state = row['state']
    pending = row['pending']
    action = pending['action'] if pending else state.get('last_action') or {}
    before = pending['before'] if pending else state.get('last_before') or {}
    last_page = state.get('last_after') or {}
    settled_map = not pending and last_page.get('handler') == 'map' and last_page.get('scene') == 'map'
    move = state.get('move_target')
    shop_exit = None
    paid_quote = None
    unpaid_quote = None
    result_match = None
    event_join_archive = None
    if settled_map:
        if (not state.get('map_anchor') or state.get('shop_balance_due') is not None
                or move is not None and (not isinstance(move, dict) or not _closed_encounter(port, move, action, before, last_page))):
            return None
    elif pending and action.get('type') == 'shop_buy_confirm':
        from .screen_shop import paid_receipt_matches
        from .screen_shop_resume import debited_shelf, pending_payment, read_closed_receipt

        paid_quote = pending_payment(state, pending)
        if not paid_quote:
            return None
    elif action.get('type') in ('shop_buy_confirm', 'shop_buy_close'):
        from .screen_shop import paid_receipt_matches
        previous_action = state.get('last_action') or {}
        previous_page = state.get('last_before') or {}
        paid_quote = previous_action.get('quote') or {}
        due = state.get('shop_balance_due') or {}
        if (action.get('quote') != paid_quote
                or due.get('before') != paid_quote.get('gold') or due.get('price') != paid_quote.get('price')
                or due.get('kind') != paid_quote.get('kind')
                or (due.get('kind') == 'relic' and due.get('catalog_id') != paid_quote.get('catalog_id'))):
            return None
        if previous_action.get('type') == 'shop_buy_confirm':
            if (previous_page.get('handler') != 'shop' or previous_page.get('shop_state') != 'confirmation'
                    or not paid_receipt_matches(last_page, paid_quote)
                    or (pending and not paid_receipt_matches(before, paid_quote))):
                return None
        elif (pending or previous_action.get('type') != 'shop_buy_close' or last_page.get('handler') != 'shop'
              or last_page.get('shop_state') != 'shop' or not paid_receipt_matches(previous_page, paid_quote)
              or not port.reconcile(action, previous_page, last_page)):
            return None
    elif not pending and action.get('type') == 'shop_buy_quote':
        from .screen_shop import saved_unpaid_relic_quote, unpaid_relic_quote_matches

        unpaid_quote = saved_unpaid_relic_quote(state)
        if unpaid_quote is None:
            return None
    elif not pending:
        if (action.get('type') != 'start_battle' or state.get('battle_started') is not True
                or before.get('handler') != 'battle' or before.get('scene') != 'team'
                or last_page.get('handler') != 'battle' or not port.reconcile(action, before, last_page)):
            return None
    elif action['type'] in ('battle_next', 'advance_clear_screen'):
        result_match = result_continuation(state, pending)
        if result_match is None:
            return None
    elif action['type'] == 'close_joined':
        if (state.get('last_action') == dict(type='event_select', event_id=1112, choice_id=11122)
                and action.get('unit_ids') == [104701]):
            from .screen_event_join_trace import read_event_join_followup

            _checkpoint(port)
            event_join_archive = read_event_join_followup(app_root, row, checkpoint=lambda: _checkpoint(port))
            if (not event_join_archive or event_join_archive.get('operation_id') != pending['id']
                    or any(event_join_archive.get(key) != row[key] for key in ('binding', 'run_id', 'revision'))):
                return None
        elif (not battle_join(state, pending) or state['move_target'].get('kind') not in ('normal', 'ex', 'boss')
              or not _observed_acquisition(state, pending)):
            return None
    elif action['type'] == 'shop_leave_confirm':
        from .screen_shop_area_transfer import selected_shop_exit
        shop_exit = selected_shop_exit(state, pending)
        if not shop_exit:
            return None
    elif action['type'] not in ('formation_tab', 'start_battle') or not formation_continuation_context(directory, server, serial):
        return None
    _checkpoint(port)
    previous = port.progress
    port.set_progress(dict(state, pending=pending, pending_action=action if pending else None))
    try:
        seen = port.observe(shop_quote_preview=True) if unpaid_quote else port.observe()
        _checkpoint(port)
        if (action.get('type') == 'start_battle' and seen.get('scene') == 'battle_defeat'
                and (seen.get('ordinary_retry_verified') is True or seen.get('revival_result') is not True)):
            # The ordinary defeat dialog does not identify the account or fight.
            raise BatchStopped('screen_old_run_resume_unknown')
        if settled_map:
            if not same_settled_map(state, seen, returned_from_encounter=move is not None):
                return None
        elif paid_quote:
            if action['type'] == 'shop_buy_close':
                if (seen.get('handler') != 'shop' or seen.get('scene') != 'shop' or seen.get('shop_state') != 'shop'
                        or not port.reconcile(action, before, seen)):
                    return None
            elif pending and seen.get('shop_state') == 'shop':
                if not debited_shelf(state, paid_quote, seen):
                    raise BatchStopped('screen_old_run_resume_unknown')
                receipt = read_closed_receipt(app_root, row, paid_quote, lambda: _checkpoint(port))
                if not receipt:
                    raise BatchStopped('screen_old_run_resume_unknown')
                seen = dict(seen, closed_shop_receipt=receipt)
            elif not paid_receipt_matches(seen, paid_quote):
                return None
        elif unpaid_quote:
            if not unpaid_relic_quote_matches(seen, unpaid_quote, preview_balance=True):
                return None
        elif shop_exit:
            origin = move['map']
            if (seen.get('handler') != 'map' or seen.get('scene') != 'map'
                    or seen.get('region') != origin['region'] + 1 or seen.get('gold') != shop_exit['exit_gold']
                    or (seen.get('map') or {}).get('actor_template') != origin.get('actor_template')):
                return None
        elif event_join_archive:
            from .screen_encounters import event_11122_followup

            second = port.observe()
            _checkpoint(port)
            followup = event_11122_followup(state, pending, seen, second)
            if not followup or followup['visible_unit_ids'] != event_join_archive['unit_ids']:
                return None
            return dict(binding=row['binding'], run_id=row['run_id'], revision=row['revision'],
                        operation_id=pending['id'], observed=second,
                        event_join_followup=dict(followup, binding=row['binding'], run_id=row['run_id'],
                                                 revision=row['revision']))
        elif result_match:
            if not result_match(before, seen):
                raise BatchStopped('screen_old_run_resume_unknown')
        elif action['type'] == 'close_joined':
            region = state.get('challenge_region')
            units = action['unit_ids']
            if (seen.get('handler') != 'map' or seen.get('scene') != 'map' or type(region) is not int
                    or seen.get('region') != region + int(len(units) == 2)
                    or not recruit_count_change(state, units, seen.get('unit_count'))):
                return None
        elif seen.get('handler') != 'battle':
            return None
        if action.get('type') == 'formation_tab':
            selected = seen.get('selected')
            if (seen.get('scene') != 'team' or seen.get('team_mode') != 'boss'
                    or seen.get('tab') != action['target_tab'] or not isinstance(selected, list)
                    or len(selected) > 5 or any(not isinstance(role, str) or not role.isdecimal() for role in selected)
                    or len(set(selected)) != len(selected)):
                return None
        if not settled_map and not paid_quote and not unpaid_quote and not port.reconcile(action, before, seen):
            return None
        return dict(binding=row['binding'], run_id=row['run_id'], revision=row['revision'],
                    operation_id=pending['id'] if pending else None, observed=seen)
    finally:
        port.set_progress(previous)


def read_account_id(port):
    """Use a new editable-profile OCR observation; leave the client on Adventure.

    An unidentified in-run screen is left untouched. In particular a cached ID
    supplied by configuration or a journal does not establish who is signed in.
    """
    _checkpoint(port)
    _install(port.tasker)
    offer_context = getattr(port, 'relic_offer_context', None)
    page = None
    if offer_context is not None:
        from .screen_relic_offer_navigation import visit_preview

        page = visit_preview(port, offer_context)
    page = _leave_opening_or_map(port, page or _page(port))
    if page == 'unknown':
        raise BatchStopped('screen_account_requires_logged_menu')
    if page in ('client_home', 'labyrinth_home'):
        _click(port, _HOME_BACK if page == 'labyrinth_home' else 'LabyClientHomeToAdventure')
        _wait(port, 'LabyClientAdventureObserved')
        page = 'adventure'
    if page == 'adventure':
        _click(port, 'LabyClientOpenMainMenuOnce')
        _wait(port, 'LabyClientMainMenuObserved')
        page = 'menu'
    if page == 'menu':
        _click(port, 'LabyClientOpenProfileOnce')
    receipt = observe_profile(port.tasker, stopped=port.stop)
    account = profile_player_id(receipt)
    if offer_context is not None and account != offer_context['binding']['account_id']:
        raise BatchStopped('screen_account_unverified')
    _click(port, 'LabyClientProfileBackOnce')
    _wait(port, 'LabyClientMainMenuObserved')
    _click(port, 'LabyClientMenuToAdventureOnce')
    _wait(port, 'LabyClientAdventureObserved')
    return account


def _restore_page(progress, pending):
    kind = pending['action']['type'] if pending else None
    prior = pending['before'] if pending else progress.get('last_after') or {}
    if pending is None and prior.get('scene') == 'relic_choice' and (progress.get('last_action') or {}).get('type') == 'confirm_move':
        from .screen_relic_offer_resume import offer_source

        if not offer_source(progress, pending):
            raise BatchStopped('screen_old_run_resume_unknown')
        return 'relic_offer'
    if kind == 'browse_guild':
        from .screen_guild_resume import validate_browse
        validate_browse(progress, pending)
        return 'guild_list'
    if kind == 'open_difficulty':
        from .screen_guild_resume import validate_open_difficulty

        validate_open_difficulty(progress, pending)
        return 'difficulty_list'
    if kind == 'confirm_departure':
        return 'paid_departure'
    if kind == 'close_ticket':
        return 'link_reward'
    if kind == 'close_event_gold':
        return 'event_reward'
    if (kind == 'inventory_roles_scroll' and progress.get('resume_map_inventory') is True
            and (progress.get('last_action') or {}).get('type') == 'inventory_roles_open'):
        return 'inventory_scan'
    if (kind == 'select_relic' and pending['action'].get('remaining') == 1
            and (progress.get('move_target') or {}).get('kind') == 'relic'):
        from .screen_relic_reward_recovery import selected_relic

        if not selected_relic(progress, pending):
            raise BatchStopped('screen_old_run_resume_unknown')
        return 'selected_relic_reward'
    if (kind == 'close_relic' and pending['action'].get('remaining') == 1
            and (progress.get('move_target') or {}).get('kind') == 'relic'):
        return 'last_relic'
    if kind == 'shop_leave_confirm':
        from .screen_area_transfer import visible_terminal_target
        from .screen_shop_area_transfer import selected_shop_exit

        if visible_terminal_target(progress.get('move_target'), 4, 'shop'):
            if not selected_shop_exit(progress, pending):
                raise BatchStopped('screen_old_run_resume_unknown')
            return 'terminal_shop_exit'
    if kind == 'opening_joined_close' and pending['action'].get('await_reward') == 'relic_or_map':
        from .screen_departure_resume import is_pending_grant

        if not is_pending_grant(progress, pending):
            raise BatchStopped('screen_old_run_resume_unknown')
        return 'opening_grant'
    if kind == 'close_joined':
        from .config import valid_guild_id
        from .screen_joined_resume import battle_join

        move = progress.get('move_target') or {}
        if move.get('kind') == 'event' and (move.get('encounter') or {}).get('scene') == 'event':
            if battle_join(progress, pending):
                return 'event_reward'
            if ((progress.get('last_action') or {}).get('type') == 'event_select'
                    and (progress.get('last_after') or {}).get('scene') == 'joined'):
                from .screen_event_recovery import direct_event_join

                if not direct_event_join(progress, pending):
                    raise BatchStopped('screen_old_run_resume_unknown')
                return 'event_reward'
        entry_tickets = progress.get('entry_tickets')
        admitted = (type(entry_tickets) is int and entry_tickets >= 1
                    and valid_guild_id(progress.get('actual_guild_id')))
        if (battle_join(progress, pending) and not progress.get('external_run')
                and (progress.get('departure_receipt') or admitted)):
            return 'joined_reward'
    if kind == 'move':
        receipt = progress.get('departure_receipt') or {}
        home_tickets = receipt.get('home_tickets') if isinstance(receipt, dict) else None
        if type(home_tickets) is int and home_tickets >= 0:
            return 'previous_move'
        if progress.get('opening_grant_receipt') and progress.get('area_transfer_receipt'):
            return 'move_after_area_transfer'
    if kind == 'open_adventure':
        return 'adventure'
    if progress.get('clear_seen') or kind == 'settle_clear':
        return 'labyrinth_home'
    if (prior.get('handler') in ('map', 'encounters', 'shop', 'battle', 'settlement')
            or prior.get('scene') == 'opening' or progress.get('actual_guild_id') or progress.get('move_target')
            or progress.get('shop_balance_due') or kind in ('select_guild', 'continue_labyrinth')):
        return 'active_run'
    if kind is not None:
        return 'labyrinth_home'
    return 'adventure'


def _grant_map_visible(seen):
    read_id = seen.get('opening_map_read_id')
    frame = seen.get('frame')
    return (seen.get('scene') == 'unknown' and seen.get('raw_scene') == 'map'
            and seen.get('opening_wait') == 'grant_map_stability' and seen.get('opening_map_visible') is True
            and type(read_id) is int and read_id > 0 and type(seen.get('region')) is int and seen['region'] == 1
            and type(seen.get('unit_count')) is int and seen['unit_count'] == 4
            and all(type(seen.get(key)) is int and seen[key] >= 0 for key in ('gold', 'relic_count'))
            and isinstance(frame, str) and len(frame) == 64 and all(c in '0123456789abcdef' for c in frame))


def _wait_for_resume(port, before, *, grant_home_checked=False):
    from . import screen_entry

    deadline = monotonic() + 30
    while monotonic() < deadline:
        _checkpoint(port)
        seen = port.observe()
        if screen_entry.reconcile({'type': 'continue_labyrinth'}, before, seen):
            return
        if grant_home_checked and _grant_map_visible(seen):
            # The player is back in the map. The owner still has to verify the
            # starting tile and later settle the outstanding character grant.
            return
        sleep(.25)
    raise BatchStopped('screen_old_run_resume_unknown')


def restore_after_identity(port, progress, pending, *, stopped_move=False):
    """After the owner's account check, navigate back to an existing game's evidence."""
    from . import screen_entry

    target = 'stopped_move' if stopped_move else _restore_page(progress, pending)
    if target == 'adventure':
        return
    port.set_progress(dict(progress, pending=pending, pending_action=pending['action'] if pending else None))
    _checkpoint(port)
    page = port.observe()
    if page.get('scene') == 'adventure':
        screen_entry.dispatch(port, {'type': 'open_labyrinth'}, page)
        _wait(port, 'LabyHomeObserved')
        page = port.observe()
    if page.get('scene') != 'labyrinth_home':
        raise BatchStopped('screen_old_run_resume_unknown')
    home_receipt = None
    if target == 'previous_move':
        from .screen_move_resume import validate_move_home

        if not validate_move_home(progress, pending, page):
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'restored_move_home': page}
    elif target == 'stopped_move':
        from .screen_move_resume import validate_stopped_move_home

        if not validate_stopped_move_home(progress, pending, page):
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'restored_move_home': page}
    elif target == 'move_after_area_transfer':
        from .screen_move_resume import validate_unissued_move_home

        if not validate_unissued_move_home(progress, pending, page):
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'restored_move_home': page}
    elif target == 'paid_departure':
        from .screen_departure_resume import validate_paid_home

        validate_paid_home(progress, pending, page)
        home_receipt = {'paid_departure_home': page}
    elif target == 'link_reward':
        from .screen_link_recovery import validate_link_home

        if validate_link_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'link_home': page}
    elif target == 'event_reward':
        from .screen_event_recovery import validate_event_home

        if validate_event_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'event_home': page}
    elif target == 'inventory_scan':
        from .screen_inventory_resume import validate_inventory_home

        if not validate_inventory_home(progress, pending, page):
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'inventory_home': page}
    elif target == 'selected_relic_reward':
        from .screen_relic_reward_recovery import validate_relic_reward_home

        if not validate_relic_reward_home(progress, pending, page):
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'relic_reward_home': page}
    elif target == 'last_relic':
        from .screen_area_transfer import validate_relic_home

        if validate_relic_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'relic_home': page}
    elif target == 'relic_offer':
        from .screen_area_transfer import validate_area_home

        if not validate_area_home(progress, page):
            raise BatchStopped('screen_old_run_resume_unknown')
    elif target == 'terminal_shop_exit':
        from .screen_shop_area_transfer import validate_shop_exit_home

        if validate_shop_exit_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'shop_exit_home': page}
    elif target == 'opening_grant':
        from .screen_departure_resume import validate_grant_home

        if validate_grant_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'grant_home': page}
    elif target == 'joined_reward':
        from .screen_joined_resume import validate_join_home

        if validate_join_home(progress, pending, page) is not True:
            raise BatchStopped('screen_old_run_resume_unknown')
        home_receipt = {'joined_home': page}
    elif target in ('guild_list', 'difficulty_list'):
        from .screen_guild_resume import validate_home, validate_list

        validate_home(progress, page)
        _checkpoint(port)
        screen_entry.dispatch(port, {'type': 'open_departure'}, page)
        deadline = monotonic() + 15
        while True:
            _checkpoint(port)
            guild = port.observe()
            if guild.get('scene') not in ('labyrinth_home', 'unknown') or monotonic() >= deadline:
                break
            sleep(.25)
        if target == 'difficulty_list' and guild.get('scene') == 'difficulty':
            current = progress['actual_difficulty']
            if (guild.get('handler') != 'entry' or not guild.get('frame')
                    or type(guild.get('guild_read_id')) is not int or guild['guild_read_id'] <= 0
                    or type(guild.get('selected_level')) is not int or guild['selected_level'] != current
                    or current not in (guild.get('levels') or []) or not (guild.get('controls') or {}).get('cancel')):
                raise BatchStopped('screen_old_run_resume_unknown')
            # The requested selector is already visible. The owner reads it again
            # through the normal open_difficulty acknowledgement.
            return
        validate_list(progress, guild)
        if target == 'guild_list':
            return {'home': page, 'guild': guild}
        _checkpoint(port)
        second = port.observe()
        validate_list(progress, second)
        ids = (guild.get('guild_read_id'), second.get('guild_read_id'))
        if (any(type(value) is not int or value <= 0 for value in ids) or ids[0] == ids[1]
                or guild['visible_guild_ids'] != second['visible_guild_ids']):
            raise BatchStopped('screen_old_run_resume_unknown')
        return {'difficulty_home': page, 'first_guild': guild, 'second_guild': second}
    if target == 'labyrinth_home' or page.get('run_active') is False:
        # An idle card is evidence for the owner's outstanding intent. Never
        # open a new game merely to look for the result of the previous one.
        return
    if page.get('run_active') is not True:
        raise BatchStopped('screen_old_run_resume_unknown')
    _checkpoint(port)
    screen_entry.dispatch(port, {'type': 'continue_labyrinth'}, page)
    if target == 'relic_offer':
        from .screen_relic_offer_navigation import wait_for_cards

        wait_for_cards(port, progress)
        return
    _wait_for_resume(port, page, grant_home_checked=target == 'opening_grant')
    return home_receipt
