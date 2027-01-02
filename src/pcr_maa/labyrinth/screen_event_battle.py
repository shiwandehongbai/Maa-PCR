"""Tie delayed event currency to the selected card and its observed outcome."""
from .. import ocr_texts
from .events import BATTLES, ROLE_OPTIONS
from .screen_move_resume import _digest


def _binding(move):
    origin = move.get('map') or {}
    encounter = move.get('encounter') or {}
    if (move.get('kind') != 'event' or encounter.get('kind') != 'event' or encounter.get('scene') != 'event'
            or not _digest(origin.get('frame_sha256')) or not _digest(encounter.get('frame'))
            or type(move.get('target')) is not int or type(origin.get('region')) is not int):
        return None
    return dict(origin_frame=origin['frame_sha256'], encounter_frame=encounter['frame'],
                target=move['target'], region=origin['region'])


def track_event_battle(saved, action, before, after, updated):
    """Called only after the owner has reconciled the corresponding game action."""
    move = updated.get('move_target') or {}
    binding = _binding(move)
    if not binding:
        return
    kind = action.get('type')
    if kind == 'event_select':
        from .screen_event_gold import arena_offer
        offer = arena_offer(before, action)
        if offer:
            selected = next(control for control in before['controls'] if control['choice_id'] == action['choice_id'])
            evidence = dict(offer, **binding, offer_description=selected['arena_ocr']['description'])
        else:
            evidence = _direct_offer(move, before, action, after)
        if not evidence:
            if 'event_battle' in move:
                updated['move_target'] = {key: value for key, value in move.items() if key != 'event_battle'}
            return
    else:
        evidence = dict(move.get('event_battle') or {})
        if not evidence or any(evidence.get(key) != value for key, value in binding.items()):
            return
        if evidence.get('event_kind') == 'direct_recruit':
            return
        if (kind == 'enter_challenge' and before.get('scene') == evidence['challenge_kind']
                and action.get('challenge_kind') == before['scene'] and before.get('can_challenge') is True
                and after.get('scene') == 'team' and after.get('team_mode') == 'battle'):
            evidence['challenge_frame'] = before['frame']
        elif (kind == 'start_battle' and _digest(evidence.get('challenge_frame')) and before.get('scene') == 'team'
              and before.get('team_mode') == 'battle' and after.get('scene') in ('battle', 'battle_victory')):
            evidence['start_frame'] = before['frame']
        elif (kind == 'battle_next' and _digest(evidence.get('start_frame'))
              and action.get('stage') == before.get('battle_result_stage') == 'win'
              and before.get('scene') == 'battle_victory' and before.get('can_advance') is True):
            evidence['win_frame'] = before['frame']
        elif (kind == 'select_unit' and _digest(evidence.get('win_frame')) and after.get('scene') == 'joined'
              and action.get('unit_id') in after.get('added_unit_ids', ())):
            if type(after.get('gold')) is int and after['gold'] >= 0:
                evidence.update(gold_before_bonus=after['gold'], gold_before_bonus_frame=after['frame'])
        else:
            return
    updated['move_target'] = dict(move, event_battle=evidence)


def _direct_offer(move, before, action, after):
    from .screen_event_gold import direct_event_offer

    if after.get('handler') != 'encounters' or after.get('scene') != 'joined' or not _digest(after.get('frame')):
        return None
    units = after.get('added_unit_ids')
    if not _roster(units):
        return None
    offer = direct_event_offer(before, action)
    if not offer:
        return None
    result = dict(offer, **_binding(move), event_kind='direct_recruit', joined_frame=after['frame'], unit_ids=list(units))
    origin = move['map']
    if type(after.get('gold')) is int and after['gold'] >= 0:
        result.update(gold_before_bonus=after['gold'], gold_before_bonus_frame=after['frame'])
    elif type(origin.get('gold')) is int and origin['gold'] >= 0:
        # A free imprint card sends the player directly to the join popup.
        result.update(gold_before_bonus=origin['gold'], gold_before_bonus_frame=origin['frame_sha256'])
    return result


