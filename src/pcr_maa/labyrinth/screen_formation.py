"""Plan and verify one native formation input per durable screen transaction."""
import math
import re

from .batch import BatchStopped
from .encounters import BY_ID, boss_quest_encounter
from .roles import combat_context, configured_optimizer, strategy_value
from .screen_relic_preview import _values as map_mark_values
from .teams import boss_plan


SCENES = {'team'}
_EDIT = {'formation_toggle', 'formation_tab', 'formation_filter', 'formation_scroll'}


class FormationRoleNotVisibleBeforeInput(BatchStopped):
    """A fresh formation read barred this add before any input was dispatched."""

    def __init__(self, preflight):
        super().__init__('screen_team_changed_before_input')
        self.preflight = preflight


def _role(uid):
    if type(uid) is not int or not 100001 <= uid <= 999901 or uid % 100 != 1:
        return None
    return str(uid // 100)


def _roles(ids):
    if not isinstance(ids, list):
        return None
    roles = [_role(uid) for uid in ids]
    if not roles or None in roles or len(set(roles)) != len(roles):
        return None
    return sorted(roles)


class _Checkpoint:
    def __init__(self, port):
        self.port = port

    def checkpoint(self):
        if self.port.stop():
            raise BatchStopped('stopped')


def _read(port, page):
    owned = _roles(port.progress.get('owned_unit_ids'))
    check = _Checkpoint(port)
    # An incomplete roster must not narrow the portrait matcher. An unseen
    # variant could otherwise be misidentified as its nearest known character.
    data, _ = port.characters.read(check, page, roster=owned)
    selected = data['selected']
    if (not data['stable'] or not all(c['trusted'] for c in data['members'])
            or len(set(selected)) != len(data['members'])
            or (owned is not None and not set(selected) <= set(owned))
            or page == 'boss' and data.get('boss_tab') not in (1, 2, 3)):
        raise BatchStopped('team_readback_unknown')
    visible = sorted({c['character_id'] for c in data['cards'] if c['trusted']})
    roster = owned
    if roster is None:
        # The first view adds screen-verified identities to the local planning
        # pool. Keep that pool stable when a tab change or scroll shows other cards.
        operation = port.progress.get('pending_action') or port.progress.get('last_action') or {}
        if operation.get('type') in _EDIT | {'start_battle'} and operation.get('page') == page:
            roster = operation['roster']
        else:
            known = _roles(port.progress.get('known_unit_ids')) or []
            roster = sorted(set(known) | set(visible) | set(selected))
        if not roster:
            raise BatchStopped('screen_team_owned_roles_unknown')
    else:
        visible = [role for role in visible if role in roster]
    bar = data.get('scrollbar') or {}
    pos = bar.get('position')
    if type(pos) not in (int, float) or not math.isfinite(pos) or not 0 <= pos <= 1:
        pos = None
    return dict(scene='team', team_mode=page, page=page, selected=selected, visible=visible,
                tab=data.get('boss_tab'), list_filter=data['filter'], list_signature=data['signature'],
                scrollable=bar.get('can_scroll'), scroll_position=pos, roster=roster, roster_complete=owned is not None)


def observe(port, scene):
    if scene.kind != 'team':
        return None
    pending = port.progress.get('pending_action') or {}
    if pending.get('type') == 'start_battle':
        # The party screen can linger until the fight loads. Reading its members
        # across that transition waits for a team that is already in battle.
        return None
    page = 'boss' if scene.payload.get('team_mode') == 'boss' else 'battle'
    reading = _read(port, page)
    # Member stability alone cannot establish that a moving list has settled.
    # Two independent geometry observations are necessary before using its position.
    if pending.get('type') == 'formation_scroll' and reading['scroll_position'] is not None:
        next_read = _read(port, page)
        if (next_read['scroll_position'] is None or abs(next_read['scroll_position'] - reading['scroll_position']) > .02
                or next_read['selected'] != reading['selected'] or next_read['tab'] != reading['tab']
                or next_read['list_filter'] != reading['list_filter']):
            return None
        return next_read
    return reading


def _local_context(strategy, before, progress):
    boss = before['page'] == 'boss'
    challenge = progress.get('challenge_kind')
    expected_kind = {'boss_challenge': 'boss', 'ex_challenge': 'ex', 'normal_challenge': 'normal'}.get(challenge)
    move = progress.get('move_target') or {}
    graph = move.get('map') or {}
    defense = None
    if (expected_kind and move.get('kind') == expected_kind and type(graph.get('region')) is int
            and graph['region'] == progress.get('challenge_region')):
        defense = map_mark_values(graph).get('守备')
        count = graph.get('relic_count')
        if defense is None and type(count) is int and count == progress.get('relic_stacks_count'):
            value = (progress.get('relic_stacks') or {}).get('守备')
            if type(value) is int and 0 <= value <= 30:
                defense = value

    last = progress.get('last_action') or {}
    entry = last if last.get('type') == 'enter_challenge' and last.get('challenge_kind') == challenge else {}
    encounter = None
    if boss and challenge == 'boss_challenge':
        encounter = boss_quest_encounter(progress.get('challenge_region'), entry.get('quest_id'))
    elif challenge == 'ex_challenge':
        encounter = BY_ID.get(entry.get('encounter_id'))
    targets = entry.get('target_count')
    if type(targets) is not int or not 1 <= targets <= 5:
        targets = getattr(encounter, 'targets', None)
    context = combat_context(strategy, boss=boss, extreme=challenge == 'ex_challenge',
                             defense=defense if defense is not None else 0,
                             targets=targets or 1, encounter=encounter)
    missing = []
    if defense is None:
        missing.append('守备层数')
    if boss or challenge == 'ex_challenge':
        if targets is None:
            missing.append('目标数')
        missing.append('有效角色名单')
    return context, missing


def _tables(port, before, progress, decision):
    roster = before['roster']
    boss = before['page'] == 'boss'
    last = progress.get('last_action') or {}
    retry_scope = 'boss' if boss else 'battle'
    failed_teams = tuple(tuple(team) for team in (progress.get('move_target') or {}).get(
        f'{retry_scope}_retry_failed_teams', ()))
    if (last.get('type') in _EDIT and last.get('page') == before['page']
            and last.get('roster') == roster and last.get('tables')):
        if any(tuple(team) in failed_teams for team in last['tables']):
            raise BatchStopped('battle_retry_team_exhausted')
        return last['tables'], last['step'], last.get('seek'), last.get('plan_note', '沿用已核对的编队')
    strategy = port.settings.strategy
    requested = 3 if boss and strategy_value(strategy, 'boss_mode', 'multi') != 'single' else 1
    quest_id = last.get('quest_id') if last.get('type') == 'enter_challenge' else None
    # Missing native encounter identity makes the local optimizer the useful path.
    if before.get('roster_complete') is False:
        note = f'使用本地编队。本局已核实 {len(roster)} 名候选角色，完整名单尚未确认。'
    elif progress.get('actual_difficulty') != 5:
        note = '使用本地编队。上游当前只支持难度 5。'
    elif type(quest_id) is not int or quest_id <= 0:
        note = '使用本地编队。画面尚未确认本场关卡编号。'
    else:
        capacity = 3 if boss else 1
        reply = port.suggest(decision, 'team', dict(quest_id=quest_id,
            party_count=capacity, past_attempts=progress.get('past_attempts', [])), before, progress)
        if reply and reply.get('action') == 'team':
            parties = reply.get('parties')
            if (type(parties) is not list or not 1 <= len(parties) <= capacity
                    or any(type(p) is not list or not 1 <= len(p) <= 5 for p in parties)):
                raise BatchStopped('screen_team_suggestion_invalid')
            ids = [_role(uid) for party in parties for uid in party]
            if None in ids or len(set(ids)) != len(ids) or not set(ids) <= set(roster):
                raise BatchStopped('screen_team_suggestion_invalid')
            tables = [sorted(_role(uid) for uid in party) for party in parties]
            if any(tuple(team) in failed_teams for team in tables):
                note = '使用本地编队。决策器建议包含已战败的队伍。'
            elif len(tables) <= requested:
                return tables + [[] for _ in range(capacity - len(tables))], 0, None, f'采用决策器推荐的队伍。关卡 {quest_id}。'
            else:
                note = '使用本地编队。已设置首领单队，上游推荐了多队方案。'
        elif reply and reply.get('action') != 'noop':
            raise BatchStopped('screen_team_manual_review')
        else:
            note = '使用本地编队。决策服务未给出可用队伍。'
    optimizer = configured_optimizer(strategy)
    if before.get('roster_complete') is False:
        roster = [role for role in roster if role in optimizer.profiles]
    if not roster or not all(role in optimizer.profiles for role in roster):
        raise BatchStopped('team_roster_unknown')
    context, missing = _local_context(strategy, before, progress)
    if missing:
        note += ' 本场未读到' + '、'.join(missing) + '。'
    if boss:
        plan = boss_plan(optimizer, roster, context, requested=requested, excluded=failed_teams)
        if failed_teams and not plan.teams:
            raise BatchStopped('battle_retry_team_exhausted')
        if not plan.teams or plan.safe_count < 1:
            raise BatchStopped('team_strategy_unknown')
        tables = [sorted(team.members) for team in plan.teams]
        return tables + [[] for _ in range(3 - len(tables))], 0, None, note
    if failed_teams:
        plan = optimizer.retry_best(roster, context, failed_teams=failed_teams,
                                    last_failed_team=failed_teams[-1], retry_number=len(failed_teams))
        if not plan or not plan.members or tuple(sorted(plan.members)) in failed_teams:
            raise BatchStopped('battle_retry_team_exhausted')
    else:
        plan = optimizer.best(roster, context, battle=True)
    if not plan or not plan.members:
        raise BatchStopped('team_strategy_unknown')
    return [sorted(plan.members)], 0, None, note


def _seek(before, role, seek):
    if before['list_filter'] != 'ALL':
        return dict(type='formation_filter', target_filter='ALL', seek=None)
    pos = before['scroll_position']
    if not before['scrollable'] or pos is None:
        raise BatchStopped('screen_formation_role_not_visible:' + role)
    seek = seek if seek and seek.get('role') == role else dict(role=role, direction='down', count=0)
    direction = seek['direction']
    if direction == 'down' and pos >= .98:
        direction = 'up'
    elif direction == 'up' and pos <= .02:
        raise BatchStopped('screen_formation_role_not_visible:' + role)
    if seek['count'] >= 48:
        raise BatchStopped('screen_formation_list_search_exhausted')
    return dict(type='formation_scroll', direction=direction,
                seek=dict(role=role, direction=direction, count=seek['count'] + 1))


def choose(port, before, progress, decision):
    if before.get('scene') != 'team':
        return None
    tables, step, seek, note = _tables(port, before, progress, decision)
    boss = before['page'] == 'boss'
    count = len(tables)
    # First free roles from other teams, then fill. Revisit every tab once
    # after editing to verify the three actual team identities before Start.
    while step < count * 3:
        phase, index = divmod(step, count)
        target = tables[index]
        base = dict(page=before['page'], roster=before['roster'], step=step, tables=tables, plan_note=note)
        if boss and before['tab'] != index + 1:
            return dict(base, type='formation_tab', target_tab=index + 1)
        selected = before['selected']
        excess = sorted(set(selected) - set(target))
        missing = sorted(set(target) - set(selected))
        if phase == 2 and (excess or missing):
            raise BatchStopped('team_readback_unknown')
        if excess:
            return dict(base, type='formation_toggle', role=excess[0], adding=False)
        if phase == 1 and missing:
            if not before['visible']:
                # Selected members alone say nothing about the candidate list.
                return None
            visible = next((uid for uid in missing if uid in before['visible']), None)
            if visible:
                return dict(base, type='formation_toggle', role=visible, adding=True)
            return dict(base, **_seek(before, missing[0], seek))
        step += 1
        seek = None
    return dict(type='start_battle', roster=before['roster'], page=before['page'], tables=tables, plan_note=note)


def role_missing_before_input(action, before, preflight):
    """Match a refused add to a fresh read with an unchanged, complete formation."""
    if not isinstance(preflight, dict):
        return False
    page, role = before.get('page'), action.get('role')
    selected, roster, old_visible, visible = (before.get('selected'), before.get('roster'),
                                            before.get('visible'), preflight.get('visible'))
    old_sig, new_sig = before.get('list_signature'), preflight.get('list_signature')
    return (action.get('type') == 'formation_toggle' and action.get('adding') is True
            and page in ('battle', 'boss') and action.get('page') == page
            and before.get('handler') == 'battle'
            and before.get('roster_complete') is True and preflight.get('roster_complete') is True
            and before.get('scene') == preflight.get('scene') == 'team'
            and before.get('team_mode') == preflight.get('team_mode') == page
            and before.get('list_filter') == preflight.get('list_filter') == 'ALL'
            and all(before.get(key) == preflight.get(key) for key in ('page', 'tab', 'selected', 'roster'))
            and (before.get('tab') in (1, 2, 3) if page == 'boss' else before.get('tab') is None)
            and all(isinstance(values, list) and all(isinstance(v, str) for v in values)
                    for values in (selected, roster, old_visible, visible))
            and len(selected) == len(set(selected)) < 5 and len(roster) == len(set(roster))
            and action.get('roster') == roster and set(selected) <= set(roster)
            and set(old_visible) <= set(roster) and set(visible) <= set(roster)
            and role in old_visible and role not in selected and role not in visible
            and all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)
                    for value in (old_sig, new_sig)) and old_sig != new_sig)


