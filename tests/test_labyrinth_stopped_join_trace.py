from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from pcr_maa.labyrinth import screen_account, screen_encounters, screen_opening_invite, screen_stopped_join_trace
from pcr_maa.labyrinth.config import Goal, Settings
from pcr_maa.labyrinth.screen_run_store import ScreenRunStore, existing_screen_context


BINDING = dict(server='cn', device='127.0.0.1:5555', account_id=42)
DEVICE = dict(uuid='1270015555', hash='controller')
SETTINGS = Settings((Goal(4, 1),), difficulty=5)
UNIT = 131701
ACTION = dict(type='close_joined', unit_ids=[UNIT])
JOINED = dict(scene='joined', handler='encounters', frame='3'*64,
              added_unit_ids=[UNIT], candidate_actions=[ACTION])
MAP = dict(scene='map', handler='map', region=2, unit_count=11)
NAMESPACE = 'LabyCharacters' + 'e'*32
PROCESS = b'[Px17][Tx8] '
STOP_THREAD = b'[Px17][Tx9] '


@pytest.fixture
def store(tmp_path):
    directory = tmp_path / 'journal'
    store = ScreenRunStore(directory, BINDING, SETTINGS.payload())
    selected = dict(type='select_unit', choice_num=1, unit_id=UNIT)
    source = dict(frame_sha256='6'*64, region=2, current=0, edges=[[0, 1]], unit_count=10)
    store.update(dict(run_id=store.run_id, challenge_kind='normal_challenge', challenge_region=2,
                      battle_started=True, move_target=dict(kind='normal', target=1, map=source,
                        recruit_win=dict(target=1, origin_frame=source['frame_sha256'], frame='7'*64)),
                      last_action=selected,
                      last_before=dict(scene='unit_choice', frame='2'*64, candidate_actions=[selected]),
                      last_after=dict(JOINED, frame='1'*64)))
    store.begin(ACTION, JOINED)
    return store


def _event(event, **payload):
    return (PROCESS + b'[MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] [msg='
            + event.encode() + b'] [details=' + json.dumps(payload, separators=(',', ':')).encode() + b']')


def _trace(store):
    task, stop, reco = 102, 104, 301
    entry = NAMESPACE + 'OpeningJoinedCloseOnce' + store.pending['id']
    control = dict(name='LabyRoleRewardJoinedClose', detail=dict(best=dict(text='关闭')))
    joined = dict(name=NAMESPACE + 'OpeningJoinedIdentity', detail=dict(best=dict(detail=dict(
        page='joined', joined_identity_schema='joined-fullpack-v1', roles_joined=['1317']))))
    return [
        PROCESS + b'[args_=["-s","127.0.0.1:5555","shell","cat"]]',
        _event('Tasker.Task.Starting', task_id=task, entry=entry, **DEVICE),
        _event('Node.PipelineNode.Starting', task_id=task, node_id=201, name=entry),
        _event('Node.NextList.Starting', task_id=task, name=entry),
        _event('Node.Recognition.Starting', task_id=task, reco_id=reco, name=entry),
        STOP_THREAD + b'[MaaTaskerPostStop] [tasker=true] | enter',
        STOP_THREAD + b'[MaaNS::TaskNS::Context::create] [id=104] [tasker=true]',
        _event('Node.Recognition.Succeeded', task_id=task, reco_id=reco, name=entry,
               reco_details=dict(algorithm='And', box=[610, 564, 55, 28], detail=[control, joined])),
        _event('Node.NextList.Failed', task_id=task, name=entry),
        PROCESS + f'need_to_stop [pretask.name={entry}] [task_id_={task}]'.encode(),
        _event('Tasker.Task.Succeeded', task_id=task, entry=entry, **DEVICE),
        _event('Tasker.Task.Starting', task_id=stop, entry='MaaTaskerPostStop', **DEVICE),
        _event('Tasker.Task.Succeeded', task_id=stop, entry='MaaTaskerPostStop', **DEVICE),
        PROCESS + b'[Logger] Close log',
    ]


def _write(root, messages, owner='b'*32):
    path = root / '.runtime/labyrinth-work/runs' / owner / 'native/maa/maafw.log'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'\n'.join(messages))


@pytest.mark.parametrize('case', ['good', 'full_role_id', 'action', 'controller_input', 'late_stop', 'open_log',
                                  'wrong_operation', 'wrong_role', 'wrong_device', 'duplicate_archive',
                                  'conflicting_archive'])
