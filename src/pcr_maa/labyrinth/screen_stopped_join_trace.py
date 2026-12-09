"""Recover an ordinary battle reward close cancelled before any input."""
from hashlib import sha256
import json
from pathlib import Path
import re

from ..character.catalog import game_unit_id
from ..preset_execution import Journal
from .batch import BatchStopped
from .screen_archived_join import _content, _runs
from .screen_joined_resume import _observed_acquisition, battle_join
from .screen_run_store import _valid_id, _write, existing_screen_context
from .screen_unissued_move_trace import _EVENT


_START = 'Tasker.Task.Starting'
_DONE = 'Tasker.Task.Succeeded'
_STOP = 'MaaTaskerPostStop'
_OWNER = re.compile(rb'\[Px\d+\]')
_THREAD = re.compile(rb'\[Px\d+\]\[Tx\d+\]')


def stopped_join_units(state, pending):
    if (not battle_join(state, pending) or state.get('external_run') or state.get('shop_balance_due') is not None
            or state['move_target'].get('kind') != 'normal' or state.get('challenge_kind') != 'normal_challenge'
            or not _valid_id(pending.get('id'))):
        return None
    action, before = pending['action'], pending['before']
    if before.get('candidate_actions') != [action]:
        return None
    return _observed_acquisition(state, pending)


def _identity(row, entry, units):
    result = row.get('reco_details') or {}
    checks = result.get('detail')
    if result.get('algorithm') != 'And' or not result.get('box') or not isinstance(checks, list) or len(checks) != 2:
        return False
    close, joined = checks
    best_close = close.get('detail', {}).get('best') or {}
    best_join = (joined.get('detail', {}).get('best') or {}).get('detail') or {}
    roles = best_join.get('roles_joined')
    return (close.get('name') == 'LabyRoleRewardJoinedClose' and best_close.get('text') == '关闭'
            and joined.get('name') == entry.split('OpeningJoinedCloseOnce')[0] + 'OpeningJoinedIdentity'
            and best_join.get('page') == 'joined' and best_join.get('joined_identity_schema') == 'joined-fullpack-v1'
            and isinstance(roles, list) and len(roles) == 1 and game_unit_id(roles[0]) == units[0])


