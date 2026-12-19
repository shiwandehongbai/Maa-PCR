"""Client-side character pack initialization from official data."""
import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from pcr_maa.character import catalog, dataset


def _official_database(path):
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT);
        CREATE TABLE unlock_unit_condition (unit_id INTEGER);
    ''')
    db.executemany('INSERT INTO unit_data VALUES (?, ?)', [
        (100101, '日和莉'), (100201, '优衣'), (100301, '怜'),
        (100401, '未奏希'), (100501, '茉莉'), (106001, '未解锁角色')])
    db.executemany('INSERT INTO unlock_unit_condition VALUES (?)',
                   [(100101,), (100201,), (100301,), (100401,), (100501,)])
    db.commit()
    db.close()


def _overrides(extra=True):
    return {
        'sha256': 'a' * 64,
        'characters': {
            '1001': {'aliases': ['日和', 'ヒヨリ'], 'attribute': 'FIRE'},
            '1002': {'attribute': 'WATER'},
        },
        'extraCharacters': {
            '1000': {'name': '未知角色', 'officialName': '', 'aliases': ['Unknown'],
                     'attribute': None, 'available': True},
        } if extra else {},
    }


def test_build_catalog_uses_official_units_and_curated_overrides(tmp_path):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    result = dataset.build_catalog(db, _overrides())
    assert result['schemaVersion'] == 2
    assert result['source']['databaseVersion'] == '202612111840'
    rows = {row['id']: row for row in result['characters']}
    assert list(rows) == ['1000', '1001', '1002', '1003', '1004', '1005']
    assert rows['1001'] == {
        'id': '1001', 'name': '日和莉', 'officialName': '日和莉',
        'aliases': ['日和莉', '日和', 'ヒヨリ'], 'attribute': 'FIRE', 'available': True}
    assert rows['1002']['aliases'] == ['优衣'] and rows['1002']['attribute'] == 'WATER'
    assert rows['1003']['attribute'] is None and rows['1003']['aliases'] == ['怜']
    assert rows['1000']['name'] == '未知角色' and rows['1000']['attribute'] is None
    # Units absent from unlock_unit_condition are never invented from unit_data.
    assert '1060' not in rows


def test_build_catalog_keeps_aliases_when_db_name_already_matches(tmp_path):
    db = tmp_path / '1.db'
    _official_database(db)
    result = dataset.build_catalog(db, {'sha256': 'b', 'characters': {}, 'extraCharacters': {}})
    assert [row['aliases'] for row in result['characters']][:2] == [['日和莉'], ['优衣']]


def test_build_catalog_rejects_missing_or_unreadable_database(tmp_path):
    with pytest.raises(dataset.CharacterDataError, match='character_data_database_missing'):
        dataset.build_catalog(tmp_path / 'missing.db', _overrides())
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'not sqlite')
    with pytest.raises(dataset.CharacterDataError, match='character_data_database_invalid'):
        dataset.build_catalog(bad, _overrides())
    empty = tmp_path / '202601010000.db'
    sqlite3.connect(empty).close()
    with pytest.raises(dataset.CharacterDataError, match='character_data_database_invalid'):
        dataset.build_catalog(empty, _overrides())


def test_overrides_file_is_valid_and_carries_curated_fields():
    data = dataset.load_overrides()
    assert len(data['sha256']) == 64
    assert '1001' in data['characters'] and data['characters']['1001']['attribute'] == 'FIRE'
    assert data['extraCharacters']['1000']['name'] == '未知角色'
    assert len(data['characters']) + len(data['extraCharacters']) >= 373


def test_overrides_validation_rejects_bad_rows(tmp_path, monkeypatch):
    path = tmp_path / 'overrides.json'
    monkeypatch.setattr(dataset, 'OVERRIDES_FILE', path)
    dataset.load_overrides.cache_clear()
    try:
        path.write_text('{"schemaVersion":2}', encoding='utf-8')
        with pytest.raises(dataset.CharacterDataError, match='character_data_overrides_invalid'):
            dataset.load_overrides()
        path.write_text(json.dumps({'schemaVersion': 1, 'characters': {
            '1001': {'attribute': 'ELEMENT'}}, 'extraCharacters': {}}), encoding='utf-8')
        with pytest.raises(dataset.CharacterDataError, match='character_data_overrides_invalid'):
            dataset.load_overrides()
    finally:
        dataset.load_overrides.cache_clear()


class _FakeService:
    def __init__(self, db_path, *, images=(), fail=(), version=202612111840):
        self.db_path = db_path
        self.images = set(images)
        self.fail = set(fail)
        self.db_version = version
        self.force_updates = []
        self.load_manifest = []
        self.closed = False

    async def latest_manifest_version(self):
        return int(self.db_version)

    async def ensure_database(self, version=None, *, force_update=False, load_manifest=True):
        self.force_updates.append(force_update)
        self.load_manifest.append(load_manifest)
        if version is not None:
            self.db_version = int(version)
            expected = Path(self.db_path).with_name(str(version) + '.db')
            if expected.is_file():
                self.db_path = expected
        return self.db_path

    async def get_unit_icon(self, unit_id, star=3):
        key = f'{unit_id}{star * 10 + 1}'
        if key in self.fail:
            raise RuntimeError('download failed')
        if key in self.images:
            return Image.new('RGBA', (128, 128), (unit_id % 256, star, 7, 255))
        return None

    async def close(self):
        self.closed = True


def _run(coro):
    return asyncio.run(coro)


def test_initialize_pack_writes_verified_pack_and_is_idempotent(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    images = {'100111', '100131', '100161', '100211'}
    service = _FakeService(db, images=images, fail={'100311'})
    events = []
    result = _run(dataset.initialize_pack(root, service=service,
                                         progress=lambda *row: events.append(row)))
    assert result['status'] == 'updated'
    assert result['databaseVersion'] == '202612111840'
    assert result['characters'] == 6 and result['icons'] == 4 and result['missingIcons'] == 14
    assert service.force_updates == [False] and service.load_manifest == [False]
    assert service.closed is False
    pack = root / 'assets/character-pack'
    assert dataset.pack_ready(pack)
    manifest = json.loads((pack / dataset.MANIFEST_FILE).read_text(encoding='utf-8'))
    assert manifest['icons'] == {'file': 'icons.json', 'sha256': manifest['icons']['sha256'],
                                 'count': 4, 'missing': 14}
    icons = json.loads((pack / 'icons.json').read_text(encoding='utf-8'))
    row = icons['characterIcons'][0]
    assert row['ownerId'] == '1001' and row['variant'] == '11'
    assert row['file'] == 'icons/characters/icon_unit_100111.png'
    assert hashlib.sha256((pack / row['file']).read_bytes()).hexdigest() == row['sha256']
    assert events[0] == ('start', 0, 1) and events[-1] == ('done', 1, 1)
    assert ('icons', 18, 18) in events

    # Reloading through the shared catalog layer reads the generated pack.
    monkeypatch.setattr(catalog, 'PACK', pack)
    catalog.load_character_pack.cache_clear()
    entries, pictures, names = catalog.load_character_pack()
    assert [entry['unit_icon_id'] for entry in entries] == ['100111', '100131', '100161', '100211']
    assert pictures.shape == (4, 128, 128, 3)
    assert catalog.resolve_character_name('日和') == '1001'
    assert catalog.resolve_character_name('日和莉') == '1001'

    again = _run(dataset.initialize_pack(root, service=service))
    assert again['status'] == 'up_to_date'
    assert dataset.pack_status(root) == {
        'initialized': True, 'path': str(pack), 'databaseVersion': '202612111840',
        'characters': 6, 'icons': 4}


def test_loaded_character_views_follow_runtime_pack_update_without_manual_cache_clear(tmp_path, monkeypatch):
    from pcr_maa.labyrinth import roles

    old_db = tmp_path / '202612111840.db'
    _official_database(old_db)
    new_db = tmp_path / '202612120000.db'
    _official_database(new_db)
    current = [_overrides()]
    current[0]['extraCharacters']['1999'] = {
        'name': '旧角色', 'officialName': '旧角色', 'aliases': [],
        'attribute': 'FIRE', 'available': True}
    monkeypatch.setattr(dataset, 'load_overrides', lambda: current[0])
    root = tmp_path / 'player'
    _run(dataset.initialize_pack(root, service=_FakeService(old_db, images={'100111'})))
    pack = root / 'assets/character-pack'
    monkeypatch.setattr(catalog, 'PACK', pack)
    saved_optimizers = tuple(roles._CONFIGURED_OPTIMIZERS.items())
    roles._CONFIGURED_OPTIMIZERS.clear()
    catalog.load_character_pack.cache_clear()
    roles.load_optimizer.cache_clear()
    try:
        old_entries, old_images, old_names = catalog.load_character_pack()
        old_people = {row['id']: row for row in catalog.load_character_catalog()}
        assert old_entries and old_images.shape[0] == len(old_entries)
        assert old_names['1999']['name'] == old_people['1999']['name'] == '旧角色'
        old_optimizer = roles.load_optimizer()
        old_configured = roles.configured_optimizer()
        assert old_optimizer.profiles['1999'].data['attribute'] == 'FIRE'
        assert old_configured.profiles['1999'].data['displayName'] == '旧角色'

        current[0] = _overrides()
        current[0]['extraCharacters']['1999'] = {
            'name': '新角色', 'officialName': '新角色', 'aliases': [],
            'attribute': 'WATER', 'available': True}
        result = _run(dataset.initialize_pack(
            root, service=_FakeService(new_db, images={'100111'}, version=202612120000), update=True))
        assert result['status'] == 'updated'

        # The normal read paths see the committed pack without cache clearing or restart.
        entries, images, names = catalog.load_character_pack()
        people = {row['id']: row for row in catalog.load_character_catalog()}
        assert entries and images.shape[0] == len(entries)
        assert names['1999']['name'] == people['1999']['name'] == '新角色'
        assert names['1999']['attribute'] == people['1999']['attribute'] == 'WATER'
        optimizer = roles.load_optimizer()
        configured = roles.configured_optimizer()
        assert optimizer.profiles['1999'].data['displayName'] == '新角色'
        assert optimizer.profiles['1999'].data['attribute'] == 'WATER'
        assert configured is not old_configured
        assert configured.profiles['1999'].data['displayName'] == '新角色'
        assert configured.profiles['1999'].data['attribute'] == 'WATER'
    finally:
        catalog.load_character_pack.cache_clear()
        roles.load_optimizer.cache_clear()
        roles._CONFIGURED_OPTIMIZERS.clear()
        roles._CONFIGURED_OPTIMIZERS.update(saved_optimizers)


def test_initialize_pack_rebuilds_when_database_or_overrides_change(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    current = _overrides()
    monkeypatch.setattr(dataset, 'load_overrides', lambda: current)
    root = tmp_path / 'player'
    service = _FakeService(db, images={'100111'})
    assert _run(dataset.initialize_pack(root, service=service))['status'] == 'updated'
    assert _run(dataset.initialize_pack(root, service=service))['status'] == 'up_to_date'
    changed = dict(current, sha256='b' * 64)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: changed)
    assert _run(dataset.initialize_pack(root, service=service))['status'] == 'updated'
    newer = tmp_path / '202612120000.db'
    _official_database(newer)
    service2 = _FakeService(newer, images={'100111'}, version=202612120000)
    result = _run(dataset.initialize_pack(root, service=service2, update=True))
    assert result['status'] == 'updated' and result['databaseVersion'] == '202612120000'
    assert service2.force_updates == [False] and service2.db_version == 202612120000


def test_initialize_pack_keeps_previous_pack_on_failures(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    good = _FakeService(db, images={'100111'})
    _run(dataset.initialize_pack(root, service=good))
    pack = root / 'assets/character-pack'
    before = {p.relative_to(pack): p.read_bytes() for p in pack.rglob('*') if p.is_file()}

    # A rebuild with no portrait at all fails before replacing the existing pack.
    empty = _FakeService(db, images=set())
    with pytest.raises(dataset.CharacterDataError, match='character_data_icons_unavailable'):
        _run(dataset.initialize_pack(root, service=empty, force=True))
    after = {p.relative_to(pack): p.read_bytes() for p in pack.rglob('*') if p.is_file()}
    assert after == before
    assert not [path for path in pack.parent.iterdir()
                if path.name.startswith(('.character-pack-', 'character-pack.old-'))]

    class Broken(_FakeService):
        async def ensure_database(self, *, force_update=False, load_manifest=True):
            raise RuntimeError('offline')

    with pytest.raises(dataset.CharacterDataError, match='character_data_download_failed'):
        _run(dataset.initialize_pack(root, service=Broken(db)))


def test_catalog_reports_missing_pack_without_guessing(tmp_path, monkeypatch):
    from pcr_maa.labyrinth import roles

    monkeypatch.setattr(catalog, 'PACK', tmp_path)
    catalog.load_character_pack.cache_clear()
    roles.load_optimizer.cache_clear()
    with pytest.raises(catalog.BatchStopped, match='character_data_missing'):
        catalog.resolve_character_name('日和')
    with pytest.raises(catalog.BatchStopped, match='character_data_missing'):
        catalog.load_character_catalog()
    with pytest.raises(catalog.BatchStopped, match='character_data_missing'):
        catalog.load_character_pack()
    try:
        assert roles.load_optimizer().profiles
    finally:
        roles.load_optimizer.cache_clear()
    assert dataset.pack_status(tmp_path)['initialized'] is False
    with pytest.raises(dataset.CharacterDataError, match='character_data_missing'):
        dataset.require_pack(tmp_path.parent)
    catalog.load_character_pack.cache_clear()


def test_pack_ready_detects_missing_or_corrupt_icon_and_rebuilds(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    service = _FakeService(db, images={'100111'})
    _run(dataset.initialize_pack(root, service=service))
    pack = root / 'assets/character-pack'
    icon = pack / 'icons/characters/icon_unit_100111.png'

    icon.unlink()
    assert not dataset.pack_ready(pack)
    assert _run(dataset.initialize_pack(root, service=service, update=True))['status'] == 'updated'
    assert dataset.pack_ready(pack)

    icon.write_bytes(b'corrupted')
    assert not dataset.pack_ready(pack)
    assert _run(dataset.initialize_pack(root, service=service, update=True))['status'] == 'updated'
    assert dataset.pack_ready(pack)


def test_initialize_pack_deduplicates_cross_character_icons(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())

    class Duplicate(_FakeService):
        async def get_unit_icon(self, unit_id, star=3):
            return Image.new('RGBA', (128, 128), (star, 7, 9, 255))

    result = _run(dataset.initialize_pack(tmp_path / 'player', service=Duplicate(db)))
    pack = tmp_path / 'player' / 'assets/character-pack'
    icons = json.loads((pack / dataset.ICON_INDEX_FILE).read_text(encoding='utf-8'))
    rows = icons['characterIcons']
    assert [row['ownerId'] for row in rows] == ['1000', '1000', '1000']
    assert len({row['sha256'] for row in rows}) == 3
    assert len(list((pack / dataset.ICONS_DIRECTORY).glob('*.png'))) == 3
    assert result['icons'] == 3 and result['missingIcons'] == 15


def test_initialize_pack_expires_cached_icons_on_version_change(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    first = _FakeService(db, images={'100111'})
    _run(dataset.initialize_pack(root, service=first))

    cache = tmp_path / 'pcr-cache' / 'image'
    cache.mkdir(parents=True)
    stale = cache / 'unit_icon_unit_100111.png'
    stale.write_bytes(b'stale')
    images = type('Images', (), {'path': cache})()

    newer = tmp_path / '202612120000.db'
    _official_database(newer)

    class Cached(_FakeService):
        async def get_unit_icon(self, unit_id, star=3):
            return Image.new('RGBA', (128, 128), (unit_id % 256, star, 7, 255))

    second = Cached(newer, version=202612120000)
    second.images = images
    result = _run(dataset.initialize_pack(root, service=second, update=True))
    assert result['status'] == 'updated'
    assert not stale.exists()


def test_first_initialization_reuses_cached_icons(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    cache = tmp_path / 'pcr-cache' / 'image'
    cache.mkdir(parents=True)
    cached = cache / 'unit_icon_unit_100111.png'
    cached.write_bytes(b'cached portrait')

    class Cached(_FakeService):
        async def get_unit_icon(self, unit_id, star=3):
            return Image.new('RGBA', (128, 128), (unit_id % 256, star, 7, 255))

    service = Cached(db, images={'100111'})
    service.images = type('Images', (), {'path': cache})()
    result = _run(dataset.initialize_pack(root, service=service))
    assert result['status'] == 'updated'
    assert cached.read_bytes() == b'cached portrait'


def test_recover_pack_restores_backup_and_removes_stale_candidates(tmp_path):
    assets = tmp_path / 'assets'
    assets.mkdir()
    target = assets / 'character-pack'
    backup = assets / 'character-pack.old-123'
    backup.mkdir()
    (backup / 'manifest.json').write_text('{}', encoding='utf-8')
    stale = assets / '.character-pack-dead'
    stale.mkdir()
    (stale / 'partial').write_text('partial', encoding='utf-8')

    dataset._recover_pack(target)
    assert (target / 'manifest.json').is_file()
    assert not backup.exists() and not stale.exists()


def test_initialize_pack_reports_busy_lock(tmp_path, monkeypatch):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    monkeypatch.setattr(dataset, 'LOCK_RETRIES', 1)
    monkeypatch.setattr(dataset, '_try_lock',
                        lambda stream: (_ for _ in ()).throw(OSError('busy')))
    with pytest.raises(dataset.CharacterDataError, match='character_data_busy'):
        _run(dataset.initialize_pack(tmp_path / 'player', service=_FakeService(db)))


@pytest.mark.parametrize('failure', ['timeout', 'unavailable', 'wrong_size'])
def test_partial_update_keeps_working_portraits_and_retries(tmp_path, monkeypatch, failure):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    images = {'100111', '100131', '100211'}
    _run(dataset.initialize_pack(root, service=_FakeService(db, images=images)))
    pack = dataset.pack_dir(root)
    before = {f.relative_to(pack): f.read_bytes() for f in pack.rglob('*') if f.is_file()}

    class Interrupted(_FakeService):
        async def get_unit_icon(self, unit_id, star=3):
            if unit_id == 1002 and star == 1:
                if failure == 'timeout':
                    raise TimeoutError()
                if failure == 'wrong_size':
                    return Image.new('RGBA', (64, 64))
                return None
            return await super().get_unit_icon(unit_id, star)

    version = 202612120000
    broken = Interrupted(db, images=images, version=version)
    with pytest.raises(dataset.CharacterDataError, match='character_data_icons_unavailable'):
        _run(dataset.initialize_pack(root, service=broken, update=True))
    assert dataset.pack_ready(pack)
    assert before == {f.relative_to(pack): f.read_bytes() for f in pack.rglob('*') if f.is_file()}
    recovered = _FakeService(db, images=images, version=version)
    result = _run(dataset.initialize_pack(root, service=recovered, update=True))
    assert result['status'] == 'updated' and result['icons'] == 3
    assert dataset.pack_status(root)['databaseVersion'] == str(version)
    assert _run(dataset.initialize_pack(root, service=recovered, update=True))['status'] == 'up_to_date'


@pytest.mark.parametrize('existing', [False, True])
def test_update_requires_listed_icons_but_not_unpublished_stars(tmp_path, monkeypatch, existing):
    db = tmp_path / '202612111840.db'
    _official_database(db)
    monkeypatch.setattr(dataset, 'load_overrides', lambda: _overrides())
    root = tmp_path / 'player'
    if existing:
        previous = _FakeService(db, images={'100111', '100211', '100311'})
        _run(dataset.initialize_pack(root, service=previous))
    before = dataset.pack_status(root)
    service = _FakeService(db, images={'100111'}, version=202612120000)
    service.assets = type('Assets', (), {'registries': {
        'a/unit_icon_unit_100111.unity3d': ('one', 'Android'),
        'a/unit_icon_unit_100211.unity3d': ('two', 'Android'),
    }})()
    with pytest.raises(dataset.CharacterDataError, match='100211'):
        _run(dataset.initialize_pack(root, service=service, update=True))
    assert dataset.pack_status(root) == before
    service.images.add('100211')
    result = _run(dataset.initialize_pack(root, service=service, update=True))
    assert result['status'] == 'updated' and result['icons'] == 2
    assert _run(dataset.initialize_pack(root, service=service, update=True))['status'] == 'up_to_date'
