"""Runtime character pack initialized on the client from official CN data.

The character catalog, icon manifest and portrait PNGs are no longer shipped
with a release.  ``initialize_pack`` uses the ``pcr-data`` release wheel pinned
in ``requirements-runtime.lock`` (declared in ``pyproject.toml``) to fetch the
official CN master database and
the ``unit_icon_unit_*`` bundles, derives the catalog from ``unit_data``
joined with ``unlock_unit_condition``, overlays the curated fields the master
lacks (aliases, element attribute and identities absent from the current
unlock table) and writes one verified pack under ``assets/character-pack``.

Layout of the generated pack::

    assets/character-pack/
        manifest.json                 # database version, file digests, counts
        characters.json               # id, name, officialName, aliases, attribute
        icons.json                    # ownerId, variant, file, size, sha256
        icons/characters/icon_unit_<id>.png

``catalog.PACK`` resolves to this directory; nothing outside this module and
the character package needs to know where the pack came from.
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACK_DIRECTORY = Path('assets') / 'character-pack'
CATALOG_FILE = 'characters.json'
ICON_INDEX_FILE = 'icons.json'
MANIFEST_FILE = 'manifest.json'
ICONS_DIRECTORY = 'icons/characters'
OVERRIDES_FILE = Path(__file__).with_name('overrides.json')
ATTRIBUTES = ('FIRE', 'WATER', 'WIND', 'LIGHT', 'DARK')
STARS = ((1, '11'), (3, '31'), (6, '61'))
ICON_SIZE = (128, 128)
ICON_CONCURRENCY = 6
LOCK_RETRIES = 120
LOCK_INTERVAL = 0.5

_CHARACTER_ID = re.compile(r'[0-9]{4,6}')


class CharacterDataError(RuntimeError):
    """A character data initialization failure with a stable reason code."""

    def __init__(self, reason, detail=''):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail

    def __str__(self):
        return self.reason + (': ' + self.detail if self.detail else '')


def pack_dir(root=None):
    """The writable pack directory under a checkout or installed player root."""
    base = Path(root).resolve() if root is not None else ROOT
    return base / PACK_DIRECTORY


def _remove_path(path):
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink()
    except OSError:
        pass


def _recover_pack(target):
    """Restore a pack left behind between the rename and commit steps."""
    parent = target.parent
    if not parent.is_dir():
        return
    backups = []
    for path in parent.glob(target.name + '.old-*'):
        try:
            backups.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    backups.sort()
    if not target.exists() and backups:
        _, restore = backups.pop()
        try:
            os.replace(restore, target)
        except OSError:
            backups.append((0, restore))
    if target.exists():
        for _, path in backups:
            _remove_path(path)
    for path in parent.glob('.character-pack-*'):
        _remove_path(path)


def _try_lock(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream):
    try:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@asynccontextmanager
async def _character_pack_lock(target):
    lock = target.parent.parent / '.runtime' / 'character-pack.lock'
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        stream = lock.open('a+b')
    except OSError as error:
        raise CharacterDataError('character_data_lock_failed', str(error)) from error
    locked = False
    try:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        for attempt in range(LOCK_RETRIES):
            try:
                _try_lock(stream)
                locked = True
                break
            except OSError:
                if attempt + 1 == LOCK_RETRIES:
                    raise CharacterDataError('character_data_busy', str(lock))
                await asyncio.sleep(LOCK_INTERVAL)
        yield
    finally:
        if locked:
            _unlock(stream)
        stream.close()


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _clean_aliases(value, path):
    if type(value) is not list or any(type(word) is not str or not word.strip() for word in value):
        raise CharacterDataError('character_data_overrides_invalid', path)
    result = []
    for word in value:
        if word not in result:
            result.append(word)
    return result


@lru_cache(maxsize=1)
def load_overrides():
    """Curated fields the official master does not carry, pinned in source."""
    try:
        raw = OVERRIDES_FILE.read_bytes()
        data = json.loads(raw.decode('utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise CharacterDataError('character_data_overrides_invalid', str(error)) from error
    if (type(data) is not dict or data.get('schemaVersion') != 1
            or type(data.get('characters')) is not dict or type(data.get('extraCharacters')) is not dict):
        raise CharacterDataError('character_data_overrides_invalid', 'schema')
    characters = {}
    for key, row in data['characters'].items():
        if _CHARACTER_ID.fullmatch(key) is None or type(row) is not dict:
            raise CharacterDataError('character_data_overrides_invalid', key)
        item = {}
        if 'aliases' in row:
            item['aliases'] = _clean_aliases(row['aliases'], key)
        if 'attribute' in row:
            if row['attribute'] is not None and row['attribute'] not in ATTRIBUTES:
                raise CharacterDataError('character_data_overrides_invalid', key)
            item['attribute'] = row['attribute']
        if set(row) - {'aliases', 'attribute'}:
            raise CharacterDataError('character_data_overrides_invalid', key)
        characters[key] = item
    extra = {}
    for key, row in data['extraCharacters'].items():
        if _CHARACTER_ID.fullmatch(key) is None or type(row) is not dict:
            raise CharacterDataError('character_data_overrides_invalid', key)
        if set(row) != {'name', 'officialName', 'aliases', 'attribute', 'available'}:
            raise CharacterDataError('character_data_overrides_invalid', key)
        if (type(row['name']) is not str or not row['name'].strip()
                or type(row['officialName']) is not str or type(row['available']) is not bool
                or (row['attribute'] is not None and row['attribute'] not in ATTRIBUTES)):
            raise CharacterDataError('character_data_overrides_invalid', key)
        extra[key] = dict(row, aliases=_clean_aliases(row['aliases'], key))
    return {'sha256': _sha256_bytes(raw), 'characters': characters, 'extraCharacters': extra}


def build_catalog(db_path, overrides=None):
    """Derive the character catalog from the readable official CN master.

    Playable identities come from ``unit_data`` joined with
    ``unlock_unit_condition``.  Aliases and the element attribute come from the
    curated overrides; identities missing from the current unlock table are
    appended from ``extraCharacters`` so saved configurations keep resolving.
    """
    overrides = load_overrides() if overrides is None else overrides
    path = Path(db_path)
    if not path.is_file():
        raise CharacterDataError('character_data_database_missing', str(path))
    try:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    except sqlite3.Error as error:
        raise CharacterDataError('character_data_database_invalid', str(error)) from error
    try:
        rows = db.execute(
            'SELECT DISTINCT u.unit_id, u.unit_name FROM unit_data AS u '
            'JOIN unlock_unit_condition AS c ON c.unit_id = u.unit_id '
            'WHERE u.unit_id % 100 = 1 ORDER BY u.unit_id').fetchall()
        version = path.stem if path.stem.isdecimal() else None
    except sqlite3.Error as error:
        raise CharacterDataError('character_data_database_invalid', str(error)) from error
    finally:
        db.close()
    if not rows:
        raise CharacterDataError('character_data_database_invalid', 'no unlockable units')
    characters = []
    seen = set()
    for unit_id, unit_name in rows:
        if type(unit_id) is not int or type(unit_name) is not str or not unit_name.strip():
            continue
        key = str(unit_id // 100)
        if key in seen:
            continue
        seen.add(key)
        override = overrides['characters'].get(key, {})
        aliases = []
        for word in (unit_name, *override.get('aliases', ())):
            if type(word) is str and word.strip() and word not in aliases:
                aliases.append(word)
        characters.append({
            'id': key, 'name': unit_name, 'officialName': unit_name,
            'aliases': aliases, 'attribute': override.get('attribute'), 'available': True})
    for key, row in overrides['extraCharacters'].items():
        if key in seen:
            continue
        seen.add(key)
        aliases = []
        for word in (row['name'], row['officialName'], *row['aliases']):
            if word.strip() and word not in aliases:
                aliases.append(word)
        characters.append({
            'id': key, 'name': row['name'], 'officialName': row['officialName'],
            'aliases': aliases, 'attribute': row['attribute'], 'available': row['available']})
    characters.sort(key=lambda row: int(row['id']))
    return {
        'schemaVersion': 2,
        'source': {
            'catalog': 'official CN master unit_data + unlock_unit_condition',
            'databaseVersion': version or '',
            'overrides': 'pcr_maa.character.overrides.json',
        },
        'characters': characters,
    }


def _expire_cached_unit_icons(service, characters):
    """Drop cached 1/3/6-star portraits when the database version changes.

    pcr-data caches images by unit id only, so a version bump would otherwise
    keep returning the previous artwork for every existing character.
    """
    images = getattr(service, 'images', None)
    if images is None:
        return
    try:
        directory = Path(images.path)
    except (AttributeError, OSError, TypeError):
        return
    for character in characters:
        owner = character['id']
        for _, variant in STARS:
            try:
                (directory / f'unit_icon_unit_{owner}{variant}.png').unlink()
            except OSError:
                pass


def _deduplicate_icons(entries, missing, target):
    """Keep one deterministic owner when several characters share artwork.

    The official client can publish the same image for two unit ids (for
    example 1057/1701 six-star).  Global portrait matching treats a tie as
    unknown, so the lower unit id keeps the shared artwork and the other
    character is recorded as a missing variant.
    """
    entries.sort(key=lambda row: (int(row['ownerId']), row['variant']))
    owners = {}
    for row in entries:
        owners.setdefault(row['sha256'], set()).add(row['ownerId'])
    keep = {digest: min(ids, key=int) for digest, ids in owners.items()}
    kept = []
    for row in entries:
        if row['ownerId'] != keep[row['sha256']]:
            missing.append((row['ownerId'] + row['variant'],
                            'duplicate:' + keep[row['sha256']]))
            try:
                (target / row['file']).unlink()
            except OSError:
                pass
        else:
            kept.append(row)
    return kept


async def _collect_icons(service, characters, target, *, progress=None, cancelled=None):
    """Fetch every 1/3/6-star portrait and write the icon index for the pack."""
    icons_dir = target / ICONS_DIRECTORY
    icons_dir.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(ICON_CONCURRENCY)
    entries = []
    missing = []
    total = len(characters) * len(STARS)
    done = 0

    def stopped():
        return cancelled is not None and cancelled()

    async def fetch(character, star, variant):
        nonlocal done
        async with semaphore:
            if stopped():
                raise CharacterDataError('character_data_cancelled')
            owner = character['id']
            icon_id = owner + variant
            image = None
            try:
                image = await service.get_unit_icon(int(owner), star)
                if image is not None and tuple(image.size) != ICON_SIZE:
                    missing.append((icon_id, 'size ' + str(tuple(image.size))))
                    image = None
                elif image is None:
                    missing.append((icon_id, 'unavailable'))
            except Exception as error:  # pcr-data single-icon failures never abort the batch
                missing.append((icon_id, type(error).__name__))
                image = None
            if image is not None:
                name = 'icon_unit_' + icon_id + '.png'
                path = icons_dir / name
                image.save(path, format='PNG')
                width, height = ICON_SIZE
                file = (ICONS_DIRECTORY + '/' + name)
                entries.append(dict(ownerId=owner, variant=variant, file=file, format='png',
                                    width=width, height=height, sha256=_sha256_file(path)))
            done += 1
            if progress is not None:
                progress('icons', done, total)

    await asyncio.gather(*(fetch(character, star, variant)
                           for character in characters for star, variant in STARS))
    if stopped():
        raise CharacterDataError('character_data_cancelled')
    entries = _deduplicate_icons(entries, missing, target)
    missing.sort(key=lambda row: row[0])
    return entries, missing


def _write_json(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    path.write_bytes(data)
    return _sha256_bytes(data)


def _commit_directory(candidate, target):
    """Replace ``target`` with the complete ``candidate`` directory."""
    backup = None
    if target.exists():
        backup = target.with_name(target.name + '.old-' + str(os.getpid()))
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        os.replace(target, backup)
    try:
        os.replace(candidate, target)
    except OSError:
        if backup is not None and backup.exists() and not target.exists():
            os.replace(backup, target)
        raise
    try:
        os.chmod(target, 0o755)
    except OSError:
        pass
    if backup is not None:
        # The committed pack is already live; a locked old directory on Windows
        # must not turn a successful update into a failure.
        try:
            shutil.rmtree(backup)
        except OSError:
            pass


async def _initialize_locked(target, service, *, update, force, overrides, progress, cancelled):
    _recover_pack(target)
    previous_version = _manifest_version(target)
    if update:
        try:
            version = str(int(await service.latest_manifest_version()))
        except Exception as error:
            raise CharacterDataError('character_data_download_failed', str(error)) from error
        if not force and _current(target, version, overrides['sha256']):
            if progress is not None:
                progress('done', 1, 1)
            return dict(status='up_to_date', path=str(target), databaseVersion=version)
        if progress is not None:
            progress('start', 0, 1)
        try:
            db_path = await service.ensure_database(version=int(version), load_manifest=False)
        except Exception as error:
            raise CharacterDataError('character_data_download_failed', str(error)) from error
    else:
        try:
            db_path = await service.ensure_database(force_update=False, load_manifest=False)
        except Exception as error:
            raise CharacterDataError('character_data_download_failed', str(error)) from error
        version = str(getattr(service, 'db_version', None) or Path(db_path).stem)
        if not force and _current(target, version, overrides['sha256']):
            if progress is not None:
                progress('done', 1, 1)
            return dict(status='up_to_date', path=str(target), databaseVersion=version)
        if progress is not None:
            progress('start', 0, 1)
    catalog = build_catalog(db_path, overrides)
    catalog['source']['databaseVersion'] = version
    if previous_version is not None and previous_version != version:
        _expire_cached_unit_icons(service, catalog['characters'])
    target.parent.mkdir(parents=True, exist_ok=True)
    candidate = Path(tempfile.mkdtemp(prefix='.character-pack-', dir=target.parent))
    try:
        catalog_sha = _write_json(candidate / CATALOG_FILE, catalog)
        icon_entries, missing = await _collect_icons(service, catalog['characters'], candidate,
                                                     progress=progress, cancelled=cancelled)
        if not icon_entries:
            raise CharacterDataError('character_data_icons_unavailable')
        # pcr-data returns None both for unpublished variants and failed
        # downloads. get_unit_icon has already loaded this version's registry.
        registry = getattr(getattr(service, 'assets', None), 'registries', None)
        unavailable = {key for key, reason in missing if not reason.startswith('duplicate:')}
        if registry:
            lost = {key for key in unavailable if f'a/unit_icon_unit_{key}.unity3d' in registry}
        elif unavailable and pack_ready(target):
            # For providers without a manifest, retain previously verified coverage.
            previous = _load_json(target / ICON_INDEX_FILE)['characterIcons']
            lost = {row['ownerId'] + row['variant'] for row in previous} & unavailable
        else:
            lost = set()
        if lost:
            raise CharacterDataError('character_data_icons_unavailable',
                                     'missing portraits: ' + ','.join(sorted(lost)))
        icons = {
            'schemaVersion': 1,
            'source': {
                'icons': 'official CN client unit_icon_unit_* bundles via pcr-data',
                'databaseVersion': version,
            },
            'coverage': {
                'catalogCharacters': len(catalog['characters']),
                'iconFiles': len(icon_entries),
                'missingIcons': len(missing),
            },
            'characterIcons': icon_entries,
        }
        icons_sha = _write_json(candidate / ICON_INDEX_FILE, icons)
        manifest = {
            'schemaVersion': 1,
            'databaseVersion': version,
            'overridesSha256': overrides['sha256'],
            'catalog': {'file': CATALOG_FILE, 'sha256': catalog_sha,
                        'characters': len(catalog['characters'])},
            'icons': {'file': ICON_INDEX_FILE, 'sha256': icons_sha,
                      'count': len(icon_entries), 'missing': len(missing)},
        }
        _write_json(candidate / MANIFEST_FILE, manifest)
        _commit_directory(candidate, target)
    except BaseException:
        shutil.rmtree(candidate, ignore_errors=True)
        raise
    if progress is not None:
        progress('done', 1, 1)
    return dict(status='updated', path=str(target), databaseVersion=version,
                characters=len(catalog['characters']), icons=len(icon_entries),
                missingIcons=len(missing))


async def initialize_pack(root=None, *, data_dir=None, update=False, force=False,
                          service=None, progress=None, cancelled=None):
    """Ensure a verified pack exists; download official data when it does not.

    ``service`` lets tests inject a pcr-data compatible ``DataService``.
    Returns a summary dict with ``status``: ``up_to_date`` or ``updated``.
    """
    target = pack_dir(root)
    overrides = load_overrides()
    own_service = service is None
    if own_service:
        try:
            from pcr_data import DataService, DataSettings
        except ImportError as error:
            raise CharacterDataError('character_data_dependency_missing', str(error)) from error
        try:
            service = DataService(DataSettings.load(data_dir))
        except Exception as error:
            raise CharacterDataError('character_data_download_failed', str(error)) from error
    try:
        async with _character_pack_lock(target):
            return await _initialize_locked(target, service, update=update, force=force,
                                            overrides=overrides, progress=progress,
                                            cancelled=cancelled)
    finally:
        if own_service:
            try:
                await service.close()
            except Exception:
                pass


def initialize_pack_sync(root=None, **kwargs):
    """Blocking wrapper for callers without a running event loop."""
    return asyncio.run(initialize_pack(root, **kwargs))


def _load_json(path):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return None


def _manifest_version(pack):
    manifest = _load_json(Path(pack) / MANIFEST_FILE)
    if type(manifest) is not dict:
        return None
    version = manifest.get('databaseVersion')
    return version if type(version) is str and version else None


def _current(pack, version, overrides_sha256):
    if not pack_ready(pack):
        return False
    manifest = _load_json(pack / MANIFEST_FILE)
    return (type(manifest) is dict and manifest.get('databaseVersion') == version
            and manifest.get('overridesSha256') == overrides_sha256)


def pack_ready(pack=None):
    """Whether a complete, digest-matching pack exists in ``pack``."""
    pack = Path(pack) if pack is not None else pack_dir()
    manifest = _load_json(pack / MANIFEST_FILE)
    if type(manifest) is not dict or manifest.get('schemaVersion') != 1:
        return False
    catalog = manifest.get('catalog')
    icons = manifest.get('icons')
    if type(catalog) is not dict or type(icons) is not dict:
        return False
    for section, default in ((catalog, CATALOG_FILE), (icons, ICON_INDEX_FILE)):
        name = section.get('file', default)
        if type(name) is not str or Path(name).name != name:
            return False
        path = pack / name
        try:
            if not path.is_file() or _sha256_file(path) != section.get('sha256'):
                return False
        except OSError:
            return False
    icon_index = _load_json(pack / icons.get('file', ICON_INDEX_FILE))
    if (type(icon_index) is not dict or icon_index.get('schemaVersion') != 1
            or type(icon_index.get('characterIcons')) is not list):
        return False
    rows = icon_index['characterIcons']
    if not rows or not (pack / ICONS_DIRECTORY).is_dir():
        return False
    for row in rows:
        if type(row) is not dict:
            return False
        name = row.get('file')
        if type(name) is not str:
            return False
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            return False
        path = pack / relative
        try:
            if not path.is_file() or _sha256_file(path) != row.get('sha256'):
                return False
        except OSError:
            return False
    return True


def pack_status(root=None):
    """Read-only status for diagnostics and scripts; never touches the network."""
    pack = pack_dir(root)
    manifest = _load_json(pack / MANIFEST_FILE) if pack.is_dir() else None
    ready = pack_ready(pack)
    result = {'initialized': ready, 'path': str(pack)}
    if ready and type(manifest) is dict:
        result.update(databaseVersion=manifest.get('databaseVersion'),
                      characters=(manifest.get('catalog') or {}).get('characters'),
                      icons=(manifest.get('icons') or {}).get('count'))
    return result


def require_pack(root=None):
    """Return the pack directory or raise ``character_data_missing``."""
    pack = pack_dir(root)
    if not pack_ready(pack):
        raise CharacterDataError('character_data_missing', str(pack))
    return pack
