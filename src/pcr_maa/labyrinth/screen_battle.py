"""Guard battle inputs using the visible page. Only the settlement owner awards a clear."""
import re

from .. import ocr_texts
from ..frame_recognition import frame_pixel_sha256
from .batch import BatchStopped


_CHALLENGES = frozenset(('normal_challenge', 'ex_challenge', 'boss_challenge'))
_WINS = frozenset(('battle_victory', 'boss_summary'))
SCENES = _CHALLENGES | _WINS | {'team', 'battle', 'battle_defeat', 'unknown'}

_WIN_SUCCESSORS = {
    'free_role_reward', 'role_reward', 'relic_reward', 'link_reward', 'item_reward',
    'chest', 'map', 'area_transition', 'score_result', 'final_clear',
    'clear_congratulations', 'clear_character_summary', 'clear_reward_animation',
    'clear_chest_animation', 'unit_choice', 'relic_choice', 'ticket_choice',
}


def _final_boss(progress):
    area = progress.get('challenge_region')
    total = progress.get('challenge_total_areas')
    return (progress.get('battle_started') is True
            and progress.get('challenge_kind') == 'boss_challenge'
            and type(area) is int and type(total) is int
            and area == total and total in (3, 5))


def owns_battle_start(progress, pending_action=None):
    # Include a start still awaiting its first readback during a short fight.
    if progress.get('challenge_kind') not in _CHALLENGES:
        return False
    previous = progress.get('last_action') or {}
    pending = pending_action if pending_action is not None else progress.get('pending_action') or {}
    return ((previous.get('type') == 'start_battle' and progress.get('battle_started') is True)
            or pending.get('type') == 'start_battle')


def pending_boss_summary(state, pending):
    """An interrupted intermediate Boss result, with its original route and confirmed start."""
    from .screen_area_transfer import visible_terminal_target
    from .screen_move_resume import _digest

    before = pending['before']
    start, team, battle = (state.get(key) for key in ('last_action', 'last_before', 'last_after'))
    move = state.get('move_target')
    if (not all(isinstance(row, dict) for row in (start, team, battle, move))
            or pending['action'] != {'type': 'battle_next', 'stage': 'boss_summary'}
            or state.get('shop_balance_due') is not None or state.get('external_run')
            or state.get('final_boss_victory') or state.get('last_boss_victory') is not True
            or state.get('challenge_kind') != 'boss_challenge' or state.get('battle_started') is not True
            or state.get('region') != 3 or state.get('challenge_region') != 3
            or state.get('total_areas') != 5 or state.get('challenge_total_areas') != 5
            or not visible_terminal_target(move, 3, 'boss')):
        return False
    encounter = move.get('encounter')
    return (isinstance(encounter, dict) and encounter.get('kind') == 'boss'
            and encounter.get('scene') == 'boss_challenge' and start.get('type') == 'start_battle'
            and start.get('page') == team.get('page') == team.get('team_mode') == 'boss'
            and team.get('handler') == battle.get('handler') == before.get('handler') == 'battle'
            and team.get('scene') == 'team' and battle.get('scene') == 'battle'
            and before.get('scene') == before.get('battle_result_stage') == 'boss_summary'
            and before.get('can_advance') is True and before.get('boss_victory_verified') is True
            and not before.get('final_boss_victory')
            and all(_digest(row.get('frame')) for row in (encounter, team, battle, before)))


def verified_boss_items(before, seen):
    """Require both the WIN anchor and the distinct rewards banner on a fresh frame."""
    from .screen_move_resume import _digest

    return (seen.get('handler') == 'battle' and seen.get('scene') == 'battle_victory'
            and seen.get('battle_result_stage') == 'items' and seen.get('can_advance') is True
            and seen.get('boss_victory_verified') is True and not seen.get('final_boss_victory')
            and _digest(seen.get('frame')) and seen['frame'] != before.get('frame'))


def _result_scene(scene, progress):
    if scene.kind != 'unknown':
        return scene
    if progress.get('challenge_kind') != 'boss_challenge' or not owns_battle_start(progress):
        return None
    from .autoplay import _owned_boss_summary_scene
    return _owned_boss_summary_scene(scene, {'block_type': 8})


