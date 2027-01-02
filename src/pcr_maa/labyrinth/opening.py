"""Upstream configured invitations with fresh Maa selection and joined feedback.
Each input belongs to a locked Batch intent; actual joined identities and final Map
are read independently. Private SDK creation/account qualification remains
with the caller. Generic card resources come from the pinned upstream pack.
"""
from collections.abc import Mapping
from .. import native, ocr_texts
from .batch import BatchStopped
from .config import valid_guild_id
from .ocr_evidence import remember as _remember_evidence
from .strategies import UPSTREAM_OPENING_SLOTS
from .timing import Timings

JOINED_CONFIRMATION_TIMEOUT_SECONDS=12
INVITATION_TRANSITION_TIMEOUT_SECONDS=45
POST_GRANT_MAP_STABILITY_SECONDS=12

# Opening defaults are shared with the legacy helpers below; see
# strategies.UPSTREAM_OPENING_SLOTS (documented in LABYRINTH_GUILD_ROSTERS.md
# and LABYRINTH_UPSTREAM_PARITY.md).  An empty GUI selection always means
# "use these".


def _guild_units(settings,guild_id):
    """The selected guild's full character-id list, when the GUI supplied it.

    Optional: configurations saved before this field (or older GUI builds) have
    no guild_units and keep the historical per-card matching path.  Settings
    validation already guarantees unique 4-6 digit ids per guild, and freezes
    the parsed mapping (MappingProxyType), so any Mapping is accepted here; an
    exact-dict check silently dropped every real parsed configuration.
    """
    strategy=getattr(settings,'strategy',None)
    units=getattr(strategy,'guild_units',None) if strategy is not None else None
    if not isinstance(units,Mapping):return None
    value=units.get(str(guild_id)) if type(guild_id) is int else None
    if type(value) not in (tuple,list) or not value:return None
    return tuple(value)

def automatic_slots(optimizer, route, guild_id, roster, visible, mode):
    """Shortlist complete trios, never treating a forecast as a recruited unit."""
    from itertools import combinations
    from .decision import Decision, DecisionPolicy
    from .roles import Context
    from .strategies import GRANTED, opening_roster

    if mode not in ('smart_score', 'fast', 'stable') or not roster or route is None:
        return None
    granted = GRANTED.get(guild_id, ())
    default = opening_roster(guild_id, roster)
    if not default or not all(uid in optimizer.profiles for uid in default + granted):
        return None
    cases = [n.block_type for n in route.nodes if n.area <= 2 and n.block_type in (2, 3)][:3]
    if not cases:
        return None
    # The first normal and EX quests are usually hidden. Cover packs and
    # single targets without assigning an invented quest ID or win rate.
    single, group = Context(targets=1), Context(targets=3)
    available = [u for u in roster if u not in granted and u in optimizer.profiles
                 and optimizer.profiles[u].position is not None]
    if len(available) < 3 or not set(default) <= set(available):
        return None
    leaders = sorted(available, key=lambda u: max(
        optimizer.priority(optimizer.profiles[u], c) for c in (single, group)), reverse=True)
    pool = tuple(dict.fromkeys(default + tuple(leaders[:9])))
    trios = [default] + [row for row in combinations(pool, 3) if row != default]
    scored = []
    for trio in trios:
        members = trio + granted
        one, many = (optimizer.score(members, c) for c in (single, group))
        # Use the same personal ratings and survival settings as live parties.
        value = sum(many.score if kind == 2 else one.score for kind in cases) / len(cases)
        ready = min(one.frontline, many.frontline) >= optimizer.cfg('minimumReliableVanguard')
        scored.append((ready, Decision(trio, points=value, fit=min(one.score, many.score),
                                       cost=len(set(trio) - visible))))
    safe = [d for ready, d in scored if ready] or [d for _, d in scored]
    if mode == 'fast':
        # Among the stronger candidates prefer those ready on this page.
        safe = sorted(safe, key=lambda row: row.points, reverse=True)[:3]
        safe = [d for d in safe if d.cost == min(row.cost for row in safe)]
    chosen = DecisionPolicy.decide(mode, safe, 'opening', 3).action
    if set(chosen) == set(default):
        return None
    # Order only affects paging. CharacterNavigation still verifies every card.
    return tuple((uid,) for uid in sorted(chosen, key=lambda key: key not in visible))


