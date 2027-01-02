"""Use the current visible region of the labyrinth without a protocol route."""

from maa.custom_recognition import CustomRecognition

from .. import native, ocr_texts
from ..frame_recognition import same_frame_context
from .batch import BatchStopped
from .game_session import _root
from .scene import runtime_resource
from .screen_map_registration import _bright_neighbours, landed, same_position

SCENES = frozenset(('map', 'move_confirmation', 'rest', 'area_transition'))
_OBSERVER = 'LabyScreenMap'
_READ = 'LabyScreenMapRead'
_MOVE = 'LabyScreenMapMoveOnce'
_PAN = 'LabyScreenMapPanOnce'
_KINDS = {1: 'start', 2: 'normal', 3: 'ex', 4: 'link', 5: 'event', 6: 'relic',
          7: 'shop', 8: 'boss'}
_ARRIVAL = {
    'normal': {'normal_challenge', 'team'}, 'ex': {'ex_challenge', 'team'},
    'boss': {'boss_challenge', 'team'}, 'link': {'ticket_choice'},
    'event': {'event', 'event_animation', 'rest'}, 'relic': {'relic_choice'},
    'shop': {'shop'},
}


def _node(graph, uid):
    if type(uid) is int:
        return next((n for n in graph['nodes'] if n['id'] == uid), None)
    return None


def _kind(node):
    value = node.get('kind')
    return _KINDS.get(value, value)


def _options(graph):
    return [target for source, target in graph['edges']
            if source == graph['current'] and target != source and _node(graph, target)]


def _next_column_clipped(graph):
    row = _node(graph, graph['current'])
    if not row:
        return False
    x, _, w, _ = row['box']
    # The active column might extend beyond the right edge (360px pitch).
    return not _options(graph) and x + w + 360 > 1280


def _same_target_box(old, new, crop_pairs, horizontal_shift=0):
    a, b = old['box'], new['box']
    if abs(a[0]+horizontal_shift-b[0]) > 6 or any(abs(x-y) > 6 for x, y in zip(a[1:3], b[1:3])):
        return False
    if abs(a[3]-b[3]) <= 6:
        return True
    return (a[2] == b[2] and old.get('active') is True and new.get('active') is True
            and (_kind(new), b[2], min(a[3], b[3]), max(a[3], b[3])) in crop_pairs)


def _corresponding_target(before, target, fresh, crop_pairs=()):
    """Recheck both ends of an observed walkable edge on the actual click frame."""
    if (before['region'] != fresh['region'] or before.get('actor_template') != fresh.get('actor_template')
            or target not in _options(before)):
        return None
    source, dest = _node(before, before['current']), _node(before, target)
    current = _node(fresh, fresh['current'])
    if source is None or current is None or (_kind(source) is not None and
            _kind(current) is not None and _kind(source) != _kind(current)):
        return None
    # The camera scrolls horizontally. Bind the lit endpoint to its position
    # relative to the occupied platform on the latest, still-unconsumed plan.
    if any(abs(a - b) > 6 for a, b in zip(source['box'][1:], current['box'][1:])):
        return None
    shift = current['box'][0] - source['box'][0]
    hits = [node for uid in _options(fresh) if (node := _node(fresh, uid)) and
            _kind(node) == _kind(dest) and node.get('active') is not False and
            _same_target_box(dest, node, crop_pairs, shift)]
    return hits[0] if len(hits) == 1 else None


def _read_relic_marks(context, image, graph, preview):
    rows = {row['id']: row for row in graph['nodes']}
    kinds = {_kind(rows[target]) for target in _bright_neighbours(graph, rows)}
    from .relics import read_map_marks_frame
    # The reader returns only identified marks with a legible counter. A badge
    # omitted from the compact HUD supplies no numerical evidence.
    if preview or 'relic' in kinds:
        values = read_map_marks_frame(context, image)['values']
    elif kinds & {'normal', 'ex', 'boss'}:
        values = read_map_marks_frame(context, image, only_mark=ocr_texts.text('labyrinth.mark.guard'))['values']
    else:
        return
    if values:
        graph['relic_mark_counts'] = dict(frame_sha256=graph['frame_sha256'], values=values)


