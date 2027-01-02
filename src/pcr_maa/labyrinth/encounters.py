"""Pinned EX/Boss guide data, native detail probes and effective-role scanning.

Adapted from LabyrinthExEncounterStrategy/Recognition and EntryRecognitionSession,
fixed upstream b8d8af912269cfea9ad65fd4e284d0d64da8e118 (CC BY-NC-SA 4.0).
Capabilities use existing generated facts; an unknown fact never earns credit.
"""
from dataclasses import dataclass
import json,re,time
from uuid import uuid4
from maa.custom_recognition import CustomRecognition
from .. import native, ocr_texts
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .text_normalize import normalize_encounter
from .timing import Timings

@dataclass(frozen=True)
class Encounter:
    id:str
    name:str
    targets:int
    aliases:tuple=()
    requirements:tuple=()  # (any-of capabilities, member count, minimum score)
    preferred:tuple=()     # (capability, preferred member count)
    fallback:tuple=()      # (primary capability, primary count, alternatives, limit)
    enemy:str='UNKNOWN'
    isolation_radius:int|None=None

    def __post_init__(self):
        if self.enemy not in ('PHYSICAL','MAGIC','MIXED','UNKNOWN') or (self.isolation_radius is not None and
                (type(self.isolation_radius) is not int or self.isolation_radius<=0)):
            raise ValueError('invalid_encounter_formation')

EX=(
 Encounter('ghost_lord','幽灵领主',1,preferred=(('HEAL',1),),enemy='MAGIC',isolation_radius=300),
 Encounter('good_friend_x','好朋友X',1,requirements=((('DOT',),2,50),)),
 Encounter('island_whale','岛鲸',1),
 Encounter('antimatter_beast','反物质兽',1),
 Encounter('giant_tuna','巨型吞拿鱼',1,preferred=(('HEAL',1),)),
 Encounter('lava_dragon','熔岩龙',1),
 Encounter('queen_bee','黄蜂女王',2,aliases=('蜂后',),requirements=((('CONTROL',),1,50),),preferred=(('BURST',1),)),
 Encounter('misora','美空',2,preferred=(('AOE',1),('BURST',1))),
 Encounter('multi_explosion_relic','爆炸・遗物',5,requirements=((('SHIELD','CONTROL'),1,50),),preferred=(('HEAL',1),)),
 Encounter('multi_kurumi_shadow','胡桃的暗影',5,requirements=((('DOT',),2,50),)),
 Encounter('multi_ny_karyl_shadow','凯露（新年）的暗影',5,requirements=((('WIDE_AOE','AOE'),1,50),),
     preferred=(('WIDE_AOE',2),('BACKLINE_AOE',1)),fallback=(('WIDE_AOE',3,('PUSH','PULL'),1),)),
 Encounter('multi_mifuyu_work_shadow','美冬（工作服）的暗影',5,requirements=((('TAUNT','SHIELD'),1,50),),preferred=(('HEAL',1),)),
 Encounter('multi_ruka_shadow','流夏的暗影',5,preferred=(('SHIELD',1),)),
 Encounter('multi_destruction_relic','破坏・遗物',5,preferred=(('BURST',1),)),
)
FROST_WOLF=Encounter('boss_frost_wolf','冰霜魔狼',3,preferred=(('AOE',1),('DOT',1)))
BY_ID={s.id:s for s in (*EX,FROST_WOLF)}
_CAPABILITIES={'DOT':('dot',),'CONTROL':('control',),'SHIELD':('shield',),'HEAL':('healing','regeneration'),
 'TAUNT':('taunt',),'AOE':('aoeDamage',),'WIDE_AOE':('wideAoeCoverage',),'BACKLINE_AOE':('backlineAoeCoverage',),
 'PUSH':('enemyPush',),'PULL':('enemyPull',),'BURST':('burstDamage',)}
_SKILLS={'CONTROL':('CONTROL',),'SHIELD':('SHIELD',),'HEAL':('HEAL','REGENERATION'),'PUSH':('PUSH',),'PULL':('PULL',)}

def capability(profile,kind):
    data=profile.data;values=[data.get('functions',{}).get(key) for key in _CAPABILITIES[kind]]
    if kind=='CONTROL':values.append(data.get('support',{}).get('control'))
    if any(f.get('effect') in _SKILLS.get(kind,()) for f in data.get('skillFacts',())):values.append(80)
    return max((v for v in values if type(v) in (int,float)),default=None)

