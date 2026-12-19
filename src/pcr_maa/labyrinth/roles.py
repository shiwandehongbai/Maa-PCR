"""Port of upstream role scoring, bounded search and three-card decisions.

The generic scorer preserves measured damage, synergy, survivability and
subjective rating weights. Encounter-specific rules require a validated guide
adapter; no unknown capability is invented. Static data is cached per process.
"""
from dataclasses import dataclass,replace
from functools import lru_cache
from itertools import combinations
from math import prod,isfinite
from pathlib import Path
from collections import OrderedDict
from contextvars import ContextVar
from collections.abc import Mapping
import json
import heapq
import re

DATA=Path(__file__).resolve().parents[3]/'assets/labyrinth'

# A role reward at a large run roster evaluates about 2.3e5 distinct five-member
# teams, while the combinatorics call the memo about 3.5 times per team. The old
# 32768-entry bound missed nearly all of that reuse (one decision made about
# 0.8M calls with only ~1k hits); 2^18 entries keep one full decision resident
# and still bound memory for every later decision in the same process.
SCORE_CACHE_SIZE=1<<18

# Catalog copies are immutable inside one owned run. Keeping the configured
# copy (and therefore its score memo) across rewards, events and team planning
# avoids rebuilding the 373-profile deep copy on every call.
CONFIGURED_OPTIMIZER_CACHE_SIZE=4
def clamp(x,lo=0,hi=100): return max(lo,min(hi,x))
def z(v): return 0 if v is None else v

@dataclass(frozen=True)
class Context:
    defense: int = 0
    targets: int = 1
    enemy: str = 'UNKNOWN'
    boss: bool = False
    prefer_single: bool = False
    recovery: bool = False
    relaxed: bool = False
    effective_ids: tuple[str,...] = ()
    encounter: object = None
    def __post_init__(self):
        if type(self.defense) is not int or self.defense<0 or type(self.targets) is not int or self.targets<1 or self.enemy not in ('PHYSICAL','MAGIC','MIXED','UNKNOWN'):
            raise ValueError('invalid_role_context')
    @property
    def effective_enemy(self):
        return self.enemy if self.enemy!='UNKNOWN' else getattr(self.encounter,'enemy','UNKNOWN')

class Profile:
    def __init__(self,v):
        self.data=v
        self.id=v['characterId']
        self.position=v.get('position')
    def val(self,k): return z(self.data.get(k))
    def f(self,k): return z(self.data.get('functions',{}).get(k))
    def s(self,k): return z(self.data.get('support',{}).get(k))
    @property
    def rating(self):
        return next((self.data[k] for k in ('personalScore','userScore','baseQuality') if self.data.get(k) is not None),None)
    @property
    def ready(self):
        v=self.data
        return all(v.get(k) is not None for k in ('roleClass','attribute','damageType','position')) and v.get('dataConfidence',{}).get('support')!='missing' and (v.get('modelStatus','').startswith('database-v') or v.get('physicalDamagePotential') is not None and v.get('magicDamagePotential') is not None)
    def damage(self,system,targets):
        prefix='physical' if system=='PHYSICAL' else 'magic'
        v=self.data.get(prefix+'Damage'+str(min(targets,3))+'Target')
        return self.val(prefix+'DamagePotential') if v is None else v
    def universal(self):
        role=self.data.get('roleClass');physical=self.val('physicalTeamUplift');magic=self.val('magicTeamUplift')
        offense=min(physical,magic)>=.08 or self.s('universalOffense')>=35
        survival=self.s('universalSurvival')>=35
        return (role=='治疗者' and max(self.f('healing'),self.f('regeneration'))>=25
                or role=='掩护者' and (self.f('reliableVanguard')>=45 or survival)
                or role=='增益者' and offense)
    def vanguard(self,c):
        p=self.data.get('vanguardProfile')
        if p is None:
            modeled=self.f('reliableVanguard')*.75+self.f('selfSustain')*.25
            fallback=min(100,45+self.f('selfSustain')*.25+self.s('universalSurvival')*.2) if self.data.get('roleClass')=='掩护者' else 0
            return max(modeled,fallback)
        if p.get('requiresAllyInFront'): return 0
        physical=z(p.get('physicalDurability'));magic=z(p.get('magicDurability'));enemy=c.effective_enemy
        panel=physical if enemy=='PHYSICAL' else magic if enemy=='MAGIC' else (physical+magic)/2 if enemy=='MIXED' else min(physical,magic)
        conventional=clamp(panel*.68+self.f('reliableVanguard')*.17+self.f('selfSustain')*.1+self.s('universalSurvival')*.05)
        evasion=z(p.get('physicalEvasion')) if enemy=='PHYSICAL' else z(p.get('magicEvasion')) if enemy=='MAGIC' else min(z(p.get('physicalEvasion')),z(p.get('magicEvasion'))) if enemy=='MIXED' else 0
        return clamp(conventional+max(z(p.get('untargetable'))*.2,z(p.get('invulnerability'))*.2,evasion*.35,z(p.get('revive'))*.12))