def _battle_hud(port, scene):
    """Match the timer, menu and HP or AUTO control on the same live battle frame."""
    from maa.pipeline import JOCR
    from .. import native
    from .scene import BATTLE_MENU, BATTLE_TIMER, _primitive

    if not (owns_battle_start(port.progress) and scene.payload.get('same_frame') is True):
        return None
    image = port.tasker.controller.cached_image
    if image is None or frame_pixel_sha256(image) != scene.payload.get('frame_pixel_sha256'):
        return None
    def read(roi, pattern):
        job = native.wait_job(port.tasker.post_recognition(
            'OCR', JOCR(roi=roi, expected=[pattern], threshold=.8), image))
        nodes = (getattr(job.get(), 'nodes', None) or []) if job.succeeded else []
        hit = _primitive(nodes[0].recognition, 'battle_hud') if len(nodes) == 1 else None
        if not hit or hit['score'] < .8 or not re.fullmatch(pattern, hit['text'] or ''):
            return None
        return hit['text']

    if not read(BATTLE_MENU[1], BATTLE_MENU[0]):
        return None
    timer = read(BATTLE_TIMER[1], BATTLE_TIMER[0])
    if not timer:
        return None
    health = read((688, 52, 239, 32), r'^[0-9]{1,12}[/／][0-9]{1,12}$')
    if health:
        current, maximum = map(int, re.split(r'[/／]', health))
        if maximum > 0 and current <= maximum:
            return dict(scene='battle', boss_hp=current, boss_max_hp=maximum, timer=timer)
    if read((1170, 514, 105, 82), ocr_texts.text('labyrinth.battle_auto')):
        return dict(scene='battle', timer=timer, auto_control_visible=True)
    return None


def _ordinary_retry(scene):
    payload = scene.payload
    controls = payload.get('controls', {})
    return (scene.kind == 'battle_defeat' and payload.get('same_frame') is True
            and payload.get('ordinary_retry_verified') is True
            and payload.get('battle_failure_layout') != 'two_button'
            and 'RETRY' in controls and 'END' in controls)


def observe(port, scene):
    raw_kind = scene.kind
    original = scene
    scene = _result_scene(scene, port.progress)
    if scene is None:
        return _battle_hud(port, original)
    kind = scene.kind
    if kind not in SCENES:
        return None
    if kind == 'team':
        from . import screen_formation
        return screen_formation.observe(port, scene)
    controls = scene.payload.get('controls', {})
    observation = {'scene': kind}
    if kind in _CHALLENGES:
        observation['can_challenge'] = 'BATTLE_CHALLENGE_BUTTON' in controls
        if (kind == 'ex_challenge' and observation['can_challenge'] and
                getattr(port, 'decision_enabled', False) and port.progress.get('actual_difficulty') == 5):
            from .screen_quest import observe_quest_id, single_ex_guide
            region = port.progress.get('region')
            quest = observe_quest_id(port, scene, region)
            if quest is not None:
                observation['quest_id'] = quest
                guide = single_ex_guide(port, region, quest)
                if guide is not None:
                    observation.update(encounter_id=guide.id, target_count=guide.targets)
    elif kind in _WINS:
        anchors = scene.payload.get('anchors', {})
        observation['can_advance'] = 'next' in controls
        observation['battle_result_stage'] = (
            'boss_summary' if kind == 'boss_summary' else
            'items' if 'BATTLE_RESULT_REWARD_BANNER' in anchors else 'win')
        owned_summary = (raw_kind == 'unknown' and kind == 'boss_summary' and
                         'BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON' in anchors)
        if (('WIN' in anchors or owned_summary) and port.progress.get('battle_started') is True
                and port.progress.get('challenge_kind') == 'boss_challenge'):
            observation['boss_victory_verified'] = True
            if _final_boss(port.progress):
                observation['final_boss_victory'] = True
    elif kind == 'battle_defeat':
        # This layout is the existing game's already-resolved revival result.
        observation['revival_result'] = (scene.payload.get('battle_failure_layout') == 'two_button'
                                         and 'REVIVE_NEXT' in controls)
        if _ordinary_retry(scene):
            observation['ordinary_retry_verified'] = True
    return observation


