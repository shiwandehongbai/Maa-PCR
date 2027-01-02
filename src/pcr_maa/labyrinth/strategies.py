"""Ported opening and event helpers (upstream CC BY-NC-SA 4.0) and free rewards.

Only recognized identities enter decisions. Selection and purchase confirmation
remain the responsibility of the Maa adapter, using a new frame after input.
"""
from dataclasses import dataclass
from .. import ocr_texts

# One table for all login methods. Guilds 6..10 were added from
# SatenRuiko10032/limingjie-assistant a9ac22e6. The guild 2 healer fallback
# and guild 8 trio follow Flysky701/LimingjieDesktop 6271e88f, checked
# against the CN selection lists. See LABYRINTH_GUILD_ROSTERS.md.
# Alternatives in a slot are ordered. Explicit player rosters stay separate.
UPSTREAM_OPENING_SLOTS = {
 1: (('1075',),('1351',),('1059',)),
 2: (('1089',),('1088','1002'),('1003','1801','1225')),
 3: (('1025',),('1308',),('1145',)),
 4: (('1242',),('1339',),('1136','1115','1236','1238')),
 5: (('1091',),('1171',),('1011',)),
 6: (('1348',),('1344',),('1054','1116')),
 7: (('1082',),('1117',),('1138',)),
 8: (('1033',),('1026',),('1038',)),
 9: (('1079',),('1168',),('1251',)),
 10: (('1056',),('1299',),('1051',))}
OPENING = UPSTREAM_OPENING_SLOTS  # historical name used by ported tests
GRANTED = {5: ('1068',)}
_MARK_HASTE = ocr_texts.text('labyrinth.mark.haste')
_MARK_CRIT = ocr_texts.text('labyrinth.mark.crit')
_MARK_GUARD = ocr_texts.text('labyrinth.mark.guard')
_MARK_ENHANCE = ocr_texts.text('labyrinth.mark.enhance')
_MARK_WEAKEN = ocr_texts.text('labyrinth.mark.weaken')
MARKS = (_MARK_HASTE,_MARK_CRIT,_MARK_GUARD,_MARK_ENHANCE,_MARK_WEAKEN)
ALIASES = {ocr_texts.text('labyrinth.mark.crit_variant'):_MARK_CRIT,
           ocr_texts.text('labyrinth.mark.weaken_variant'):_MARK_WEAKEN,
           ocr_texts.text('labyrinth.mark.weaken_typo'):_MARK_WEAKEN}

def opening_roster(guild_id,available):
    if guild_id not in UPSTREAM_OPENING_SLOTS: raise ValueError('invalid_guild')
    result=tuple(next((c for c in slot if c in available),None) for slot in UPSTREAM_OPENING_SLOTS[guild_id])
    if None in result: return None
    if len(set(result)) != 3: raise ValueError('duplicate_opening_role')
    return result

def next_opening_role(guild_id,available,selected):
    if guild_id not in UPSTREAM_OPENING_SLOTS: raise ValueError('invalid_guild')
    for slot in UPSTREAM_OPENING_SLOTS[guild_id]:
        if not set(slot)&set(selected):
            candidate=next((c for c in slot if c in available and c not in selected),None)
            if candidate: return candidate
    return None

@dataclass(frozen=True)
class Relic:
    relic_id: str
    mark: str
    bonus: int
    recognized: bool = True
    def __post_init__(self):
        if not self.relic_id or type(self.bonus) is not int or self.bonus<=0 or type(self.recognized) is not bool:
            raise ValueError('invalid_relic')
        object.__setattr__(self,'mark',ALIASES.get(self.mark,self.mark))


def relic_focus(stacks,*,locked_focus=None,priority=(),debuff_pivot_minimum=12,debuff_pivot_tolerance=2):
    stacks={m:stacks.get(m,0) for m in MARKS}
    unfinished=[m for m in MARKS if stacks[m]<15]
    highest=max(unfinished,key=lambda m:stacks[m],default=None)
    pivot=stacks[_MARK_WEAKEN]>=debuff_pivot_minimum and (highest is None or stacks[_MARK_WEAKEN]+debuff_pivot_tolerance>=stacks[highest])
    retained=locked_focus if locked_focus in unfinished else None
    preferred=next((m for m in priority if m in unfinished),None)
    return (_MARK_WEAKEN if pivot else retained or preferred or highest or _MARK_WEAKEN),pivot


def choose_relic(offers, *, priority=(), planning=None, explain=None):
    """With a verified protocol snapshot compare every identified card.

    A visible three-star card is a proven maximum even if another card's
    tier was unreadable. Otherwise do not silently favor a lower-tier card.
    """
    if len(set(priority)) != len(priority) or set(priority) - set(MARKS):
        raise ValueError('invalid_relic_priority')
    weights = {mark: len(priority) - index for index, mark in enumerate(priority)}
    best = key = None
    highest = []
    unknown = False
    for offer in offers:
        tier = offer.rarity
        if tier is None:
            unknown = True
            continue
        if (type(tier) is not int or not 1 <= tier <= 3 or offer.mark not in MARKS
                or type(offer.current) is not int or offer.current < 0
                or type(offer.bonus) is not int or offer.bonus <= 0):
            return None
        useful = min(offer.bonus, max(0, 15 - offer.current))
        rank = (tier, useful, weights.get(offer.mark, 0))
        if key is None or tier > key[0]:
            highest = [offer]
        elif tier == key[0]:
            highest.append(offer)
        if key is None or rank > key:
            best, key = offer, rank
    if unknown and (key is None or key[0] < 3):
        return None
    if (getattr(planning, 'state', {}).get('route_mode') in ('smart_score', 'stable', 'fast')
            and len(offers) > 1 and not unknown
            and all(getattr(card, 'identity', None) is not None for card in offers)):
        from .relic_planning import choose_free
        return choose_free(offers, planning, weights, explain=explain)
    if (planning is not None and len(highest) > 1
            and all(getattr(card, 'identity', None) is not None for card in highest)):
        # The fallback above also covers OCR-only cards, including mixed
        # identity evidence. No partial model may rank just one candidate.
        from .relic_planning import break_tie
        context = planning() if callable(planning) else planning
        if context is not None:
            return break_tie(highest, context, weights, explain=explain)
    return best
