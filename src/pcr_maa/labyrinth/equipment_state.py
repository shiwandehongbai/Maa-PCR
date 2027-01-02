"""Ephemeral evidence for reusing an ordinary team's last equipment check.

The account hands control to Maa after entry. There is no live inventory RPC
on that path. Keep a positive result only across known, completed encounters.
ExtraEquip (18) is distinct from labyrinth relics (26), summon tickets and
alpha coins. Never infer an unchanged inventory from relic counters alone.
"""
from dataclasses import dataclass, field

from .. import ocr_texts
from .batch import BatchStopped, GameRunSession

# CN 202612111840 adds ten guild relics to the packaged 202611021739
# icon catalog. Only the exact names are needed for item-result classification.
_GUILD_RELICS = {
    '光耀慈乐之音': 40006, '苍蓝子夜': 40007, '伊丽莎白守护者': 40008,
    '高贵紫藤庐': 40009, '兵法二海一流': 40010, '为你低吟浅唱': 50006,
    '恶魔伪王国军之战栗': 50007, '橡实精魂': 50008, '利维坦召唤': 50009, '缚誓玫瑰': 50010,
}


def applies(strategy, kind):
    return (getattr(strategy, 'special_equipment_mode', 'off') == 'auto_equip'
            and kind in ('NORMAL', 'EX', 'BOSS')
            and kind in getattr(strategy, 'special_equipment_battles', ()))


@dataclass
class _NormalBattle:
    session: GameRunSession
    index: int
    last_seen: int
    paused: float
    candidate: tuple = ()
    equipped: tuple = ()
    won: bool = False
    shops: set = field(default_factory=set)


def _clear(batch):
    if getattr(batch, '_equipment_battle', None) is not None:
        batch._equipment_battle = None


def _paused(batch):
    return getattr(getattr(batch, 'stopped', None), 'paused_seconds', 0.)


def _session(batch, route):
    handle = getattr(batch, '_game_session', None)
    if (type(handle) is not GameRunSession or handle.route is not route
            or route.source != 'protocol' or handle.binding != batch.binding or handle.run_id != batch.run_id):
        return None
    # Includes the retained owner and the game's launch identity. A new run
    # must never inherit evidence from a previous session of the same account.
    return batch.game_session(route)


def _position(route, node):
    return next((i for i, current in enumerate(route.nodes) if current is node), None)


def formation(batch, route, node, kind, *, retry_number, fallback):
    """Start a fresh formation attempt, even if the plan later turns out identical."""
    previous = getattr(batch, '_equipment_battle', None)
    _clear(batch)
    if (getattr(batch, '_game_session', None) is None
            or not applies(getattr(batch.settings, 'strategy', None), kind)):
        return
    # One attempt may replan several times, but a defeat or a single-to-multi
    # fallback opens a new attempt on the *same* block, possibly the same team.
    batch._equipment_attempt = object()
    if (kind != 'NORMAL' or node.block_type != 2 or type(retry_number) is not int
            or retry_number != 0 or fallback is not False):
        return
    session = _session(batch, route)
    if session is None:
        return
    index = _position(route, node)
    if index is None:
        return
    current = _NormalBattle(session, index, index, _paused(batch))
    batch._equipment_battle = current
    if (previous is None or previous.session is not session or not previous.won
            or previous.paused != current.paused or previous.last_seen >= index):
        return
    # A route step is committed only after its page and successor were
    # accepted. Ticket and relic choices have their own typed result guards.
    # An event may branch into combat or a different reward, so don't infer
    # anything across it. Shops need their actual purchase and exit receipts.
    for i in range(previous.index + 1, index):
        block_type = route.nodes[i].block_type
        if block_type not in (1, 4, 6) and not (block_type == 7 and i in previous.shops):
            return
    current.candidate = previous.equipped


def _matching(batch, enter_id, block_id, kind):
    battle = getattr(batch, '_equipment_battle', None)
    if battle is None:
        return None
    route = battle.session.route
    if (kind != 'NORMAL' or route.enter_id != enter_id or route.nodes[battle.index].block_id != block_id
            or _session(batch, route) is not battle.session or _paused(batch) != battle.paused):
        _clear(batch)
        return None
    return battle


def can_reuse(batch, enter_id, block_id, kind, signature):
    """Called only after the live team and its equipment entry are stable."""
    battle = _matching(batch, enter_id, block_id, kind)
    if battle is None:
        return False
    candidate, battle.candidate = battle.candidate, ()
    return bool(candidate and candidate == signature)


