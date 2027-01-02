"""Read and operate the departure reward and three-role invitation from game screens."""
import re

from .config import GUILD_COUNT, valid_guild_id
from .batch import BatchStopped
from .character_recognition import CALLBACK, canonical_id, game_unit_id
from .game_session import _root
from .opening import _guild_units, opening_catalog_pipeline, POST_GRANT_MAP_STABILITY_SECONDS
from .ocr_evidence import remember as _remember_evidence
from .scene import runtime_resource
from .screen_map_registration import correspondence
from .strategies import UPSTREAM_OPENING_SLOTS
from .. import native, ocr_texts


SCENES = frozenset({'free_role_reward', 'joined', 'item_reward', 'unknown', 'map'})
_DEPARTURE = frozenset({'select_guild', 'confirm_departure'})


def _near_departure(progress):
    last = progress.get('last_action') or {}
    pending = progress.get('pending_action') or (progress.get('pending') or {}).get('action') or {}
    return any(a.get('type') in _DEPARTURE for a in (last, pending))


def _pending(progress):
    return progress.get('pending_action') or (progress.get('pending') or {}).get('action') or {}


def _after_guild_five_grant(action):
    return (action.get('type') == 'opening_joined_close' and action.get('guild_id') == 5
            and action.get('await_reward') == 'relic_or_map')


def _grant_start_observed(view):
    graph = view.get('map') or {}
    survey = graph.get('survey') or {}
    start = survey.get('start')
    frame = view.get('frame')
    return (view.get('region') == graph.get('region') == 1 and view.get('unit_count') == 4
            and type(start) is int and start == graph.get('current') == (view.get('position') or {}).get('current')
            and graph.get('actor_template') == 'labyrista' and isinstance(frame, str) and len(frame) == 64
            and frame == graph.get('frame_sha256') == survey.get('frame_sha256'))


def _opening_map_read(view):
    graph, position = view.get('map'), view.get('position')
    read_id, frame = view.get('map_read_id'), view.get('frame')
    if (type(read_id) is not int or read_id <= 0 or not isinstance(frame, str)
            or not re.fullmatch('[0-9a-f]{64}', frame) or not isinstance(graph, dict)
            or not isinstance(position, dict) or graph.get('frame_sha256') != frame
            or type(graph.get('current')) is not int or not graph.get('nodes')
            or not isinstance(graph.get('edges'), list)
            or any(position.get(k) != graph.get(k) for k in ('current', 'region', 'nodes', 'edges'))):
        return {}
    hud = {key: view.get(key) for key in ('region', 'gold', 'unit_count', 'relic_count')}
    if (any(type(n) is not int or n < 0 or graph.get(k) != n for k, n in hud.items())
            or not 1 <= hud['region'] <= 5):
        return {}
    return dict(hud, opening_map_visible=True, opening_map_read_id=read_id,
                opening_start_visible=_grant_start_observed(view))


def _same_opening_fork(first, current):
    mapping = correspondence(first, current)
    if not mapping or mapping.get(first['current']) != current['current']:
        return False
    original = {b for a, b in first['edges'] if a == first['current']}
    visible = {b for a, b in current['edges'] if a == current['current']}
    return len(original) >= 2 and {mapping.get(b) for b in original} == visible


def _grant_roster(progress, pending):
    if progress.get('actual_guild_id') != 5:
        return None
    roles = progress.get('opening_selected') or []
    if len(roles) != 3:
        return None
    try:
        invited = {game_unit_id(role) for role in roles}
    except BatchStopped:
        return None
    expected = invited | {106801}
    known = progress.get('owned_unit_ids') or progress.get('known_unit_ids') or ()
    action = pending.get('action') or {}
    before = pending.get('before') or {}
    joined = action.get('joined_ids')
    if (len(expected) != 4 or set(known) != expected or before.get('opening_step') != 'joined'
            or before.get('guild_id') != 5 or before.get('joined_ids') != joined
            or not isinstance(joined, list) or set(joined) not in (invited, {106801})):
        return None
    return sorted(expected)