class MaaOpening:
    def __init__(self,tasker,stamp,*,timings=None,characters=None):
        self.tasker,self.stamp=tasker,stamp
        self.timings=timings or Timings()
        self.used=set();self.granted_used=set();self.grants={};self._characters=characters
    def _run(self,node,*,input=False):
        with self.timings.measure('page_wait'):
            receipt=native.run(self.tasker,node,reset_hits=(node,) if input else ())
        if not receipt['native_ok'] or not any(n['name']==node and n['completed'] for n in receipt['nodes']):
            raise BatchStopped('opening_input_unknown' if input else 'opening_readback_unknown')
        if input and not any(n['name']==node and n.get('action') and n['action']['success'] for n in receipt['nodes']):
            raise BatchStopped('opening_input_unknown')
        return receipt
    def _wait_invitation_joined(self,batch,enter_id,invited):
        from .scene import MaaSceneRuntime
        # Leave a full portrait read after three slow entrances, within the caller's deadline.
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+INVITATION_TRANSITION_TIMEOUT_SECONDS+JOINED_CONFIRMATION_TIMEOUT_SECONDS)
        token=native.RUN_DEADLINE.set(deadline)
        try:
            MaaSceneRuntime(self.tasker,self.stamp,timings=self.timings,stopped=batch.stopped).wait_for(
                batch,{'joined'},source={'map','role_reward','free_role_reward'},timeout=INVITATION_TRANSITION_TIMEOUT_SECONDS,
                reason='opening_readback_unknown',acquisition_fields=dict(
                    enter_id=enter_id,invitation_operation_id=invited['operation_id']))
            # Read the actual arrivals independently from the joined-page anchors.
            batch.checkpoint()
            _,receipt=self.characters.read(batch,'joined',stable=False,timeout=JOINED_CONFIRMATION_TIMEOUT_SECONDS)
            return receipt
        finally:native.RUN_DEADLINE.reset(token)
    @property
    def characters(self):
        if self._characters is None:
            from .character_recognition import MaaCharacters
            self._characters=MaaCharacters(self.tasker,timings=self.timings)
        return self._characters
    def invite(self,batch,enter_id,*,guild_id,context=None,slots=None,creation_operation_id=None):
        """Three upstream configured invitation slots, at any supported difficulty."""
        from .character_recognition import CharacterNavigation,canonical_id,SELECTION_CONFIRMATION_TIMEOUT_SECONDS
        from .portrait_cache import joined_portrait_readback
        from .roles import configured_optimizer
        if type(enter_id) is not int or enter_id<=0 or not valid_guild_id(guild_id):
            raise BatchStopped('opening_identity_required')
        automatic = slots is None
        if slots is None:
            # All ten departure guilds carry upstream defaults.  A guild without
            # one must never borrow another guild's picks: stop and let the GUI
            # supply three explicit slots instead.
            slots=UPSTREAM_OPENING_SLOTS.get(guild_id)
            if slots is None:raise BatchStopped('opening_roster_required')
        claim=self._creation_key(enter_id,creation_operation_id)
        if enter_id in self.used or claim in self.used:raise BatchStopped('opening_already_attempted')
        previous=self.grants.get(claim)
        if previous is not None and (previous.get('binding')!=batch.binding.payload() or previous.get('enter_id')!=enter_id or previous.get('roles_joined')!=['1068']):
            raise BatchStopped('opening_grant_binding_unknown')
        if type(slots) not in (tuple,list) or len(slots)!=3:raise BatchStopped('opening_slots_invalid')
        slots=tuple(tuple(canonical_id(v) for v in row) for row in slots)
        if any(not row or len(set(row))!=len(row) for row in slots) or len(set(v for row in slots for v in row))!=sum(map(len,slots)):
            raise BatchStopped('opening_slots_invalid')
        optimizer=configured_optimizer(getattr(batch.settings,'strategy',None))
        if any(v not in optimizer.profiles for row in slots for v in row):raise BatchStopped('opening_slots_invalid')
        self.used.add(claim);batch.checkpoint()
        empty=self.stamp(source='maa',enter_id=enter_id,page='opening_empty',native=self._run('LabyOpeningEmptyObserved'))
        batch.observation(empty,enter_id=enter_id,page='opening_empty')
        roster=_guild_units(batch.settings,guild_id)
        characters=self.characters;nav=CharacterNavigation(characters,self.stamp,expected_roster=roster);selected=[]
        observation,_=characters.read(batch,'opening',expected_roster=roster)
        if observation['count']!=0 or observation['selected']:raise BatchStopped('opening_selection_unknown')
        if automatic:
            route = getattr(batch, 'opening_route', None)
            if route is not None and route.enter_id == enter_id:
                visible = {c['character_id'] for c in observation['cards'] if c['trusted']}
                chosen = automatic_slots(optimizer, route, guild_id, roster, visible, batch.settings.policy.mode)
                if chosen:
                    slots = chosen
                    batch.emit_log('按前两区战斗和公会预置角色选择出发三人，逐张核对邀请。')
        for row in slots:
            attrs=tuple(dict.fromkeys(optimizer.profiles[key].data.get('attribute') for key in row if optimizer.profiles[key].data.get('attribute')))
            observation,matches=nav.seek(batch,enter_id,'opening',observation,row,filters=attrs)
            visible={c['character_id'] for c in matches};role=next(key for key in row if key in visible)
            before=sorted(selected);after=sorted((*before,role));fields=dict(enter_id=enter_id,role_id=role)
            def send(oid):
                params=dict(mode='toggle',page='opening',role_id=role,expected_selected=before)
                if roster:params['expected_roster']=list(roster)
                _,sent=characters.run('ToggleOnce',params,input=True)
                return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            clicked=batch.transaction('opening_select',fields,send)
            batch.checkpoint();actual,receipt=characters.wait_for(batch,'opening',lambda value:value['count']==len(after) and role in value['selected'] and set(value['selected'])<=set(after) and not any(c['selected'] and not c['trusted'] for c in value['cards']),expected_roster=roster,timeout=SELECTION_CONFIRMATION_TIMEOUT_SECONDS)
            batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,native=receipt,input_native=clicked['input_native'],selection_verified=True),**fields)
            selected=after;observation=actual
        nodes=opening_catalog_pipeline()
        if not self.tasker.resource.override_pipeline(nodes):raise BatchStopped('opening_pipeline_unavailable')
        fields=dict(enter_id=enter_id,expected_roles=selected)
        def invite(oid):
            params=dict(mode='invite',page='opening',expected_selected=selected)
            if roster:params['expected_roster']=list(roster)
            _,sent=characters.run('InviteOnce',params,input=True)
            return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('opening_invite',fields,invite)
        batch.checkpoint();receipt=self._wait_invitation_joined(batch,enter_id,clicked)
        _,actual=joined_portrait_readback(receipt);ids=sorted(person.character_id for person in actual)
        if ids!=selected:raise BatchStopped('opening_joined_unknown')
        joined=batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,roles_joined=ids,native=receipt,input_native=clicked['input_native']),**fields)
        # Joining identities are already committed. Close only the dedicated
        # joined page; harmless OCR changes cannot erase that result.
        close_fields=dict(enter_id=enter_id,phase='invitation_close')
        def close(oid):
            sent=self._run('LabyOpeningAnyJoinedCloseOnce',input=True)
            return self.stamp(source='maa',operation_id=oid,**close_fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('opening_close',close_fields,close)
        batch.checkpoint();hit,receipt=self._after_invitation(batch,guild_id,enter_id=enter_id,
            grant_pending=guild_id==5 and previous is None)
        closed=batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**close_fields,page=hit,native=receipt,input_native=clicked['input_native']),**close_fields)
        granted=self.grants.get(claim)
        if closed['page']=='joined':
            granted=self.consume_granted(batch,enter_id,guild_id=guild_id,next_node='LabyMapObserved',page='map',creation_operation_id=creation_operation_id)
            closed=granted['granted']['closed']
        actual=sorted(set(selected)|set(granted['roles_joined'] if granted else ()))
        return dict(joined,roles_joined=actual,invitation=dict(source='maa',enter_id=enter_id,empty=empty,joined=joined,closed=closed),granted=granted)
    @staticmethod
    def _creation_key(enter_id,creation_operation_id):
        if type(enter_id) is not int or enter_id<=0:raise BatchStopped('opening_identity_required')
        if creation_operation_id is None:return enter_id
        import re
        if type(creation_operation_id) is not str or re.fullmatch(r'[0-9a-f]{32}',creation_operation_id) is None:
            raise BatchStopped('opening_creation_identity_required')
        return (enter_id,creation_operation_id)
    def _install_joined(self):
        from .portrait_cache import joined_portrait_pipeline
        nodes={}
        for count in (1,2,3):nodes.update(joined_portrait_pipeline(count))
        from .interruptions import date_changed_pipeline
        from .session import reconnect_pipeline
        from copy import deepcopy
        for pipeline,root in ((date_changed_pipeline(),'LabyDateChangedObserved'),(reconnect_pipeline(),'LabyDisconnect6002Observed')):
            nodes.update({key:deepcopy(pipeline[key]) for key in [root]+pipeline[root]['all_of']})
        if not self.tasker.resource.override_pipeline(nodes):raise BatchStopped('opening_pipeline_unavailable')
    def _choice(self,batch,entry,names,*,timeout=3000):
        from .game_session import _root,_box
        if not self.tasker.resource.override_pipeline({entry:dict(recognition='Or',any_of=names,action='DoNothing',next=[],timeout=timeout,pre_delay=0,post_delay=0)}):
            raise BatchStopped('opening_pipeline_unavailable')
        batch.checkpoint();receipt=self._run(entry);batch.checkpoint();raw=_root(receipt,entry).get('recognition')
        if (type(raw) is not list or not 1<=len(raw)<=len(names) or any(type(row) is not dict for row in raw)
            or [row.get('name') for row in raw]!=names[:len(raw)]
            or any(row.get('box') is not None for row in raw[:-1]) or not _box(raw[-1].get('box'))):
            raise BatchStopped('opening_readback_unknown')
        hit=raw[-1]['name']
        if hit=='LabyDateChangedObserved':raise BatchStopped('date_changed')
        if hit=='LabyDisconnect6002Observed':raise BatchStopped('disconnected')
        return hit,receipt
    def observe_joined(self,batch,enter_id):
        """Shared same-frame joined identities; no input or owned inference."""
        from .portrait_cache import joined_portrait_readback
        self._creation_key(enter_id,None);self._install_joined()
        _,receipt=self.characters.read(batch,'joined',stable=False,timeout=JOINED_CONFIRMATION_TIMEOUT_SECONDS)
        batch.checkpoint()
        layout,items=joined_portrait_readback(receipt)
        observed=self.stamp(source='maa',enter_id=enter_id,page='joined',roles_joined=sorted(item.character_id for item in items),native=receipt)
        batch.observation(observed,enter_id=enter_id,page='joined')
        return dict(observed,layout=layout)
    def prepare_grant(self):
        from .character_recognition import CALLBACK
        identity=self.characters.namespace+'OpeningGrantIdentity'
        # The first And result is the click target. Its sibling rechecks the sole arrival on the same frame.
        guard=dict(recognition='And',all_of=['LabyRoleRewardJoinedClose',identity],
            next=[],timeout=3000,pre_delay=0,post_delay=0)
        nodes={identity:dict(recognition='Custom',custom_recognition=CALLBACK,
                custom_recognition_param=dict(mode='read',page='joined',expected_role='1068'),action='DoNothing'),
            'LabyOpeningGrantObserved':dict(guard,action='DoNothing'),
            'LabyOpeningGrantCloseOnce':dict(guard,action='Click',target=True,max_hit=1)}
        if not self.tasker.resource.override_pipeline(nodes):raise BatchStopped('opening_pipeline_unavailable')
        return 'LabyOpeningGrantObserved'
    def _after_invitation(self,batch,guild_id,*,enter_id=None,grant_pending=False):
        self._install_joined()
        # invite() installs this before the invitation; re-install so a direct
        # transition call also has the item-page nodes.
        if not self.tasker.resource.override_pipeline(opening_catalog_pipeline()):
            raise BatchStopped('opening_pipeline_unavailable')
        names=['LabyDateChangedObserved','LabyDisconnect6002Observed']
        if guild_id==5:names.append(self.prepare_grant())
        # A departure guild's starting relic can also present a one-shot item
        # result before the map. Guild 5's relic joins 1068 (the joined page
        # above); guild 9's grants 3000 alpha coins as a "迷宫遗物效果" item page.
        # Keep the item branch before MAP: the modal dims the map anchors, and
        # only the observed page may be closed, on a fresh guarded click. Then
        # read the map; a repeated/unknown page still stops this transition.
        names.append('LabyOpeningItemRewardObserved')
        # The map can appear briefly before either guild's starting relic reward.
        item_pending=guild_id==9
        if not (grant_pending or item_pending):names.append('LabyMapObserved')
        entry='LabyOpeningAfterInvitationObserved'
        timeout=15000 if grant_pending or item_pending else 3000
        hit,_=self._choice(batch,entry,names,timeout=timeout)
        if hit=='LabyOpeningItemRewardObserved':
            if item_pending and not grant_pending:names.append('LabyMapObserved')
            hit=self._close_item_reward(batch,entry,names,enter_id=enter_id,
                timeout=15000 if grant_pending else 3000)
        receipt=self._run(hit);batch.checkpoint()
        return ('map' if hit=='LabyMapObserved' else 'joined'),receipt

    def _close_item_reward(self,batch,entry,names,*,enter_id,timeout=3000):
        fields=dict(phase='opening_item_reward_close')
        if type(enter_id) is int and enter_id>0:fields['enter_id']=enter_id

        def close(oid):
            sent=self._run('LabyOpeningItemRewardCloseOnce',input=True)
            return self.stamp(source='maa',operation_id=oid,**fields,native=sent,
                input_native=sent,input_action_verified=True)

        batch.transaction('opening_item_reward_close',fields,close)
        # The same reward can remain visible during its close animation.
        for _ in range(3):
            hit,_=self._choice(batch,entry,names,timeout=timeout)
            if hit!='LabyOpeningItemRewardObserved':return hit
        raise BatchStopped('opening_readback_unknown')

    def _map_after_grant(self, batch, enter_id, entry, interruptions):
        from .autoplay import _poll_pause

        item = 'LabyOpeningItemRewardObserved'
        map_node = 'LabyMapObserved'
        reward_pages = [*interruptions, item]
        pages = [*reward_pages, map_node]
        # The map can be visible between the two popups. Keep looking for the
        # relic result until the map has remained visible for the reward window.
        hit, _ = self._choice(batch, entry, pages)
        stable_after = native.active_now() + POST_GRANT_MAP_STABILITY_SECONDS
        while hit == map_node:
            if native.active_now() >= native.RUN_DEADLINE.get():
                raise BatchStopped('opening_readback_unknown')
            if native.active_now() >= stable_after:
                try:
                    return self._run(map_node)
                except BatchStopped as error:
                    if error.args != ('opening_readback_unknown',):
                        raise
                # A popup may have replaced the map on the independent receipt
                # frame. Require a fresh item observation before sending input.
                self._choice(batch, entry, reward_pages)
                break
            _poll_pause(self.tasker, batch, entry, 'opening_readback_unknown')
            if native.active_now() >= native.RUN_DEADLINE.get():
                raise BatchStopped('opening_readback_unknown')
            hit, _ = self._choice(batch, entry, pages)

        self._close_item_reward(batch, entry, pages, enter_id=enter_id)
        return self._run(map_node)

    def consume_granted(self,batch,enter_id,*,guild_id,next_node='LabyOpeningEmptyObserved',page='opening_empty',creation_operation_id=None):
        """Close only a freshly observed sole 1068 grant; grant never follows config alone."""
        if type(guild_id) is not int or guild_id!=5:raise BatchStopped('opening_grant_scope_unknown')
        if (next_node,page) not in (('LabyOpeningEmptyObserved','opening_empty'),('LabyMapObserved','map')):
            raise BatchStopped('opening_grant_postcondition_unknown')
        key=self._creation_key(enter_id,creation_operation_id)
        if key in self.granted_used:raise BatchStopped('opening_grant_already_attempted')
        if page=='map' and not self.tasker.resource.override_pipeline(opening_catalog_pipeline()):
            raise BatchStopped('opening_pipeline_unavailable')
        self.granted_used.add(key);batch.checkpoint()
        joined=self.observe_joined(batch,enter_id)
        if joined['layout']!='joined1' or joined['roles_joined']!=['1068']:raise BatchStopped('opening_grant_identity_unknown')
        self.prepare_grant()
        fields=dict(enter_id=enter_id,navigation_target=page,roles_joined=['1068'])
        def close(oid):
            sent=self._run('LabyOpeningGrantCloseOnce',input=True)
            return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('opening_granted_close',fields,close)
        batch.checkpoint();entry='LabyOpeningGrantPostObserved'
        names=['LabyDateChangedObserved','LabyDisconnect6002Observed']
        if page=='opening_empty':
            from .scene import MaaSceneRuntime,OBSERVATION_TIMEOUT_SECONDS
            MaaSceneRuntime(self.tasker,self.stamp,timings=self.timings,stopped=batch.stopped).wait_for(
                batch,{'free_role_reward'},source={'map','joined'},timeout=OBSERVATION_TIMEOUT_SECONDS,
                reason='opening_readback_unknown')
            hit,_=self._choice(batch,entry,[*names,next_node])
            receipt=self._run(hit)
        else:
            receipt=self._map_after_grant(batch,enter_id,entry,names)
        batch.checkpoint()
        closed=batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,page=page,native=receipt,input_native=clicked['input_native']),**fields)
        actual=dict(joined,granted=dict(source='maa',enter_id=enter_id,joined=joined,closed=closed))
        self.grants[key]=actual
        return actual