@dataclass(frozen=True,slots=True)
class Evaluation:
    members: tuple[str,...]
    score: float
    system_score: float
    damage_type: str
    frontline: float
    sustain: float
    player_coverage: float
    active_bonuses: tuple[tuple[str,float],...]

# A ranking can visit tens of thousands of teams drawn from the same small
# pool. Prepare the per-role numbers once, never mutate the catalog or retain
# this snapshot in the team memo. Nested/concurrent searches get their own view.
_RANK_ROSTER = ContextVar('rank_roster', default=None)


def _damage_type(kinds):
    physical = 'PHYSICAL' in kinds
    if 'MAGIC' in kinds:
        return 'MIXED' if physical else 'MAGIC'
    return 'PHYSICAL' if physical else 'NONE'


class _RankSearch:
    """Immutable per-role values and ordered bonus tuples for one search."""

    def __init__(self, optimizer, context, candidates):
        self.optimizer = optimizer
        self.context = context
        self.roster = {p.id: _ScoredRole(optimizer, p, context) for p in candidates}
        self.bonuses = {}


class _ScoredRole:
    def __init__(self, optimizer, role, context):
        cfg = optimizer.config
        targets = min(context.targets, 3)
        self.role = role
        self.attribute = role.data.get('attribute')
        self.system = None if role.universal() else role.data.get('damageType')
        self.position = role.position if role.position is not None else 2**31 - 1
        self.frontline = role.vanguard(context)
        self.rating = role.rating
        self.physical = role.damage('PHYSICAL', targets)
        self.magic = role.damage('MAGIC', targets)
        self.physical_factor = 1 + optimizer.uplift(role, 'PHYSICAL')
        self.magic_factor = 1 + optimizer.uplift(role, 'MAGIC')
        self.heal = max(role.f('healing'), role.f('regeneration'))
        self.survival = role.s('universalSurvival')
        self.sustain = max(self.heal, self.survival * .85)
        self.physical_reduction = role.f('physicalAttackReduction')
        self.magic_reduction = role.f('magicAttackReduction')
        self.physical_down = role.f('physicalDefenseDown')
        self.magic_down = role.f('magicDefenseDown')
        self.boss_mechanism = role.f('bossMechanismValue')
        self.single = role.f('singleTargetDamage')
        self.area = role.f('aoeDamage')
        self.multi = role.data.get('functions', {}).get('threeTargetDamage' if targets == 3 else 'twoTargetDamage')
        if self.multi is None:
            self.multi = (self.physical + self.magic if targets >= 2 else
                          role.damage('PHYSICAL', 2) + role.damage('MAGIC', 2))
        threshold = cfg['compositeOffenseThreshold']
        self.offensive = max(self.physical + self.magic, role.s('universalOffense')) >= threshold
        self.physical_support = max(role.s('physicalOffense'), self.physical_down) >= threshold
        self.magic_support = max(role.s('magicOffense'), self.magic_down) >= threshold
        tank, healer = role.f('pureTank'), role.f('pureHealer')
        self.pure = max(tank, healer) >= cfg['pureRoleThreshold']
        self.tank = tank >= healer
        self.penalized = self.pure and max(self.boss_mechanism, role.f('selfSustain')) < cfg['bossSpecialistThreshold']