def contribution(members,strategy):
    if strategy is None:return 0
    strength=lambda p,kind:capability(p,kind) or 0
    value=sum(sum(sorted((strength(p,kind)/100 for p in members if strength(p,kind)>=50),reverse=True)[:count])
        for kind,count in strategy.preferred)
    for kinds,count,minimum in strategy.requirements:
        value+=min(count,sum(any(strength(p,k)>=minimum for k in kinds) for p in members))/count
    for primary,count,kinds,limit in strategy.fallback:
        if sum(strength(p,primary)>=50 for p in members)<count:
            scores=[max(strength(p,k) for k in kinds) for p in members]
            value+=sum(sorted((v/100 for v in scores if v>=50),reverse=True)[:limit])
    return value

def formation_risk(members,context):
    # Static positions approximate the initial formation; battle skills may move allies.
    radius=getattr(context.encounter,'isolation_radius',None)
    if radius is None or not members:return 0
    front=min(members,key=lambda p:p.position if p.position is not None else 2**31-1)
    if front.position is None:return max(0,len(members)-1)
    return sum(p.id!=front.id and (p.position is None or p.position-front.position<=radius
        or p.data.get('roleClass')=='掩护者') for p in members)


def guide_core(optimizer,ids,context):
    strategy=context.encounter
    if strategy is None:return ()
    roles=[optimizer.profiles[uid] for uid in ids];core=[]
    # The effect filter is a preference. Leave a second tank available for
    # mechanism requirements or a short roster without forcing both into battle.
    has_tank = False
    for p in sorted(roles, key=lambda p: p.rating or 0, reverse=True):
        if p.id not in context.effective_ids:
            continue
        if p.data.get('roleClass') == '掩护者':
            if has_tank:
                continue
            has_tank = True
        core.append(p.id)
    for kinds,count,minimum in strategy.requirements:
        covers=lambda p:any((capability(p,k) or 0)>=minimum for k in kinds)
        need=max(0,count-sum(p.id in core and covers(p) for p in roles))
        core.extend(p.id for p in sorted((p for p in roles if p.id not in core and covers(p)),
            key=lambda p:max(capability(p,k) or 0 for k in kinds),reverse=True)[:need])
    gate=optimizer.cfg('relaxedMinimumReliableVanguard' if context.relaxed else 'minimumReliableVanguard')
    tanks=[p for p in roles if p.position is not None and p.vanguard(context)>=gate]
    def compatible(uid,tank):
        role=optimizer.profiles[uid]
        if tank.id==uid:return True
        if strategy.isolation_radius is not None:
            return role.data.get('roleClass')!='掩护者' and role.position-tank.position>strategy.isolation_radius
        return tank.position<=role.position
    return tuple(uid for uid in core if optimizer.profiles[uid].position is not None and
        any(compatible(uid,t) for t in tanks))[:3]

def boss_encounter(node):
    return boss_quest_encounter(getattr(node,'area',None),getattr(node,'quest_id',None))

def boss_quest_encounter(area,quest):
    from .routes import BOSSES
    if area not in BOSSES or type(quest) is not int:return None
    ordinal=quest//100%100
    if quest//100000!=(7703 if area==3 else 7705) or not 1<=ordinal<=20:return None
    return FROST_WOLF if BOSSES[area][(ordinal-1)%5]==319604 else None

def _normalized(text):
    return normalize_encounter(text, shadow_of=ocr_texts.text('labyrinth.encounter.shadow_of'),
                               shadow=ocr_texts.text('labyrinth.encounter.shadow'))

def _variants(text,observed=False):
    values=set()
    for row in text.splitlines():
        row=_normalized(row)
        if not row:continue
        candidates=[row]
        noise=lambda ch:ch.isascii() and (ch.isalnum() or ch in ':;|[]{}<>_')
        if observed and len(row)>=4:
            if noise(row[0]):candidates.append(row[1:])
            if noise(row[-1]):candidates.append(row[:-1])
        for value in candidates:
            values.add(value)
            shadow=ocr_texts.text('labyrinth.encounter.shadow')
            if value.endswith(shadow) and len(value)>4:values.add(value[:-len(shadow)])
    return values