def readback(batch, enter_id, block_id, kind, signature, result):
    battle = _matching(batch, enter_id, block_id, kind)
    if battle is None:
        return
    if result not in ('confirmed', 'unchanged', 'reused'):
        _clear(batch)
        return
    battle.equipped = signature


def _receipt(batch, route, node, value):
    return (type(value) is dict and value.get('verified') is True
            and value.get('binding') == batch.binding.payload()
            and type(value.get('frame')) is int and value['frame'] == batch.last_frame
            and value.get('enter_id') == route.enter_id and value.get('block_id') == node.block_id)


def battle_result(batch, route, node, result):
    battle = _matching(batch, route.enter_id, node.block_id, 'NORMAL')
    if battle is None:
        return
    if (route is not battle.session.route or node is not route.nodes[battle.index]
            or not battle.equipped or not _receipt(batch, route, node, result)
            or result.get('battle_finished') is not True or result.get('outcome') != 'won'
            or result.get('team') != list(battle.equipped)):
        _clear(batch)
        return
    battle.won = True


def _after_win(batch, route, node):
    battle = getattr(batch, '_equipment_battle', None)
    if battle is None:
        return None
    if not battle.won or _session(batch, route) is not battle.session:
        _clear(batch)
        return None
    index = _position(route, node)
    if index is None or index < battle.last_seen:
        _clear(batch)
        return None
    battle.last_seen = index
    return battle


def _known_item(name, relic_id=None):
    if type(name) is not str or not name:
        return False
    if name in _GUILD_RELICS:
        return relic_id is None or relic_id == _GUILD_RELICS[name]
    # CN 202612111840 labyrinth_summon_unit.name plus the client shop labels.
    # Do not use substring checks: unknown goods must trigger a fresh check.
    if relic_id is None and (name in (ocr_texts.text('labyrinth.item.alpha_coin'),
                                      ocr_texts.plain('labyrinth.item.battle_reward_imprint'),
                                      ocr_texts.plain('labyrinth.item.all_select_imprint'),
                                      ocr_texts.plain('labyrinth.item.all_random_imprint'),
                                      ocr_texts.plain('labyrinth.item.pure_imprint'),
                                      ocr_texts.plain('labyrinth.item.rabirista_imprint'))
            or ocr_texts.fullmatches('labyrinth.link.name', name)
            or ocr_texts.fullmatches('labyrinth.item.guild_imprint', name)
            or ocr_texts.fullmatches('labyrinth.item.class_imprint', name)):
        return True
    from .relic_recognition import load_catalog
    try:
        catalog = load_catalog()
    except BatchStopped:
        return False
    return any(fact.name == name and (relic_id is None or fact.id == relic_id) for fact in catalog.facts)


def item_reward(batch, route, node, actual):
    """An unidentified row, incomplete OCR, or new item revokes the candidate."""
    if _after_win(batch, route, node) is None:
        return
    items = actual.get('items') if type(actual) is dict else None
    if (type(items) is not list or not items or actual.get('status') != 'observed'
            or actual.get('same_frame') is not True or type(actual.get('native')) is not dict
            or actual['native'].get('native_ok') is not True):
        _clear(batch)
        return
    rows = [ocr_texts.plain('labyrinth.obtained_title')]
    for item in items:
        if (type(item) is not dict or type(item.get('quantity')) is not int or item['quantity'] <= 0
                or not _known_item(item.get('name'))):
            _clear(batch)
            return
        rows.append(f"{item['name']}×{item['quantity']}")
    if actual.get('signature') not in (rows, tuple(rows)):
        _clear(batch)


def shop_result(batch, route, node, result):
    battle = _after_win(batch, route, node)
    if battle is None:
        return
    if (node.block_type != 7 or not _receipt(batch, route, node, result) or result.get('page') != 'map'
            or type(result.get('purchases')) is not list):
        _clear(batch)
        return
    for purchase in result['purchases']:
        if (type(purchase) is not dict or purchase.get('verified') is not True
                or purchase.get('binding') != batch.binding.payload() or purchase.get('enter_id') != route.enter_id
                or type(purchase.get('item_id')) is not str
                or not purchase['item_id'].startswith(f'{route.enter_id}:{node.block_id}:')
                or purchase.get('inventory_added') is not True or purchase.get('currency') != 'run_coins'
                or not _known_item(purchase.get('name'), purchase.get('relic_id'))):
            _clear(batch)
            return
    battle.shops.add(battle.last_seen)
