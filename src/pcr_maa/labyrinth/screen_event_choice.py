"""Event choices for an already logged-in client. Rewards are read on their own pages."""
from functools import lru_cache
from hashlib import sha256
import json
from types import SimpleNamespace

from maa.custom_recognition import CustomRecognition
from .. import native, ocr_texts, player_log
from .autoplay import _detail
from .batch import BatchStopped
from .event_execution import choose_event_once
from .event_context import condition_met, unavailable_preferences
from .screen_replay_state import screen_balance, screen_budget, screen_forecast
from .event_observation import DATA, NAME, catalogue
from .event_outcomes import preferred
from .events import Choice, Planner
from .roles import Context, configured_optimizer, strategy_value
from .scene import _primitive, runtime_resource
from .screen_readback import is_read_miss
from .strategies import MARKS


SCENES = frozenset({'event', 'event_animation', 'item_reward'})
_FOLLOWING = frozenset({'map', 'unit_choice', 'relic_choice', 'ticket_choice', 'joined',
                        'free_role_reward', 'role_reward', 'relic_reward', 'link_reward', 'event_obtained',
                        'normal_challenge', 'ex_challenge', 'boss_challenge', 'area_transition', 'chest',
                        'battle', 'team', 'rewards', 'character_animation'})


@lru_cache(maxsize=1)
def _option_data():
    unit_ids = json.loads((DATA / 'screen-event-choices.json').read_text(encoding='utf-8'))['unit_ids']
    return {int(e['id']): {
        int(c['id']): dict(choice_id=int(c['id']), choice_num=c['slot'],
                          condition_type=c.get('conditionType', 0), condition_value=c.get('conditionValue', 0),
                          unit_id=unit_ids.get(c['id'])) for c in e['choices']
    } for e in catalogue()['events']}


def _result_source(progress):
    if progress.get('opening_active') or progress.get('clear_seen'):
        return None
    pending = progress.get('pending')
    if pending:
        action, before = pending['action'], pending['before']
    else:
        if (progress.get('last_after') or {}).get('scene') not in ('event_obtained', 'item_reward'):
            return None
        action, before = progress.get('last_action') or {}, progress.get('last_before') or {}
    if action == {'type': 'rest'} and before.get('scene') == 'rest' and before.get('handler') == 'map':
        from .screen_move_resume import _digest
        move = progress.get('move_target') or {}
        region = (move.get('map') or {}).get('region')
        gold = progress.get('gold')
        if (not progress.get('shop_balance_due') and move.get('kind') == 'event' and _digest(before.get('frame'))
                and type(region) is int and 1 <= region <= 5 and type(gold) is int and gold >= 0):
            return dict(type='rest', rest_frame=before['frame'], region=region, gold_before=gold)
        return None
    if action not in before.get('candidate_actions', ()):
        return None
    if action['type'] == 'event_select' and before.get('scene') == 'event':
        if action.get('choice_id') in _option_data().get(action.get('event_id'), {}):
            return action
    if action['type'] == 'event_skip_animation' and before.get('scene') == 'event_animation':
        return action
    if action['type'] == 'close_event_result' and before.get('scene') in ('event_obtained', 'item_reward'):
        origin = before.get('event_source')
        if origin == action.get('event_source') and not (before['scene'] == 'item_reward' and progress.get('shop_balance_due')):
            return origin
    return None


