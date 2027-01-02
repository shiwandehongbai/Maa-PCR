"""Historical checkpoint replay helpers. Excluded from player builds."""
from dataclasses import replace

from .. import ocr_texts
from .event_context import _amount, _CHAIN_EVENTS, base_forecast, bind_event
from .event_outcomes import PRINCIPAL


_SLOT_SEQUENCE = (13161, 23161, 33161)


def _reward_signature(amount):
    return [ocr_texts.plain('labyrinth.obtained_title'),
            f"{ocr_texts.text('labyrinth.item.alpha_coin')}×{amount}"]


def _screen_key(progress):
    from .screen_move_resume import _digest
    move = progress.get('move_target') or {}
    source = move.get('map') or {}
    entry = move.get('encounter') or {}
    run = progress.get('decision_run_id')
    if (move.get('kind') != 'event' or entry.get('kind') != 'event' or entry.get('scene') != 'event'
            or not _digest(entry.get('frame')) or not _digest(source.get('frame_sha256'))
            or type(run) is not int or run <= 0 or type(move.get('target')) is not int
            or type(source.get('gold')) is not int or not 0 <= source['gold'] <= 9_999_999
            or type(source.get('region')) is not int or source['region'] != progress.get('region')):
        return None
    return [run, source['region'], move['target'], source['frame_sha256'], entry['frame'], source['gold'],
            progress.get('actual_guild_id'), move.get('event_origin_id')]


def _source_reads(saved, before):
    """No extra capture. Require two separate map tasks at the same departure point."""
    from .screen_map_registration import same_position
    from .screen_move_resume import _digest
    previous = saved.get('last_after') or {}
    old, new = previous.get('map') or {}, before.get('map') or {}
    reads = [previous.get('map_read_id'), before.get('map_read_id')]
    if (not all(type(i) is int and i > 0 for i in reads) or reads[0] == reads[1]
            or any(page.get('scene') != 'map' or page.get('handler') != 'map'
                   or not _digest(page.get('frame')) or page['frame'] != graph.get('frame_sha256')
                   or type(page.get('gold')) is not int or page['gold'] != graph.get('gold')
                   for page, graph in ((previous, old), (before, new)))
            or old.get('gold') != new.get('gold') or old.get('region') != new.get('region')
            or not same_position(old, new)):
        return None
    return reads


def departure_balance(progress, event_id):
    """Two independent same-node wallet readings, before accepting any reward."""
    move = progress.get('move_target') or {}
    reads = move.get('event_wallet_reads')
    if (not _screen_key(progress) or type(event_id) is not int or move.get('event_origin_id') != event_id
            or not isinstance(reads, list) or len(reads) != 2
            or not all(type(n) is int and n > 0 for n in reads) or reads[0] == reads[1]
            or progress.get('shop_balance_due') or progress.get('pending') or progress.get('pending_action')):
        return None
    gold = move['map']['gold']
    return gold if progress.get('gold') == gold else None


def _chain_rows(state):
    from .screen_move_resume import _digest
    move = state.get('move_target') or {}
    proof = move.get('slot_receipts')
    if not isinstance(proof, dict) or not proof.get('key') or proof['key'] != _screen_key(state):
        return None
    rows = proof.get('rows')
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(_SLOT_SEQUENCE):
        return None
    for index, row in enumerate(rows):
        if (not isinstance(row, dict) or row.get('choice') != _SLOT_SEQUENCE[index]
                or not _digest(row.get('offer')) or not _digest(row.get('reward'))
                or type(row.get('amount')) is not int or not 0 < row['amount'] <= 9_999_999):
            return None
    return rows


