"""Read, select and confirm the random imprint cards for a screen-only run."""
from .. import ocr_texts
from . import links
from .batch import BatchStopped
from .roles import load_optimizer


SCENES = frozenset({'link_reward', 'item_reward'})
# CN 202611131613, labyrinth_summon_unit.item_id by exact item name.
_FIRE = ocr_texts.text('labyrinth.element.fire')
_WATER = ocr_texts.text('labyrinth.element.water')
_WIND = ocr_texts.text('labyrinth.element.wind')
_LIGHT = ocr_texts.text('labyrinth.element.light')
_DARK = ocr_texts.text('labyrinth.element.dark')
_TICKETS = {_FIRE: 31100000, _WATER: 31200000, _WIND: 31300000, _LIGHT: 31400000, _DARK: 31500000}
_ATTRIBUTES = {_FIRE: 'FIRE', _WATER: 'WATER', _WIND: 'WIND', _LIGHT: 'LIGHT', _DARK: 'DARK'}
_FOLLOWING = frozenset({
    'map', 'unit_choice', 'free_role_reward', 'relic_choice',
    'event', 'chest', 'area_transition',
})


def _reader(port):
    reader = getattr(port, '_screen_link_reader', None)
    if reader is None:
        if not port.tasker.resource.override_pipeline({**links.link_pipeline(), **links.result_pipeline()}):
            raise BatchStopped('link_runtime_unavailable')
        reader = links.MaaLinkReward(port.tasker, None)
        port._screen_link_reader = reader
    return reader


def _read_cards(port):
    return links.link_offers(_reader(port)._run('LabyLinkObserved'))


def _actions(offers):
    return [dict(type='select_ticket', choice_num=offer.slot + 1, element=offer.element,
                 ticket_id=_TICKETS[offer.element], count=offer.quantity, remaining=offer.remaining)
            for offer in offers]


def _matches_close(action, before):
    return (action.get('type') == 'close_ticket' and before.get('scene') == 'link_obtained'
            and before.get('candidate_actions') == [action] and bool(before.get('frame'))
            and type(action.get('count')) is int and action['count'] > 0
            and type(action.get('remaining')) is int and action['remaining'] > 0
            and action.get('element') in _TICKETS and before.get('element') == action['element']
            and before.get('quantity') == action['count']
            and before.get('ticket_id') == action.get('ticket_id') == _TICKETS[action['element']])


def pending_close(progress):
    pending = progress.get('pending') or {}
    action = pending.get('action') or {}
    return action if _matches_close(action, pending.get('before') or {}) else None


def _result_source(progress):
    pending = progress.get('pending')
    if pending:
        action = pending['action']
        if action.get('type') == 'close_ticket':
            if pending_close(progress) is None:
                raise BatchStopped('link_result_source_unknown')
            return action
        return action if action.get('type') == 'select_ticket' else None
    action = progress.get('last_action') or {}
    if action.get('type') == 'select_ticket' and (progress.get('last_after') or {}).get('scene') == 'link_obtained':
        return action
    return None


def observe(port, scene):
    if scene.kind == 'link_reward':
        offers = _read_cards(port)
        port._screen_link_offers = offers
        actions = _actions(offers)
        choices = [dict(choice_num=a['choice_num'], ticket_id=a['ticket_id'], count=a['count']) for a in actions]
        return dict(scene='ticket_choice', remaining=offers[0].remaining, choices=choices, candidate_actions=actions)
    if scene.kind != 'item_reward':
        return None
    source = _result_source(port.progress)
    if source is None:
        return None
    reader = _reader(port)
    with links.obtained_guard(port.tasker, source['element'], quantity=source['count']):
        receipt = reader._run('LabyLinkObtainedObserved')
        obtained = links.link_obtained(receipt, source['element'], quantity=source['count'])
    return dict(scene='link_obtained', element=obtained['element'], quantity=obtained['quantity'],
                ticket_id=_TICKETS[obtained['element']], candidate_actions=[dict(source, type='close_ticket')])