class Optimizer:
    cache_teams = True

    def __init__(self,profiles,config):
        self.profiles=profiles;self.config=config
        if set(config['attributeDamageBonus'])!=set(str(i) for i in range(1,6)): raise ValueError('attribute_bonuses_required')
        if abs(sum(config[k] for k in ('systemDamageWeight','systemSurvivalWeight','systemFunctionWeight','systemFormationWeight','systemCohesionWeight'))-1)>1e-6: raise ValueError('role_weights_invalid')
    def cfg(self,k): return self.config[k]
    def uplift(self,p,system):
        prefix='physical' if system=='PHYSICAL' else 'magic';value=p.data.get(prefix+'TeamUplift')
        if p.data.get('modelStatus','').startswith('database-v') and value is not None:
            return clamp(value,self.cfg('modeledRoleNegativeUpliftFloor'),self.cfg('modeledRolePositiveUpliftCap'))
        return clamp((p.s(prefix+'Offense')+p.s('universalOffense'))/100*self.cfg('supportMultiplierAt100'),0,self.cfg('legacyRoleUpliftCap'))
    @staticmethod
    def damage_type(team):
        return _damage_type({p.data.get('damageType') for p in team if not p.universal()})

    def _evaluate(self,ids,c):
        if not ids or len(ids)>5 or len(set(ids))!=len(ids): raise ValueError('invalid_team')
        cfg = self.cfg
        t = min(c.targets, 3)
        search = _RANK_ROSTER.get()
        if search is not None and search.optimizer is self and search.context is c:
            try:
                team = [search.roster[uid] for uid in ids]
            except KeyError:
                # A nested score can include a role outside the bounded candidates.
                search = None
        else:
            search = None
        if search is None:
            team = [_ScoredRole(self, self.profiles[uid], c) for uid in ids]

        # Preserve member order for equal attribute bonuses, front-line ties
        # and floating point addition. It also determines the score tie-break.
        counts, group = {}, {}
        for p in team:
            a = p.attribute
            if a is not None:
                counts[a] = counts.get(a, 0) + 1
                group[a] = group.get(a, 0) + p.physical + p.magic
        levels = self.config['attributeDamageBonus']
        bonuses = [(a, levels[str(n)]) for a, n in counts.items() if levels[str(n)] > 0]
        bonuses.sort(key=lambda item: group[item[0]] * item[1], reverse=True)
        active = tuple(bonuses[:cfg('maximumActiveAttributeBonuses')])
        if search is not None and self.cache_teams:
            active = search.bonuses.setdefault(active, active)
        bonuses = dict(active)

        def output(base, factors):
            uplift = clamp(prod(factors) - 1, cfg('combinedTeamUpliftFloor'), cfg('combinedTeamUpliftCap'))
            return sum(base) * (1 + uplift)

        physical = output([p.physical * (1 + bonuses.get(p.attribute, 0)) for p in team],
                          [p.physical_factor for p in team])
        magic = output([p.magic * (1 + bonuses.get(p.attribute, 0)) for p in team],
                       [p.magic_factor for p in team])
        total = physical + magic
        ratio = physical / total if total > 0 else 0
        dtype = _damage_type({p.system for p in team})
        frontline = min(team, key=lambda p: p.position).frontline
        minimum = cfg('minimumReliableVanguard')
        front_for_team = (minimum + (frontline - minimum) * cfg('bossExcessVanguardSurvivalRetention')
                          if c.boss and frontline > minimum else frontline)
        sustain = max(p.sustain for p in team)
        has_front = frontline >= minimum
        has_sustain = sustain >= cfg('minimumEffectiveSustain')
        pr = max(p.physical_reduction for p in team)
        mr = max(p.magic_reduction for p in team)
        enemy = c.effective_enemy
        reduction = pr if enemy == 'PHYSICAL' else mr if enemy == 'MAGIC' else (pr + mr) / 2 if enemy == 'MIXED' else max(pr, mr)
        support = (sum(p.survival for p in team) / len(team) + max(p.heal for p in team) + reduction) / 3
        survival = front_for_team * .7 + support * .3
        pd = max(p.physical_down for p in team)
        md = max(p.magic_down for p in team)
        defense_down = pd if dtype == 'PHYSICAL' else md if dtype == 'MAGIC' else (pd + md) / 2 if dtype == 'MIXED' else 0
        multi = max(p.multi for p in team)
        scenario = max(p.single for p in team) if t == 1 else max(max(p.area for p in team), multi)
        function = (scenario + defense_down + max(p.boss_mechanism for p in team)) / 3
        defended = c.defense >= cfg('defenseBaselineStacks')
        missing = sum((not has_front, not defended and not has_sustain, t >= 2 and multi < cfg('minimumAoe'),
                       t == 1 and scenario < cfg('minimumSingleTarget'), defense_down < cfg('minimumDefenseDown')))
        ratings = [p.rating for p in team if p.rating is not None]
        coverage = len(ratings) / len(team)
        player = sum(ratings) / len(ratings) if ratings else None
        pure_penalty = sum(cfg('postFourDefensePureRolePenalty') for p in team if p.penalized) if defended else 0
        tanks = healers = 0
        for p in team:
            if (not p.pure or p.offensive or dtype in ('PHYSICAL', 'MIXED') and p.physical_support
                    or dtype in ('MAGIC', 'MIXED') and p.magic_support):
                continue
            if p.tank:
                tanks += 1
            else:
                healers += 1
        duplicate_factor = 1
        if not defended:
            duplicate_factor = cfg('lowestDefenseDuplicateMultiplier' if c.defense <= 1 else 'lowDefenseDuplicateMultiplier')
        if c.recovery or not has_front or not defended and not has_sustain:
            duplicate_factor *= cfg('survivalRecoveryDuplicateMultiplier')
        duplicate=(max(0,tanks-1)+max(0,healers-1))*cfg('duplicatePureRolePenalty')*duplicate_factor
        multiplier=1;gate_penalty=0
        if c.defense<=3:
            prefix='lowestDefense' if c.defense<=1 else 'lowDefense'
            if not has_front and not has_sustain: multiplier=cfg(prefix+'NoAnchorMultiplier');gate_penalty=cfg(prefix+'GatePenalty')
            elif not has_front or not has_sustain: multiplier=cfg(prefix+'OneAnchorMultiplier')
        damage=clamp(total/len(team)/cfg('damageSoftCeiling'))
        formation=clamp(100-gate_penalty*cfg('formationSurvivalGatePenaltyMultiplier')-missing*cfg('formationMissingFunctionPenalty')-pure_penalty)
        cohesion=clamp(max(ratio,1-ratio)*100,50,100) if total>0 else 100
        effective=sum(uid in c.effective_ids for uid in ids)*cfg('encounterEffectiveCharacterBonus')/len(team)
        from .encounters import contribution
        guide=contribution([p.role for p in team],c.encounter)*cfg('encounterPreferredCapabilityBonus') if c.encounter is not None else 0
        raw=clamp(damage*cfg('systemDamageWeight')+clamp(survival)*cfg('systemSurvivalWeight')+clamp(function)*cfg('systemFunctionWeight')+formation*cfg('systemFormationWeight')+cohesion*cfg('systemCohesionWeight')+effective+guide)
        mixed=cfg('battleMixedDamagePenalty') if c.prefer_single and dtype=='MIXED' else 0
        system=max(0,raw-duplicate-mixed)
        weight=cfg('playerWeight')*coverage if player is not None else 0
        pre=z(player)*weight+raw*(1-weight)
        score=max(0,max(0,pre*multiplier-gate_penalty*cfg('riskGatePenaltyWeight'))-duplicate-mixed)
        return Evaluation(ids, score, system, dtype, frontline, sustain, coverage, active)

    score = lru_cache(maxsize=SCORE_CACHE_SIZE)(_evaluate)

    def priority(self,p,c):
        scenario=p.f('singleTargetDamage') if c.targets==1 else max(p.f('aoeDamage'),p.f('threeTargetDamage' if c.targets>=3 else 'twoTargetDamage'))
        system=(max(p.damage('PHYSICAL',c.targets),p.damage('MAGIC',c.targets))+p.f('reliableVanguard')*.5+clamp(max(p.val('physicalTeamUplift'),p.val('magicTeamUplift'))*100)*.45+max(p.f('physicalDefenseDown'),p.f('magicDefenseDown'))*.3+scenario*.2)/2.45
        if p.id in c.effective_ids: system+=self.cfg('encounterEffectiveCharacterBonus')
        if c.encounter is not None:
            from .encounters import capability,contribution
            system+=(sum((capability(p,kind) or 0)>=50 for kind,_ in c.encounter.preferred)
                +contribution((p,),replace(c.encounter,preferred=(),fallback=())))*self.cfg('encounterPreferredCapabilityBonus')
        weight=self.cfg('playerWeight') if p.rating is not None else 0
        return z(p.rating)*weight+clamp(system)*(1-weight)
    def eligible(self,team,c):
        if any(p.position is None for p in team): return False
        pos=min(p.position for p in team);gate=self.cfg('relaxedMinimumReliableVanguard' if c.relaxed else 'minimumReliableVanguard')
        return all(p.vanguard(c)>=gate for p in team if p.position==pos)
    def ranked(self,ids,c,*,required=(),battle=False,system_only=False,limit=1,cohesive=False,excluded=()):
        from .encounters import formation_risk
        ids=tuple(dict.fromkeys(ids))
        if not ids or any(x not in self.profiles for x in ids): return ()
        required=tuple(required)
        required_ids=set(required)
        if not required_ids<=set(ids): return ()
        team=[self.profiles[x] for x in ids]
        if battle:team=[p for p in team if p.position is not None]
        if not team or not required_ids<={p.id for p in team}:return ()
        size=min(5,len(team));bound=self.cfg('exhaustiveRosterLimit')
        gate=self.cfg('relaxedMinimumReliableVanguard' if c.relaxed else 'minimumReliableVanguard')
        # A front-line gate can only choose between alternatives. A forced roster
        # (the three-role opening, or a pool where nobody reaches the gate) has
        # nothing to choose, and the no-anchor penalty already lowers its score;
        # filtering it here would turn a legal opening into a terminal dead end.
        vanguards={p.id for p in team if p.vanguard(c)>=gate} if battle and len(team)>size else set()
        gated=bool(vanguards)
        if len(team)>bound:
            ordered=sorted(team,key=lambda p:self.priority(p,c),reverse=True)
            forced=[]
            if gated:
                front=min((p for p in team if p.id in vanguards),key=lambda p:(p.position,p.id))
                compatible=sorted((p for p in ordered if p!=front and (p.id in vanguards or p.position>front.position)),
                    key=lambda p:formation_risk((front,p),c))[:size-1]
                if len(compatible)!=size-1:return ()
                forced=[front]+compatible
            forced.extend(self.profiles[x] for x in required)
            team=list(dict.fromkeys(forced+ordered))[:bound]
        excluded={tuple(sorted(group)) for group in excluded}
        members=tuple(p.id for p in team)
        if len(required_ids)>size or not required_ids<=set(members):return ()
        if gated:
            # An unqualified role at the same foremost position blocks the team.
            front_order={p.id:(p.position,p.id in vanguards) for p in team}
        if cohesive:
            kinds={p.id:p.data.get('damageType') for p in team if not p.universal()}
            physical={uid for uid,kind in kinds.items() if kind=='PHYSICAL'}
            magic={uid for uid,kind in kinds.items() if kind=='MAGIC'}

        def candidates():
            if not required_ids:
                return combinations(members,size)
            # Inserting the same fixed indices preserves the combination order
            # used to break equal scores, including after shortlist truncation.
            fixed=tuple(i for i,uid in enumerate(members) if uid in required_ids)
            optional=tuple(i for i,uid in enumerate(members) if uid not in required_ids)
            return (tuple(members[i] for i in sorted(fixed+other))
                    for other in combinations(optional,size-len(fixed)))

        isolated=getattr(c.encounter,'isolation_radius',None) is not None
        evaluate = self.score if self.cache_teams else self._evaluate

        def rank(apply_gate):
            ranked=[]
            for ordinal,keys in enumerate(candidates()):
                if excluded and tuple(sorted(keys)) in excluded:continue
                if apply_gate and min(keys,key=front_order.__getitem__) not in vanguards:continue
                if cohesive and not physical.isdisjoint(keys) and not magic.isdisjoint(keys):continue
                evaluation=evaluate(keys,c)
                risk=formation_risk(tuple(self.profiles[x] for x in keys),c) if isolated else 0
                item=(-risk,evaluation.system_score if system_only else evaluation.score,-ordinal,evaluation)
                if len(ranked)<limit: heapq.heappush(ranked,item)
                elif item[:3]>ranked[0][:3]: heapq.heapreplace(ranked,item)
            ranked.sort(key=lambda v:v[:3],reverse=True)
            return tuple(v[3] for v in ranked)
        token = _RANK_ROSTER.set(_RankSearch(self, c, team))
        try:
            found = rank(gated)
            # Only relax an impossible front-line gate after trying the mixed
            # pool. An empty cohesive pass must first give mixed teams a chance.
            return rank(False) if not found and gated and not cohesive else found
        finally:
            _RANK_ROSTER.reset(token)

    def best(self,ids,c,*,required=(),battle=False,system_only=False,excluded=()):
        ids=tuple(dict.fromkeys(ids))
        if not ids or any(uid not in self.profiles for uid in ids):return None
        isolated=getattr(c.encounter,'isolation_radius',None) is not None
        if battle and c.encounter is not None and not required and not excluded:
            from .encounters import guide_core,formation_risk
            required=guide_core(self,tuple(dict.fromkeys(ids)),c)
            if isolated and required:
                core=self.ranked(ids,c,required=required,battle=True,system_only=system_only)
                ordinary=self.ranked(ids,c,battle=True,system_only=system_only)
                if core and (not ordinary or formation_risk([self.profiles[x] for x in core[0].members],c)<=
                        formation_risk([self.profiles[x] for x in ordinary[0].members],c)):return core[0]
                return ordinary[0] if ordinary else None
        if battle and c.prefer_single and not isolated:
            found=self.ranked(ids,c,required=required,battle=True,system_only=system_only,cohesive=True,excluded=excluded)
            if found:return found[0]
        found=self.ranked(ids,c,required=required,battle=battle,system_only=system_only,excluded=excluded)
        return found[0] if found else None

    def retry_best(self,ids,c,*,failed_teams=(),last_failed_team=None,retry_number=1):
        """Known defeat selects a distinct team; EX second failure may swap in healing."""
        ids=tuple(dict.fromkeys(ids));excluded={tuple(sorted(team)) for team in failed_teams}
        recovery=replace(c,recovery=True)
        isolated=getattr(c.encounter,'isolation_radius',None) is not None
        isolated_retry=self.best(ids,recovery,battle=True,excluded=excluded) if isolated else None
        if c.encounter is not None and retry_number>=2 and last_failed_team and len(last_failed_team)==5:
            if set(last_failed_team)<=set(ids) and all(uid in self.profiles for uid in ids):
                failed=[self.profiles[uid] for uid in last_failed_team]
                gate=self.cfg('relaxedMinimumReliableVanguard' if c.relaxed else 'minimumReliableVanguard')
                removable=sorted((p for p in failed if p.vanguard(c)<gate),
                    key=lambda p:(p.id in c.effective_ids,p.rating if p.rating is not None else float('-inf'),p.id))
                strength=lambda p:max(p.f('healing'),p.f('regeneration'),p.f('pureHealer'))
                healers=sorted((self.profiles[uid] for uid in ids if uid not in last_failed_team and
                    (self.profiles[uid].data.get('roleClass')=='治疗者' or strength(self.profiles[uid])>=50)),
                    key=lambda p:(p.data.get('roleClass')=='治疗者',strength(p),p.rating or 0,p.id),reverse=True)
                for removed in removable:
                    for healer in healers:
                        candidate=tuple(p.id for p in failed if p!=removed)+(healer.id,)
                        plan=self.best(candidate,recovery,battle=True,excluded=excluded)
                        if plan is not None and len(plan.members)==5:
                            if isolated_retry is not None:
                                from .encounters import formation_risk
                                risk=lambda result:formation_risk([self.profiles[x] for x in result.members],c)
                                if risk(plan)>risk(isolated_retry):return isolated_retry
                            return plan
        return isolated_retry if isolated else self.best(ids,recovery,battle=True,excluded=excluded)

    def choose_role(self,candidates,acquired,c,weights=(1,.35,.2)):
        if not candidates or len(set(candidates))!=len(candidates):return None
        owned=tuple(x for x in acquired if x not in candidates)
        if any(x not in self.profiles for x in set(owned)|set(candidates)):return None
        # Repeated placements often have the same remaining ordered roster.
        # The winner can depend on order, the forced candidate and this context.
        @lru_cache(maxsize=64)
        def choose(pool, required):
            return self.best(pool, c, required=required, system_only=True)

        rankings=[]
        for candidate in candidates:
            pool=tuple(dict.fromkeys(owned+(candidate,)));plans=[]
            for placement in range(len(weights)):
                if len(pool)-1<placement*5:continue
                remaining=pool;teams=[]
                for layer in range(len(weights)):
                    if layer>0 and len(remaining)<5:continue
                    team_pool=tuple(x for x in remaining if x!=candidate) if layer<placement else remaining
                    if layer<placement and len(team_pool)<5:break
                    required=(candidate,) if layer==placement else ()
                    team=choose(team_pool, required)
                    if team is None:break
                    teams.append(team);remaining=tuple(x for x in remaining if x not in team.members)
                if len(teams)<=placement or candidate not in teams[placement].members:continue
                system=sum(team.system_score*weights[i] for i,team in enumerate(teams))/sum(weights[:len(teams)])
                plans.append((system,-placement,tuple(teams)))
            if not plans:return None
            best=max(plans,key=lambda v:v[:2]);p=self.profiles[candidate];weight=self.cfg('playerWeight') if p.rating is not None else 0
            rankings.append(dict(character_id=candidate,score=z(p.rating)*weight+best[0]*(1-weight),system_score=best[0],placement=-best[1],teams=best[2]))
        rankings.sort(key=lambda v:(v['score'],z(self.profiles[v['character_id']].rating)),reverse=True)
        return tuple(rankings)