def _retry_source(before, progress, kind):
    challenge = f'{kind}_challenge'
    page = 'boss' if kind == 'boss' else 'battle'
    if (before.get('scene') != 'battle_defeat' or before.get('ordinary_retry_verified') is not True
            or before.get('revival_result') is True
            or progress.get('battle_started') is not True or progress.get('challenge_kind') != challenge
            or progress.get('pending_action') or progress.get('external_run') or progress.get('final_boss_victory')):
        return None
    guild, region = progress.get('actual_guild_id'), progress.get('challenge_region')
    move = progress.get('move_target') or {}
    origin, encounter = move.get('map') or {}, move.get('encounter') or {}
    previous, team = progress.get('last_action') or {}, progress.get('last_before') or {}
    acknowledged = progress.get('last_after') or {}
    if (type(guild) is not int or guild <= 0 or progress.get('target_guild_id') != guild
            or type(region) is not int or region <= 0 or region != progress.get('region')
            or origin.get('region') != region or move.get('kind') != kind or encounter.get('kind') != kind
            or encounter.get('scene') not in (challenge, 'team')
            or previous.get('type') != 'start_battle' or previous.get('page') != page
            or team.get('scene') != 'team' or team.get('team_mode') != page or team.get('handler') != 'battle'
            or acknowledged.get('scene') not in ('battle', 'battle_defeat') or acknowledged.get('handler') != 'battle'):
        return None
    from .screen_move_resume import _digest

    if (not _digest(origin.get('frame_sha256')) or not _digest(encounter.get('frame'))
            or type(move.get('target')) is not int or move['target'] < 0
            or [origin.get('current'), move['target']] not in origin.get('edges', ())):
        return None
    return move, previous, team


def boss_retry_action(before, progress, strategy):
    if getattr(strategy, 'boss_mode', None) != 'multi':
        return None
    source = _retry_source(before, progress, 'boss')
    if not source:
        return None
    move, previous, _ = source
    count = move.get('boss_retry_count', 0)
    # Match the existing multi-Boss attempts budget for this strategy.
    limit = 2 if strategy.reroll_after_three_battle_failures else 1
    failed, tables = move.get('boss_retry_failed_teams', []), previous.get('tables')
    if (type(count) is not int or not 0 <= count < limit
            or not isinstance(failed, list) or bool(failed) != bool(count) or len(failed) > count * 3
            or not isinstance(tables, list) or len(tables) != 3 or not any(tables)
            or any(not isinstance(team, list) or len(team) > 5
                   or any(not isinstance(role, str) or not role.isdecimal() for role in team)
                   or team != sorted(set(team)) for team in [*failed, *tables])):
        return None
    parties = {tuple(team) for team in [*failed, *tables] if team}
    return dict(type='retry_battle', retry=count + 1, failed_teams=[list(team) for team in sorted(parties)])


def retry_action(before, progress, strategy):
    challenge = progress.get('challenge_kind')
    if challenge == 'boss_challenge':
        return boss_retry_action(before, progress, strategy)
    if challenge not in ('normal_challenge', 'ex_challenge'):
        return None
    source = _retry_source(before, progress, challenge.removesuffix('_challenge'))
    if not source:
        return None
    move, previous, team = source
    # The existing normal/EX policy allows two retries per encounter.
    count = move.get('battle_retry_count', 0)
    failed, tables = move.get('battle_retry_failed_teams', []), previous.get('tables')
    roster = previous.get('roster')
    if (type(count) is not int or not 0 <= count < 2 or not isinstance(failed, list) or len(failed) != count
            or not isinstance(tables, list) or len(tables) != 1 or not isinstance(roster, list)
            or roster != team.get('roster') or tables[0] != team.get('selected')
            or any(not isinstance(party, list) or not 1 <= len(party) <= 5
                   or any(not isinstance(role, str) or not role.isdecimal() or role not in roster for role in party)
                   or party != sorted(set(party)) for party in [*failed, *tables])):
        return None
    parties = [*failed, *tables]
    if len(set(map(tuple, parties))) != len(parties):
        return None
    return dict(type='retry_battle', challenge_kind=challenge, retry=count + 1, failed_teams=parties)


def _scene_action(before, progress, strategy):
    scene = before['scene']
    if scene in _CHALLENGES and before.get('can_challenge') is True:
        action = {'type': 'enter_challenge', 'challenge_kind': scene}
        for key in ('quest_id', 'encounter_id', 'target_count'):
            if before.get(key) is not None:
                action[key] = before[key]
        return action
    if progress.get('battle_started') is not True:
        return None
    if scene in _WINS and before.get('can_advance') is True:
        return {'type': 'battle_next', 'stage': before['battle_result_stage']}
    if scene == 'battle_defeat':
        if before.get('revival_result') is True:
            return {'type': 'advance_revival_result'}
        retry = retry_action(before, progress, strategy)
        if retry:
            return retry
        raise BatchStopped('screen_battle_defeated')
    return None