def guard_map_after_grant(port, view):
    """Hold the last join receipt through a briefly visible map before the relic dialog."""
    progress = port.progress
    pending = progress.get('pending') or {}
    if not _after_guild_five_grant(_pending(progress)) or view.get('scene') != 'map':
        port._opening_grant_map = None
        return view
    read_id = view.get('map_read_id')
    key = (progress.get('run_id'), pending.get('id'), view.get('gold'), view.get('unit_count'), view.get('relic_count'))
    summary = _opening_map_read(view)
    waiting = dict(scene='unknown', raw_scene='map', opening_wait='grant_map_stability', frame=view.get('frame'), **summary)
    graph = view.get('map') or {}
    survey = graph.get('survey') or {}
    roster = _grant_roster(progress, pending)
    if (not roster or not summary or not all(part is not None for part in key)
            or graph.get('actor_template') != 'labyrista' or view['region'] != 1 or view['unit_count'] != 4
            or 'start' not in survey or survey.get('frame_sha256') != view['frame']):
        port._opening_grant_map = None
        return waiting
    record = getattr(port, '_opening_grant_map', None)
    same_fork = record is not None and record[0] == key and _same_opening_fork(record[3], graph)
    if not summary['opening_start_visible']:
        # A bobbing leader can hide one pillar. Only two positive START reads
        # can finish; a hidden pillar may bridge them on the registered fork.
        if survey['start'] is not None or not same_fork:
            port._opening_grant_map = None
        return waiting
    now = native.active_now()
    if not same_fork:
        port._opening_grant_map = (key, now, read_id, graph)
        return waiting
    if read_id == record[2] or now - record[1] < POST_GRANT_MAP_STABILITY_SECONDS:
        return waiting
    return dict(view, opening_grant_map_stable=True, opening_grant_roster_ids=roster,
                opening_grant_map_reads=[record[2], read_id], opening_grant_map_seconds=now-record[1])


def _item_nodes(port):
    resource = runtime_resource(port.tasker)
    if not getattr(resource, '_screen_opening_item_installed', False):
        nodes = opening_catalog_pipeline()
        nodes['LabyScreenOpeningItemVisible'] = dict(nodes['LabyOpeningItemRewardObserved'], timeout=0)
        nodes['LabyScreenOpeningItemText'] = dict(nodes['LabyOpeningItemRewardTitle'],
                                                  roi=[390, 20, 515, 550])
        nodes['LabyScreenOpeningItemDetails'] = dict(nodes['LabyOpeningItemRewardObserved'],
            all_of=['LabyScreenOpeningItemText','LabyOpeningItemRewardClose'], timeout=0)
        if not resource.override_pipeline(nodes):
            raise BatchStopped('opening_pipeline_unavailable')
        resource._screen_opening_item_installed = True


def _item_details(port):
    _item_nodes(port)
    receipt = native.run(port.tasker, 'LabyScreenOpeningItemVisible')
    if not receipt.get('native_ok'):
        return None
    node = 'LabyScreenOpeningItemDetails'
    receipt = native.run(port.tasker, node)
    if not receipt.get('native_ok'):
        return {}
    parts = _root(receipt, node).get('recognition') or []
    rows = next((p['detail'].get('all', []) for p in parts if p.get('name') == 'LabyScreenOpeningItemText'), [])
    return _effect_items(rows)


def _effect_items(rows):
    from .screen_inventory_relics import _names, _words_in
    from .relics import item_reward_values
    sources = [m[1] for t, _ in _words_in(rows, (425, 82, 465, 55))
               if (m := re.fullmatch(ocr_texts.text('labyrinth.opening.effect_source_capture'), t))]
    if len(sources) != 1:
        return {}
    details = dict(effect_source=sources[0])
    labels = sorted(_words_in(rows, (446, 182, 415, 373)), key=lambda w:w[1][1])
    items = item_reward_values('\n'.join(t for t, _ in labels))['items']
    if not items or any(i['quantity'] is None for i in items):
        return details
    details['items'] = items
    # The effect can award different items. Only exact, uniquely named relics
    # observed with a count of one are usable as new inventory identities.
    ids = [_names().get(i['name']) for i in items if i['quantity'] == 1]
    if len(ids) == len(items) and all(type(uid) is int for uid in ids) and len(set(ids)) == len(ids):
        details['added_relic_ids'] = ids
    return details