def _similarity(a,b):
    if a==b:return 1
    previous=[0]*(len(b)+1)
    for left in a:
        current=[0]
        for i,right in enumerate(b):current.append(previous[i]+1 if left==right else max(current[-1],previous[i+1]))
        previous=current
    aa={a[i:i+2] for i in range(len(a)-1)};bb={b[i:i+2] for i in range(len(b)-1)}
    return max(previous[-1]/max(1,len(a),len(b)),2*len(aa&bb)/(len(aa)+len(bb)) if aa and bb else 0)

def match_name(text):
    if type(text) is not str:return None
    observed=_variants(text,True)
    if not observed:return None
    scored=sorted(((max(_similarity(a,b) for name in (s.name,*s.aliases) for a in _variants(name) for b in observed),s)
        for s in EX),key=lambda row:row[0],reverse=True)
    best,strategy=scored[0]
    return strategy if best>=.72 and (best-scored[1][0]>=.08 or best>=.96) else None

def _rect(values):return tuple(round(v*2/3) for v in values)
_MULTI=tuple(_rect((x,599,70,70)) for x in (395,697,995,1295,1595))
_DUAL=tuple(tuple(_rect(box) for box in pair) for pair in (
 ((856,570,56,56),(1138,570,56,56)),((852,604,56,56),(1152,604,56,56))))

def _coverage(image,box,predicate,step):
    x,y,w,h=box;pixels=image[y:y+h:step,x:x+w:step]
    if pixels.size==0:return 0
    # Native images are BGR; arithmetic must not wrap uint8 differences.
    import numpy as np
    b,g,r=(pixels[:,:,i].astype(np.int16) for i in (0,1,2))
    return float(np.mean(predicate(r,g,b)))

def info_score(image,box):
    bright=_coverage(image,box,lambda r,g,b:(r>=180)&(g>=190)&(b>=195),2)
    cyan=_coverage(image,box,lambda r,g,b:(b>=150)&(b-r>=20)&(b-g>=5),2)
    return (min(bright,.55)*.65+min(cyan,.50)*.35)/.5325

def ex_layout(image):
    scores=[info_score(image,box) for box in _MULTI]
    if sum(v>=.34 for v in scores)>=4:
        return 'multi',list(_MULTI[2]) if scores[2]>=.34 else None
    pair=max(_DUAL,key=lambda pair:sum(info_score(image,box) for box in pair))
    if all(info_score(image,box)>=.34 for box in pair):return 'dual',list(pair[1])
    return 'single',None

def _detail_present(image):
    blue=lambda r,g,b:(b>=145)&(b-r>=20)&(b-g>=5)
    light=lambda r,g,b:(r>=195)&(g>=195)&(b>=195)
    return (_coverage(image,_rect((500,45,900,90)),blue,3)>=.35 and
        _coverage(image,_rect((540,140,820,90)),light,3)>=.70 and
        _coverage(image,_rect((520,500,850,300)),light,3)>=.50 and
        _coverage(image,_rect((790,930,340,60)),light,3)>=.70)

def encounter_pipeline(namespace):
    values={}
    for key,roi,pattern in (
        ('SingleName',_rect((520,550,420,65)),'.+'),('DetailName',_rect((585,140,500,70)),'.+'),
        ('DetailClose',_rect((750,915,420,115)),ocr_texts.text('common.close')),
        ('SingleDetails',_rect((1395,590,155,88)),ocr_texts.text('labyrinth.details'))):
        values[namespace+key]=dict(recognition='OCR',expected=pattern,roi=list(roi),threshold=.8,
            action='DoNothing',next=[],timeout=1500,pre_delay=0,post_delay=0)
    for suffix,action,timeout in (('Read','DoNothing',3000),('OpenOnce','Click',3000),('CloseOnce','Click',2500)):
        values[namespace+suffix]=dict(recognition='Custom',custom_recognition='LabyrinthEncounter',
            custom_recognition_param=dict(mode='unqualified'),action=action,target=True,
            next=[],timeout=timeout,rate_limit=250,pre_delay=0,post_delay=0)
        if action=='Click':values[namespace+suffix]['max_hit']=1
    _remember_encounter_evidence(namespace)
    return values


def _remember_encounter_evidence(namespace):
    _remember_evidence(namespace+'DetailClose','common.close')
    _remember_evidence(namespace+'SingleDetails','labyrinth.details')