class _EventResult(CustomRecognition):
    """A semantic result and its close control must come from the same image."""
    def __init__(self):
        super().__init__()
        from .relics import RelicBusinessRecognition
        self.item = RelicBusinessRecognition()

    def analyze(self, context, argv):
        if self.item.stopped is not None and self.item.stopped():
            return None
        params = json.loads(argv.custom_recognition_param or '{}') or {}
        if not isinstance(params, dict):
            return None
        def word(node):
            return _primitive(context.run_recognition(node, argv.image), node)

        if word('LabySceneWord_NO_REWARD_TITLE') and word('LabySceneWord_NO_REWARD_BODY'):
            close = word('LabySceneWord_CONFIRM')
            signature, items = [ocr_texts.plain('labyrinth.no_reward.exact')], []
        else:
            item_frame = SimpleNamespace(image=argv.image, custom_recognition_param='{"mode":"item"}')
            result = self.item.analyze(context, item_frame)
            if result is None:
                return None
            reading = result.detail
            signature, items = list(reading['signature'] or ()), reading['items']
            if not signature or not items or any(i['quantity'] is None for i in items):
                return None
            close = word('LabyRelicItemReadClose')
        if close is None or ('signature' in params and params['signature'] != signature):
            return None
        result = dict(signature=signature, items=items)
        if params.get('read_gold') is True:
            from .screen_inventory_gold import read_dialog_gold
            amount = _alpha_coin_amount(items)
            gold = read_dialog_gold(context, argv.image)
            if (amount is None or gold is None or 'amount' in params and params['amount'] != amount
                    or 'gold' in params and params['gold'] != gold):
                return None
            result.update(amount=amount, gold=gold, result_frame=sha256(argv.image.tobytes()).hexdigest())
        return self.AnalyzeResult(close['box'], result)


def _alpha_coin_amount(items):
    if (not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
            or items[0].get('name') != ocr_texts.text('labyrinth.item.alpha_coin')):
        return None
    quantity = items[0].get('quantity')
    return quantity if type(quantity) is int and quantity > 0 else None


def verified_gold_page(view):
    from .screen_move_resume import _digest
    amount = _alpha_coin_amount(view.get('items'))
    return (view.get('scene') == 'event_gold_obtained' and _digest(view.get('result_frame'))
            and view.get('frame', view['result_frame']) == view['result_frame']
            and type(view.get('result_read_id')) is int and view['result_read_id'] > 0
            and (view.get('event_source') or {}).get('type') == 'event_select'
            and bool(view.get('signature')) and amount is not None and view.get('amount') == amount
            and type(view.get('gold')) is int and view['gold'] >= amount
            and view.get('candidate_actions') == [dict(type='close_event_gold', amount=amount)])


def _result_receipt(port, signature=None, *, read_gold=False, amount=None, gold=None):
    from .relics import relic_business_pipeline
    resource = runtime_resource(port.tasker)
    name = 'LabyrinthEventResult'
    observer = getattr(resource, '_labyrinth_screen_event_result', None)
    if observer is None:
        observer = _EventResult()
        from .screen_inventory_gold import install
        install(resource)
        if not resource.override_pipeline(relic_business_pipeline()) or not resource.register_custom_recognition(name, observer):
            raise BatchStopped('event_result_install_failed')
        resource._labyrinth_screen_event_result = observer
    observer.item.stopped = port.stop
    prefix = 'LabyScreenArenaGold' if read_gold else 'LabyScreenEventResult'
    node = prefix + ('Read' if signature is None else 'Close')
    spec = dict(recognition='Custom', custom_recognition=name, roi=[0, 0, 1280, 720],
                action='DoNothing' if signature is None else 'Click', target=True,
                timeout=3000, pre_delay=0, post_delay=0, next=[])
    params = dict(read_gold=read_gold)
    if signature is not None:
        params['signature'] = signature
        spec['max_hit'] = 1
    if amount is not None and gold is not None:
        params.update(amount=amount, gold=gold)
    spec['custom_recognition_param'] = params
    if not resource.override_pipeline({node: spec}):
        raise BatchStopped('event_result_install_failed')
    if signature is None:
        # A miss on a DoNothing read cannot change the receipt for the preceding click.
        receipt = native.run(port.tasker, node)
    else:
        receipt = native.run(port.tasker, node, reset_hits=(node,), require_input=True)
    done = next((n for n in receipt.get('nodes', ()) if n.get('name') == node and n.get('completed')), None)
    if not done or not receipt.get('native_ok'):
        if signature is None and read_gold and is_read_miss(receipt, node):
            raise BatchStopped('screen_detail_readback_unknown')
        return None
    if signature is not None and (done.get('action') or {}).get('success') is not True:
        raise BatchStopped('event_result_close_unknown')
    return _detail(done.get('recognition')), receipt