def choose(port, before, progress, decision):
    if before['scene'] == 'link_obtained':
        return before['candidate_actions'][0]
    if before['scene'] != 'ticket_choice':
        return None
    actions = before['candidate_actions']
    reply = port.suggest(decision, 'ticket_choice', {'choices': before['choices']}, before, progress)
    if reply is not None:
        if reply.get('action') == 'select' and type(reply.get('choice_num')) is int:
            return next((a for a in actions if a['choice_num'] == reply['choice_num']), None)
        if reply.get('action') != 'noop':
            return None
    offers = port._screen_link_offers
    if _actions(offers) != actions:
        return None
    return actions[links.preferred_choice(offers).slot]


def dispatch(port, action, before):
    if action not in before.get('candidate_actions', ()):
        raise BatchStopped('link_input_unknown')
    reader = _reader(port)
    if before['scene'] == 'ticket_choice' and action['type'] == 'select_ticket':
        offers = _read_cards(port)
        if _actions(offers) != before['candidate_actions']:
            raise BatchStopped('link_offers_changed')
        with links.selection_guard(port.tasker, offers, action['choice_num'] - 1):
            return reader._run('LabyLinkSelectOnce', input=True)
    if before['scene'] == 'link_obtained' and action['type'] == 'close_ticket':
        with links.obtained_guard(port.tasker, action['element'], quantity=action['count']):
            return reader._run('LabyLinkObtainedCloseOnce', input=True)
    raise BatchStopped('link_input_unknown')


def _same_element(unit_id, element):
    if type(unit_id) is not int or unit_id <= 0:
        return False
    profiles = load_optimizer().profiles
    profile = profiles.get(str(unit_id))
    if profile is None and unit_id % 100 == 1:
        profile = profiles.get(str(unit_id // 100))
    return profile is not None and profile.data.get('attribute') == _ATTRIBUTES[element]


def _add_joined_page(grant, after):
    members = after.get('added_unit_ids')
    if (type(members) is not list or not 1 <= len(members) <= 3
            or not all(_same_element(uid, grant['element']) for uid in members)):
        return False
    all_units = [*grant['unit_ids'], *members]
    if len(all_units) > grant['count'] or len(set(all_units)) != len(all_units):
        return False
    after['link_grant'] = dict(grant, unit_ids=all_units)
    return True


def reconcile_joined_close(action, before, after):
    grant = before.get('link_grant') or {}
    previous = grant.get('unit_ids')
    members = before.get('added_unit_ids')
    if (action.get('type') != 'close_joined' or before.get('scene') != 'joined'
            or action not in before.get('candidate_actions', ()) or not members or members != action.get('unit_ids')
            or grant.get('element') not in _TICKETS or grant.get('ticket_id') != _TICKETS[grant['element']]
            or not grant.get('source_frame') or type(grant.get('count')) is not int
            or type(grant.get('remaining')) is not int or grant['remaining'] < 1
            or type(previous) is not list or not 1 <= len(previous) <= grant['count']
            or previous[-len(members):] != members
            or not all(_same_element(uid, grant['element']) for uid in previous)
            or len(set(previous)) != len(previous)):
        return False
    if after.get('scene') == 'joined':
        return _add_joined_page(grant, after)
    if len(previous) != grant['count']:
        return False
    if grant['remaining'] > 1:
        return after.get('scene') == 'ticket_choice' and after.get('remaining') == grant['remaining'] - 1
    return after.get('scene') in _FOLLOWING


def reconcile(action, before, after):
    if action not in before.get('candidate_actions', ()):
        return False
    if action['type'] == 'select_ticket' and before['scene'] == 'ticket_choice':
        return (after.get('scene') == 'link_obtained' and after.get('ticket_id') == action['ticket_id']
                and after.get('element') == action['element'] and after.get('quantity') == action['count'])
    if _matches_close(action, before) and after.get('scene') == 'joined':
        grant = dict(ticket_id=action['ticket_id'], element=action['element'], count=action['count'],
                     remaining=action['remaining'], source_frame=before['frame'], unit_ids=[])
        return _add_joined_page(grant, after)
    return False
