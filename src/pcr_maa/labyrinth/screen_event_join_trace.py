"""Read the native record of event 11122's second recruitment dialog."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from .. import ocr_texts
from .batch import BatchStopped
from .profile import PROFILE_NODE, profile_player_id
from .screen_archived_join import _content, _ID, _runs
from .screen_event_battle_trace import _frame, _read
from .screen_move_resume import _digest
from .screen_unissued_move_trace import _EVENT


_SCENE = 'LabySceneObserved'
_SELECT = 'LabyEventSelectOnce'
_STOP = 'MaaTaskerPostStop'
_READ = re.compile(r'LabyCharacters[0-9a-f]{32}Read')
_START = 'Tasker.Task.Starting'
_DONE = 'Tasker.Task.Succeeded'
_FAIL = 'Tasker.Task.Failed'
_NODE = 'Node.PipelineNode.Succeeded'
_ACTION = 'Node.Action.Succeeded'
_ACTION_START = 'Node.Action.Starting'
_PID = re.compile(rb'\[Px\d+\]')
_LIMIT = 32 * 1024**2
_OLD = [104701]
_EVENT_SELECT = dict(type='event_select', event_id=1112, choice_id=11122)
_JOIN_CLOSE = dict(type='close_joined', unit_ids=_OLD)


def _intent(context):
    binding, state, pending = (context[k] for k in ('binding', 'state', 'pending'))
    before, original, event = pending['before'], state['last_after'], state['last_before']
    if (not _ID.fullmatch(context['run_id']) or state.get('run_id') != context['run_id']
            or not _ID.fullmatch(pending['id']) or type(context['revision']) is not int or context['revision'] <= 0
            or type(binding.get('account_id')) is not int or binding['account_id'] <= 0
            or not isinstance(binding.get('device'), str) or not binding['device']
            or pending['action'] != _JOIN_CLOSE or state['last_action'] != _EVENT_SELECT
            or event.get('scene') != 'event' or event.get('handler') != 'encounters'
            or event.get('event_id') != 1112 or _EVENT_SELECT not in event.get('candidate_actions', ())
            or any(v.get('scene') != 'joined' or v.get('handler') != 'encounters'
                   or v.get('added_unit_ids') != _OLD or _JOIN_CLOSE not in v.get('candidate_actions', ())
                   for v in (before, original))
            or any(not _digest(v.get('frame')) for v in (event, before, original))
            or not all(type(v.get('joined_read_id')) is int for v in (before, original))
            or not 0 < original['joined_read_id'] < before['joined_read_id']
            or 104701 not in state.get('owned_unit_ids', ())):
        return None
    return event['frame'], original['joined_read_id'], before['joined_read_id']


def _events(raw, *, marker=b''):
    for line in BytesIO(raw):
        if marker not in line or b'!!!OnEventNotify!!!' not in line:
            continue
        hit = _EVENT.search(line)
        pid = _PID.search(line)
        if hit is None or pid is None:
            raise ValueError('native_archive_event_invalid')
        yield pid[0], line[1:24], hit[1].decode('ascii'), json.loads(hit[2])


def _device(row):
    return row.get('uuid'), row.get('hash')


def _serial(raw, serial):
    quoted = json.dumps(serial, ensure_ascii=True).encode('ascii')
    return b'[args_=["-s",' + quoted + b',' in raw


def _profile(logs, owner, stamp, task, device, binding, checkpoint):
    # The original profile may be in a rotated segment of this same Maa process.
    matches = []
    for path in logs:
        checkpoint()
        raw = _content(path, _LIMIT)
        if PROFILE_NODE.encode() not in raw or not _serial(raw, binding['device']):
            continue
        seen = {}
        for pid, at, event, row in _events(raw, marker=PROFILE_NODE.encode()):
            ident = row.get('task_id')
            if pid != owner or at >= stamp or type(ident) is not int or not 0 < ident < task:
                continue
            if event == _NODE and row.get('name') == PROFILE_NODE:
                action = row.get('action_details') or {}
                if action.get('action') != 'DoNothing' or action.get('success') is not True:
                    continue
                fact = dict(name=PROFILE_NODE, completed=True, action=dict(name=PROFILE_NODE, success=True,
                    raw=action.get('detail')), recognition=row['reco_details']['detail'])
                seen[ident] = profile_player_id(dict(tasker_inited=True, native_ok=True, task_id=ident, nodes=[fact]))
            elif event == _DONE and ident in seen and row.get('entry') == PROFILE_NODE and _device(row) == device:
                matches.append((seen[ident], ident, sha256(raw).hexdigest()))
    return matches[0][1:] if len(matches) == 1 and matches[0][0] == binding['account_id'] else None


def _tasks(events, owner, source_task, device):
    """Collect a continuous sequence of completed tasks and their actual actions."""
    tasks = []
    active = None
    for pid, _, event, row in events:
        task = row.get('task_id')
        if not tasks and not (event == _START and task == source_task):
            continue
        if pid != owner:
            return None
        if event == _START:
            if active is not None or _device(row) != device or type(task) is not int or (tasks and task <= tasks[-1]['id']):
                return None
            active = dict(id=task, entry=row['entry'], nodes=[], starts=[], actions=[])
            tasks.append(active)
        elif event.startswith('Tasker.Task.'):
            if (not active or task != active['id'] or row.get('entry') != active['entry']
                    or _device(row) != device or event not in (_DONE, _FAIL)):
                return None
            active['success'] = event == _DONE
            active = None
        elif event in (_NODE, _ACTION_START, _ACTION):
            if active is None or task != active['id']:
                return None
            field = {_NODE: 'nodes', _ACTION_START: 'starts', _ACTION: 'actions'}[event]
            active[field].append(row)
        elif (event.startswith('Node.Action.') or event.startswith('Controller.Action.')
                and row.get('action') not in ('Screencap', 'screencap')):
            return None
    if active is not None or not tasks or tasks[-1]['entry'] != _STOP or not tasks[-1]['success']:
        return None
    return tasks


def _action(task, kind):
    if not task['success'] or len(task['nodes']) != 1 or len(task['starts']) != 1 or len(task['actions']) != 1:
        return None
    node, started, finished = task['nodes'][0], task['starts'][0], task['actions'][0]
    action = node.get('action_details') or {}
    if (all(row.get('name') == task['entry'] for row in (node, started, finished))
            and action.get('action') == kind and action.get('success') is True
            and type(action.get('action_id')) is int and action['action_id'] > 0
            and started.get('action_id') == action['action_id']
            and finished.get('action_details') == action):
        return node
    return None


def _inside(point, box):
    return (type(point) is list and len(point) == 2 and type(box) is list and len(box) == 4
            and all(type(v) is int for v in point + box) and box[2] > 0 and box[3] > 0
            and box[0] <= point[0] < box[0]+box[2] and box[1] <= point[1] < box[1]+box[3])


def _click(node, word_name, word_pattern):
    action = node['action_details']
    parts = node['reco_details']['detail']
    words = [part['detail']['best'] for part in parts if part.get('name') == word_name]
    point = action.get('detail', {}).get('point')
    text = words[0].get('text') if len(words) == 1 else None
    return point if (len(words) == 1 and type(text) is str
                     and re.fullmatch(word_pattern, text) is not None
                     and action.get('box') == words[0].get('box') and _inside(point, action['box'])) else None


def _joined(node, name):
    seen = _read(node, name)
    roles, portraits = seen.get('roles_joined'), seen.get('portraits')
    if (seen.get('page') != 'joined' or seen.get('joined_identity_schema') != 'joined-fullpack-v1'
            or type(roles) is not list or not roles
            or any(type(role) is not str or re.fullmatch(r'[1-9][0-9]{3,5}', role) is None for role in roles)
            or len(set(roles)) != len(roles) or type(portraits) is not list
            or [p.get('character_id') for p in portraits] != roles
            or any(p.get('trusted') is not True or p.get('slot') != i for i, p in enumerate(portraits))):
        return None
    return [int(role)*100+1 for role in roles]


def _chain(tasks, first_read, before_read, owned):
    if len(tasks) < 7 or tasks[1]['entry'] != _SELECT:
        return None
    select = _action(tasks[1], 'Click')
    if not select:
        return None
    guard = _read(select, 'LabyEventSelectGuard')
    point = _click(select, 'LabyEventSelectWord', ocr_texts.text('labyrinth.select'))
    choices = [c['choice_id'] for c in guard.get('choices', ()) if _inside(point, c.get('box'))]
    if (guard.get('event_id') != 1112 or guard.get('trusted') is not True or guard.get('same_frame') is not True
            or not _digest(guard.get('frame_pixel_sha256')) or choices != [11122]):
        return None

    read_name = next((t['entry'] for t in tasks if t['id'] == before_read), '')
    if not _READ.fullmatch(read_name):
        return None
    close_name = read_name.removesuffix('Read') + 'OpeningJoinedCloseOnce'
    old_ids, close, next_units, last_scene = set(), None, None, None
    followups = []
    for task in tasks[2:-1]:
        name = task['entry']
        if name == close_name:
            node = _action(task, 'Click')
            if (close or not node or old_ids != {first_read, before_read}
                    or _click(node, 'LabyRoleRewardJoinedClose', ocr_texts.text('common.close')) is None
                    or _joined(node, name.removesuffix('CloseOnce')+'Identity') != _OLD):
                return None
            close, last_scene = task['id'], None
        elif name in (_SCENE, read_name, 'LabyScreenEntryObserved', 'LabyScreenGuildRead'):
            node = _action(task, 'DoNothing')
            if not node:
                if task['success'] or task['nodes'] or task['starts'] or task['actions'] or name == read_name:
                    return None
                continue
            if name == _SCENE:
                scene = _read(node, name)
                last_scene = scene.get('kind'), _frame(scene)
                if close and (last_scene[0] not in ('unknown', 'connecting', 'joined')
                              or followups and last_scene[0] != 'joined'):
                    return None
            if name == read_name:
                units = _joined(node, name)
                if not units:
                    return None
                if not close:
                    if units != _OLD:
                        return None
                    if task['id'] in (first_read, before_read):
                        old_ids.add(task['id'])
                else:
                    if (not last_scene or last_scene[0] != 'joined' or not last_scene[1]
                            or set(units) & owned or next_units is not None and next_units != units):
                        return None
                    next_units = units
                    followups.append(task['id'])
                    last_scene = None
        else:
            return None
    if (len(followups) < 2 or tasks[-2]['id'] != followups[-1]
            or any(tasks[-1][k] for k in ('nodes', 'starts', 'actions'))):
        return None
    return dict(unit_ids=next_units, select_task=tasks[1]['id'], close_task=close,
                first_followup_task=followups[0], last_followup_task=followups[-1], stop_task=tasks[-1]['id'])


def closed_tasks(owner, serial, source, kind):
    """Anchor an uninterrupted sequence to one scene frame on the bound device."""
    logs = owner/'native/maa'
    path = logs/'maafw.log'
    if not path.resolve().is_relative_to(owner.resolve()):
        return None
    raw = _content(path, _LIMIT)
    if b'[Logger] Close log' not in raw[-32768:] or source.encode() not in raw or not _serial(raw, serial):
        return None
    anchors = [(pid, stamp, row['task_id']) for pid, stamp, event, row in _events(raw, marker=source.encode())
               if event == _NODE and row.get('name') == _SCENE and
               _frame(_read(row, _SCENE)) == source and _read(row, _SCENE).get('kind') == kind]
    if len(anchors) != 1:
        return None
    pid, stamp, original = anchors[0]
    task_marker = f'"task_id":{original}'.encode()
    starts = [row for p, _, event, row in _events(raw, marker=task_marker)
              if p == pid and event == _START and row.get('task_id') == original]
    if len(starts) != 1:
        return None
    device = _device(starts[0])
    uuids = {serial, re.sub(r'[.:]', '', serial)} if re.fullmatch(r'\d+(?:\.\d+){3}:\d+', serial) else {serial}
    if device[0] not in uuids or not isinstance(device[1], str) or not device[1]:
        return None
    tasks = _tasks(_events(raw), pid, original, device)
    if tasks:
        return tasks, sha256(raw).hexdigest(), pid, stamp, device


def _archive(owner, context, intent, checkpoint):
    source, first, before = intent
    logs = owner/'native/maa'
    binding = context['binding']
    chain = closed_tasks(owner, binding['device'], source, 'event')
    if not chain:
        return None
    tasks, digest, pid, stamp, device = chain
    original = tasks[0]['id']
    origin = _action(tasks[0], 'DoNothing') if tasks else None
    event = _read(origin, _SCENE).get('payload', {}).get('event', {}) if origin else {}
    if (event.get('event_id') != 1112 or event.get('trusted') is not True
            or event.get('same_frame') is not True or event.get('frame_pixel_sha256') != source):
        return None
    result = _chain(tasks, first, before, set(context['state']['owned_unit_ids']))
    if not result:
        return None
    profile = _profile(sorted(logs.glob('maafw*.log')), pid, stamp, original, device, binding, checkpoint)
    if not profile:
        return None
    return dict(result, owner_run=owner.name, profile_task=profile[0], profile_sdk_sha256=profile[1],
                sdk_sha256=digest, source_frame=source, source_task=original,
                joined_before_task=before)


def read_event_join_followup(app_root, context, *, checkpoint):
    """Prove the old close was sent and return the otherwise untouched successor."""
    try:
        intent = _intent(context)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if not intent:
        return None
    found = []
    for owner in _runs(Path(app_root)/'.runtime/labyrinth-work/runs'):
        checkpoint()
        try:
            proof = _archive(owner, context, intent, checkpoint)
        except (AttributeError, BatchStopped, KeyError, OSError, TypeError, ValueError):
            continue
        if proof is not None:
            found.append(proof)
    if len(found) != 1:
        return None
    return dict(found[0], run_id=context['run_id'], revision=context['revision'],
                operation_id=context['pending']['id'], binding=context['binding'])