def _sdk(raw, entry_pattern, serial, units):
    if b'[Logger] Close log' not in raw[-32768:]:
        return None
    serial_bytes = json.dumps(serial, ensure_ascii=True).encode()
    if b'[args_=["-s",' + serial_bytes + b',' not in raw:
        return None
    uuids = {serial}
    if re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}:[0-9]+', serial):
        uuids.add(re.sub(r'[.:]', '', serial))
    events = []
    lines = raw.splitlines()
    process = None
    for index, line in enumerate(lines):
        if b'MaaNS::EventDispatcher::notify] !!!OnEventNotify!!!' not in line:
            continue
        match = _EVENT.search(line)
        if not match:
            if events:
                return None
            continue
        event, row = match[1].decode('ascii'), json.loads(match[2])
        if not events and not (event == _START and entry_pattern.fullmatch(row.get('entry', ''))):
            continue
        owner = _OWNER.search(line)
        if not owner or process is not None and owner[0] != process:
            return None
        process = owner[0]
        if (event.startswith('Node.Action.')
                or event.startswith('Controller.Action.') and row.get('action') not in ('Screencap', 'screencap')
                or (row.get('action_details') or {}).get('action') not in (None, 'DoNothing')):
            return None
        events.append((index, event, row))

    tasks = [(index, event, row.get('entry'), row.get('task_id'), row.get('uuid'), row.get('hash'))
             for index, event, row in events if event.startswith('Tasker.Task.')]
    if len(tasks) < 4 or len(tasks) % 2:
        return None
    begun, ended = tasks[:2]
    entry, task, uuid, device_hash = begun[2:]
    if (ended[1:] != (_DONE, entry, task, uuid, device_hash) or uuid not in uuids
            or not isinstance(device_hash, str) or not device_hash or type(task) is not int or task <= 0):
        return None
    previous = task
    for start, end in zip(tasks[2::2], tasks[3::2]):
        stop = start[3]
        if (start[1:] != (_START, _STOP, stop, uuid, device_hash) or end[1:] != (_DONE, _STOP, stop, uuid, device_hash)
                or type(stop) is not int or stop <= previous):
            return None
        previous = stop

    stages = [(index, event, row) for index, event, row in events
              if row.get('task_id') == task and event.startswith(('Node.PipelineNode.', 'Node.Recognition.', 'Node.NextList.'))]
    if [event for _, event, _ in stages] != ['Node.PipelineNode.Starting', 'Node.NextList.Starting',
            'Node.Recognition.Starting', 'Node.Recognition.Succeeded', 'Node.NextList.Failed']:
        return None
    _, _, node = stages[0]
    recog_start, _, first = stages[2]
    recog_end, _, final = stages[3]
    reco = first.get('reco_id')
    if (any(row.get('name') != entry for _, _, row in stages)
            or type(node.get('node_id')) is not int or node['node_id'] <= 0
            or type(reco) is not int or reco <= 0 or final.get('reco_id') != reco or not _identity(final, entry, units)):
        return None

    # The first stop must be requested during the guard and cancel that task.
    stop = tasks[2][3]
    request = None
    for line in lines[recog_start + 1:recog_end]:
        thread = _THREAD.search(line)
        if not thread or not thread[0].startswith(process):
            continue
        if b'[MaaTaskerPostStop] [tasker=true] | enter' in line:
            request = thread[0]
        if request == thread[0] and f'::Context::create] [id={stop}] [tasker=true]'.encode() in line:
            break
    else:
        return None
    if not any(f'need_to_stop [pretask.name={entry}] [task_id_={task}]'.encode() in line
               for line in lines[recog_end + 1:ended[0]]):
        return None
    return dict(task_id=task, entry=entry, stop_task_id=stop, sdk_sha256=sha256(raw).hexdigest())


def read_stopped_join(app_root, context, *, checkpoint):
    pending, binding = context['pending'], context['binding']
    units = stopped_join_units(context['state'], pending)
    if not units:
        return None
    suffix = 'OpeningJoinedCloseOnce' + pending['id']
    pattern = re.compile(r'LabyCharacters[0-9a-f]{32}' + suffix)
    found = None
    for owner in _runs(Path(app_root) / '.runtime/labyrinth-work/runs'):
        checkpoint()
        path = owner / 'native/maa/maafw.log'
        if not path.is_file() or not path.resolve().is_relative_to(owner.resolve()):
            continue
        try:
            raw = _content(path, 32 * 1024**2)
            if suffix.encode() not in raw:
                continue
            proof = _sdk(raw, pattern, binding['device'], units)
        except (AttributeError, KeyError, OSError, TypeError, ValueError, BatchStopped):
            return None
        if not proof or found is not None:
            return None
        found = dict(proof, owner_run=owner.name)
    return found


def claim_stopped_join(directory, context, seen, proof):
    """Record the one recovery attempt while leaving the original intent pending."""
    pending, binding = context['pending'], context['binding']
    units = stopped_join_units(context['state'], pending)
    before = pending['before']
    if (not units or not proof or any(seen.get(key) != before.get(key) for key in
            ('handler', 'scene', 'frame', 'added_unit_ids', 'candidate_actions'))):
        return False
    directory = Path(directory)
    with Journal(directory / 'write-lock').locked():
        if existing_screen_context(directory, binding['server'], binding['device']) != context:
            return False
        path = directory / 'stopped-join-recovery' / (pending['id'] + '.json')
        if path.exists():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, dict(run_id=context['run_id'], revision=context['revision'], operation_id=pending['id'],
                          binding=binding, source_frame=before['frame'], original_sdk=proof))
    return True