def _roster(ids):
    return (isinstance(ids, list) and 1 <= len(ids) <= 3
            and all(type(uid) is int and uid > 0 for uid in ids) and len(set(ids)) == len(ids))


def _recruits_for_card(ids, choice_id):
    from .roles import load_optimizer
    if choice_id not in ROLE_OPTIONS or not _roster(ids):
        return False
    profiles = load_optimizer().profiles
    for uid in ids:
        profile = profiles.get(str(uid))
        if profile is None and uid % 100 == 1:
            profile = profiles.get(str(uid // 100))
        if profile is None or profile.data.get('roleClass') != ROLE_OPTIONS[choice_id]:
            return False
    return True


def event_bonus_source(progress):
    move = progress.get('move_target') or {}
    evidence = move.get('event_battle') or {}
    binding = _binding(move)
    if (not evidence or not binding or any(evidence.get(k) != v for k, v in binding.items())
            or not _digest(evidence.get('offer_frame')) or progress.get('shop_balance_due') is not None):
        return None
    event_id, choice_id = evidence.get('event_id'), evidence.get('choice_id')
    if type(choice_id) is not int or type(event_id) is not int or choice_id // 10 != event_id:
        return None
    selection = dict(type='event_select', event_id=event_id, choice_id=choice_id)
    if evidence.get('event_kind') == 'direct_recruit':
        from .screen_event_gold import direct_quote_matches
        if (progress.get('battle_started') is True or not _digest(evidence.get('joined_frame'))
                or not direct_quote_matches(evidence) or not _recruits_for_card(evidence.get('unit_ids'), choice_id)):
            return None
        return selection
    if (not all(_digest(evidence.get(key)) for key in ('challenge_frame', 'start_frame', 'win_frame'))
            or progress.get('battle_started') is not True
            or progress.get('challenge_region') != binding['region']
            or evidence.get('challenge_kind') != progress.get('challenge_kind')):
        return None
    battle = BATTLES.get(choice_id)
    from .screen_event_gold import _parse_card
    description = evidence.get('offer_description')
    if (not battle
            or evidence['challenge_kind'] != ('normal_challenge' if battle[0] else 'ex_challenge')
            or not isinstance(description, str) or type(evidence.get('amount')) is not int
            or _parse_card(description) != (evidence['amount'], evidence['challenge_kind'])):
        return None
    return selection


def verified_direct_join(progress, pending):
    from .screen_event_recovery import direct_event_join

    units = direct_event_join(progress, pending)
    evidence = (progress.get('move_target') or {}).get('event_battle') or {}
    if (not units or evidence.get('event_kind') != 'direct_recruit' or evidence.get('unit_ids') != units
            or event_bonus_source(progress) != progress.get('last_action')
            or evidence.get('joined_frame') not in {
                progress['last_after'].get('frame'), pending['before'].get('frame')}):
        return None
    return units


def requires_event_bonus(progress, pending):
    """A known bonus keeps an unobserved reward from being settled on the bare map."""
    if not pending or (pending.get('action') or {}).get('type') != 'close_joined':
        return False
    move = progress.get('move_target') or {}
    if not _binding(move):
        return False
    if event_bonus_source(progress):
        return True
    if progress.get('battle_started') is True and progress.get('challenge_kind') in ('normal_challenge','ex_challenge'):
        return True
    from .screen_event_recovery import direct_event_join
    choice = (progress.get('last_action') or {}).get('choice_id')
    return type(choice) is int and choice in ROLE_OPTIONS and bool(direct_event_join(progress, pending))


def matches_bonus(progress, reading):
    if not event_bonus_source(progress) or not isinstance(reading, dict):
        return False
    items = reading.get('items')
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        return False
    evidence = progress['move_target']['event_battle']
    gold = reading.get('gold')
    before = evidence.get('gold_before_bonus')
    return (items[0].get('name') == ocr_texts.text('labyrinth.item.alpha_coin') and type(items[0].get('quantity')) is int
            and items[0]['quantity'] == evidence['amount'] and type(gold) is int and gold >= evidence['amount']
            and (before is None or type(before) is int and _digest(evidence.get('gold_before_bonus_frame'))
                 and before + evidence['amount'] == gold))
