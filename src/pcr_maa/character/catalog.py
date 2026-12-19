"""Character identity and the client-initialized portrait catalog.

Identity here means only what the game itself calls a character: the canonical
role id, the game unit id, the display name and the aliases.  Portrait bytes and
their per-file digest live in the pack initialized under ``assets/character-pack``
by :mod:`pcr_maa.character.dataset`, so a caller can unwrap the pack without
knowing anything about scoring or how the official data was fetched.

``BatchStopped`` is the one exception type and it is defined here: identity
failures originate in this layer.  ``labyrinth.batch`` re-exports the same class,
so the batch code's ``except BatchStopped`` and its importers keep working.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import os
import re
import unicodedata

import cv2
import numpy as np


from .dataset import CATALOG_FILE, ICON_INDEX_FILE, PACK_DIRECTORY

PACK = Path(__file__).resolve().parents[3] / PACK_DIRECTORY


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


def _file_revision(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _catalog_revision(pack):
    try:
        return _file_revision(pack / CATALOG_FILE)
    except OSError:
        raise BatchStopped('character_data_missing') from None


def _pack_revision(pack):
    try:
        return _file_revision(pack / CATALOG_FILE), _file_revision(pack / ICON_INDEX_FILE)
    except OSError:
        raise BatchStopped('character_data_missing') from None


@lru_cache(maxsize=1)
def _catalog_for_revision(pack, revision):
    """Parse one catalog revision; the revision is part of the cache key."""
    try:
        raw = json.loads((pack / CATALOG_FILE).read_text(encoding='utf-8'))
    except OSError:
        raise BatchStopped('character_data_missing') from None
    return tuple(dict(row) for row in raw['characters'])


def load_character_catalog():
    """Return the initialized catalog's character rows as a tuple.

    Callers that only need identity metadata use this instead of reading the
    runtime pack layout themselves.  The cached rows follow pack replacement by
    keying their cache on the active catalog file revision; callers treat the
    returned rows as read-only.
    """
    pack = PACK
    return _catalog_for_revision(pack, _catalog_revision(pack))


def resolve_character_name(value, *, profiles=None):
    """Match exact names only. Different forms can share an ambiguous alias.

    The catalog carries every name a player can read: the roster name, the
    official name and the aliases.  ``profiles`` optionally adds names from a
    caller's own catalog, for a caller whose saved configuration re-derived a
    display name that differs from the packed one.
    """
    if type(value) is not str or not value.strip():
        raise BatchStopped('character_identity_unknown')
    name = normalized_name(value)
    revision = _catalog_revision(PACK)
    path = PACK / CATALOG_FILE
    keys = set(_catalog_name_index(path, revision).get(name, ()))
    if profiles:
        names = tuple((person.data.get('displayName', ''), key) for key, person in profiles.items())
        keys.update(_profile_name_index(names).get(name, ()))
    keys = {canonical_id(key) for key in keys}
    if len(keys) != 1 or '1000' in keys:
        raise BatchStopped('character_identity_unknown')
    return next(iter(keys))


@lru_cache(maxsize=1)
def _load_character_pack(pack, catalog_revision, icon_revision):
    """Decode one catalog/icon-index revision into cached pack records."""
    rows = _catalog_for_revision(pack, catalog_revision)
    try:
        icons = json.loads((pack / ICON_INDEX_FILE).read_text(encoding='utf-8'))
    except OSError:
        raise BatchStopped('character_data_missing') from None
    names = {c['id']: c for c in rows}

    entries = []
    selected = []
    for icon in icons['characterIcons']:
        key = canonical_id(icon['ownerId'])
        if icon['ownerId'] not in names:
            continue
        selected.append(icon)
        person = names[icon['ownerId']]
        entries.append(dict(character_id=key, name=person.get('officialName') or person['name'],
            variant=icon['variant'], icon_owner_id=icon['ownerId'], unit_icon_id=icon['ownerId'] + icon['variant'],
            attribute=person.get('attribute'),
            aliases=tuple(dict.fromkeys([person['name'], person.get('officialName', ''), *person.get('aliases', [])]))))
    if not entries:
        raise BatchStopped('character_resource_unknown')

    # Decode into disjoint rows of one array. Publishing it only after every
    # digest and dimension passed keeps catalog order independent of thread order.
    images = np.empty((len(entries), 128, 128, 3), dtype=np.uint8)

    def decode(index):
        icon = selected[index]
        raw = (pack / icon['file']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != icon['sha256']:
            raise BatchStopped('character_resource_changed')
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (icon['height'], icon['width']) or image.shape[:2] != (128, 128):
            raise BatchStopped('character_resource_unknown')
        cv2.cvtColor(image, cv2.COLOR_BGR2RGB, dst=images[index])

    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1), thread_name_prefix='portrait') as pool:
        list(pool.map(decode, range(len(entries))))
    return tuple(entries), images, names


def load_character_pack():
    """Every packed portrait, its catalog person and its decoded 128x128 image.

    Returns ``(entries, images, names)``: the entries carry the identity and the
    elemental attribute the catalog records for that character, ``images`` is one
    stacked RGB array and ``names`` maps a catalog person id to its raw record.
    The cache key includes the catalog and icon-index revisions, so a pack
    replaced by the runtime updater is observed without a process restart.
    """
    pack = PACK
    catalog_revision, icon_revision = _pack_revision(pack)
    return _load_character_pack(pack, catalog_revision, icon_revision)


def _clear_character_caches():
    _catalog_for_revision.cache_clear()
    _load_character_pack.cache_clear()


# Keep the cache helpers callers already use for tests and diagnostics.
load_character_catalog.cache_clear = _clear_character_caches
load_character_pack.cache_clear = _clear_character_caches
load_character_pack.cache_info = _load_character_pack.cache_info