def _relic_arrival_region(progress):
    """Request the extra map evidence only for the pending last relic of a known area."""
    pending = progress.get('pending') or {}
    if progress.get('external_run') or (pending.get('action') or {}).get('type') != 'close_relic':
        return None
    from .screen_area_transfer import selected_relic_close, terminal_move
    move = progress.get('move_target') or {}
    region = (move.get('map') or {}).get('region')
    if type(region) is int and region in (1, 2) and selected_relic_close(progress, pending) and terminal_move(move):
        return region + 1
    return None


def observe_relic_preview(port):
    """Read the mark HUD on the single map opened from an untouched relic offer."""
    previous = getattr(port, '_read_preview_relic_marks', False)
    port._read_preview_relic_marks = True
    try:
        return port.observe()
    finally:
        port._read_preview_relic_marks = previous


class _ScreenMapRecognition(CustomRecognition):
    def __init__(self, resource):
        super().__init__()
        from .screen_map_anchor import ScreenMapAnchor
        self.anchor = ScreenMapAnchor()
        self.anchor.install(resource)
        self.expected = None
        self.read_preview_marks = False
        self.relic_arrival_region = None

    def analyze(self, context, argv):
        if context.tasker.stopping:
            return None
        context = same_frame_context(context, argv.image)
        preview = argv.node_name == _READ and self.read_preview_marks
        graph = (self.anchor.read_relic_preview_frame(context, argv.image) if preview
                 else self.anchor.read_frame(context, argv.image, details=argv.node_name == _READ))
        if not graph or _node(graph, graph['current']) is None:
            return None
        if argv.node_name == _READ:
            if preview:
                graph['relic_offer_preview'] = True
            elif self.relic_arrival_region == graph['region'] and graph['survey']['start'] is None:
                from .screen_map_entry_gate import read_entry_gate
                entry = read_entry_gate(argv.image, graph)
                if entry:
                    graph['entry_gate'] = entry
            _read_relic_marks(context, argv.image, graph, self.read_preview_marks)
            return self.AnalyzeResult(box=[0, 0, 1, 1], detail=graph)
        if argv.node_name == _PAN and self.expected is not None:
            old, _ = self.expected
            if _next_column_clipped(graph) and same_position(old, graph):
                return self.AnalyzeResult(box=[0, 0, 1, 1], detail={'region': graph['region']})
            return None
        if argv.node_name != _MOVE or self.expected is None:
            return None
        target = _corresponding_target(*self.expected, graph, self.anchor.crop_pairs)
        if target is None:
            return None
        x, y, w, h = target['box']
        planned = _node(self.expected[0], self.expected[1])['box']
        return self.AnalyzeResult(box=[x + w // 2, y + min(h - 1, int(planned[3] * .32 + .5)), 1, 1],
                                  detail={'region': graph['region'], 'node': target})


def _reader(port):
    resource = runtime_resource(port.tasker)
    holder = getattr(resource, '_labyrinth_screen_map_reader', None)
    if holder is None:
        from .relics import map_digit_pipeline
        holder = _ScreenMapRecognition(resource)
        setting = dict(recognition='Custom', custom_recognition=_OBSERVER, roi=[0, 0, 1280, 720],
                       timeout=1100, pre_delay=0, post_delay=0, next=[])
        if not resource.override_pipeline({
                **map_digit_pipeline(),
                _READ: dict(setting, action='DoNothing'),
                _MOVE: dict(setting, action='Click', target=True, max_hit=1),
                _PAN: dict(setting, action='Swipe', begin=[861, 418, 1, 1], end=[573, 418, 1, 1],
                           duration=450, end_hold=220, max_hit=1)}):
            raise BatchStopped('screen_map_pipeline_unavailable')
        if not resource.register_custom_recognition(_OBSERVER, holder):
            raise BatchStopped('screen_map_registration_failed')
        resource._labyrinth_screen_map_reader = holder
    return holder


def observe(port, scene):
    preview = getattr(port, '_read_preview_relic_marks', False) is True
    if scene.kind not in SCENES and (not preview or scene.kind != 'unknown'):
        return None
    if scene.kind == 'move_confirmation':
        return dict(scene=scene.kind, node_kind=_KINDS.get(scene.payload.get('node_type')),
                    move_target_verified=scene.payload.get('move_target_verified') is True)
    if scene.kind != 'map' and not (preview and scene.kind == 'unknown'):
        return dict(scene=scene.kind)
    reader = _reader(port)
    reader.read_preview_marks = preview
    reader.relic_arrival_region = None if preview else _relic_arrival_region(getattr(port, 'progress', {}))
    try:
        receipt = native.run(port.tasker, _READ)
    finally:
        reader.read_preview_marks = False
        reader.relic_arrival_region = None
    if not receipt.get('native_ok'):
        return None
    recognition = _root(receipt, _READ).get('recognition') or {}
    best = recognition.get('best') if isinstance(recognition, dict) else None
    graph = best.get('detail') if isinstance(best, dict) else None
    if (not isinstance(graph, dict) or type(graph.get('region')) is not int
            or not isinstance(graph.get('nodes'), list) or not isinstance(graph.get('edges'), list)
            or _node(graph, graph.get('current')) is None):
        return None
    scope = getattr(port, 'progress', {}).get('decision_run_id')
    if not preview and type(scope) is int and scope > 0:
        from .screen_map_atlas import ScreenMapAtlas
        if getattr(port, '_screen_map_scope', None) != scope:
            port._screen_map_atlas = ScreenMapAtlas(scope)
            port._screen_map_scope = scope
        graph = port._screen_map_atlas.observe(graph)
    position = {key: graph[key] for key in ('region', 'current', 'nodes', 'edges')}
    from .screen_map_progress import column_for
    historical = (getattr(port, '_historical_column_source', None) if type(scope) is int
                  and getattr(port, '_historical_column_scope', None) == scope else None)
    column = None if preview else column_for(graph, getattr(port, 'progress', {}), historical)
    if column is not None:
        graph = dict(graph, route_column=column)
        position.update(route_column=column, frame_sha256=graph['frame_sha256'])
    status = {key: graph[key] for key in ('total_areas', 'gold', 'unit_count', 'relic_count', 'block_id')
              if graph.get(key) is not None}
    return dict(scene='map', region=graph['region'], position=position, map=graph,
                map_read_id=receipt['task_id'], choices=_options(graph), **status)


def _matches(kind, arrival):
    if arrival['scene'] == 'move_confirmation':
        return (arrival.get('move_target_verified') is True and kind in _ARRIVAL
                and arrival.get('node_kind') == kind)
    if arrival['scene'] == 'team':
        return (kind in ('boss', 'normal', 'ex') and
                arrival.get('team_mode') == ('boss' if kind == 'boss' else 'battle'))
    if arrival['scene'] == 'shop':
        return kind == 'shop' and arrival.get('shop_state') == 'shop'
    return arrival['scene'] in _ARRIVAL.get(kind, ())


def choose(port, before, progress, decision):
    kind = before['scene']
    if kind == 'map':
        graph = before['map']
        if graph.get('relic_offer_preview'):
            return None
        choices = _options(graph)
        if not choices:
            if _next_column_clipped(graph) and (progress.get('last_action') or {}).get('type') != 'pan_map':
                return dict(type='pan_map')
            return None
        # Only local edges belong to this route. The surrounding world is not sent
        # to the decision service as a complete, server-numbered region map.
        current = _node(graph, graph['current'])
        block_id = before.get('block_id')
        if (graph.get('complete') is True and graph.get('service_map') and decision is not None
                and type(block_id) is int and block_id > 0 and current and current.get('block_id') == block_id):
            reply = port.suggest(decision, 'path', {'map_complete': True, 'map': graph['service_map']},
                                 before, progress)
            if reply and reply.get('action') == 'move' and type(reply.get('next_block_id')) is int:
                hits = [i for i in choices if _node(graph, i).get('block_id') == reply['next_block_id']]
                if len(hits) == 1:
                    return dict(type='move', target=hits[0], kind=_kind(_node(graph, hits[0])))
        # Local approximation of routes.select_route's value ordering. Only
        # compare events against relics where the user's A3/A5 rule applies.
        order = ['boss', 'link', 'relic', 'ex', 'shop', 'normal', 'event']
        if (graph['region'] in (3, 5) and port.settings.policy.third_choice == 'event'
                and {'event', 'relic'} <= {_kind(_node(graph, uid)) for uid in choices}):
            order.remove('event')
            order.insert(order.index('relic'), 'event')
        def priority(uid):
            value = _kind(_node(graph, uid))
            return order.index(value) if value in order else len(order)
        uid = min(choices, key=priority)
        return dict(type='move', target=uid, kind=_kind(_node(graph, uid)))
    tracked = progress.get('move_target')
    if kind == 'move_confirmation':
        if tracked and _matches(tracked.get('kind'), before):
            origin, target = tracked['map'], tracked['target']
            if target in _options(origin) and _kind(_node(origin, target)) == tracked['kind']:
                return dict(type='confirm_move', kind=before['node_kind'])
        return None
    if kind == 'rest':
        return dict(type='rest')
    if kind == 'area_transition' and tracked:
        return dict(type='next_area', region=tracked['map']['region'])
    return None


def dispatch(port, action, before):
    if action['type'] == 'confirm_move':
        if before['scene'] != 'move_confirmation' or not _matches(action.get('kind'), before):
            raise BatchStopped('screen_move_confirmation_unverified')
        scene = port.last_scene
        if (scene.kind != 'move_confirmation' or scene.payload.get('move_target_verified') is not True
                or _KINDS.get(scene.payload.get('node_type')) != action['kind']):
            raise BatchStopped('screen_move_confirmation_unverified')
    if action['type'] not in ('move', 'pan_map'):
        return port.runtime.perform(port.last_scene, action['type'])
    holder = _reader(port)
    entry = _MOVE if action['type'] == 'move' else _PAN
    holder.expected = (before['map'], action.get('target'))
    try:
        receipt = native.run(port.tasker, entry, reset_hits=(entry,), require_input=(entry == _MOVE))
        node = _root(receipt, entry)
        if node.get('action', {}).get('success') is not True:
            raise BatchStopped('screen_map_input_unknown')
        return receipt
    except native.NativeTaskSucceededWithoutInput as error:
        if entry == _MOVE and port.stop():
            raise BatchStopped('stopped') from error
        raise
    finally:
        holder.expected = None


def reconcile(action, before, after):
    action_type = action['type']
    if ((before['scene'] == 'map' and not isinstance(before.get('map'), dict)) or
            (after['scene'] == 'map' and not isinstance(after.get('map'), dict))):
        return False
    if action_type == 'pan_map' and after['scene'] == 'map':
        old, new = before['map'], after['map']
        return (same_position(old, new) and
                _node(old, old['current'])['box'][0] - _node(new, new['current'])['box'][0] >= 50)
    if action_type == 'move':
        if after['scene'] == 'map':
            return landed(before['map'], after['map'], action['target'])
        return _matches(action.get('kind'), after)
    if action_type == 'confirm_move':
        return after['scene'] != 'move_confirmation' and _matches(action.get('kind'), after)
    if action_type == 'next_area':
        return after['scene'] == 'map' and after.get('region') == action['region'] + 1
    if action_type == 'rest':
        return after['scene'] in ('item_reward', 'map', 'area_transition')
    return False