def _item_close_node(port, before):
    node = 'LabyOpeningItemRewardCloseOnce'
    if not before.get('added_relic_ids'):
        return node
    nodes = opening_catalog_pipeline()
    guards = list(nodes[node]['all_of'])
    text = nodes['LabyOpeningItemRewardTitle']
    source = 'LabyScreenOpeningEffectSource'
    nodes[source] = dict(text, roi=[425,82,465,55],
        expected=ocr_texts.pattern('labyrinth.opening.effect_source', {'source': before['effect_source']}))
    _remember_evidence(source,'labyrinth.opening.effect_source',{'source':before['effect_source']})
    guards.append(source)
    for index, item in enumerate(before['items']):
        label = 'LabyScreenOpeningAcquired' + str(index)
        nodes[label] = dict(text, roi=[446,182,415,373],
            expected=ocr_texts.pattern('labyrinth.opening.acquired_item', {'item': item['name']}))
        _remember_evidence(label,'labyrinth.opening.acquired_item',{'item':item['name']})
        guards.append(label)
    checked = 'LabyScreenOpeningEffectCloseOnce'
    nodes[checked] = dict(nodes[node], all_of=guards)
    if not runtime_resource(port.tasker).override_pipeline(nodes):
        raise BatchStopped('opening_pipeline_unavailable')
    return checked


def _departure_guild(progress):
    if progress.get('opening_active') is not True and not _near_departure(progress):
        return None
    guild = progress.get('guild_id')
    return guild if valid_guild_id(guild) else None


def verified_departure(view, guild):
    grants = view.get('departure_rewards') or {}
    return (view.get('actual_guild_id') == guild and grants.get('mark') == 1
            and (guild != 3 or grants.get('oath') == 1))


def _params(port, guild):
    roster = _guild_units(port.settings, guild)
    return {'expected_roster': list(roster)} if roster else {}


def _initial_guild(settings, view):
    """Match unrestricted, trusted portraits against every available guild roster."""
    if view.get('count') != 0 or view.get('required_count') != 3 or not view.get('stable'):
        return None
    observed = {card['character_id'] for card in view['cards'] if card.get('trusted') and card.get('character_id')}
    if len(observed) < 3:
        return None
    candidates = []
    for guild in range(1, GUILD_COUNT + 1):
        roster = _guild_units(settings, guild)
        if not roster:
            return None
        if observed.issubset(roster):
            candidates.append(guild)
    if len(candidates) == 1:
        return candidates[0], sorted(observed)
    return None


def _read_characters(port, page, **params):
    try:
        return port.characters.run('Read', dict(mode='read', page=page, **params))
    except BatchStopped as error:
        if str(error) not in ('game_session_readback_unknown', 'character_readback_unknown',
                              'portrait_joined_unknown'):
            raise
        return None


def observe(port, scene):
    guild = _departure_guild(port.progress)
    if guild is None or scene.kind not in SCENES:
        return None
    base = dict(scene='opening', guild_id=guild)
    waiting = dict(scene='unknown')
    if scene.kind == 'free_role_reward':
        pending = port.progress.get('pending_action') or (port.progress.get('pending') or {}).get('action') or {}
        identify = pending.get('type') in _DEPARTURE and not valid_guild_id(port.progress.get('actual_guild_id'))
        result = _read_characters(port, 'opening', **({} if identify else _params(port, guild)))
        if result is None:
            return waiting
        view, _ = result
        if view.get('required_count') != 3 or not view.get('stable'):
            return waiting
        if identify:
            actual = _initial_guild(port.settings, view)
            if actual is None or actual[0] != guild:
                return waiting
            base.update(actual_guild_id=actual[0], observed_roster_ids=actual[1])
        cards = view['cards']
        if any(c['selected'] and not c['trusted'] for c in cards):
            return waiting
        visible = [c['character_id'] for c in cards if c['trusted'] and not c['selected']]
        selected = sorted(view['selected'])
        # Scrolling can hide a selected role. Keep only identities from the last
        # verified edit; the new role must occur independently on the new frame.
        history = port.progress.get('opening_selected') or []
        combined = sorted(set(history) | set(selected))
        if len(selected) == view['count']:
            if not set(history).issubset(selected):
                return waiting
            known = selected
        elif len(combined) == view['count']:
            known = combined
        else:
            return waiting
        bar = view.get('scrollbar') or {}
        return dict(base, opening_step='select', opening_selected=known,
                    visible_selected=selected, visible_roles=visible, count=view['count'],
                    filter=view.get('filter'), scroll_position=bar.get('position'),
                    can_scroll=bar.get('can_scroll'))
    if scene.kind == 'joined':
        result = _read_characters(port, 'joined')
        if result is None:
            return waiting
        # MaaCharacters.run validates this full-pack joined receipt before returning the view.
        reading, _ = result
        joined = sorted(game_unit_id(role) for role in reading['roles_joined'])
        if not port.progress.get('opening_active') and (guild != 5 or joined != [106801]):
            return waiting
        return dict(base, opening_step='joined', joined_ids=joined)
    pending = _pending(port.progress)
    item_due = (_after_guild_five_grant(pending) or pending.get('await_reward') == 'item'
                or pending.get('type') == 'opening_item_close')
    if (scene.kind == 'item_reward' and port.progress.get('opening_active')
            or item_due and scene.kind in ('map', 'unknown')):
        details = _item_details(port)
        if details is not None:
            return dict(base, opening_step='item_reward', **details)
    return None