class EncounterRecognition(CustomRecognition):
    def __init__(self,namespace):super().__init__();self.namespace=namespace
    def analyze(self,context,argv):
        from .scene import _primitive
        try:
            if context.tasker.stopping:return None
            params=json.loads(argv.custom_recognition_param);mode=params.get('mode')
            if mode=='model_panel' and argv.node_name==self.namespace+'Read':
                from .battle_enemy import read_panel
                panel=read_panel(context,argv.image,self.namespace)
                if context.tasker.stopping:return None
                return self.AnalyzeResult([0,0,1,1],panel)
            if mode not in ('read','open','close'):return None
            def word(key):
                result=context.run_recognition(self.namespace+key,argv.image)
                value=_primitive(result,key)
                if value is not None or key not in ('SingleName','DetailName'):return value
                # The narrow title row may be split by Maa into separate native
                # words (e.g. a seasonal suffix). Preserve their row order.
                if result is None or result.hit is not True:return None
                raw=result.raw_detail
                if type(raw) is str:raw=json.loads(raw)
                rows=raw.get('filtered') if type(raw) is dict else None
                from .scene import _box,_score
                if (type(rows) is not list or not 1<=len(rows)<=8 or
                    any(type(w) is not dict or type(w.get('text')) is not str or not w['text'].strip()
                        or not _box(w.get('box')) or not _score(w.get('score')) or w['score']<.8 for w in rows)):return None
                text=''.join(w['text'] for w in sorted(rows,key=lambda w:w['box'][0]))
                return dict(text=text,native=raw)
            detail=_detail_present(argv.image)
            if detail:
                close=word('DetailClose');name=word('DetailName')
                if close is None or name is None or mode=='open':return None
                strategy=match_name(name['text']);identity=strategy.id if strategy else None
                if mode=='close' and (params.get('detail_owned') is not True or params.get('encounter_id')!=identity):return None
                box=close['box'] if mode=='close' else [0,0,1,1]
                fields=dict(page='detail',encounter_id=identity,raw_name=name['text'])
                if (params.get('model_detail') is True and argv.node_name==self.namespace+
                        ('CloseOnce' if mode=='close' else 'Read')):
                    # Never turn an optional stat OCR miss into another click or block
                    # the existing close after the owner's own guard has succeeded.
                    from .battle_enemy import read_monster_detail
                    try:fields['profile']=read_monster_detail(context,argv.image,self.namespace)
                    except Exception:fields['profile']=dict(reason='enemy_panel_unreadable')
                if context.tasker.stopping:return None
                return self.AnalyzeResult(box,fields)
            if mode not in ('read','open'):return None
            from .scene import challenge_visible
            if not challenge_visible(context,argv.image):return None
            extreme=context.run_recognition('LabySceneWord_EXTREME',argv.image)
            suffix=context.run_recognition('LabySceneTemplate_BATTLE_CHALLENGE_SUFFIX_EXTREME_0',argv.image)
            if not any(v is not None and v.hit for v in (extreme,suffix)):return None
            layout,target=ex_layout(argv.image);strategy=None;name=None
            if layout=='single':
                name=word('SingleName');strategy=match_name(name['text']) if name else None
                if strategy and strategy.targets!=1:strategy=None
                details=word('SingleDetails');target=details['box'] if details else None
            if mode=='open' and (target is None or params.get('layout')!=layout):return None
            point=[target[0]+target[2]//2,target[1]+target[3]//2,1,1] if mode=='open' else [0,0,1,1]
            if context.tasker.stopping:return None
            return self.AnalyzeResult(point,dict(page='challenge',layout=layout,
                encounter_id=strategy.id if strategy else None,raw_name=name['text'] if name else None,target=target))
        except Exception as error:
            import logging
            logging.getLogger(__name__).error('Labyrinth encounter recognition failed: %s',type(error).__name__)
            return None

class MaaEncounter:
    def __init__(self,tasker,stamp,*,timings=None):
        self.tasker,self.stamp,self.timings=tasker,stamp,timings or Timings()
        from .scene import runtime_resource
        resource=runtime_resource(tasker)
        self.callback=getattr(resource,'_labyrinth_encounter_observer',None)
        if self.callback is None:
            self.namespace='LabyEncounter'+uuid4().hex;self.callback=EncounterRecognition(self.namespace)
            if not resource.register_custom_recognition('LabyrinthEncounter',self.callback) or not resource.override_pipeline(encounter_pipeline(self.namespace)):
                raise BatchStopped('encounter_runtime_unavailable')
            resource._labyrinth_encounter_observer=self.callback
        else:self.namespace=self.callback.namespace
        _remember_encounter_evidence(self.namespace)
    def _run(self,suffix,params,*,input=False):
        from .game_session import _root
        node=self.namespace+suffix;resource=self.tasker.resource;original=resource.get_node_data(node)
        if not resource.override_pipeline({node:dict(custom_recognition_param=params)}):
            if input:raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='encounter_guard_failed'))
            raise BatchStopped('encounter_readback_unknown')
        try:
            with self.timings.measure('page_wait'):receipt=native.run(self.tasker,node,reset_hits=(node,) if input else ())
            root=_root(receipt,node);action=root.get('action')
            if type(action) is not dict or action.get('name')!=node or action.get('success') is not True:
                raise BatchStopped('encounter_input_unknown' if input else 'encounter_readback_unknown')
            detail=None
            if not input:
                raw=root.get('recognition',{});detail=raw.get('best',{}).get('detail') if type(raw) is dict else None
                if type(detail) is not dict:raise BatchStopped('encounter_readback_unknown')
        except BaseException:
            try:resource.override_pipeline({node:original})
            except Exception:pass
            raise
        # Each next call writes this namespace's current params. An ACK is not
        # erased by a non-business restoration failure after a completed input.
        try:restored=resource.override_pipeline({node:original})
        except Exception:restored=False
        if not restored and not input:raise BatchStopped('encounter_guard_restore_failed')
        return detail,receipt
    def _read(self,batch,page,timeout,*,model=False):
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+timeout)
        params=dict(mode='read')
        if model and page=='detail':params['model_detail']=True
        while native.active_now()<deadline:
            batch.checkpoint();token=native.RUN_DEADLINE.set(deadline)
            try:
                try:value,receipt=self._run('Read',params)
                except BatchStopped as error:
                    if str(error) not in ('encounter_readback_unknown','game_session_readback_unknown'):raise
                    continue
                batch.checkpoint()
                if native.active_now()>=deadline:raise BatchStopped('encounter_readback_unknown')
                if value.get('page')==page:return value,receipt
            finally:native.RUN_DEADLINE.reset(token)
        raise BatchStopped('encounter_readback_unknown')
    def _panel_ready(self):
        from .battle_enemy import panel_pipeline
        from .scene import runtime_resource
        resource=runtime_resource(self.tasker)
        if getattr(resource,'_labyrinth_panel_namespace',None)!=self.namespace:
            if not resource.override_pipeline(panel_pipeline(self.namespace)):return False
            resource._labyrinth_panel_namespace=self.namespace
        return True
    def enemy_panel(self,batch):
        """One supplementary read. Never invoke an open/close action on a miss."""
        batch.checkpoint()
        if not self._panel_ready():return dict(reason='enemy_reader_unavailable'),None
        try:panel,receipt=self._run('Read',dict(mode='model_panel'))
        except BatchStopped as error:
            if str(error) not in ('encounter_readback_unknown','game_session_readback_unknown'):raise
            panel,receipt=dict(reason='enemy_panel_unreadable'),None
        batch.checkpoint()
        return panel,receipt

    def _read_ex_transition(self,batch,page,layout,target,*,model):
        """Supplement an already confirmed page within its original read budget."""
        detail=page=='detail'
        timeout=10 if detail else 5
        if not model:return self._read(batch,page,timeout)
        params=dict(mode='read')
        if detail:
            from .battle_enemy import canonical_name
            params['model_detail']=True
        with native.bounded(timeout):
            value,receipt=self._read(batch,page,timeout,model=True)
            deadline=native.RUN_DEADLINE.get()
            for _ in range(2):
                if detail:
                    # Only a missing OCR reading can be replaced. A disagreement is final.
                    if value.get('profile')!={'reason':'enemy_panel_unreadable'}:break
                    guide=BY_ID.get(value.get('encounter_id'))
                    raw=value.get('raw_name')
                    if (guide not in EX or guide.targets!=(2 if layout=='dual' else 5)
                            or type(raw) is not str
                            or canonical_name(raw) not in {canonical_name(n) for n in (guide.name,*guide.aliases)}):break
                elif value.get('layout')==layout and value.get('target')==target:
                    break
                batch.checkpoint()
                # Leave room for one complete Read (3000 ms) and a polling interval.
                if deadline-native.active_now()<=3.25:break
                try:
                    fresh,new_receipt=self._run('Read',params)
                except BatchStopped as error:
                    batch.checkpoint()
                    if str(error) not in ('encounter_readback_unknown','game_session_readback_unknown'):raise
                    break
                except RuntimeError as error:
                    batch.checkpoint()
                    if not native.retry_after_stall(error,self.tasker):raise
                    break
                batch.checkpoint()
                # A changed page or monster invalidates the earlier close guard, even on a late read.
                if fresh.get('page')!=page:raise BatchStopped('encounter_readback_unknown')
                if detail and (fresh.get('encounter_id')!=value['encounter_id']
                               or type(fresh.get('raw_name')) is not str
                               or canonical_name(fresh['raw_name'])!=canonical_name(raw)):
                    raise BatchStopped('encounter_identity_unknown')
                if native.active_now()>=deadline:break
                value,receipt=fresh,new_receipt
            return value,receipt

    def observe_ex(self,batch,enter_id,block_id,*,model=False):
        value,receipt=self._read(batch,'challenge',3);details_opened=False;layout=value['layout']
        strategy=BY_ID.get(value['encounter_id'])
        collect=model is True and layout in ('dual','multi') and strategy is None
        if strategy is None:
            fields=dict(enter_id=enter_id,block_id=block_id,layout=value['layout'])
            if value.get('target') is None:raise BatchStopped('encounter_identity_unknown')
            preview=receipt
            target=value['target']
            read_stats=collect and self._panel_ready()
            def opened(oid):
                batch.checkpoint();sent=self._run('OpenOnce',dict(mode='open',layout=value['layout']),input=True)[1]
                return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            clicked=batch.transaction('ex_detail_open',fields,opened)
            opened_native=clicked['input_native']
            value,receipt=self._read_ex_transition(batch,'detail',layout,target,model=read_stats)
            details_opened=True
            detail_native=receipt
            batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,native=receipt,
                input_native=clicked['input_native'],detail_open_verified=True),**fields)
            identity=value['encounter_id'];strategy=BY_ID.get(identity)
            close_params=dict(mode='close',detail_owned=True,encounter_id=identity)
            if read_stats:close_params['model_detail']=True
            def closed(oid):
                batch.checkpoint();sent=self._run('CloseOnce',close_params,input=True)[1]
                return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            clicked=batch.transaction('ex_detail_close',fields,closed)
            _,receipt=self._read_ex_transition(batch,'challenge',layout,target,model=read_stats)
            batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,native=receipt,
                input_native=clicked['input_native'],detail_close_verified=True),**fields)
        result=dict(strategy=strategy,target_count=strategy.targets if strategy else {'single':1,'dual':2,'multi':5}[layout],encounter_id=strategy.id if strategy else None,
            native=receipt,details_opened=details_opened,guide_fallback_verified=details_opened and strategy is None)
        batch.observation(self.stamp(source='maa',enter_id=enter_id,block_id=block_id,encounter_id=result['encounter_id'],
            target_count=result['target_count'],encounter_observed=True,guide_fallback_verified=result['guide_fallback_verified'],native=receipt),
            enter_id=enter_id,block_id=block_id)
        if collect:
            from .battle_enemy import DetailEvidence
            result['model_detail']=DetailEvidence(self,batch,batch.last_frame,enter_id,block_id,
                (preview,opened_native,detail_native,clicked['input_native'],receipt))
        return result