def _catalog_identities():
    """Catalog facts the scorer consumes, without knowing the pack layout."""
    from ..character.catalog import BatchStopped, load_character_catalog
    try:
        people = load_character_catalog()
    except BatchStopped as error:
        if error.args != ('character_data_missing',):
            raise
        return ()
    return tuple((person['id'], person.get('officialName') or person['name'], person.get('attribute'))
                 for person in people)


@lru_cache(maxsize=1)
def _load_optimizer(catalog_identities):
    raw=json.loads((DATA/'labyrinth-role-decision.json').read_text(encoding='utf-8'))
    defaults=json.loads((DATA/'scoring-defaults.json').read_text(encoding='utf-8'));defaults.update(raw['scoring'])
    profiles={r['characterId']:Profile(r) for r in raw['characters']}
    # Upstream withKnownRoleIdentities: a catalog identity can participate with
    # only existing facts. It never acquires a synthetic attribute/position/T.
    for key, display_name, _ in catalog_identities:
        if key not in profiles and key!='1000':
            profiles[key]=Profile(dict(characterId=key,displayName=display_name))
    # The elemental attribute is a game fact and lives on the character.  The
    # scoring table predates that move and still carries a copy; the catalog
    # wins so there is one source, and the table only fills unknown ids.
    for key, _, attribute in catalog_identities:
        profile=profiles.get(key)
        if profile is not None and attribute:
            profile.data['attribute']=attribute
    return Optimizer(profiles,defaults)


