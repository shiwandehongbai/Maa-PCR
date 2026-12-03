"""Character identity and the packed portrait catalog.

Identity here means only what the game itself calls a character: the canonical
role id, the game unit id, the display name and the aliases.  Portrait bytes and
their per-file digest live in the shared pack, so a caller can unwrap the pack
without knowing anything about scoring.

``BatchStopped`` is the one exception type.  The Labyrinth batch layer raises
``BatchStopped``, which subclasses this, so existing ``except BatchStopped``
sites keep catching identity failures raised from here.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import re
import unicodedata

import cv2
import numpy as np


PACK = Path(__file__).resolve().parents[3] / 'assets/labyrinth/character-pack'


class BatchStopped(RuntimeError):
    """A batch intent stopped.

    This class lives in the shared layer because character identity failures are
    raised from here, and the Labyrinth batch code catches one type.  Batch
    re-exports it so every existing ``except BatchStopped`` keeps working.
    """


def normalized_name(value):
    """Fold full-width brackets and whitespace for name comparison."""
    value = unicodedata.normalize('NFKC', value)
    return re.sub(r'\s+', '', value.replace('（', '(').replace('）', ')'))


def canonical_id(value):
    """Canonical role id, folding paired/triple artwork onto one identity.

    Seasonal ids stay distinct and a six-digit role id is never truncated.
    """
    if type(value) is not str or re.fullmatch(r'[0-9]{4,6}', value) is None:
        raise BatchStopped('character_identity_unknown')
    return {'1183': '1807', '1184': '1807', '1204': '1808', '1205': '1808', '1206': '1808',
            '1217': '1809', '1218': '1809', '1243': '1810', '1244': '1810',
            '1281': '1811', '1282': '1811'}.get(value, value)


def game_unit_id(role):
    """Convert a recognized labyrinth character ID to the game unit ID."""
    key = canonical_id(role)
    if len(key) == 4:
        return int(key) * 100 + 1
    if len(key) == 6:
        return int(key)
    raise BatchStopped('character_identity_unknown')


@dataclass(frozen=True)
class IconCandidate:
    character_id: str
    name: str
    variant: str
    confidence: float
    icon_owner_id: str
    unit_icon_id: str


@dataclass(frozen=True)
class IconMatch:
    character_id: str | None
    name: str | None
    variant: str | None
    confidence: float
    rival_confidence: float
    rival_margin: float
    trusted: bool
    candidates: tuple[IconCandidate, ...]
    unit_icon_id: str | None = None


@dataclass(frozen=True)
class IconMask:
    right: bool = False
    top_left: bool = False
    top_right: bool = False
    bottom_left: bool = False
    bottom_band: bool = False
    min_y: float = 0
    max_y: float = 1


def _index_character_names(pairs):
    index = {}
    for word, key in pairs:
        if type(word) is str:
            index.setdefault(normalized_name(word), set()).add(key)
    return index


@lru_cache(maxsize=1)
def _catalog_name_index(path, revision):
    # The file identity and timestamps in the cache key follow catalog replacement.
    catalog = json.loads(path.read_text(encoding='utf-8'))
    return _index_character_names(
        (word, person['id'])
        for person in catalog['characters']
        for word in (person.get('name'), person.get('officialName'), *person.get('aliases', []))
    )


@lru_cache(maxsize=1)
def _profile_name_index(names):
    return _index_character_names(names)


def resolve_character_name(value, *, optimizer=None):
    """Match exact names only. Different forms can share an ambiguous alias."""
    if type(value) is not str or not value.strip():
        raise BatchStopped('character_identity_unknown')
    name = normalized_name(value)
    path = PACK / 'characters.landosolroster.json'
    stat = path.stat()
    revision = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    catalog_ids = _catalog_name_index(path, revision).get(name, ())

    # Callers can supply editable profiles. Only the identity fields affect this index.
    if optimizer is None:
        from ..labyrinth.roles import load_optimizer
        optimizer = load_optimizer()
    profiles = optimizer.profiles
    names = tuple((person.data.get('displayName', ''), key) for key, person in profiles.items())
    profile_ids = _profile_name_index(names).get(name, ())
    keys = {canonical_id(key) for key in (*catalog_ids, *profile_ids)}
    if len(keys) != 1 or '1000' in keys:
        raise BatchStopped('character_identity_unknown')
    return next(iter(keys))


@lru_cache(maxsize=1)
def load_character_pack():
    """Every packed portrait, its catalog person and its decoded 128x128 image.

    Returns ``(entries, images, names)``: the entries carry identity plus the
    attribute the scoring catalog knows, ``images`` is one stacked RGB array and
    ``names`` maps a catalog person id to its raw record.
    """
    catalog = json.loads((PACK / 'characters.landosolroster.json').read_text(encoding='utf-8'))
    icons = json.loads((PACK / 'icons.json').read_text(encoding='utf-8'))
    names = {c['id']: c for c in catalog['characters']}

    from ..labyrinth.roles import load_optimizer
    profiles = load_optimizer().profiles

    entries = []
    images = []
    for icon in icons['characterIcons']:
        key = canonical_id(icon['ownerId'])
        p = PACK / icon['file']
        if icon['ownerId'] not in names:
            continue
        raw = p.read_bytes()
        if hashlib.sha256(raw).hexdigest() != icon['sha256']:
            raise BatchStopped('character_resource_changed')
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (icon['height'], icon['width']) or image.shape[:2] != (128, 128):
            raise BatchStopped('character_resource_unknown')
        person = names[icon['ownerId']]
        entries.append(dict(character_id=key, name=person.get('officialName') or person['name'],
            variant=icon['variant'], icon_owner_id=icon['ownerId'], unit_icon_id=icon['ownerId'] + icon['variant'],
            attribute=profiles[key].data.get('attribute') if key in profiles else None,
            aliases=tuple(dict.fromkeys([person['name'], person.get('officialName', ''), *person.get('aliases', [])]))))
        images.append(image[:, :, ::-1].copy())
    if not entries:
        raise BatchStopped('character_resource_unknown')
    return tuple(entries), np.stack(images), names