def _effective_grid(view):
    """A model input needs whole, contiguous rows. A missed card is not an empty slot."""
    rows = {}
    cards = view.get('cards', ())
    for card in cards:
        box = card.get('box')
        if (type(box) is not list or len(box) != 4 or not all(type(n) is int for n in box)
                or box[2:] != [130, 130]):
            return False
        rows.setdefault(box[1], []).append(box[0])
    # Both formation pages use the same eight-column grid, snapped to the
    # visible card edges. A clipped final row can be shorter than eight.
    tops = sorted(rows)
    if not tops or len(tops) > 3 or any(not 125 <= y-x <= 165 for x, y in zip(tops, tops[1:])):
        return False
    for y in tops:
        columns = sorted(rows[y])
        if len(columns) > 8 or y != tops[-1] and len(columns) != 8:
            return False
        if any(abs(x - (82 + 141*i)) > 14 for i, x in enumerate(columns)):
            return False
    return True


def _effective_edge(view, *, top):
    bar = view.get('scrollbar', {})
    if 'formation_edge' in bar:
        if (view.get('page') != 'battle' or view.get('filter') != 'EFFECTIVE_EFFECT'
                or view.get('stable') is not True or bar.get('visible') is not True):
            return False
        if bar.get('can_scroll') is False:
            return bar['formation_edge'] == 'both'
        pos = bar.get('position')
        return (bar.get('can_scroll') is True and type(pos) in (float, int) and 0 <= pos <= 1
                and bar['formation_edge'] == ('top' if top else 'bottom'))
    if bar.get('can_scroll') is not True:
        return True
    pos = bar.get('position')
    return (bar.get('visible') is True and type(pos) in (float, int) and 0 <= pos <= 1
            and (pos <= .02 if top else pos >= .98))


