"""Offline confirmation timing, including successful results returned too late."""
from types import SimpleNamespace as NS

import pytest

from pcr_maa import native, player_log
from pcr_maa.labyrinth import autoplay, character_recognition as cr, opening, scene
from test_labyrinth_joined_confirmation import callback, receipt
from test_labyrinth_scene_budgets import SlowOwner, runtime, slow


@pytest.fixture
def confirmation(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    result = callback(monkeypatch)
    evidence = receipt(result.detail)
    state = NS(scene_seconds=1.852, read_seconds=1.198, stop=False, stop_on_read=False,
        budgets=[], inputs=[])

    def checkpoint():
        if state.stop:
            raise scene.BatchStopped('stopped')

    def observe(**kwargs):
        state.budgets.append(native.RUN_DEADLINE.get())
        slow.now += state.scene_seconds
        return scene.Scene('joined', evidence, {})

    view = runtime(NS())
    view.observe = observe
    view.perform = lambda *args, **kwargs: state.inputs.append(args)
    monkeypatch.setattr(scene, 'MaaSceneRuntime', lambda *args, **kwargs: view)
    characters = cr.MaaCharacters.__new__(cr.MaaCharacters)

    def read(suffix, params):
        assert suffix == 'Read' and params['page'] == 'joined'
        state.budgets.append(native.RUN_DEADLINE.get())
        slow.now += state.read_seconds
        state.stop = state.stop_on_read
        return result.detail, evidence

    characters.run = read
    state.port = opening.MaaOpening(NS(), lambda **kwargs: kwargs, characters=characters)
    state.batch = NS(checkpoint=checkpoint, stopped=lambda: state.stop,
        observation=lambda value, **kwargs: value)
    state.evidence = evidence
    return state


@pytest.mark.parametrize('scene_seconds,read_seconds', [(1.852, 1.198), (1.799, 1.260), (3.2, 5), (20, 10.1), (44, 11.9)])
def test_opening_accepts_slow_confirmed_identities(confirmation, slow, scene_seconds, read_seconds):
    value = confirmation
    value.scene_seconds, value.read_seconds = scene_seconds, read_seconds
    assert value.port._wait_invitation_joined(value.batch, 1, dict(operation_id='offline')) == value.evidence
    assert slow.now > 3 and value.budgets == pytest.approx([45, scene_seconds + 12])
    assert value.inputs == [] and native.RUN_DEADLINE.get() == float('inf')


@pytest.mark.parametrize('scene_seconds,read_seconds,stopped', [
    (1.852, 12.1, False), (1.852, 1.198, True), (1.852, 12.1, True), (44, 12.1, False)])
def test_opening_rejects_late_result_and_stop_without_input(confirmation, scene_seconds, read_seconds, stopped):
    value = confirmation
    value.scene_seconds = scene_seconds
    value.read_seconds, value.stop_on_read = read_seconds, stopped
    with pytest.raises(scene.BatchStopped, match='^stopped$' if stopped else '^character_readback_unknown$'):
        value.port._wait_invitation_joined(value.batch, 1, dict(operation_id='offline'))
    assert value.inputs == [] and value.budgets == pytest.approx([45, scene_seconds + 12])
    assert native.RUN_DEADLINE.get() == float('inf')


@pytest.mark.parametrize('parent', [.5, 2.5])
def test_opening_never_extends_parent_deadline(confirmation, parent):
    value = confirmation
    token = native.RUN_DEADLINE.set(parent)
    try:
        reason = 'opening_readback_unknown' if parent < value.scene_seconds else 'character_readback_unknown'
        with pytest.raises(scene.BatchStopped, match='^' + reason + '$'):
            value.port._wait_invitation_joined(value.batch, 1, dict(operation_id='offline'))
        assert value.budgets == [parent] * (1 if parent < value.scene_seconds else 2)
        assert value.inputs == [] and native.RUN_DEADLINE.get() == parent
    finally:
        native.RUN_DEADLINE.reset(token)


@pytest.mark.parametrize('parent', [2, float('inf')])
def test_opening_other_joined_read_uses_normal_identity_budget(confirmation, parent):
    value = confirmation
    value.read_seconds = 3.1
    value.port._install_joined = lambda: None
    token = native.RUN_DEADLINE.set(parent)
    try:
        if parent == 2:
            with pytest.raises(scene.BatchStopped, match='^character_readback_unknown$'):
                value.port.observe_joined(value.batch, 1)
        else:
            assert value.port.observe_joined(value.batch, 1)['layout'] == 'joined3'
        assert value.budgets == [min(parent, 12)] and value.inputs == []
        assert native.RUN_DEADLINE.get() == parent
    finally:
        native.RUN_DEADLINE.reset(token)


@pytest.mark.parametrize('seconds', [12.096, 19.8])
def test_runner_observation_uses_full_scene_budget(slow, seconds):
    owner = SlowOwner(slow, seconds=seconds, kind='map')
    runner = autoplay.AutoplayRunner.__new__(autoplay.AutoplayRunner)
    runner.runtime, runner.stamp = runtime(owner), lambda **kwargs: kwargs
    batch = NS(checkpoint=lambda: None, observation=lambda *args, **kwargs: None)
    assert runner._observe(batch, NS(enter_id=1)).kind == 'map'
    assert owner.observations == [(20, scene._probe_scope(set(scene._RULES)))]
    assert owner.inputs == [] and owner.stops == 0
    assert native.RUN_DEADLINE.get() == float('inf')


def test_native_delayed_opening_confirmation_has_zero_inputs(tmp_path, monkeypatch):
    import time
    import numpy as np
    from pcr_maa.replay import SavedImages
    result = callback(monkeypatch)

    def read_scene(self, context, argv):
        time.sleep(1.852)
        return self.AnalyzeResult([0, 0, 1280, 720], dict(kind='joined', payload={}))

    def read_characters(self, context, argv):
        time.sleep(1.198)
        return result

    monkeypatch.setattr(scene.SceneRecognition, 'analyze', read_scene)
    monkeypatch.setattr(cr.CharacterRecognition, 'analyze', read_characters)
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    resource = native.load_resource()
    controller = SavedImages([[np.zeros((720, 1280, 3), np.uint8)]])
    owner = native.bind(resource, controller)
    characters = cr.MaaCharacters(owner)
    port = opening.MaaOpening(owner, lambda **kwargs: kwargs, characters=characters)
    try:
        batch = NS(checkpoint=lambda: None, stopped=lambda: False)
        started = time.monotonic()
        actual = port._wait_invitation_joined(batch, 1, dict(operation_id='offline'))
        from pcr_maa.labyrinth.portrait_cache import joined_portrait_readback
        _, people = joined_portrait_readback(actual)
        assert [p.character_id for p in people] == ['1025', '1308', '1145']
        assert time.monotonic() - started >= 3.05
        assert controller.clicks == [] and controller.swipes == []
    finally:
        assert native.wait_job(owner.post_stop(), seconds=10).succeeded


# v0.2.9 player log 072ac9b6: after the third opening pick the counter and the
# selection badge arrived on different frames, and one full-card read took 7 s.
# Three reads needed 3/7/3 s, so the shared 12 s wait killed the last one.
EXPECTED_SELECTION = ['1213', '1308', '1335']


class SlowSelectionReads:
    """MaaCharacters.read stand-in with a per-frame cost on the offline clock."""

    def __init__(self, clock, frames):
        self.clock, self.frames = clock, list(frames)
        self.budgets, self.costs = [], []

    def __call__(self, batch, page, **options):
        observation, seconds = self.frames.pop(0)
        self.budgets.append(native.RUN_DEADLINE.get())
        if self.clock.now + seconds > native.RUN_DEADLINE.get():
            # The business deadline stops the in-flight read; the wait reports an
            # unreadable selection instead of accepting a late frame.
            self.clock.now = native.RUN_DEADLINE.get()
            raise cr.BatchStopped('character_readback_unknown')
        self.clock.now += seconds
        self.costs.append(seconds)
        return observation, {}


def selection_frames():
    return [
        (dict(count=3, selected=EXPECTED_SELECTION[:2], stable=False, cards=[]), 3.),
        (dict(count=3, selected=list(EXPECTED_SELECTION), stable=False, cards=[]), 7.),
        (dict(count=3, selected=list(EXPECTED_SELECTION), stable=True, cards=[]), 3.),
    ]


def selection_predicate(value):
    return value['count'] == 3 and set(value['selected']) == set(EXPECTED_SELECTION)


def selection_characters(reads):
    characters = cr.MaaCharacters.__new__(cr.MaaCharacters)
    characters.read = reads
    characters.tasker = NS()
    return characters


def test_three_slow_frames_fit_the_selection_confirmation_budget(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    assert cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS > 2 * cr.READ_TIMEOUT_SECONDS
    reads = SlowSelectionReads(slow, selection_frames())
    value, receipt = selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
        selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
    assert value['stable'] and set(value['selected']) == set(EXPECTED_SELECTION)
    assert reads.budgets == [cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS] * 3
    assert reads.costs == [3., 7., 3.] and slow.now == pytest.approx(13.)
    assert receipt == {} and native.RUN_DEADLINE.get() == float('inf')


def test_old_shared_twelve_second_wait_cuts_the_third_slow_frame(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    reads = SlowSelectionReads(slow, selection_frames())
    with pytest.raises(cr.BatchStopped, match='^character_readback_unknown$'):
        selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
            selection_predicate, timeout=12)
    assert reads.budgets == [12., 12., 12.] and reads.costs == [3., 7.]
    assert slow.now == pytest.approx(12.) and native.RUN_DEADLINE.get() == float('inf')


def test_selection_confirmation_never_extends_parent_deadline(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    reads = SlowSelectionReads(slow, selection_frames())
    parent = 5.
    token = native.RUN_DEADLINE.set(parent)
    try:
        with pytest.raises(cr.BatchStopped, match='^character_readback_unknown$'):
            selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
                selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
        assert reads.budgets == [parent, parent] and slow.now == pytest.approx(parent)
        assert native.RUN_DEADLINE.get() == parent
    finally:
        native.RUN_DEADLINE.reset(token)


def test_selection_confirmation_keeps_stop_priority(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    reads = SlowSelectionReads(slow, selection_frames())
    state = NS(stop=False)

    def checkpoint():
        if state.stop:
            raise cr.BatchStopped('stopped')

    def predicate(value):
        state.stop = True
        return True

    with pytest.raises(cr.BatchStopped, match='^stopped$'):
        selection_characters(reads).wait_for(NS(checkpoint=checkpoint), 'opening', predicate,
            timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
    assert reads.costs == [3., 7., 3.] and slow.now == pytest.approx(13.)
    assert native.RUN_DEADLINE.get() == float('inf')


def test_opening_invite_uses_the_selection_confirmation_budget(monkeypatch):
    from pcr_maa.labyrinth.batch import BatchStopped
    from pcr_maa.labyrinth.config import Goal, Settings
    waits = []

    class Characters:
        namespace = 'LabyCharacters' + 'c' * 32

        def read(self, batch, page, **options):
            return dict(count=0, selected=[], cards=[], required_count=3, stable=True), {}

        def run(self, suffix, params, *, input=False):
            return (None, dict(native_ok=True)) if input else (dict(count=0, selected=[]), {})

        def wait_for(self, batch, page, predicate, **options):
            waits.append((page, dict(options)))
            raise BatchStopped('stopped')

    class Navigation:
        def __init__(self, *args, **kwargs):
            pass

        def seek(self, batch, enter_id, page, observation, targets, *, filters=()):
            matches = [dict(character_id=role, trusted=True, selected=False) for role in targets]
            return observation, matches

    monkeypatch.setattr(cr, 'CharacterNavigation', Navigation)
    port = opening.MaaOpening(NS(resource=NS(override_pipeline=lambda nodes: True)),
        lambda **fields: fields, characters=Characters())
    port._run = lambda *args, **kwargs: {}
    batch = NS(checkpoint=lambda: None, transaction=lambda kind, fields, send: send('offline'),
        observation=lambda value, **kwargs: value, settings=Settings((Goal(1, 1),)))
    with pytest.raises(BatchStopped, match='^stopped$'):
        port.invite(batch, 7, guild_id=1, slots=(('1075',), ('1351',), ('1059',)))
    assert waits and waits[0][0] == 'opening'
    assert waits[0][1]['timeout'] == cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS


# A stalled native dispatch (the shop read-stall class) must not turn a selection
# confirmation into an immediate stop: one read-only frame may be re-issued once
# the stopped owner is proven idle.  Inputs are never repeated.
class StalledSelectionReads(SlowSelectionReads):
    """The first confirmation frame overruns its dispatch; later frames read."""

    def __init__(self, clock, frames, *, stalls=1, stop_idle=True):
        super().__init__(clock, frames)
        self.stalls, self.stop_idle = stalls, stop_idle

    def __call__(self, batch, page, **options):
        if self.stalls > 0:
            self.stalls -= 1
            self.budgets.append(native.RUN_DEADLINE.get())
            # read() bounds one dispatch to its single-read slot; the stall spends
            # that slot and the owner stops with idle evidence.
            self.clock.now = min(self.clock.now + cr.READ_TIMEOUT_SECONDS,
                                 native.RUN_DEADLINE.get())
            error = RuntimeError('Native task exceeded 90 seconds or inspection deadline')
            error.native_task = ('LabyCharacters' + 'd' * 32 + 'Read', 41)
            error.native_stop = dict(requested=True, stop_completed=True, idle=self.stop_idle)
            error.native_action_started = False
            raise cr.BatchStopped('character_readback_unknown') from error
        return super().__call__(batch, page, **options)


def confirmed_frame(seconds=3.):
    return (dict(count=3, selected=list(EXPECTED_SELECTION), stable=True, cards=[]), seconds)


def test_stalled_confirmation_frame_is_read_again_once(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    messages = []
    monkeypatch.setattr(player_log, 'text', messages.append)
    reads = StalledSelectionReads(slow, [confirmed_frame()])
    value, _ = selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
        selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
    assert value['stable'] and set(value['selected']) == set(EXPECTED_SELECTION)
    assert reads.budgets == [cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS] * 2
    assert slow.now == pytest.approx(cr.READ_TIMEOUT_SECONDS + 3.)
    assert native.RUN_DEADLINE.get() == float('inf') and not native.tasker_blocked(reads)
    message, = messages
    assert '已完成观察=0' in message and '将重读一帧' in message
    assert '原生任务=LabyCharacters' in message and 'task=41，停止后空闲=是' in message


def test_confirmation_never_retries_a_quarantined_owner(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    messages = []
    monkeypatch.setattr(player_log, 'text', messages.append)
    reads = StalledSelectionReads(slow, [confirmed_frame()], stop_idle=False)
    with pytest.raises(cr.BatchStopped, match='^character_readback_unknown$'):
        selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
            selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
    assert reads.budgets == [cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS]
    assert native.RUN_DEADLINE.get() == float('inf')
    message, = messages
    assert '停止后空闲=否' in message and '将重读一帧' not in message


def test_confirmation_retries_one_stall_only(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    messages = []
    monkeypatch.setattr(player_log, 'text', messages.append)
    reads = StalledSelectionReads(slow, [], stalls=2)
    with pytest.raises(cr.BatchStopped, match='^character_readback_unknown$'):
        selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
            selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
    assert reads.budgets == [cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS] * 2
    retry, final = messages
    assert '将重读一帧' in retry and '将重读一帧' not in final
    assert '停止后空闲=是' in retry and '停止后空闲=是' in final
    assert native.RUN_DEADLINE.get() == float('inf')


def test_confirmation_has_no_retry_without_remaining_budget(slow, monkeypatch):
    import time
    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    messages = []
    monkeypatch.setattr(player_log, 'text', messages.append)
    reads = StalledSelectionReads(slow, [confirmed_frame()])
    parent = 10.
    token = native.RUN_DEADLINE.set(parent)
    try:
        with pytest.raises(cr.BatchStopped, match='^character_readback_unknown$'):
            selection_characters(reads).wait_for(NS(checkpoint=lambda: None), 'opening',
                selection_predicate, timeout=cr.SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
        assert reads.budgets == [parent] and slow.now == pytest.approx(parent)
        message, = messages
        assert '停止后空闲=是' in message and '将重读一帧' not in message
    finally:
        native.RUN_DEADLINE.reset(token)


@pytest.mark.parametrize('page, tab', [('battle', None), ('boss', 2)])
def test_team_toggle_confirms_after_a_later_read_stalls(page, tab, slow, monkeypatch):
    import time

    from pcr_maa.labyrinth.team_execution import MaaTeam

    monkeypatch.setattr(time, 'monotonic', slow.monotonic)
    before = ['1047', '1068']
    desired = ['1068']

    def frame(selected, *, stable=True):
        return dict(selected=selected, count=len(selected), stable=stable, boss_tab=tab,
                    members=[dict(trusted=True) for _ in selected], members_only=True)

    stalled = StalledSelectionReads(slow, [(frame(desired), 2.)])
    first = SlowSelectionReads(slow, [(frame(desired, stable=False), 2.)])
    reads = []
    inputs = []
    acknowledgments = []

    def read(batch, selected_page, **options):
        assert selected_page == page and options['roster'] == tuple(before)
        if not options.get('members_only'):
            return frame(desired), {'native_ok': True}
        reads.append(selected_page)
        return (first if len(reads) == 1 else stalled)(batch, selected_page, **options)

    def run(suffix, params, *, input):
        assert input and params['expected_selected'] == before
        assert params.get('expected_tab') == tab
        inputs.append((suffix, params['role_id']))
        return None, {'native_ok': True}

    characters = selection_characters(read)
    characters.run = run
    team = MaaTeam(NS(), lambda **values: values, before, optimizer=NS(), characters=characters)
    batch = NS(checkpoint=lambda: None, transaction=lambda kind, fields, send: send('single-input'),
               observation=lambda value, **fields: acknowledgments.append(value))

    actual, receipt = team._edit(batch, 297, 50801, page, desired, frame(before))

    assert actual['selected'] == desired and receipt['native_ok']
    assert inputs == [('ToggleOnce', '1047')]
    assert len(reads) == 3 and slow.now == pytest.approx(cr.READ_TIMEOUT_SECONDS + 4.)
    assert [value['operation_id'] for value in acknowledgments if value['selection_verified']] == ['single-input']


@pytest.mark.parametrize('page,stalls,deadline,slots,recovered', [
    ('opening', (), 60, [12], True),
    ('opening', (True,), 60, [12, 24], True),
    ('reward', (True,), 60, [12, 24], True),
    ('joined', (True,), 60, [12, 24], True),
    ('opening', (False,), 60, [12], False),
    ('opening', (True, True), 60, [12, 24], False),
    ('opening', (True,), 8, [8], False),
])
def test_successor_probe_bounds_stall_recovery(slow, page, stalls, deadline, slots, recovered):
    characters = cr.MaaCharacters.__new__(cr.MaaCharacters)
    characters.tasker = NS()
    observation = dict(page=page)
    reads = []
    pending_stalls = iter(stalls)

    def run(suffix, params, *, input=False):
        assert suffix == 'Read' and params['page'] == page and not input
        reads.append(native.RUN_DEADLINE.get())
        idle = next(pending_stalls, None)
        if idle is not None:
            slow.now = native.RUN_DEADLINE.get()
            error = RuntimeError('Native task exceeded 90 seconds or inspection deadline')
            error.native_task = ('LabyCharactersRead', 41)
            error.native_stop = dict(idle=idle)
            raise error
        return observation, {}

    characters.run = run
    batch = NS(checkpoint=lambda: None)
    token = native.RUN_DEADLINE.set(deadline)
    try:
        if recovered:
            assert characters.probe(batch, page) is observation
        else:
            with pytest.raises(RuntimeError, match='Native task exceeded'):
                characters.probe(batch, page)
        assert reads == slots
        assert native.RUN_DEADLINE.get() == deadline
    finally:
        native.RUN_DEADLINE.reset(token)