def observe(port, scene):
    if scene.kind == 'item_reward':
        from .screen_event_battle import event_bonus_source, matches_bonus
        source = event_bonus_source(port.progress)
        if source is not None:
            result = _result_receipt(port, read_gold=True)
            if result is None or not result[0]:
                return None
            reading, receipt = result
            amount, gold = _alpha_coin_amount(reading['items']), reading.get('gold')
            if (amount is None or type(gold) is not int or gold < amount
                    or not matches_bonus(port.progress, reading)):
                return None
            return dict(scene='event_gold_obtained', event_source=source, signature=reading['signature'],
                        result_frame=reading['result_frame'], result_read_id=receipt['task_id'],
                        items=reading['items'], amount=amount, gold=gold,
                        candidate_actions=[dict(type='close_event_gold', amount=amount)])
        source = _result_source(port.progress)
        if source is None:
            return None
        result = _result_receipt(port)
        if result is None or not result[0]:
            return None
        reading, _ = result
        close = dict(type='close_event_result', signature=reading['signature'], event_source=source)
        # The map handler reconciles a rest against a verified item_reward.
        kind = 'item_reward' if source['type'] == 'rest' else 'event_obtained'
        return dict(scene=kind, event_source=source, items=reading['items'],
                    signature=reading['signature'], candidate_actions=[close])
    if scene.kind == 'event_animation':
        return dict(scene=scene.kind, candidate_actions=[dict(type='event_skip_animation')])
    if scene.kind != 'event':
        return None
    event = scene.payload.get('event', {})
    if event.get('trusted') is not True and type(event.get('event_id')) is int:
        again = port.runtime.observe(probe_kinds=('event',), timeout=4)
        fresh = again.payload.get('event', {})
        if again.kind != 'event' or fresh.get('event_id') != event['event_id']:
            return None
        event = fresh
    if event.get('trusted') is not True or event.get('same_frame') is not True:
        return None
    event_id = event['event_id']
    options = _option_data().get(event_id, {})
    controls = event.get('choices', [])
    if not options or len(controls) != len(options) or {c['choice_id'] for c in controls} != set(options):
        return None
    if any(options[c['choice_id']]['choice_num'] != c['slot'] + 1 for c in controls):
        return None
    actions = [dict(type='event_select', event_id=event_id, choice_id=c['choice_id'])
               for c in controls if c['enabled_confidence'] >= .35]
    return dict(scene='event', event_id=event_id, frame=event['frame_pixel_sha256'],
                options=[dict(row) for row in options.values()], controls=controls, candidate_actions=actions)