def load_optimizer():
    """Scoring profiles for the active catalog revision.

    The cached argument is the catalog's identity/attribute tuple, so replacing
    the runtime character pack also replaces identities derived from it.
    """
    return _load_optimizer(_catalog_identities())


load_optimizer.cache_clear = _load_optimizer.cache_clear


def strategy_value(strategy,key,default=None):
    return strategy.get(key,default) if isinstance(strategy,dict) else getattr(strategy,key,default)


def combat_context(strategy, *, boss, extreme, defense, targets, encounter, effective_ids=()):
    """Apply the player's damage-system preference to the observed encounter."""
    prefer_single = extreme or (boss and strategy_value(strategy, 'prefer_pure_boss_damage_system', True))
    return Context(defense=defense, targets=targets, encounter=encounter, boss=boss,
                   prefer_single=bool(prefer_single), effective_ids=tuple(effective_ids))


_STRATEGY_FIELDS=('scoring_overrides','personal_scores','player_weight','duplicate_role_penalty',
    'mixed_damage_penalty','effective_character_system_bonus','attribute_pairing_bonus_enabled')

def _plain(value):
    """Canonical JSON-able form; mapping proxies and tuples are normalized."""
    if isinstance(value,Mapping):return {str(key):_plain(item) for key,item in value.items()}
    if isinstance(value,(list,tuple)):return [_plain(item) for item in value]
    if value is None or isinstance(value,(str,int,float,bool)):return value
    return repr(value)