def track_screen_funds(saved, action, before, after, updated):
    """Called only after the existing screen runner has reconciled its pending input."""
    from .screen_event_choice import _alpha_coin_amount
    from .screen_move_resume import _digest
    move = updated['move_target']
    if action['type'] in ('move', 'confirm_move'):
        if action['type'] == 'move':
            reads = _source_reads(saved, before)
            if reads:
                move = dict(move, event_wallet_reads=reads)
        if after.get('scene') == 'event' and type(after.get('event_id')) is int:
            move = dict(move, event_origin_id=after['event_id'])
        updated['move_target'] = move
        return
    if action['type'] != 'close_event_result':
        return
    source = action.get('event_source') or {}
    uid = source.get('choice_id')
    if uid not in _SLOT_SEQUENCE:
        return
    key = _screen_key(updated)
    offer = saved.get('last_before') or {}
    prior = saved.get('last_after') or {}
    amount = _alpha_coin_amount(before.get('items'))
    index = _SLOT_SEQUENCE.index(uid)
    rows = _chain_rows(saved) if index else []
    signature = _reward_signature(amount)
    if (not key or move.get('event_origin_id') != 1316 or rows is None or len(rows) != index or amount is None
            or source != dict(type='event_select', event_id=uid // 10, choice_id=uid)
            or source != saved.get('last_action') or source not in offer.get('candidate_actions', ())
            or offer.get('scene') != 'event' or offer.get('event_id') != uid // 10
            or not _digest(offer.get('frame')) or not _digest(before.get('frame')) or not _digest(prior.get('frame'))
            or any(page.get('scene') != 'event_obtained' or page.get('event_source') != source
                   or page.get('signature') != signature or page.get('items') != before['items']
                   for page in (prior, before))
            or action.get('signature') != signature or action not in before.get('candidate_actions', ())
            or not (after.get('scene') == 'map' or (after.get('scene') == 'event'
                    and index < 2 and after.get('event_id') == _SLOT_SEQUENCE[index + 1] // 10))):
        return
    row = dict(choice=uid, amount=amount, offer=offer['frame'], reward=before['frame'])
    updated['move_target'] = dict(move, slot_receipts=dict(key=key, rows=[*rows, row]))


def screen_floor(before, progress):
    """Use the old wallet minus stakes, only after the correct reward closed."""
    stage = {2316: 1, 3316: 2}.get(before.get('event_id'))
    if not stage or progress.get('shop_balance_due'):
        return None
    rows = _chain_rows(progress)
    gold = departure_balance(progress, 1316)
    if gold is None or not rows or len(rows) != stage:
        return None
    from .screen_event_choice import _alpha_coin_amount
    from .screen_move_resume import _digest
    last = progress.get('last_action') or {}
    award = progress.get('last_before') or {}
    arrived = progress.get('last_after') or {}
    uid = rows[-1]['choice']
    source = dict(type='event_select', event_id=uid // 10, choice_id=uid)
    signature = _reward_signature(rows[-1]['amount'])
    if (last.get('type') != 'close_event_result' or last.get('event_source') != source
            or last.get('signature') != signature or last not in award.get('candidate_actions', ())
            or award.get('event_source') != source or award.get('signature') != signature
            or award.get('frame') != rows[-1]['reward'] or award.get('scene') != 'event_obtained'
            or _alpha_coin_amount(award.get('items')) != rows[-1]['amount']
            or arrived.get('scene') != 'event' or arrived.get('event_id') != before['event_id']
            or not _digest(arrived.get('frame')) or not _digest(before.get('frame'))):
        return None
    remaining = gold - sum(PRINCIPAL.get(row['choice'], 0) for row in rows)
    return remaining if remaining >= 0 else None


def slot_return_matches(state, uid, amount, gold):
    """Only exact observed awards enter the reconciliation, never the planning floor."""
    rows = _chain_rows(state)
    if not rows or type(gold) is not int:
        return False
    if amount is None:
        # Stopping the chain pays nothing and spends nothing.
        if (len(rows), uid) not in ((1, 23162), (2, 33162)):
            return False
    elif rows[-1]['choice'] != uid or rows[-1]['amount'] != amount:
        return False
    before = state['move_target']['map']['gold']
    return gold == before + sum(row['amount'] - PRINCIPAL.get(row['choice'], 0) for row in rows)


def slot_exit_verified(state, observation):
    """A geometrically correct landing cannot replace a missing paid-event receipt."""
    from .screen_event_choice import _alpha_coin_amount
    action = state.get('last_action') or {}
    origin = state.get('move_target') or {}
    if action.get('type') == 'close_event_result':
        source = action.get('event_source') or {}
        uid = source.get('choice_id')
        if uid not in (23161, 33161) and not (uid == 13161 and 'slot_receipts' in origin):
            return True
        award = state.get('last_before') or {}
        amount = _alpha_coin_amount(award.get('items'))
        if (amount is None or source != dict(type='event_select', event_id=uid // 10, choice_id=uid)
                or award.get('event_source') != source or award.get('scene') != 'event_obtained'
                or award.get('signature') != _reward_signature(amount)
                or action.get('signature') != award.get('signature') or action not in award.get('candidate_actions', ())):
            return False
    elif (action.get('type') == 'event_select' and action.get('choice_id') in (23162, 33162)
          and 'slot_receipts' in origin):
        uid, amount = action['choice_id'], None
        if action.get('event_id') != uid // 10:
            return False
    else:
        return True
    returned = state.get('last_after') or {}
    gold = observation.get('gold')
    if returned.get('scene') == 'map' and returned.get('gold') != gold:
        return False
    return ((observation.get('map') or {}).get('gold', gold) == gold
            and slot_return_matches(state, uid, amount, gold))


def screen_balance(before, progress):
    if (progress.get('shop_balance_due') or before.get('event_id') in _CHAIN_EVENTS
            or progress.get('pending') or progress.get('pending_action')):
        return None
    # Screen mode carries the latest observed amount. Once a move is recorded,
    # require this event's origin map rather than a leftover from an older map.
    move = progress.get('move_target')
    if move:
        gold = departure_balance(progress, before.get('event_id'))
        return gold if before.get('gold', gold) == gold else None
    if progress.get('decision_run_id') or progress.get('last_action'):
        return None  # An interrupted run without its map origin has no current wallet.
    return _amount(before.get('gold', progress.get('gold')))


def screen_budget(before, progress):
    exact = screen_balance(before, progress)
    return exact if exact is not None else screen_floor(before, progress)


def screen_forecast(settings, before, progress, owned):
    """Screen mode knows this encounter, not a full route or future shops."""
    source = (progress.get('move_target') or {}).get('map') or {}
    area = before.get('region', source.get('region', progress.get('region')))
    guild_id = before.get('actual_guild_id', progress.get('actual_guild_id'))
    forecast = base_forecast(settings, area, guild_id, owned)
    state = dict(forecast.state)
    gold = screen_balance(before, progress)
    if gold is not None:
        state.update(gold=gold, gold_verified=True)
    for key, count, ids in (('units', 'unit_count', 'owned_unit_ids'), ('relics', 'relic_count', 'owned_relic_ids')):
        observed = before.get(count, source.get(count))
        full = before.get(ids, progress.get(ids))
        if type(observed) is int and 0 <= observed <= 999:
            state[key] = observed
        elif isinstance(full, list) and all(type(n) is int and n > 0 for n in full):
            state[key] = len(full)
    state['inventory_verified'] = 'units' in state and 'relics' in state
    state['owned_relic_ids'] = tuple(before.get('owned_relic_ids', progress.get('owned_relic_ids',
                                              progress.get('known_relic_ids', ()))) or ())
    difficulty = before.get('actual_difficulty', progress.get('actual_difficulty'))
    if type(difficulty) is int and 1 <= difficulty <= 5:
        forecast = replace(forecast, difficulty=difficulty)
    forecast = bind_event(replace(forecast, state=state, battle=dict(unavailable_reason='model_unavailable')),
                          before['event_id'])
    if gold is None:
        floor = screen_budget(before, progress)
        if floor is not None:
            forecast = replace(forecast, state=dict(forecast.state, event_gold_floor=floor))
    return forecast


def screen_held(before, progress):
    """Partial observations can exclude a duplicate, never prove a full party."""
    return (set(progress.get('owned_unit_ids') or ()) | set(progress.get('known_unit_ids') or ())
            | set(before.get('awaiting_join_ids') or ()))


def screen_role_forecast(settings, before, progress, owned):
    # A partial visual map cannot establish a suffix or turn a pre-move
    # amount into the post-reward wallet.
    from dataclasses import replace
    from .event_context import base_forecast
    source = (progress.get('move_target') or {}).get('map') or {}
    area = before.get('region', source.get('region', progress.get('region')))
    guild = before.get('actual_guild_id', progress.get('actual_guild_id'))
    forecast = base_forecast(settings, area, guild, owned or ())
    difficulty = before.get('actual_difficulty', progress.get('actual_difficulty'))
    if type(difficulty) is int and 1 <= difficulty <= 5:
        forecast = replace(forecast, difficulty=difficulty)
    return forecast


def screen_roster(optimizer, before, progress, *, keys=None):
    """Include pending choices in planning only, never write them into inventory."""
    from .character_recognition import canonical_id, game_unit_id
    owned = progress.get('owned_unit_ids')
    if (not isinstance(owned, list)
            or not set(progress.get('known_unit_ids') or ()).issubset(owned)):
        return None
    if keys is None:
        keys = {game_unit_id(key): key for key in optimizer.profiles if canonical_id(key) == key}
    ids = [*owned, *before.get('awaiting_join_ids', ()), *before.get('free_selected_unit_ids', ())]
    if any(type(uid) is not int or uid not in keys for uid in ids) or len(set(ids)) != len(ids):
        return None
    return tuple(keys[uid] for uid in ids)