def opening_catalog_pipeline():
    # Only the dedicated close inputs remain; joined identity is always read by
    # the shared fullpack reader above. A departure guild's starting relic can
    # present either the guild-5 one-role joined page or an item result
    # ("迷宫遗物效果"/"获得道具"/"遗物效果结果") over the map.
    nodes={'LabyOpeningAnyJoinedCloseOnce':dict(recognition='And',
        all_of=['LabyJoinedCloseLabel','LabyJoinedTitle'],
        action='Click',target=True,max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0)}
    # Same title/close frame as the scene item_reward class (scene.py
    # ITEM_TITLE/ITEM_CLOSE). The relic name and item line are only text on that
    # page; they must not be required to identify it.
    nodes.update({
        'LabyOpeningItemRewardTitle':dict(recognition='OCR',
            expected=ocr_texts.text('labyrinth.item_reward.title'),roi=[380,0,540,220],
            threshold=.8,action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0),
        'LabyOpeningItemRewardClose':dict(recognition='OCR',expected=ocr_texts.text('common.close'),
            roi=[350,490,590,220],threshold=.8,action='DoNothing',next=[],timeout=1000,
            pre_delay=0,post_delay=0),
        'LabyOpeningItemRewardObserved':dict(recognition='And',
            all_of=['LabyOpeningItemRewardTitle','LabyOpeningItemRewardClose'],
            action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0),
        'LabyOpeningItemRewardCloseOnce':dict(recognition='And',
            all_of=['LabyOpeningItemRewardClose','LabyOpeningItemRewardTitle'],
            action='Click',target=True,max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0),
    })
    _remember_evidence('LabyOpeningItemRewardTitle','labyrinth.item_reward.title')
    _remember_evidence('LabyOpeningItemRewardClose','common.close')
    return nodes