def dispatch(port, action, before):
    page = before['page']
    data = _read(port, page)
    if (action.get('page') != page or action.get('roster') != before['roster']
            or any(data[k] != before[k] for k in ('tab', 'selected', 'roster', 'list_filter'))):
        raise BatchStopped('screen_team_changed_before_input')
    params = dict(page=page, roster=before['roster'] if before.get('roster_complete', True) else None)
    if page == 'boss':
        params['expected_tab'] = before['tab']
    typ = action['type']
    if typ == 'formation_tab':
        suffix = 'TabOnce'
        params.update(mode='tab', tab=action['target_tab'])
    elif typ == 'formation_scroll':
        suffix = 'ScrollOnce'
        pos = data['scroll_position']
        if pos is None or before['scroll_position'] is None or abs(pos - before['scroll_position']) > .02:
            raise BatchStopped('screen_formation_list_changed')
        params.update(mode='scroll', direction=action['direction'], signature=data['list_signature'])
    elif typ == 'formation_filter':
        suffix = 'FilterOnce'
        params.update(mode='filter', filter=action['target_filter'])
    elif typ == 'formation_toggle':
        suffix = 'ToggleOnce'
        role = action['role']
        if (action['adding'] and role not in data['visible']) or (role in data['selected']) == action['adding']:
            if role_missing_before_input(action, before, data):
                raise FormationRoleNotVisibleBeforeInput(data)
            raise BatchStopped('screen_team_changed_before_input')
        params.update(mode='toggle', expected_selected=data['selected'], role_id=role)
    elif typ == 'start_battle':
        suffix = 'StartOnce'
        if data['selected'] != action['tables'][-1]:
            raise BatchStopped('team_readback_unknown')
        params.update(mode='start', expected_selected=data['selected'], expected_size=len(data['selected']))
        if page == 'boss':
            params['expected_teams'] = action['tables']
    else:
        raise BatchStopped('screen_team_action_unknown')
    _, receipt = port.characters.run(suffix, params, input=True)
    return receipt