def _slots(port, guild):
    slots = port.settings.strategy.opening_rosters.get(str(guild)) or UPSTREAM_OPENING_SLOTS[guild]
    return tuple(tuple(canonical_id(role) for role in row) for row in slots)


def choose(port, before, progress, decision):
    if before.get('scene') != 'opening' or before.get('guild_id') != _departure_guild(progress):
        return None
    guild = before['guild_id']
    action = dict(guild_id=guild)
    step = before['opening_step']
    if step == 'departure_reward':
        if verified_departure(before, guild):
            return dict(action, type='opening_departure_reward_close')
        return None
    if step == 'item_reward':
        return dict(action, type='opening_item_close')
    if step == 'joined':
        joined = before['joined_ids']
        selected_ids = sorted(game_unit_id(role) for role in progress.get('opening_selected', []))
        if joined != selected_ids and not (guild == 5 and joined == [106801]):
            return None
        action.update(type='opening_joined_close', joined_ids=joined)
        if guild == 5:
            owned = set(progress.get('owned_unit_ids') or ()) | set(progress.get('known_unit_ids') or ())
            if joined != [106801] and 106801 not in owned:
                action['await_reward'] = 'grant'
            elif joined == [106801] and len(selected_ids) != 3:
                action['await_reward'] = 'selection'
            else:
                action['await_reward'] = 'relic_or_map'
        elif guild == 9:
            action['await_reward'] = 'item'
        return action
    if step != 'select':
        return None
    selected = before['opening_selected']
    slots = _slots(port, guild)
    remaining = [row for row in slots if not set(row).intersection(selected)]
    if len(remaining) != 3 - len(selected):
        return None
    if not remaining:
        return dict(action, type='opening_invite', expected_after=selected)
    visible = set(before['visible_roles'])
    for row in remaining:
        role = next((uid for uid in row if uid in visible), None)
        if role is not None:
            return dict(action, type='opening_select', role=role,
                        expected_after=sorted([*selected, role]))
    if before.get('filter') not in (None, 'ALL'):
        return dict(action, type='opening_filter_all')
    position = before.get('scroll_position')
    if before.get('can_scroll') is not True or type(position) not in (float, int):
        return None
    previous = progress.get('last_action') or {}
    down = (position <= .02 or previous.get('type') == 'opening_scroll'
            and previous.get('direction') == 'down')
    if down and position >= .98:
        return None
    return dict(action, type='opening_scroll', direction='down' if down else 'up')