def test_native_archive_proves_only_the_bound_unissued_close(tmp_path, store, case):
    log = _trace(store)
    if case == 'action':
        log.insert(8, _event('Node.Action.Starting', task_id=102))
    elif case == 'controller_input':
        log.insert(8, _event('Controller.Action.Starting', action='Click'))
    elif case == 'late_stop':
        log[5:8] = log[7:8] + log[5:7]
    elif case == 'open_log':
        log.pop()
    elif case == 'wrong_operation':
        log = [line.replace(store.pending['id'].encode(), b'a'*32) for line in log]
    elif case == 'wrong_role':
        log[7] = log[7].replace(b'1317', b'1318')
    elif case == 'full_role_id':
        log[7] = log[7].replace(b'"1317"', b'"131701"')
    elif case == 'wrong_device':
        log[0] = log[0].replace(b'5555', b'5556')
    elif case == 'duplicate_archive':
        _write(tmp_path, log, 'c'*32)
    elif case == 'conflicting_archive':
        _write(tmp_path, log[:-1], 'c'*32)
    _write(tmp_path, log)
    context = existing_screen_context(store.directory, BINDING['server'], BINDING['device'])
    proof = screen_stopped_join_trace.read_stopped_join(tmp_path, context, checkpoint=lambda: None)
    if case in ('good', 'full_role_id'):
        assert (proof['task_id'], proof['stop_task_id'], proof['owner_run']) == (102, 104, 'b'*32)
    else:
        assert proof is None


def test_dispatch_marks_the_original_native_entry_with_the_persisted_operation(monkeypatch, store):
    port = SimpleNamespace(progress=dict(store.state, pending=store.pending), last_scene='joined')
    monkeypatch.setattr(screen_encounters, 'observe', lambda *args: JOINED)
    monkeypatch.setattr(screen_opening_invite, 'close_joined_once', lambda _, units, **details: (units, details))
    assert screen_encounters.dispatch(port, ACTION, JOINED) == ([UNIT], {'operation_id': store.pending['id']})
    port.progress.pop('pending')
    assert screen_encounters.dispatch(port, ACTION, JOINED) == ([UNIT], {})


@pytest.mark.parametrize('case', ['good', 'changed_frame', 'changed_role', 'changed_account', 'changed_settings',
                                  'missing_account', 'map_without_account'])
def test_owner_reopens_only_the_exact_unissued_close_and_keeps_original_pending(tmp_path, monkeypatch, store, case):
    _write(tmp_path, _trace(store))
    original = deepcopy(store.pending)
    original_bytes = store.path.read_bytes()
    joined = deepcopy(JOINED)
    if case == 'changed_frame':
        joined['frame'] = '4'*64
    if case == 'changed_role':
        joined['added_unit_ids'] = [UNIT+100]
    if case in ('missing_account', 'map_without_account'):
        monkeypatch.setattr(screen_stopped_join_trace, 'read_stopped_join',
                            lambda *args, **kwargs: pytest.fail('the account must be explicit before archive lookup'))
    observations = {'good': [joined, MAP, joined], 'map_without_account': [MAP]}
    seen = iter(observations.get(case, [joined]))
    clicks = []
    settings = Settings((Goal(4, 2),), difficulty=5) if case == 'changed_settings' else SETTINGS
    port = SimpleNamespace(progress={}, tasker=SimpleNamespace(), stop=lambda: False, settings=settings,
                           observe=lambda **_: next(seen), reconcile=lambda *args: args == (ACTION, JOINED, MAP))
    port.set_progress = lambda progress: setattr(port, 'progress', progress)
    def close(owner, units, *, expected_frame):
        assert owner is port and units == [UNIT] and expected_frame == JOINED['frame']
        assert store.path.read_bytes() == original_bytes
        assert (store.directory / 'stopped-join-recovery' / (original['id'] + '.json')).is_file()
        clicks.append(units)
    monkeypatch.setattr(screen_opening_invite, 'close_joined_once', close)
    args = (port, tmp_path, store.directory, BINDING['server'], BINDING['device'])
    account_by_case = {'changed_account': 43, 'missing_account': None, 'map_without_account': None}
    returned = screen_account.read_formation_continuation(*args, expected_account=account_by_case.get(case, 42))
    if case == 'good':
        assert returned['observed'] == MAP and returned['operation_id'] == original['id']
        assert screen_account.read_formation_continuation(*args, expected_account=42) is None
        assert clicks == [[UNIT]]
    elif case == 'map_without_account':
        assert returned['observed'] == MAP and returned['operation_id'] == original['id'] and not clicks
    else:
        assert returned is None and not clicks and not (store.directory / 'stopped-join-recovery').exists()
    assert store.path.read_bytes() == original_bytes
