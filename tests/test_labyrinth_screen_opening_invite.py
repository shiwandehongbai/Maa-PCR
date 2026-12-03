from types import SimpleNamespace

import pytest

from pcr_maa.labyrinth import screen_opening_invite as opening
from test_labyrinth_opening_clipped_cards import saved


def fixture_port(selected=(), visible=('1075', '1059'), **fields):
    cards = [dict(character_id=uid, trusted=True, selected=True) for uid in selected]
    cards.extend(dict(character_id=uid, trusted=True, selected=False) for uid in visible)
    view = dict(required_count=3, count=len(selected), stable=True, selected=list(selected),
                filter='ALL', scrollbar=dict(can_scroll=True, position=0.), cards=cards, **fields)
    calls = []

    def run(node, params, *, input=False):
        calls.append((node, params, input))
        return view, dict(native_ok=True)

    progress = dict(guild_id=1, opening_active=True, opening_selected=[])
    port = SimpleNamespace(progress=progress, characters=SimpleNamespace(run=run),
                           settings=SimpleNamespace(strategy=SimpleNamespace(
                               opening_rosters={}, guild_units={})))
    return port, view, calls


def read(port):
    return opening.observe(port, SimpleNamespace(kind='free_role_reward'))


def test_pending_paid_entry_uses_unrestricted_portraits_and_all_ten_guilds():
    port, view, calls = fixture_port(visible=('1021', '1025', '1028'))
    port.progress.update(guild_id=3, opening_active=False,
                         pending_action=dict(type='confirm_departure', guild_id=3, difficulty=2))
    rosters = {str(i): [str(2000+i)] for i in range(1, 11)}
    rosters['3'] = ['1021','1025','1028','1085']
    port.settings.strategy.guild_units = rosters
    observed = read(port)
    assert observed['actual_guild_id'] == 3 and observed['observed_roster_ids'] == ['1021','1025','1028']
    assert 'expected_roster' not in calls[-1][1]
    rosters['2'] = rosters['3']
    assert read(port)['scene'] == 'unknown'
    rosters.pop('2')
    assert read(port)['scene'] == 'unknown'
    rosters['2'] = ['2042']
    view['cards'].pop()
    assert read(port)['scene'] == 'unknown'

def test_native_read_select_and_invite_require_real_successors():
    port, view, calls = fixture_port()
    empty = read(port)
    select = opening.choose(port, empty, port.progress, None)
    assert select == dict(guild_id=1, type='opening_select', role='1075', expected_after=['1075'])
    assert opening.dispatch(port, select, empty)['native_ok']
    assert calls[-1] == ('ToggleOnce', dict(page='opening', mode='toggle', role_id='1075',
                                             expected_selected=[]), True)
    assert not opening.reconcile(select, empty, empty)
    view['count'], view['selected'] = 1, ['1075']
    view['cards'][0]['selected'] = True
    assert opening.reconcile(select, empty, read(port))

    selected = ['1059', '1075', '1351']
    port.progress['opening_selected'] = selected
    view.update(count=3, selected=['1075'])
    full = read(port)
    invite = opening.choose(port, full, port.progress, None)
    assert invite == dict(guild_id=1, type='opening_invite', expected_after=selected)
    opening.dispatch(port, invite, full)
    assert calls[-1][0] == 'InviteOnce' and calls[-1][1]['expected_selected'] == selected
    joined = dict(scene='opening', guild_id=1, opening_step='joined', joined_ids=[105901, 107501, 135101])
    assert opening.reconcile(invite, full, joined)
    assert not opening.reconcile(invite, full, dict(joined, joined_ids=[102501,105901,107501]))
    assert not opening.reconcile(invite, full, dict(scene='map'))
    close = opening.choose(port, joined, port.progress, None)
    assert not opening.reconcile(close, joined, dict(scene='map'))
    assert opening.reconcile(close, joined, dict(scene='map', region=1, position={'current': 1}))


def test_offscreen_members_require_previous_selection_and_new_member_visible():
    port, view, _ = fixture_port()
    view['count'] = 2
    assert read(port)['scene'] == 'unknown'
    port.progress['opening_selected'] = ['1059', '1075']
    before = read(port)
    view.update(count=3, selected=['1351'])
    after = read(port)
    action = dict(type='opening_select', guild_id=1, role='1351', expected_after=['1059','1075','1351'])
    assert opening.reconcile(action, before, after)
    assert not opening.reconcile(action, before, dict(after, visible_selected=[]))
    view.update(count=1, selected=['1351'])
    assert read(port)['scene'] == 'unknown'


def test_opening_not_reused_for_an_event_or_incomplete_selection():
    port, view, calls = fixture_port()
    port.progress['opening_active'] = False
    assert read(port) is None and not calls
    port.progress['pending'] = dict(action=dict(type='select_guild'))
    assert read(port)
    view['required_count'] = 1
    assert read(port)['scene'] == 'unknown'
    view['required_count'] = 3
    view['cards'][0].update(selected=True, trusted=False)
    assert read(port)['scene'] == 'unknown'