def close_joined_once(port, unit_ids):
    """Click the close button only on the frame that proves this entire joined party."""
    if (not isinstance(unit_ids, list) or not 1 <= len(unit_ids) <= 3
            or any(type(uid) is not int or uid <= 0 for uid in unit_ids)
            or len(set(unit_ids)) != len(unit_ids)):
        raise BatchStopped('portrait_joined_unknown')
    reader = port.characters.namespace + 'OpeningJoinedIdentity'
    node = port.characters.namespace + 'OpeningJoinedCloseOnce'
    nodes = {
        reader: dict(recognition='Custom', custom_recognition=CALLBACK,
                     custom_recognition_param=dict(mode='read', page='joined', expected_unit_ids=sorted(unit_ids)),
                     action='DoNothing'),
        node: dict(recognition='And', all_of=['LabyRoleRewardJoinedClose', reader],
                   action='Click', target=True, max_hit=1, next=[], timeout=3000, pre_delay=0, post_delay=0),
    }
    if not port.tasker.resource.override_pipeline(nodes):
        raise native.NativeInputNotSent(dict(input_execution='not_sent', reason='opening_joined_guard'))
    receipt = native.run(port.tasker, node, reset_hits=(node,))
    ack = _root(receipt, node).get('action')
    if not isinstance(ack, dict) or ack.get('name') != node or ack.get('success') is not True:
        raise BatchStopped('opening_reward_close_unverified')
    return receipt


def dispatch(port, action, before):
    kind = action['type']
    if kind == 'opening_departure_reward_close':
        from . import screen_guild_entry
        return screen_guild_entry.dispatch(port, action, before)
    if kind == 'opening_joined_close':
        if not action.get('joined_ids') or action['joined_ids'] != before.get('joined_ids'):
            raise BatchStopped('opening_joined_unknown')
        return close_joined_once(port, action['joined_ids'])
    if kind == 'opening_item_close':
        _item_nodes(port)
        node = _item_close_node(port, before)
        receipt = native.run(port.tasker, node, reset_hits=(node,))
        if _root(receipt, node).get('action', {}).get('success') is not True:
            raise BatchStopped('opening_reward_close_unverified')
        return receipt
    params = dict(page='opening', **_params(port, action['guild_id']))
    if kind == 'opening_select':
        suffix = 'ToggleOnce'
        params.update(mode='toggle', role_id=action['role'], expected_selected=before['opening_selected'])
    elif kind == 'opening_invite':
        suffix = 'InviteOnce'
        params.update(mode='invite', expected_selected=before['opening_selected'], required_count=3)
    elif kind == 'opening_scroll':
        suffix = 'ScrollOnce'
        params.update(mode='scroll', direction=action['direction'])
    elif kind == 'opening_filter_all':
        suffix = 'FilterOnce'
        params.update(mode='filter', filter='ALL')
    else:
        raise ValueError('unknown_opening_action')
    return port.characters.run(suffix, params, input=True)[1]


def reconcile(action, before, after):
    if not after or before.get('guild_id') != action.get('guild_id'):
        return False
    kind = action['type']
    if after.get('scene') == 'map':
        settled = not action.get('await_reward') or (_after_guild_five_grant(action)
            and after.get('opening_grant_map_stable') is True and _grant_start_observed(after))
        return (kind in ('opening_joined_close', 'opening_item_close') and settled
                and after.get('position') is not None and type(after.get('region')) is int)
    if after.get('scene') != 'opening' or after.get('guild_id') != action['guild_id']:
        return False
    step = after['opening_step']
    if kind == 'opening_departure_reward_close':
        return step in ('joined', 'select')
    if kind == 'opening_invite':
        return step == 'joined' and after['joined_ids'] == sorted(
            game_unit_id(role) for role in action['expected_after'])
    if kind == 'opening_joined_close':
        expected = action.get('await_reward')
        if expected == 'selection':
            return step == 'select'
        if expected in ('item', 'relic_or_map'):
            return step == 'item_reward'
        if expected == 'grant':
            return step == 'joined' and after['joined_ids'] == [106801]
        return step in ('item_reward', 'select') or (
            step == 'joined' and before['joined_ids'] != after['joined_ids'])
    if kind == 'opening_item_close':
        return step in ('select', 'joined')
    if before.get('opening_step') != 'select' or step != 'select':
        return False
    if kind == 'opening_select':
        return (after['count'] == before['count'] + 1
                and after['opening_selected'] == action['expected_after']
                and action['role'] in after['visible_selected'])
    if after['count'] != before['count'] or after['opening_selected'] != before['opening_selected']:
        return False
    if kind == 'opening_filter_all':
        return after['filter'] == 'ALL'
    if kind == 'opening_scroll' and after['filter'] == before['filter']:
        old, new = before['scroll_position'], after['scroll_position']
        if type(old) in (int, float) and type(new) in (int, float):
            return new > old if action['direction'] == 'down' else new < old
    return False
