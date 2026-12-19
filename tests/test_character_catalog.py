"""Character identity, packed portraits and unit ids: the shared base layer.

No labyrinth UI, native transport or business flow is involved here; those stay
in the labyrinth tests that consume this catalog.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pcr_maa.character import catalog
from pcr_maa.character.catalog import (BatchStopped, canonical_id, game_unit_id,
    load_character_pack, resolve_character_name)


def test_initialized_pack_icons_are_hashed_and_variants_retained():
    import json
    from pcr_maa.character.dataset import ICON_INDEX_FILE, pack_ready
    from pcr_maa.character.catalog import PACK
    assert pack_ready(PACK), 'character pack is not initialized; run scripts/init-character-data.py'
    entries,images,names=load_character_pack()
    indexed=json.loads((PACK/ICON_INDEX_FILE).read_text(encoding='utf-8'))['characterIcons']
    assert len(entries)==len(indexed)>0 and images.shape==(len(entries),128,128,3)
    assert len({e['unit_icon_id'] for e in entries})==len(entries)
    owners={}
    for row in indexed:owners.setdefault(row['sha256'],set()).add(row['ownerId'])
    assert all(len(ids)==1 for ids in owners.values())
    assert all(len(e['unit_icon_id'])==6 for e in entries)
    assert {e['variant'] for e in entries if e['character_id']=='1001'}>={'11','31','61'}
    assert '1807' in names and canonical_id('100101')=='100101'
    assert canonical_id('1183')==canonical_id('1184')=='1807'
    assert canonical_id('1075')!='1001'
    with pytest.raises(BatchStopped):canonical_id('1075x')


@pytest.mark.parametrize('failure', ['digest', 'size'])
def test_portrait_decode_keeps_order_and_never_caches_partial_pack(tmp_path, monkeypatch, failure):
    import hashlib
    import cv2
    import numpy as np

    monkeypatch.setattr(catalog, 'PACK', tmp_path)
    people, icons = [], []
    for index, key in enumerate(('1005', '1001', '1003', '1002', '1004')):
        people.append({'id': key, 'name': key})
        pixels = np.full((128, 128, 3), (7, 11, 20 + index), dtype=np.uint8)
        raw = cv2.imencode('.png', pixels)[1].tobytes()
        name = key + '.png'
        (tmp_path / name).write_bytes(raw)
        icons.append(dict(ownerId=key, variant='11', file=name, width=128, height=128,
                          sha256=hashlib.sha256(raw).hexdigest()))
    (tmp_path / catalog.CATALOG_FILE).write_text(
        json.dumps(dict(characters=people)), encoding='utf-8')
    catalog_path = tmp_path / catalog.ICON_INDEX_FILE
    bad = [*icons[:-1], dict(icons[-1], **({'sha256': '0' * 64} if failure == 'digest' else {'width': 1}))]
    catalog_path.write_text(json.dumps(dict(characterIcons=bad)), encoding='utf-8')
    load_character_pack.cache_clear()
    try:
        with pytest.raises(BatchStopped, match='character_resource_'):
            load_character_pack()
        assert load_character_pack.cache_info().currsize == 0
        catalog_path.write_text(json.dumps(dict(characterIcons=icons)), encoding='utf-8')
        entries, images, _ = load_character_pack()
        assert [row['character_id'] for row in entries] == [row['id'] for row in people]
        assert images.flags.c_contiguous
        assert images[:, 0, 0, :].tolist() == [[20 + i, 11, 7] for i in range(5)]
    finally:
        load_character_pack.cache_clear()


def test_full_names_do_not_collapse_seasonal_variants_or_unknown():
    assert resolve_character_name('可可萝')=='1059'
    assert resolve_character_name('ペコリーヌ（サマー）')=='1075'
    with pytest.raises(BatchStopped):resolve_character_name('未识别名称')
    with pytest.raises(BatchStopped):resolve_character_name('雪菲(夏日)额外文字')

def test_game_unit_id_collapses_paired_units_and_preserves_six_digit_unit_ids():
    assert game_unit_id('1184') == 180701
    assert game_unit_id('118401') == 118401
    with pytest.raises(BatchStopped):
        game_unit_id('11840')

def test_name_index_tracks_catalog_replacement_and_profile_names(tmp_path, monkeypatch):
    import os

    # PACK is patched where catalog reads it.
    monkeypatch.setattr(catalog, 'PACK', tmp_path)
    path = tmp_path / catalog.CATALOG_FILE
    people = [
        {'id': '1183', 'name': 'Pair A', 'aliases': ['Combined', 'Collides']},
        {'id': '1184', 'name': 'Pair B', 'aliases': ['Combined']},
        {'id': '1001', 'name': 'Form A', 'aliases': ['Collides']},
        {'id': '1000', 'name': 'Reserved'},
    ]
    path.write_text(json.dumps({'characters': people}), encoding='utf-8')
    reads = []
    original_read = Path.read_text

    def counted_read(self, *args, **kwargs):
        if self == path:
            reads.append(self)
        return original_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', counted_read)
    prof = SimpleNamespace(data={'displayName': 'Rating Name'})
    optimizer = SimpleNamespace(profiles={'1059': prof})
    lookup = lambda name: resolve_character_name(name, profiles=optimizer.profiles)
    assert lookup('Combined') == '1807'
    assert lookup('RatingName') == '1059'
    for invalid in ('Collides', 'Reserved', 'unknown'):
        with pytest.raises(BatchStopped, match='character_identity_unknown'):
            lookup(invalid)

    prof.data.update(personalScore=99, displayName='Form A')
    for invalid in ('RatingName', 'FormA'):
        with pytest.raises(BatchStopped, match='character_identity_unknown'):
            lookup(invalid)
    assert len(reads) == 1

    # Atomic replacement can preserve the archive's file size and timestamp.
    timestamp = path.stat().st_mtime_ns
    people[2]['name'] = 'Form B'
    replacement = tmp_path / 'replacement'
    replacement.write_text(json.dumps({'characters': people}), encoding='utf-8')
    os.utime(replacement, ns=(timestamp, timestamp))
    replacement.replace(path)
    assert lookup('FormA') == '1059'
    assert lookup('FormB') == '1001'
    assert len(reads) == 2