def test_scroll_is_one_input_and_must_move_in_expected_direction():
    port, view, calls = fixture_port(visible=('1090',))
    before = read(port)
    action = opening.choose(port, before, port.progress, None)
    assert action['type'] == 'opening_scroll' and action['direction'] == 'down'
    opening.dispatch(port, action, before)
    assert calls[-1][0] == 'ScrollOnce'
    assert not opening.reconcile(action, before, before)
    view['scrollbar']['position'] = 1.
    after = read(port)
    assert opening.reconcile(action, before, after)
    port.progress['last_action'] = action
    assert opening.choose(port, after, port.progress, None) is None


@pytest.mark.parametrize('guild,ids,accepted', [(1, [106801], False), (5, [106801], True),
                                                (5, [105901], False)])
def test_only_actual_guild_five_grant_can_precede_selection(guild, ids, accepted):
    port, _, _ = fixture_port()
    port.progress['guild_id'] = guild
    observed = dict(scene='opening', guild_id=guild, opening_step='joined', joined_ids=ids)
    assert bool(opening.choose(port, observed, port.progress, None)) is accepted


@pytest.mark.parametrize('guild,expected', [(5, 'grant'), (9, 'item')])
def test_waits_for_guild_grant_despite_transient_map(guild, expected):
    port, _, _ = fixture_port()
    roles = ['1059', '1075', '1351']
    port.progress.update(guild_id=guild, opening_selected=roles)
    joined = dict(scene='opening', guild_id=guild, opening_step='joined',
                  joined_ids=[105901, 107501, 135101])
    action = opening.choose(port, joined, port.progress, None)
    assert action['await_reward'] == expected
    assert not opening.reconcile(action, joined, dict(scene='map', region=1, position={'current': 1}))
    after = dict(joined, opening_step='item_reward') if guild == 9 else dict(joined, joined_ids=[106801])
    assert opening.reconcile(action, joined, after)


def test_guild_five_late_item_and_stable_map_are_distinct_receipts(monkeypatch):
    port, _, _ = fixture_port()
    selected = ['1011', '1091', '1171']
    roster = [101101, 109101, 117101, 106801]
    progress = dict(guild_id=5, actual_guild_id=5, opening_active=True, opening_selected=selected,
                    known_unit_ids=roster, run_id='run')
    grant = dict(scene='opening', guild_id=5, opening_step='joined', joined_ids=[106801])
    action = opening.choose(port, grant, progress, None)
    assert action['await_reward'] == 'relic_or_map'
    invited = dict(grant, joined_ids=[101101,109101,117101])
    assert opening.choose(port, invited, dict(progress, known_unit_ids=[106801]), None)['await_reward'] == 'relic_or_map'
    port.progress = dict(progress, pending={'id':'paid-grant','action':action,'before':grant})
    digest = 'f' * 64
    from test_labyrinth_move_resume import fork
    frame = fork(digest, read_id=50, offset=7)
    frame.update(unit_count=4, relic_count=1, gold=2000)
    graph = frame['map']
    graph.update(actor_template='labyrista', unit_count=4, relic_count=1, gold=2000,
                 survey={'start':7, 'frame_sha256':digest})
    clock = [100.]
    monkeypatch.setattr(opening.native, 'active_now', lambda: clock[0])
    def gate(**overrides):
        return opening.guard_map_after_grant(port, dict(frame, **overrides))
    assert not opening.reconcile(action, grant, gate())
    clock[0] += 10
    assert not opening.reconcile(action, grant, gate(map_read_id=51))
    item = dict(scene='opening', guild_id=5, opening_step='item_reward')
    assert opening.guard_map_after_grant(port, item) == item
    assert opening.reconcile(action, grant, item)
    close = opening.choose(port, item, progress, None)
    assert close['type'] == 'opening_item_close' and not opening.reconcile(close, item, item)
    port.progress['pending'] = {'id':'close-relic','action':close}
    assert opening.reconcile(close, item, gate(map_read_id=52))

    # If no relic dialog appears, require a fresh same-position read after the full window.
    port.progress['pending'] = {'id':'another-grant','action':action,'before':grant}
    occluded = dict(graph, survey=dict(start=None, frame_sha256=digest))
    waiting = gate(map=occluded)
    assert waiting == dict(scene='unknown', raw_scene='map', opening_wait='grant_map_stability',
        frame=digest, opening_map_visible=True, opening_map_read_id=50, opening_start_visible=False,
        region=1, gold=2000, unit_count=4, relic_count=1)
    for missing in (dict(map_read_id=0), dict(frame=None), dict(position={'current':7}), dict(gold=None),
                    dict(map=dict(graph, frame_sha256='b' * 64))):
        incomplete = gate(**missing)
        assert incomplete['scene'] == 'unknown' and 'opening_map_read_id' not in incomplete
        assert 'opening_map_visible' not in incomplete and 'gold' not in incomplete
    for invalid in (dict(unit_count=3), dict(region=2), dict(map=dict(graph, survey={'start':0})),
                    dict(map=dict(graph, actor_template='other')), dict(frame='b' * 64)):
        waiting = gate(**invalid)
        assert waiting['scene'] == 'unknown' and waiting['frame'] == invalid.get('frame', digest)
    port.progress['known_unit_ids'] = roster[:-1]
    assert gate()['scene'] == 'unknown'
    port.progress['known_unit_ids'] = roster
    assert not opening.reconcile(action, grant, gate())
    clock[0] += 6
    middle = gate(map=occluded, map_read_id=51)
    assert middle['opening_map_visible'] and not middle['opening_start_visible']
    assert not opening.reconcile(action, grant, middle)
    clock[0] += opening.POST_GRANT_MAP_STABILITY_SECONDS - 6
    assert not opening.reconcile(action, grant, gate())  # a stale native read
    stable = gate(map_read_id=53)
    assert opening.reconcile(action, grant, stable)
    assert stable['opening_grant_map_reads'] == [50, 53]
    assert stable['opening_grant_map_seconds'] == opening.POST_GRANT_MAP_STABILITY_SECONDS
    assert stable['opening_grant_roster_ids'] == sorted(roster)
    assert not opening.reconcile(action, grant, gate(map_read_id=54, gold=2100))
    assert not opening.reconcile(action, grant, gate(map_read_id=54,position={'current':1}))
    clock[0] += opening.POST_GRANT_MAP_STABILITY_SECONDS
    opening.guard_map_after_grant(port, dict(scene='unknown'))
    assert not opening.reconcile(action, grant, gate(map_read_id=55,position={'current':1}))