def _policy_choice(settings, before, progress, eligible):
    from .character_recognition import canonical_id
    strategy = strategy_value(settings, 'strategy')
    ids = before.get('owned_unit_ids', progress.get('owned_unit_ids', progress.get('known_unit_ids', ())))
    if not isinstance(ids, (tuple, list)):
        ids = ()
    owned = tuple(dict.fromkeys(canonical_id(str(uid // 100)) for uid in ids
                               if type(uid) is int and 100000 <= uid < 100000000 and uid % 100 == 1))
    marks = before.get('marks', progress.get('relic_stacks', progress.get('marks'))) or {}
    marks = {mark: value for mark, value in marks.items()
             if mark in MARKS and type(value) is int and 0 <= value <= 30} if isinstance(marks, dict) else {}
    forecast = screen_forecast(settings, before, progress, owned)
    planner = Planner(configured_optimizer(strategy), area=forecast.area,
                      route_mode=strategy_value(strategy_value(settings, 'policy'), 'mode', 'value'),
                      normal_win_rate=strategy_value(strategy, 'normal_win_rate', 95),
                      extreme_win_rate=strategy_value(strategy, 'extreme_win_rate', 70),
                      chain_policy=strategy_value(strategy, 'event_chain_policy', 'auto'),
                      event_choice_overrides=strategy_value(strategy, 'event_choice_overrides', {}))
    choices = [Choice(c['choice_id'], c['slot'], tuple(c['box']), c['enabled_confidence'])
               for c in before['controls'] if c['choice_id'] in eligible]
    picked = planner.decide(before['event_id'], choices, owned, Context(), marks, trusted=True, forecast=forecast)
    if not picked or not picked.action_safe or picked.choice not in choices:
        return None
    return picked


def _eligible(before, progress):
    gold = screen_budget(before, progress)
    options = _option_data().get(before.get('event_id'), {})
    if not options or before.get('options') != list(options.values()):
        return {}
    available = {c['choice_id'] for c in before['controls'] if c['choice_id'] in options
                 and options[c['choice_id']]['choice_num'] == c['slot'] + 1 and c['enabled_confidence'] >= .35}
    return {a['choice_id']: a for a in before['candidate_actions'] if a.get('choice_id') in available
            and a.get('event_id') == before['event_id'] and a.get('type') == 'event_select'
            and condition_met(options[a['choice_id']]['condition_type'],
                              options[a['choice_id']]['condition_value'], gold)}


def choose(port, before, progress, decision):
    if before['scene'] == 'event_gold_obtained':
        from .screen_event_battle import event_bonus_source, matches_bonus
        if (verified_gold_page(before) and before['event_source'] == event_bonus_source(progress)
                and matches_bonus(progress, before)):
            return before['candidate_actions'][0]
        return None
    if before['scene'] in ('event_obtained', 'item_reward'):
        return before['candidate_actions'][0] if before['event_source'] == _result_source(progress) else None
    if before['scene'] == 'event_animation':
        return dict(type='event_skip_animation')
    if before['scene'] != 'event':
        return None
    eligible = _eligible(before, progress)
    event_id = before['event_id']
    settings = getattr(port, 'settings', None)
    strategy = strategy_value(settings, 'strategy')
    overrides = strategy_value(strategy, 'event_choice_overrides', {}) or {}
    chain = strategy_value(strategy, 'event_chain_policy', 'auto')
    skipped = unavailable_preferences(event_id, strategy, eligible, screen_budget(before, progress),
                                      lower_bound=screen_balance(before, progress) is None)

    def selection(uid, reason):
        if skipped:
            reason = f'{skipped}，{reason}'
        player_log.text(f'事件 {event_id} 选择 {uid}，{reason}')
        return eligible[uid]

    if not eligible:
        player_log.text(f'事件 {event_id} 没有可用选项' + (f'，{skipped}' if skipped else ''))
        return None
    configured = preferred(event_id, eligible, overrides, chain)
    if configured is not None:
        manual = overrides.get(str(event_id), overrides.get(event_id))
        return selection(configured, '按单事件指定' if manual == configured else '按连续事件策略')
    if len(eligible) == 1:
        return selection(next(iter(eligible)), '仅此项可用')
    if decision is not None and all(type(o['unit_id']) is int for o in before['options']):
        data = dict(event_id=event_id, options=before['options'])
        advice = port.suggest(decision, 'event', data, before, progress)
        if isinstance(advice, dict) and advice.get('action') == 'select' and type(advice.get('choice_num')) is int:
            for option in before['options']:
                if option['choice_num'] == advice['choice_num'] and option['choice_id'] in eligible:
                    return selection(option['choice_id'], '按决策服务建议')
    picked = _policy_choice(settings, before, progress, eligible)
    if picked is None:
        player_log.text(f'事件 {event_id} 无法确认安全选项' + (f'，{skipped}' if skipped else ''))
        return None
    return selection(picked.choice.choice_id, getattr(picked, 'explanation', '') or '按智能决策')


def dispatch(port, action, before):
    if port.stop() or action not in before['candidate_actions']:
        raise BatchStopped('event_input_unknown')
    if action['type'] == 'close_event_gold' and before['scene'] == 'event_gold_obtained':
        if choose(port, before, port.progress, None) != action:
            raise BatchStopped('event_result_source_unknown')
        result = _result_receipt(port, before['signature'], read_gold=True, amount=action['amount'], gold=before['gold'])
        if result is None:
            raise BatchStopped('event_result_close_unknown')
        return result[1]
    if before['scene'] in ('event_obtained', 'item_reward') and action['type'] == 'close_event_result':
        if _result_source(port.progress) != action['event_source']:
            raise BatchStopped('event_result_source_unknown')
        result = _result_receipt(port, action['signature'])
        if result is None:
            raise BatchStopped('event_result_close_unknown')
        return result[1]
    if action['type'] == 'event_skip_animation' and before['scene'] == 'event_animation':
        return port.runtime.perform(port.last_scene, 'skip_event_animation')
    if (action['type'] != 'event_select' or action['event_id'] != before.get('event_id')
            or action['choice_id'] not in _eligible(before, port.progress)):
        raise BatchStopped('event_input_unknown')
    control = next(c for c in before['controls'] if c['choice_id'] == action['choice_id'])
    selected = Choice(control['choice_id'], control['slot'], tuple(control['box']), control['enabled_confidence'])
    resource = runtime_resource(port.tasker)
    if getattr(resource, '_labyrinth_event_observer', None) is None:
        observer = port.runtime.observer.event
        if not resource.register_custom_recognition(NAME, observer):
            raise BatchStopped('event_install_failed')
        resource._labyrinth_event_observer = observer
    return choose_event_once(port.tasker, before['event_id'], selected)


def reconcile(action, before, after):
    if action not in before.get('candidate_actions', ()):
        return False
    scene = after.get('scene')
    if action['type'] == 'close_event_gold' and before['scene'] == 'event_gold_obtained':
        return (verified_gold_page(before) and scene == 'map' and after.get('handler') == 'map'
                and type(after.get('gold')) is int and after['gold'] == before['gold'])
    if action['type'] == 'close_event_result' and before.get('scene') == 'item_reward':
        source = before.get('event_source') or {}
        if source.get('type') != 'rest' or source != action.get('event_source'):
            return False
        if scene == 'item_reward':
            return (after.get('event_source') == source and bool(after.get('signature'))
                    and after['signature'] != before['signature'])
        gold = after.get('gold')
        return (scene == 'map' and after.get('handler') == 'map' and after.get('region') == source['region']
                and type(gold) is int and gold >= source['gold_before'])
    if action['type'] == 'close_event_result' and before.get('scene') == 'event_obtained':
        if scene == 'event_obtained':
            return (after.get('event_source') == before['event_source'] and bool(after.get('signature'))
                    and after['signature'] != before['signature'])
        return scene in _FOLLOWING or (scene == 'event' and after.get('event_id') in _option_data())
    if scene == 'event_obtained':
        return after.get('event_source') == action and bool(after.get('signature'))
    if action['type'] == 'event_skip_animation':
        return before.get('scene') == 'event_animation' and (
            scene in _FOLLOWING or (scene == 'event' and after.get('event_id') in _option_data()))
    if (action['type'] != 'event_select' or before.get('scene') != 'event'
            or before.get('event_id') != action.get('event_id')):
        return False
    if scene == 'joined':
        from .screen_event_gold import direct_event_offer
        if direct_event_offer(before, action):
            from .screen_event_battle import _recruits_for_card
            return _recruits_for_card(after.get('added_unit_ids'), action['choice_id'])
    if scene == 'event':
        return after.get('event_id') in _option_data() and after['event_id'] != before['event_id']
    return scene in _FOLLOWING or scene == 'event_animation'