def choose(port, before, progress, decision):
    if before.get('scene') == 'team':
        from . import screen_formation
        return screen_formation.choose(port, before, progress, decision)
    return _scene_action(before, progress, getattr(getattr(port, 'settings', None), 'strategy', None))


def _enter_normal_challenge(port, scene):
    from .. import native
    from .scene import NAME

    entry = 'LabySceneActionOnce'
    button = 'BATTLE_CHALLENGE_BUTTON'
    guard = dict(kind=scene.kind, control_logical=button, control_anchor=button)
    if scene.payload.get('probe_kinds') is not None:
        guard['probe_kinds'] = scene.payload['probe_kinds']
    # All recognizers see the click task's frame. Target the current OCR
    # bounds of 挑战 while the normal page and its 查看地图 button are visible.
    nodes = {
        'LabyScreenChallengeMapButton': dict(recognition='Or', any_of=[
            'LabyNormalChallengeMap', 'LabySceneTemplate_BATTLE_CHALLENGE_VIEW_MAP_BUTTON_0',
        ], action='DoNothing', next=[]),
        'LabyScreenChallengePage': dict(recognition='Custom', custom_recognition=NAME,
            custom_recognition_param=guard, roi=[0, 0, 1280, 720], action='DoNothing', next=[]),
        entry: dict(recognition='And', all_of=['LabyNormalChallengeButton',
                    'LabyScreenChallengeMapButton', 'LabyScreenChallengePage'],
                    box_index=0, action='Click', target=True, target_offset=[0, 0, 0, 0],
                    max_hit=1, next=[], timeout=3000, pre_delay=0, post_delay=0),
    }
    if not port.tasker.resource.override_pipeline(nodes):
        raise BatchStopped('screen_challenge_guard_install_failed')
    with port.runtime.timings.measure('page_wait'):
        return native.run(port.tasker, entry, reset_hits=(entry,), require_input=True)


def dispatch(port, action, before):
    if before.get('scene') == 'team':
        from . import screen_formation
        return screen_formation.dispatch(port, action, before)
    scene = _result_scene(port.last_scene, port.progress)
    strategy = getattr(getattr(port, 'settings', None), 'strategy', None)
    if (scene is None or scene.kind != before['scene']
            or action['type'] == 'retry_battle' and not _ordinary_retry(scene)
            or action != _scene_action(before, port.progress, strategy)):
        raise BatchStopped('screen_battle_action_changed')
    if action['type'] == 'enter_challenge' and scene.kind == 'normal_challenge':
        return _enter_normal_challenge(port, scene)
    native_action = {'enter_challenge': 'challenge', 'battle_next': 'settlement_next',
                     'advance_revival_result': 'advance_revived_battle',
                     'retry_battle': 'retry_owned_boss'}[action['type']]
    return port.runtime.perform(scene, native_action)


def reconcile(action, before, after):
    source, destination = before.get('scene'), after.get('scene')
    kind = action.get('type')
    if source == 'team':
        from . import screen_formation
        return screen_formation.reconcile(action, before, after)
    if kind == 'enter_challenge':
        return (source in _CHALLENGES and before.get('can_challenge') is True
                and action.get('challenge_kind') == source
                and all(action.get(key) == before.get(key) for key in ('quest_id', 'encounter_id', 'target_count'))
                and destination == 'team'
                and after.get('team_mode') == ('boss' if source == 'boss_challenge' else 'battle'))
    if kind == 'advance_revival_result':
        return (source == 'battle_defeat' and before.get('revival_result') is True
                and destination == 'item_reward')
    if kind == 'retry_battle':
        challenge = action.get('challenge_kind', 'boss_challenge')
        page = 'boss' if challenge == 'boss_challenge' else 'battle'
        return (challenge in _CHALLENGES and source == 'battle_defeat' and before.get('ordinary_retry_verified') is True
                and before.get('revival_result') is not True and after.get('handler') == 'battle'
                and (destination == 'team' and after.get('team_mode') == page
                     or destination == challenge and after.get('can_challenge') is True))
    if (kind != 'battle_next' or source not in _WINS or before.get('can_advance') is not True
            or action.get('stage') != before.get('battle_result_stage')):
        return False
    if destination == source:
        return (source == 'battle_victory' and action['stage'] == 'win'
                and after.get('battle_result_stage') == 'items')
    return destination in _WIN_SUCCESSORS or destination in _WINS
