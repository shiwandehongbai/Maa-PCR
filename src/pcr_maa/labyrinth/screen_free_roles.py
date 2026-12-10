"""Screen-only ordinary self-pick tickets. Each action sends at most one input."""
from .batch import BatchStopped
from .character_recognition import canonical_id, game_unit_id
from .roles import configured_optimizer


SCENES = frozenset({'free_role_reward'})
_TOGGLE = 'free_role_toggle'
_SCROLL = 'free_role_scroll'
_INVITE = 'free_role_invite'


def _thumb(value):
    if not isinstance(value, dict) or value.get('can_scroll') is not True or value.get('visible') is not True:
        return None
    position = value.get('position')
    return position if type(position) in (int, float) and 0 <= position <= 1 else None


def observe(port, scene):
    if scene.kind not in SCENES:
        return None
    reading, _ = port.characters.run('Read', {'mode': 'read', 'page': 'opening'})
    count, required = reading.get('count'), reading.get('required_count')
    if (reading.get('stable') is not True or type(count) is not int or type(required) is not int
            or not 0 <= count <= required <= 3 or required < 1):
        return None
    roles = {}
    marked = []
    for card in reading['cards']:
        if card.get('trusted') is not True:
            if card.get('selected'):
                return None
            continue
        try:
            role = canonical_id(card.get('character_id'))
            uid = game_unit_id(role)
        except BatchStopped:
            return None
        if str(uid) in roles:
            return None
        roles[str(uid)] = role
        if card.get('selected'):
            marked.append(uid)
    marked.sort()
    if len(marked) > count:
        return None
    view = dict(scene=scene.kind, count=count, required_count=required, filter=reading.get('filter'),
                visible_unit_ids=list(map(int, roles)), visible_role_keys=roles, visible_selected_ids=marked,
                thumb=_thumb(reading.get('scrollbar')), party_count=reading.get('party_count'),
                all_cards_identified=len(roles) == len(reading['cards']))
    if len(marked) == count:
        view['free_selected_unit_ids'] = marked
        view['free_selected_roles'] = [roles[str(uid)] for uid in marked]
    else:
        # Identities just scrolled out of view must come from a reconciled observation
        # of this same picker, at the same position and with the same visible contents.
        prior = (port.progress or {}).get('last_after') or {}
        if all(prior.get(key) == view[key] for key in
               ('scene', 'count', 'required_count', 'filter', 'visible_role_keys', 'visible_selected_ids', 'thumb')):
            trusted_roles = prior.get('free_selected_roles', ())
            trusted = [game_unit_id(role) for role in trusted_roles]
            if (len(set(trusted)) == count and set(marked) <= set(trusted)
                    and all(roles[str(uid)] in trusted_roles for uid in marked)):
                view['free_selected_unit_ids'] = trusted
                view['free_selected_roles'] = list(trusted_roles)
    return view


def _actions(view, owned):
    selected = view.get('free_selected_unit_ids')
    if view.get('scene') not in SCENES or selected is None or len(set(selected)) != view['count']:
        return []
    if view['count'] == view['required_count']:
        return [dict(type=_INVITE, unit_ids=selected)]
    eligible = [uid for uid in view['visible_unit_ids'] if uid not in selected and uid not in owned]
    result = [dict(type=_TOGGLE, unit_id=uid) for uid in eligible]
    if view.get('thumb') is not None and view['thumb'] < .98:
        result.append(dict(type=_SCROLL))
    return result


def choose(port, before, progress, decision):
    # A ticket number and the complete server-side candidate list aren't visible on this page.
    # The existing local choice rule ranks the observed, selectable characters.
    actions = _actions(before, (progress or {}).get('owned_unit_ids') or ())
    if not actions or actions[0]['type'] == _INVITE:
        return actions[0] if actions else None
    optimizer = configured_optimizer(getattr(port.settings, 'strategy', None))
    picks = []
    for action in actions:
        if action['type'] == _TOGGLE:
            profile = optimizer.profiles.get(before['visible_role_keys'][str(action['unit_id'])])
            if profile is not None and profile.rating is not None:
                picks.append((profile.rating, action))
    if picks:
        return max(picks, key=lambda pair: pair[0])[1]
    return next((action for action in actions if action['type'] == _SCROLL), None)


def dispatch(port, action, before):
    if action not in _actions(before, (port.progress or {}).get('owned_unit_ids') or ()):
        raise BatchStopped('free_role_action_unbound')
    selected = sorted(before['free_selected_roles'])
    if action['type'] == _TOGGLE:
        suffix, params = 'ToggleOnce', dict(mode='toggle', event_free=True,
                                            role_id=before['visible_role_keys'][str(action['unit_id'])],
                                            expected_selected=selected)
    elif action['type'] == _INVITE:
        suffix, params = 'InviteOnce', dict(mode='invite', expected_selected=selected,
                                            required_count=before['required_count'])
    else:
        suffix, params = 'ScrollOnce', dict(mode='scroll', direction='down')
    _, receipt = port.characters.run(suffix, dict(params, page='opening'), input=True)
    return receipt


def reconcile(action, before, after):
    selected = before.get('free_selected_unit_ids')
    if before.get('scene') not in SCENES or not isinstance(selected, list):
        return False
    if action not in _actions(before, ()):
        return False
    kind = action['type']
    if kind == _INVITE:
        if after.get('scene') == 'joined':
            joined = after.get('added_unit_ids')
            return isinstance(joined, list) and set(selected) <= set(joined)
        # Successive imprint tickets can show another empty picker before a combined
        # JOINED dialog. The owned-party counter is independent of portrait
        # recognition: an applied invitation always advances it by the invited count.
        party_before = before.get('party_count')
        party_after = after.get('party_count')
        if (after.get('scene') in SCENES and after.get('count') == 0
                and type(party_before) is int and type(party_after) is int
                and party_after == party_before + len(selected)
                and set(selected).isdisjoint(after.get('visible_unit_ids', ()))):
            return True
        # Otherwise require actual removal at the same viewport, not just a reset.
        exposed = set(before['visible_selected_ids'])
        return (after.get('scene') in SCENES and after.get('count') == 0 and bool(exposed)
                and before['all_cards_identified'] and after.get('all_cards_identified')
                and before['filter'] == after.get('filter') and before['thumb'] == after.get('thumb')
                and set(selected).isdisjoint(after['visible_unit_ids'])
                and set(before['visible_unit_ids']).difference(selected) <= set(after['visible_unit_ids']))
    if (after.get('scene') not in SCENES or before['filter'] != after.get('filter')
            or before['required_count'] != after.get('required_count')):
        return False
    expected_roles = list(before['free_selected_roles'])
    if kind == _TOGGLE:
        uid = action['unit_id']
        role = before['visible_role_keys'][str(uid)]
        if uid not in after['visible_selected_ids'] or after['visible_role_keys'][str(uid)] != role:
            return False
        expected_roles.append(role)
    elif (before['thumb'] is None or after.get('thumb') is None or after['thumb'] <= before['thumb'] + .01
          or before['visible_unit_ids'] == after['visible_unit_ids']):
        return False
    expected = sorted(game_unit_id(role) for role in expected_roles)
    if (len(set(expected)) != after['count']
            or any(after['visible_role_keys'][str(uid)] not in expected_roles for uid in after['visible_selected_ids'])):
        return False
    after['free_selected_unit_ids'] = expected
    after['free_selected_roles'] = sorted(expected_roles, key=game_unit_id)
    return True