def test_effect_records_only_items_actually_read():
    source = dict(text='凭借拉比林斯之主的效果，', box=[510,102,243,22], score=.99)
    def read(text):
        return opening._effect_items([source, dict(text=text, box=[458,224,128,30], score=.99)])
    assert read('暴击弧弓×1')['added_relic_ids'] == [13004]
    assert 'added_relic_ids' not in read('暴击弧弓×2')
    unknown = read('未登记道具×1')
    assert unknown['items'] == [{'name':'未登记道具','quantity':1}] and 'added_relic_ids' not in unknown
    assert read('暴击弧弓') == {'effect_source':'拉比林斯之主'}


def test_joined_close_rechecks_all_three_identities_on_the_input_frame(monkeypatch):
    port, _, _ = fixture_port()
    nodes, sent = {}, []
    port.characters.namespace = 'LabyCharacters' + 'a' * 32
    port.tasker = SimpleNamespace(resource=SimpleNamespace(
        override_pipeline=lambda values: (nodes.update(values) or True)))

    def run(tasker, target, *, reset_hits):
        sent.append(target)
        assert reset_hits == (target,)
        return dict(native_ok=True, tasker_inited=True, task_id=1, nodes=[
            dict(name=target, completed=True, action=dict(name=target, success=True))])

    monkeypatch.setattr(opening.native, 'run', run)
    members = [105901, 107501, 135101]
    before = dict(scene='opening', guild_id=1, opening_step='joined', joined_ids=members)
    port.progress['opening_selected'] = ['1059', '1075', '1351']
    action = opening.choose(port, before, port.progress, None)
    opening.dispatch(port, action, before)
    assert len(sent) == 1 and nodes[sent[0]]['max_hit'] == 1
    close, read = nodes[sent[0]]['all_of']
    assert close == 'LabyRoleRewardJoinedClose'
    assert nodes[read]['custom_recognition_param']['expected_unit_ids'] == members


def test_screen_invitation_selects_real_clipped_role_and_checks_counters(saved, tmp_path, monkeypatch):
    from pcr_maa import native
    from pcr_maa.labyrinth.character_recognition import CharacterRecognizer, MaaCharacters
    from pcr_maa.replay import SavedImages

    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    controller = SavedImages([[saved.before[0]], [saved.before[1]], saved.frames * 2])
    owner = native.bind(native.load_resource(), controller)
    port, _, _ = fixture_port()
    port.characters = MaaCharacters(owner, recognizer=CharacterRecognizer(matcher=saved.matcher))

    def stable_picker():
        for _ in range(4):
            result = read(port)
            if result and result['scene'] == 'opening':
                return result
        pytest.fail('the saved picker did not become stable')

    try:
        before = stable_picker()
        assert before['opening_selected'] == []
        for role in saved.metadata['selected']:
            action = opening.choose(port, before, port.progress, None)
            assert action['role'] == role
            assert opening.dispatch(port, action, before)['native_ok']
            after = stable_picker()
            assert opening.reconcile(action, before, after)
            port.progress['opening_selected'] = after['opening_selected']
            before = after
        assert before['count'] == 2
        assert controller.clicks == [[570, 388], [288, 529]] and not controller.swipes
    finally:
        assert native.wait_job(owner.post_stop(), seconds=10).succeeded
