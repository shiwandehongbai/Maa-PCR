"""Maa three-choice role rewards: one-frame offers, guarded input, explicit readback.

Native names precede portraits. All three slots must be located; one unsafe
identity may be excluded, never guessed. Selection ACK and actual joining are
recorded separately.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import re
from .. import native, ocr_texts, player_log
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .pipeline_guard import pipeline_guard
from .roles import Context,load_optimizer,configured_optimizer,strategy_value
from .text_normalize import paren_tolerant_escaped, parens_balanced
from .timing import Timings

# Localized names and exact OCR variants verified on role reward frames.
ALIASES={'步美(怪盗)':'1215','佩可莉姆(圣诞节)':'1279','优衣(礼服)':'1156','古蕾雅':'1094',
    '比莉斯塔(超负荷)':'1212'}

def normalized_name(value):
    # One implementation: the shared character layer owns name folding.
    from ..character.catalog import normalized_name as fold
    return fold(value)

def resolve_role_name(value,optimizer):
    from .character_recognition import canonical_id,load_character_pack
    name=reward_name_key(value)
    if not name or not parens_balanced(value):
        raise BatchStopped('role_reward_profile_unknown')
    keys={canonical_id(key) for key,profile in optimizer.profiles.items() if reward_name_key(profile.data.get('displayName',''))==name}
    for person in load_character_pack()[2].values():
        if any(reward_name_key(word)==name for word in (person.get('name',''),person.get('officialName',''),*person.get('aliases',[]))):
            keys.add(canonical_id(person['id']))
    keys.update(key for alias,key in ALIASES.items() if reward_name_key(alias)==name)
    if len(keys)!=1:raise BatchStopped('role_reward_profile_unknown')
    key=next(iter(keys))
    if key not in optimizer.profiles:raise BatchStopped('role_reward_profile_unknown')
    return key

def reward_name_key(value):
    return ''.join(c.lower() for c in normalized_name(value) if c.isalnum())

def reward_name_family(value):
    return reward_name_key(normalized_name(value).split('(',1)[0])

def reward_identity_safe(card):
    # Fixed upstream reward gate; full-roster icon trust alone is insufficient.
    return (card.get('trusted') is True and bool(card.get('character_id')) and bool(card.get('name'))
        and (card.get('identity_source')=='maa_name'
            or card.get('confidence',0)>=.50 and card.get('rival_margin',0)>=.10))

@dataclass(frozen=True)
class RoleOffer:
    slot: int
    character_id: str
    words: tuple

def role_offer_from_words(slot,words,optimizer):
    words=sorted(words,key=lambda w:(w.get('box',[0,0])[1],w.get('box',[0])[0]))
    if not 1<=len(words)<=3:raise BatchStopped('role_reward_names_unknown')
    x=(124,493,863)[slot]
    for word in words:
        box=word.get('box');text=word.get('text')
        if (not isinstance(text,str) or not text.strip() or word.get('score',0)<.85
                or not isinstance(box,list) or len(box)!=4 or any(type(v) is not int for v in box)
                or box[0]<x or box[1]<444 or box[2]<=0 or box[3]<=0
                or box[0]+box[2]>x+294 or box[1]+box[3]>508):raise BatchStopped('role_reward_names_unknown')
    key=resolve_role_name(''.join(w['text'] for w in words),optimizer)
    return RoleOffer(slot,key,tuple(dict(w) for w in words))

def portrait_offers(observation,optimizer):
    cards=observation.get('cards',())
    if observation.get('page')!='reward' or tuple(c.get('slot') for c in cards)!=(0,1,2):raise BatchStopped('role_reward_unknown')
    offers=[]
    for card in cards:
        if not reward_identity_safe(card):continue
        key=card.get('character_id')
        if key not in optimizer.profiles:continue
        offers.append(RoleOffer(card['slot'],key,({'text':card['name']},)))
    if len(offers)<2:raise BatchStopped('role_reward_profile_unknown')
    if len({o.character_id for o in offers})!=len(offers):raise BatchStopped('role_reward_names_ambiguous')
    return tuple(offers)

@contextmanager
def portrait_selection(tasker,characters,offers,slot):
    # Current-frame business identities replace nine old OCR word-box guards.
    node = characters.namespace + 'Read'
    selected=next(o for o in offers if o.slot==slot)
    override={node:dict(custom_recognition_param=dict(mode='read',page='reward',expected_slot=slot,expected_role=selected.character_id)),
        'LabyRoleRewardSelectOnce':dict(recognition='And',all_of=[f'LabyRoleRewardButton{slot}',node],
            action='Click',target=True,max_hit=1,next=[],timeout=3000,rate_limit=250)}
    with pipeline_guard(tasker.resource, override, 'role_reward'):
        yield

@contextmanager
def joined_guard(tasker,selected):
    # Read the outcome sentence; the added roster item identifies the selected variant.
    pattern=r'\s*'.join(paren_tolerant_escaped(re.escape(normalized_name(w['text']))) for w in selected.words)
    overrides={
        'LabyRoleRewardJoinedMessage':dict(expected=ocr_texts.text('labyrinth.joined.message'),only_rec=False),
        'LabyRoleRewardJoinedItem':dict(expected=r'^\s*'+pattern+r'\s*$')}
    _remember_evidence('LabyRoleRewardJoinedMessage','labyrinth.joined.message')
    with pipeline_guard(tasker.resource, overrides, 'role_reward'):
        yield

def _adjacent_picker_cards(left, right):
    from .character_recognition import VIEWPORTS

    x, y, width, height = left['box']
    next_x, next_y, _, _ = right['box']
    if y == next_y:
        return 0 <= next_x - (x + width) <= width // 4
    viewport_x, _, viewport_width, _ = VIEWPORTS['opening']
    return (0 <= next_y - (y + height) <= height // 4
            and x + width >= viewport_x + viewport_width - width // 2
            and next_x <= viewport_x + width // 2)


def _picker_selection_removed(before, after, invited):
    """Verify removal of the invited cards visible before the invitation."""
    # The recognizer only marks a character ID trusted if it is unique in the frame.
    previous = {card['character_id']: i for i, card in enumerate(before) if card['trusted']}
    following = {card['character_id']: i for i, card in enumerate(after) if card['trusted']}
    visible = invited.intersection(previous)
    anchors = [role for role in previous if role in following]
    if not visible or anchors != [role for role in following if role in previous]:
        return False

    verified = set()
    for left, right in zip(anchors, anchors[1:]):
        if following[right] != following[left] + 1:
            continue
        span = before[previous[left]:previous[right] + 1]
        removed = span[1:-1]
        if (removed and all(card['trusted'] and card['selected'] and card['character_id'] in invited for card in removed)
                and all(_adjacent_picker_cards(a, b) for a, b in zip(span, span[1:]))
                and _adjacent_picker_cards(after[following[left]], after[following[right]])):
            verified.update(card['character_id'] for card in removed)
    # An unreadable card elsewhere in the viewport must not hide a proven
    # deletion. Vertical scrolling alone cannot move two cards left a column.
    if len(invited) == 1 and not verified:
        from .character_recognition import CONFIDENCE

        role = next(iter(visible))
        index = previous[role]
        span = before[max(0, index - 1):index + 3]
        if (len(span) == 4 and span[0]['trusted'] and span[1]['selected']
                and len({c['box'][1] for c in span}) == 1):
            left, right = (following.get(c['character_id']) if c['trusted'] else None for c in span[2:])
            if left is not None and left > 0 and right == left + 1:
                shifted = after[left - 1:right + 1]
                neighbour = shifted[0]
                candidates = neighbour.get('candidates', ())
                anchor = span[0]['character_id']
                if neighbour['trusted']:
                    same_neighbour = neighbour['character_id'] == anchor
                else:
                    same_neighbour = (candidates and candidates[0]['character_id'] == anchor
                        and candidates[0]['confidence'] >= CONFIDENCE
                        and all(c['character_id'] != role for c in candidates))
                if (same_neighbour and len({c['box'][1] for c in shifted}) == 1
                        and all(_adjacent_picker_cards(a, b) for a, b in zip(span, span[1:]))
                        and all(_adjacent_picker_cards(a, b) for a, b in zip(shifted, shifted[1:]))
                        and all(abs(old['box'][0] - new['box'][0]) <= old['box'][2] // 20
                                for old, new in zip(span[:3], shifted))):
                    verified.add(role)
    return verified == visible


def free_role_successor(current,actual,invited):
    """Decide whether a reset picker is a valid successor of an invitation.

    ``current`` is the picker observation taken before the invitation and
    ``actual`` the fresh read after it. Structural proofs run first; when the
    reflowed portraits cannot prove the removal, the picker's owned-party
    counter is used: an applied invitation always advances it by the invited
    count, while a picker that merely reset after a rejected invitation keeps
    it. Returns ``(accepted, detail)`` where detail is the acceptance evidence
    or the rejection reason.
    """
    from .character_recognition import CharacterNavigation

    invited=set(invited)
    if actual is None:return False,'后续选人页读回失败'
    if actual.get('stable') is not True:return False,'后续选人页尚未稳定'
    if (actual.get('count')!=0 or actual.get('selected')
            or type(actual.get('required_count')) is not int or not 1<=actual['required_count']<=3):
        return False,'选择计数未确认归零'
    before=tuple(c.get('character_id') if c.get('trusted') else None for c in current['cards'])
    visible=invited.intersection(before)
    if not visible or actual.get('filter')!=current.get('filter'):
        return False,'看不到邀请前的已选角色，或前后筛选不同'
    offered={c.get('character_id') for c in actual['cards'] if c.get('trusted')}
    if not invited.isdisjoint(offered):return False,'上一轮邀请的角色仍在候选名单'
    previous_scroll=current.get('scrollbar',{});following_scroll=actual.get('scrollbar',{})
    stationary=(previous_scroll==following_scroll or CharacterNavigation.unchanged(
        {'scrollbar':previous_scroll},{'scrollbar':following_scroll}))
    if (stationary and set(before)-invited-{None}<=offered
            and (len(actual['cards'])<len(before)
                or any(role in visible and card.get('trusted') is True and card.get('character_id')!=role
                    for role,card in zip(before,actual['cards'])))):
        return True,''
    # A changed viewport can hide unrelated cards. Require the old neighbours to
    # touch where the invited cards used to be.
    if actual.get('filter') is not None and _picker_selection_removed(
            current['cards'],actual['cards'],invited):return True,''
    party_before=current.get('party_count');party_after=actual.get('party_count')
    if type(party_before) is int and type(party_after) is int:
        if party_after==party_before+len(invited):
            return True,f"角色数 {party_before}→{party_after}"
        return False,f"角色数未增加（{party_before}→{party_after}），找不到足够的候选补位证据"
    return False,'选择已归零，但找不到足够的候选补位证据'


def forecast_for_reward(actions, route, node, *, kind, shop=None):
    """Bind a proposal to this reward and only the route following it.

    A post-battle wallet is not visible until the next map. Use a confirmed
    pre-battle balance only as a bound on model inputs, never as spendable gold.
    """
    from .routes import Route
    if type(route) is not Route or route.source != 'protocol' or node not in route.nodes:
        return None
    from dataclasses import replace
    from .event_context import protocol_boundary
    from .event_battle import verified_inventory
    from .event_outcomes import OPTIONS, PRINCIPAL, outcomes
    from .route_planning import NORMAL, EX, BOSS, EVENT, SHOP

    forecast = protocol_boundary(actions, route, node)
    if forecast.route is None:
        return forecast
    state = dict(forecast.state, gold_verified=False, inventory_verified=False)
    state.pop('gold', None)
    if kind == 'shop' and node.block_type == SHOP and shop is not None:
        roster = tuple(shop['owned'])
        state['jun_owned'] = '1047' in roster
        if shop.get('gold') is not None:
            state.update(gold=shop['gold'], gold_verified=True)
        if shop.get('relic_ids') is not None:
            state['owned_relic_ids'] = tuple(sorted(set(state['owned_relic_ids']) | set(shop['relic_ids'])))
    elif node.block_type not in (NORMAL, EX, BOSS, EVENT):
        return forecast
    prior = route.nodes[forecast.offset - 2]
    data = verified_inventory(actions, route, prior)
    if data.get('models') is None:
        return replace(forecast, state=state, battle=data)
    if node.block_type == SHOP:
        # Only a full, named post-payment receipt can attest the new balance.
        if (shop.get('gold') is None or shop.get('relic_ids') is None or not shop.get('stacks')
                or not set(data['owned']).issubset(roster) or len(set(roster)) != len(roster)):
            return replace(forecast, state=state)
        relics = tuple(sorted(set(data['relic_ids']) | set(shop['relic_ids'])))
        if 50002 in relics and 50002 not in data['relic_ids']:
            planner = getattr(actions, 'battle_planner', None)
            data['revive_available'] = getattr(planner, 'used_revive', None) is False
        data.update(owned=roster, stacks=dict(shop['stacks']), relic_ids=relics, gold=shop['gold'])
        state.update(owned_relic_ids=relics, units=len(roster), relics=len(relics),
                     inventory_verified=True)
    else:
        cost = 0
        if node.block_type == EVENT:
            receipt = getattr(actions, 'last_role_event', None)
            if not receipt or receipt[:2] != (route.enter_id, node.block_id):
                return forecast
            event, choice = receipt[2:]
            if choice not in OPTIONS.get(event, ()) or not any(
                    o.units and o.selection not in ('random_class', 'random_any') for o in outcomes(choice)):
                return forecast
            cost = PRINCIPAL.get(choice, 0)
        before = data.pop('gold')
        if before < cost:
            return forecast
        # Battle income cannot decrease the wallet; event exchanges can.
        # Both model feature views clamp coins at 10,000.
        lower = before - cost
        data['gold_bounds'] = (lower, max(lower, 10_000))
        # The current reward has not joined yet. Preserve the known starting
        # counts for projections, but do not certify a new post-battle HUD.
        state.update(units=len(data['owned']), relics=len(data['relic_ids']),
                     owned_relic_ids=data['relic_ids'])
    data['boss_mode'] = strategy_value(state.get('shop_strategy'), 'boss_mode', 'multi')
    return replace(forecast, state=state, battle=data)


def ranked_role(optimizer, candidates, acquired, context, *, strategy, forecast=None,
                free=False, log=player_log.text):
    """Rank only the currently bound cards. A recommendation never adds a role."""
    from .role_planning import plan_roles

    candidates = tuple(key for key in candidates if key not in (acquired or ()))
    if not candidates or len(set(candidates)) != len(candidates):
        return None
    ranked = plan_roles(optimizer, candidates, acquired, context,
                        weights=strategy_value(strategy, 'deployment_weights', (1, .35, .2)),
                        forecast=forecast, free=free)
    if not ranked or ranked[0].get('character_id') not in candidates:
        return None
    winner = ranked[0]
    if winner.get('explanation'):
        log(f"角色奖励 · 推荐 {winner['character_id']}，{winner['explanation']}")
    return winner['character_id']


class MaaRoleReward:
    def __init__(self,tasker,stamp,*,optimizer=None,timings=None,characters=None,forecast=None):
        self.tasker,self.stamp=tasker,stamp
        self.characters=characters
        self.forecast=forecast
        self.optimizer=optimizer or load_optimizer();self._provided_optimizer=optimizer;self.timings=timings or Timings();self.attempted=set()

    def choose_free(self,batch,enter_id,reward_id,acquired,*,defer_joined=False):
        """Plan each visible free pick afresh without assuming that the invitation succeeded."""
        from .character_recognition import CharacterNavigation,SELECTION_CONFIRMATION_TIMEOUT_SECONDS
        if type(enter_id) is not int or enter_id<=0 or not isinstance(reward_id,str) or not reward_id:
            raise BatchStopped('role_reward_identity_required')
        key=(enter_id,reward_id)
        if key in self.attempted or batch.journal.any_event(
                lambda e: e.get('operation','').startswith('event_free_role_')
                and (e.get('enter_id'),e.get('reward_id'))==key):
            raise BatchStopped('role_reward_already_attempted')
        batch.checkpoint();self.attempted.add(key)
        strategy=getattr(batch.settings,'strategy',None)
        optimizer=self._provided_optimizer or configured_optimizer(strategy)
        chars=self.characters
        if chars is None:raise BatchStopped('character_callback_unavailable')
        current,receipt=chars.read(batch,'opening')
        required=current.get('required_count')
        if type(required) is not int or not 1<=required<=3 or current['count']!=0 or current['selected']:
            raise BatchStopped('event_free_role_count_unknown')
        selected=[];scrolls=0
        nav=CharacterNavigation(chars,self.stamp)
        while len(selected)<required:
            views=nav.scroll_views(batch,enter_id,'opening',current,'down',limit=24-scrolls,reason='character_not_visible')
            excluded = set(acquired) | set(selected)
            for position, current in enumerate(views, start=scrolls):
                scrolls = position
                batch.checkpoint()
                cards=[c for c in current['cards'] if c['trusted'] and not c['selected']
                    and c['character_id'] not in excluded
                    and c['character_id'] in optimizer.profiles and optimizer.profiles[c['character_id']].rating is not None]
                if cards:break
            else:raise BatchStopped('character_not_visible')
            cards.sort(key=lambda c: (c['box'][1], c['box'][0]))
            with self.timings.measure('strategy'):
                role = ranked_role(optimizer, (card['character_id'] for card in cards),
                                   tuple(acquired) + tuple(selected), Context(), strategy=strategy,
                                   forecast=self.forecast, free=True, log=batch.emit_log)
            if role is None:
                raise BatchStopped('role_reward_strategy_unknown')
            before=sorted(selected);after=sorted(selected+[role])
            fields=dict(enter_id=enter_id,reward_id=reward_id,role_id=role,required_count=required)
            def send(oid):
                batch.checkpoint()
                _,sent=chars.run('ToggleOnce',dict(mode='toggle',page='opening',event_free=True,
                    role_id=role,expected_selected=before),input=True)
                return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            clicked=batch.transaction('event_free_role_select',fields,send)
            current,receipt=chars.wait_for(batch,'opening',lambda v:v['count']==len(after)
                and v.get('required_count')==required and set(v['selected'])<=set(after),
                timeout=SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
            batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,native=receipt,
                input_native=clicked['input_native'],selection_verified=True),**fields)
            selected=after
        fields=dict(enter_id=enter_id,reward_id=reward_id,roles=selected,required_count=required)
        def invite(oid):
            batch.checkpoint()
            _,sent=chars.run('InviteOnce',dict(mode='invite',page='opening',
                expected_selected=selected,required_count=required),input=True)
            return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('event_free_role_invite',fields,invite)
        if defer_joined:
            from .scene import MaaSceneRuntime
            invited=set(selected)
            rejected=[None]
            def advanced(value):
                if value.kind!='free_role_reward':return True
                actual=chars.probe(batch,'opening')
                # Another choice imprint resets the picker before the batch JOINED page.
                accepted,detail=free_role_successor(current,actual,invited)
                if accepted:
                    if detail:player_log.text(f'黎明界连续选人已确认（{detail}），继续下一轮')
                    return True
                rejected[0]=detail
                return False
            try:
                after=MaaSceneRuntime(self.tasker,self.stamp,timings=self.timings).wait_for(batch,{'free_role_reward','joined','event_animation'},source='free_role_reward',accept=advanced,timeout=12,reason='role_reward_readback_unknown',acquisition_fields=dict(source='maa',enter_id=enter_id,reward_id=reward_id))
            except BatchStopped as error:
                if error.args==('role_reward_readback_unknown',) and rejected[0]:
                    player_log.text(f'黎明界邀请操作已确认，后续未通过核对。{rejected[0]}。')
                raise
            return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,roles_pending=selected,inventory_added=False,selection_pending=True,following_scene=after,native=after.native,input_native=clicked['input_native']),**fields)
        batch.checkpoint();joined,receipt=chars.read(batch,'joined',stable=False)
        if sorted(joined.get('roles_joined',()))!=selected:raise BatchStopped('role_reward_readback_unknown')
        return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,
            roles_joined=selected,inventory_added=True,native=receipt,input_native=clicked['input_native'],
            input_action_verified=True),**fields,inventory_added=True)

    def choose(self,batch,enter_id,reward_id,acquired,context=Context(),*,defer_joined=False):
        if type(enter_id) is not int or enter_id<=0 or not isinstance(reward_id,str) or not reward_id:raise BatchStopped('role_reward_identity_required')
        key=(enter_id,reward_id)
        if key in self.attempted or batch.journal.any_event(
                lambda e: e.get('operation')=='role_reward_select'
                and (e.get('enter_id'),e.get('reward_id'))==key):raise BatchStopped('role_reward_already_attempted')
        batch.checkpoint()

        strategy=getattr(batch.settings,'strategy',None)
        optimizer=self._provided_optimizer or configured_optimizer(strategy)
        if self.characters is None:raise BatchStopped('character_callback_unavailable')
        observation,receipt=self.characters.read(batch,'reward',stable=False)
        offers=portrait_offers(observation,optimizer)
        with self.timings.measure('strategy'):
            role = ranked_role(optimizer, (o.character_id for o in offers), acquired, context,
                               strategy=strategy, forecast=self.forecast, log=batch.emit_log)
        if role is None:raise BatchStopped('role_reward_strategy_unknown')
        selected=next(o for o in offers if o.character_id==role)
        fields=dict(enter_id=enter_id,reward_id=reward_id,role_id=selected.character_id)
        self.attempted.add(key)
        def send(oid):
            batch.checkpoint()
            with self.timings.measure('page_wait'):result=native.run(self.tasker,'LabyRoleRewardSelectOnce',reset_hits=('LabyRoleRewardSelectOnce',))
            if not result['native_ok'] or not any(n['name']=='LabyRoleRewardSelectOnce' and n.get('completed') and n.get('action',{}).get('success') for n in result.get('nodes',())):raise BatchStopped('role_reward_input_unknown')
            return self.stamp(operation_id=oid,**fields,native=result,input_native=result,input_action_verified=True)
        guard=portrait_selection(self.tasker,self.characters,offers,selected.slot)
        with guard:clicked=batch.transaction('role_reward_select',fields,send)
        batch.checkpoint()
        if defer_joined:
            from .scene import MaaSceneRuntime
            runtime=MaaSceneRuntime(self.tasker,self.stamp,timings=self.timings)
            final_choice=observation.get('remaining')==1
            before=tuple(c.get('character_id') for c in observation['cards'])
            def advanced(value):
                if value.kind!='role_reward':return True
                actual=self.characters.probe(batch,'reward')
                if actual is None:return False
                if actual.get('remaining',0)<observation.get('remaining',0):return True
                current=tuple(c.get('character_id') for c in actual['cards'])
                # Identity completion on the same page cannot authorize another choice.
                return (tuple(c.get('slot') for c in actual['cards'])==(0,1,2)
                    and current!=before and len(set(before))==len(set(current))==3
                    and all(reward_identity_safe(c) for c in (*observation['cards'],*actual['cards'])))
            # The map can show briefly between reward rounds or before JOINED.
            after=runtime.wait_for(batch,{'role_reward','joined','event_animation'},
                source={'role_reward','map'},accept=advanced,timeout=12,
                reason='role_reward_readback_unknown',
                acquisition_fields=dict(source='maa',enter_id=enter_id,reward_id=reward_id) if final_choice else None)
            return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,roles_pending=[selected.character_id],selection_pending=True,inventory_added=False,following_scene=after,native=after.native,input_native=clicked['input_native']),**fields)
        with joined_guard(self.tasker,selected):
            observation,joined=self.characters.read(batch,'joined',stable=False,expected_role=selected.character_id)
            verified=observation['roles_joined']==[selected.character_id]
        readback=dict(verified=verified,role_id=selected.character_id,inventory_added=verified,native=joined)
        if not isinstance(readback,dict) or readback.get('verified') is not True or readback.get('role_id')!=selected.character_id or readback.get('inventory_added') is not True:raise BatchStopped('role_reward_readback_unknown')
        return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,inventory_added=True,
            native=readback,input_native=clicked['input_native'],input_action_verified=True),**fields,inventory_added=True)