def _boss_row_sweep(initial, views, ids):
    """Cross-check whole rows when two complete portraits cannot fit vertically.

    Every member needs a trusted, fully visible reading in the downward
    sweep, in the same tab with the same team. Clipped cards can only
    corroborate the order of members seen whole.
    """
    from .character_recognition import VIEWPORTS, formation_complete
    _, top, _, height = VIEWPORTS['boss']
    if len(views) < 3 or not _effective_edge(views[0], top=True) or views[-2] is views[-1]:
        return False
    selected = initial.get('selected')
    if (type(initial.get('boss_tab')) is not int or initial['boss_tab'] not in (1, 2, 3)
            or not isinstance(selected, list) or len(selected) > 5
            or not all(isinstance(uid, str) and uid for uid in selected)
            or len(set(selected)) != len(selected) or type(initial.get('count')) is not int
            or initial['count'] != len(selected)):
        return False

    def read_rows(view):
        bar = view.get('scrollbar', {})
        pos = bar.get('position')
        if (view.get('page') != 'boss' or view.get('filter') != 'EFFECTIVE_EFFECT'
                or view.get('stable') is not True or not _effective_grid(view)
                or type(view.get('boss_tab')) is not int or type(view.get('count')) is not int
                or any(view.get(k) != initial[k] for k in ('boss_tab', 'selected', 'count'))
                or bar.get('can_scroll') is not True or bar.get('visible') is not True
                or type(pos) not in (float, int) or not 0 <= pos <= 1):
            return None
        rows = {}
        for card in sorted(view['cards'], key=lambda c: (c['box'][1], c['box'][0])):
            y = card['box'][1]
            # Match the grid detector's minimum visible fraction for a clipped row.
            if min(y+130, top+height) - max(y, top) < 130*.68:
                return None
            uid = card.get('character_id') if card.get('trusted') is True else None
            if card.get('trusted') is True and uid not in ids:
                return None
            rows.setdefault(y, []).append(uid)
        if len(rows) > 2:
            return None
        return [(y, tuple(row)) for y, row in rows.items()]

    opening = read_rows(initial)
    if not opening or any(None in row for _, row in opening):
        return False
    # With fewer than eight portraits the entire list fits in one row.
    # The head plus three stationary downward readings can confirm this
    # even when elastic scrolling crops the top few pixels of that row.
    if (len(opening) == 1 and len(opening[0][1]) < 8 and len(views) == 4
            and formation_complete(initial)):
        row = opening[0][1]
        sightings = [read_rows(v) for v in views]
        if any(not rows or len(rows) != 1 or rows[0][1] != row for rows in sightings):
            return False
        head, *tail = (rows[0][0] for rows in sightings)
        if any(y < top for y in tail):
            frames = [initial, *views]
            if (not top <= head <= top + height - 130 or len(row) != len(ids)
                    or set(row) != ids or len({id(v) for v in frames}) != len(frames)
                    or not all(top - 6 <= y <= top + 6 for y in tail) or max(tail) - min(tail) > 6):
                return False

            # A card can be assigned to another team. Its marker must be
            # known and invariant, independently of the current team strip.
            for v in frames:
                if v.get('members_only') or 'formation_edge' in v['scrollbar']:
                    return False
                if any(type(c.get('selected')) is not bool for c in v['cards']):
                    return False
            flags = {tuple(c['selected'] for c in sorted(v['cards'], key=lambda c: c['box'][0]))
                     for v in frames}
            # On the short track the settled thumb can be two pixels
            # short of the end (58/60). Retain the normal movement tolerance.
            positions = [v['scrollbar']['position'] for v in views[1:]]
            return (len(flags) == 1 and min(positions) >= .96
                    and max(positions) - min(positions) <= .02)

    if not all(_effective_edge(v, top=False) for v in views[-2:]):
        return False
    full_rows, links = [], []
    previous = -1
    consecutive = 0
    for view in views:
        rows = read_rows(view)
        if not rows:
            return False
        pos = view['scrollbar']['position']
        if pos < previous - .02:
            return False
        previous = pos
        whole = [(y, row) for y, row in rows if top <= y and y + 130 <= top + height]
        if len(whole) != 1 or None in whole[0][1]:
            return False
        y, row = whole[0]
        if not full_rows or row != full_rows[-1]:
            full_rows.append(row)
            consecutive = 0
        consecutive += 1
        if len(rows) == 2:
            other, clipped = next(pair for pair in rows if pair[0] != y)
            links.append((len(full_rows)-1, -1 if other < y else 1, clipped))

    complete = [uid for row in full_rows for uid in row]
    if (consecutive < 2 or any(len(row) != 8 for row in full_rows[:-1])
            or len(complete) != len(ids) or set(complete) != ids
            or [row for _, row in opening] != full_rows[:2]):
        return False
    joined = {0} if len(opening) == 2 else set()
    for i, direction, clipped in links:
        other = i + direction
        if not 0 <= other < len(full_rows) or len(clipped) != len(full_rows[other]):
            return False
        if None in clipped and (len(clipped) != 8 or clipped.count(None) > 4
                                or not any(clipped[:4]) or not any(clipped[4:])):
            return False
        if any(a is not None and a != b for a, b in zip(clipped, full_rows[other])):
            return False
        joined.add(min(i, other))
    return len(joined) == len(full_rows) - 1


