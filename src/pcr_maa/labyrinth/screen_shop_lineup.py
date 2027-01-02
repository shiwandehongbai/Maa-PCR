"""Identify visible shop rewards without turning a partial shelf into a full lineup."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from .decision_component import component_directory
from .text_normalize import normalize_lineup_key


# game_catalog.json in the pinned Lanly component. Its 38 summon item IDs and
# names match the CN 202611131613 labyrinth_summon_unit table.
_CATALOG_HASH = 'd471f1dff68e722cfd817d786a3511686a274228a4841dd3117064ea23e9b472'
def _name_key(name):
    return normalize_lineup_key(name)


@lru_cache(maxsize=2)
def _ticket_ids(path, mtime_ns):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _CATALOG_HASH:
        return {}
    rows = json.loads(raw)['tables']['labyrinth_summon_unit']
    return {_name_key(row['name']): row['item_id'] for row in rows}


def reward_identity(item, *, repository=None):
    """Return (reward_type, reward_id) for a verified card on this frame."""
    if item.get('verified') is not True:
        return None
    if item.get('kind') == 'relic' and item.get('identity_source') == 'static_icon':
        relic_id = item.get('catalog_id')
        if type(relic_id) is int and relic_id > 0:
            return 26, relic_id
    if item.get('kind') != 'role_imprint' or not isinstance(item.get('name'), str):
        return None
    root = Path(__file__).resolve().parents[3] if repository is None else repository
    path = component_directory(root) / 'data/game_catalog.json'
    try:
        ids = _ticket_ids(path, path.stat().st_mtime_ns)
    except OSError:
        return None
    ticket_id = ids.get(_name_key(item['name']))
    return (25, ticket_id) if ticket_id is not None else None