def _strategy_fingerprint(strategy):
    if strategy is None:return 'none'
    payload=getattr(strategy,'payload',None)
    if callable(payload):value=payload()
    elif isinstance(strategy,Mapping):value=dict(strategy)
    else:value={key:getattr(strategy,key,None) for key in _STRATEGY_FIELDS}
    return json.dumps(_plain(value),sort_keys=True,ensure_ascii=False,separators=(',',':'))

def _database_fingerprint():
    from ..database.common_cn import DATABASE_SNAPSHOT
    snapshot=DATABASE_SNAPSHOT.get()
    if snapshot is None or not snapshot.facts:return ('','')
    # The verifier binds the sha256 to the exact facts; the pair is immutable.
    return (snapshot.version,snapshot.sha256)

_CONFIGURED_OPTIMIZERS=OrderedDict()

def configured_optimizer(strategy=None):
    """Configured catalog copy shared by every consumer in this owned run.

    Catalog facts, the strategy and the frozen run database do not change inside
    one owned run, so rebuilding the profile copy per reward only discarded the
    team-score memo. The copy (and its lru memo) is retained instead; team
    planning, events and both reward kinds now reuse the same scored teams.
    Invalid configuration still raises on first use and is never cached.
    """
    key=(_strategy_fingerprint(strategy),_database_fingerprint(),_catalog_identities())
    optimizer=_CONFIGURED_OPTIMIZERS.get(key)
    if optimizer is not None:
        _CONFIGURED_OPTIMIZERS.move_to_end(key)
        return optimizer
    optimizer=_build_configured_optimizer(strategy)
    _CONFIGURED_OPTIMIZERS[key]=optimizer
    while len(_CONFIGURED_OPTIMIZERS)>CONFIGURED_OPTIMIZER_CACHE_SIZE:
        _CONFIGURED_OPTIMIZERS.popitem(last=False)
    return optimizer