def scan_effective(characters,batch,stamp,enter_id,block_id,*,page,roster,with_status=False):
    from .character_recognition import CharacterNavigation,formation_complete
    if page not in ('battle','boss'):raise ValueError('effective_page_required')
    nav=CharacterNavigation(characters,stamp,roster=roster);observation,_=characters.read(batch,page,roster=roster)
    if observation['filter']!='EFFECTIVE_EFFECT':
        observation=nav.move(batch,enter_id,page,observation,filter='EFFECTIVE_EFFECT',block_id=block_id)
    ids=set();skipped=False
    empty = observation.get('empty_effective_verified') is True
    if not empty:
        scroll = observation.get('scrollbar', {}).get('can_scroll') is True
        initial = observation
        boss_views = [] if with_status and page == 'boss' and scroll else None
        # A clipped final card can vanish on both sweeps. A trusted identity
        # from the first viewport must still be present in the verified list.
        initial_ids = {c.get('character_id') for c in observation['cards']
                       if c.get('trusted') is True} if with_status and scroll else set()
        if formation_complete(observation) and not (with_status and scroll):
            views=(observation,)
        else:
            observation=nav.edge(batch,enter_id,page,observation,'up',block_id=block_id,verify_effective_edge=True)
            views=nav.scroll_views(batch,enter_id,page,observation,'down',block_id=block_id,verify_effective_edge=True)
        if with_status and boss_views is None and not _effective_edge(observation, top=True):
            skipped = True
        previous = None
        for observation in views:
            if observation['filter']!='EFFECTIVE_EFFECT':raise BatchStopped('effective_filter_changed')
            if boss_views is not None:
                boss_views.append(observation)
            elif with_status:
                seen = {c.get('character_id') for c in observation['cards'] if c.get('trusted') is True}
                if (observation.get('page') != page or not _effective_grid(observation)
                        or len(seen) != len(observation['cards']) or previous and not previous.intersection(seen)):
                    skipped = True
                previous = seen
            for card in observation['cards']:
                if card.get('trusted') is True and card.get('character_id') in roster:ids.add(card['character_id'])
                else:skipped=True
        if boss_views is not None:
            skipped = not _boss_row_sweep(initial, boss_views, ids)
        elif with_status and (not _effective_edge(observation, top=False) or not initial_ids <= ids):
            skipped = True
    elif observation.get('cards'):raise BatchStopped('effective_empty_conflict')
    observation=nav.move(batch,enter_id,page,observation,filter='ALL',block_id=block_id)
    # A completed empty scan stays empty; there is no catalog/old-encounter fallback.
    batch.observation(stamp(source='maa',enter_id=enter_id,block_id=block_id,effective_ids=sorted(ids),
        effective_scan_verified=True,effective_scan_skipped_unsafe=skipped,filter_restored=observation['filter']=='ALL'),
        enter_id=enter_id,block_id=block_id)
    result = tuple(sorted(ids))
    if with_status:
        complete = (empty or bool(result)) and not skipped and observation['filter'] == 'ALL'
        return result, complete
    return result