def reconcile(action, before, after):
    typ = action.get('type')
    if typ == 'start_battle':
        return after.get('scene') in ('battle', 'battle_victory', 'battle_defeat', 'boss_summary')
    if (typ not in _EDIT or after.get('scene') != 'team' or before['page'] != after.get('page')
            or before['roster'] != after.get('roster')):
        return False
    if typ == 'formation_tab':
        return after['tab'] == action['target_tab']
    if after['tab'] != before['tab']:
        return False
    if typ == 'formation_toggle':
        role = action['role']
        return after['selected'] == sorted(set(before['selected']) ^ {role})
    if after['selected'] != before['selected']:
        return False
    if typ == 'formation_filter':
        return after['list_filter'] == action['target_filter']
    pos, next_pos = before['scroll_position'], after['scroll_position']
    if pos is None or next_pos is None or before['list_filter'] != after['list_filter']:
        return False
    return (next_pos > pos + .005 if action['direction'] == 'down' else next_pos < pos - .005)


def formation_continuation_context(directory, server, device):
    """Read a bound boss formation intent for normal live reconciliation."""
    from .screen_run_store import existing_screen_context

    row = existing_screen_context(directory, server, device)
    if not row or not row['pending']:
        return None
    state, pending = row['state'], row['pending']
    action, before = pending['action'], pending['before']
    kind, source = action.get('type'), before.get('tab')
    tables = action.get('tables')
    if (state.get('shop_balance_due') is not None
            or state.get('battle_started') is not False or state.get('challenge_kind') != 'boss_challenge'
            or kind not in ('formation_tab', 'start_battle') or action.get('page') != 'boss'
            or before.get('scene') != 'team' or before.get('page') != 'boss' or before.get('team_mode') != 'boss'
            or type(source) is not int or not 1 <= source <= 3 or not isinstance(tables, list) or len(tables) != 3
            or any(not isinstance(team, list) or len(team) > 5 for team in tables)):
        return None
    if kind == 'formation_tab':
        target = action.get('target_tab')
        if type(target) is not int or not 1 <= target <= 3 or target == source:
            return None
    else:
        roles = [role for team in tables for role in team]
        if (source != 3 or before.get('selected') != tables[2] or not roles
                or any(not isinstance(role, str) or not role for role in roles) or len(set(roles)) != len(roles)
                or any(team != sorted(team) for team in tables)):
            return None
    return row