def _build_configured_optimizer(strategy=None):
    """Copy configuration/personal votes without changing shared catalog facts."""
    import copy
    from ..character.snapshot import apply_unit_facts
    from ..database.common_cn import DATABASE_SNAPSHOT
    base=load_optimizer();snapshot=DATABASE_SNAPSHOT.get()
    if snapshot is not None and snapshot.facts:
        profiles=apply_unit_facts(base.profiles,snapshot.facts,snapshot.version,profile_factory=Profile)
        base=Optimizer(profiles,copy.deepcopy(base.config))
    config=copy.deepcopy(base.config)
    overrides=strategy_value(strategy,'scoring_overrides',{})
    scores=strategy_value(strategy,'personal_scores',{})
    try:overrides,scores=dict(overrides),dict(scores)
    except (TypeError,ValueError):raise ValueError('role_strategy_invalid') from None
    for key,value in overrides.items():
        if key not in ('systemDamageWeight','systemSurvivalWeight','systemFunctionWeight','systemFormationWeight','systemCohesionWeight') or type(value) not in (int,float) or not isfinite(value) or not 0<=value<=1:raise ValueError('role_strategy_invalid')
        config[key]=value
    settings=(('player_weight','playerWeight',70,100),('duplicate_role_penalty','duplicatePureRolePenalty',8,1),
        ('mixed_damage_penalty','battleMixedDamagePenalty',15,1),('effective_character_system_bonus','encounterEffectiveCharacterBonus',8,1))
    for field,key,default,divisor in settings:
        value=strategy_value(strategy,field,default)
        if type(value) not in (int,float) or not isfinite(value) or not 0<=value<=(100 if divisor==100 else 30):raise ValueError('role_strategy_invalid')
        config[key]=value/divisor
    enabled=strategy_value(strategy,'attribute_pairing_bonus_enabled',True)
    if type(enabled) is not bool:raise ValueError('role_strategy_invalid')
    if not enabled:config['attributeDamageBonus']={key:0.0 for key in config['attributeDamageBonus']}
    profiles={key:Profile(copy.deepcopy(p.data)) for key,p in base.profiles.items()}
    for key,value in scores.items():
        if (type(key) is not str or re.fullmatch(r'[1-9][0-9]{3,5}',key) is None
                or type(value) not in (int,float) or not isfinite(value) or not 0<=value<=100):raise ValueError('role_personal_score_invalid')
        # Preserve saved ratings for identities absent from this catalog.
        if key in profiles:profiles[key].data['personalScore']=value
    return Optimizer(profiles,config)
