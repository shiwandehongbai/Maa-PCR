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


def test_all_original_icons_hashed_and_variants_retained():
    entries,images,names=load_character_pack()
    assert len(entries)==800 and images.shape==(800,128,128,3)
    assert len({e['unit_icon_id'] for e in entries})==800
    assert all(len(e['unit_icon_id'])==6 for e in entries)
    assert {e['variant'] for e in entries if e['character_id']=='1001'}>={'11','31','61'}
    assert '1807' in names and canonical_id('100101')=='100101'
    assert canonical_id('1183')==canonical_id('1184')=='1807'
    assert canonical_id('1075')!='1001'
    with pytest.raises(BatchStopped):canonical_id('1075x')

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
    path = tmp_path / 'characters.landosolroster.json'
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
