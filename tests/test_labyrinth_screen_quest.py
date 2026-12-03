from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from types import SimpleNamespace as NS

import numpy as np
import pytest

from pcr_maa.labyrinth import screen_quest as quest
from pcr_maa.database.common_cn import DatabaseSnapshot


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / 'fixture.db'
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
          CREATE TABLE labyrinth_quest_data(quest_id INTEGER, quest_type INTEGER, wave_group_id INTEGER);
          CREATE TABLE labyrinth_wave_group_data(wave_group_id INTEGER, enemy_id_1 INTEGER,
              enemy_id_2 INTEGER, enemy_id_3 INTEGER, enemy_id_4 INTEGER, enemy_id_5 INTEGER);
          CREATE TABLE labyrinth_enemy_parameter(enemy_id INTEGER, name TEXT);
          INSERT INTO labyrinth_enemy_parameter VALUES (1,'幽灵领主'),(2,'好朋友X');
          INSERT INTO labyrinth_wave_group_data VALUES (101,1,0,0,0,0),(102,2,0,0,0,0),(103,1,2,0,0,0);
          INSERT INTO labyrinth_quest_data VALUES
              (770120101,2,101),(770120201,2,102),(770120301,2,102),
              (770220101,2,101),(770320101,2,103),(770320201,2,101),
              (770110101,1,101),(770330101,3,101);
        """)
    snapshot = DatabaseSnapshot(version='202611131613', sha256=sha256(path.read_bytes()).hexdigest())
    path.rename(tmp_path / ('master_cn.' + snapshot.sha256 + '.db'))
    (tmp_path / 'master_cn.metadata.json').write_text(
        json.dumps({'version': snapshot.version, 'sha256': snapshot.sha256}), encoding='utf-8')
    return tmp_path, snapshot


def test_single_enemy_index_scopes_region_and_kind_and_keeps_ambiguity(catalog):
    directory, snapshot = catalog
    assert quest._index(directory, snapshot) == {
        (1, '幽灵领主'): {770120101}, (1, '好朋友X'): {770120201, 770120301},
        (2, '幽灵领主'): {770220101},
    }
    assert quest._index(directory, DatabaseSnapshot(version='202610010000', sha256=snapshot.sha256)) == {}
    port = NS(_single_ex_quests=quest._index(directory, snapshot))
    assert quest.single_ex_guide(port, 1, 770120101).id == 'ghost_lord'
    assert quest.single_ex_guide(port, 1, 770120201) is None  # ambiguous name
    assert quest.single_ex_guide(port, 3, 770320201) is None  # also in a multi-enemy quest


def test_single_enemy_observation_uses_same_frame_and_exact_complete_name(catalog, monkeypatch):
    directory, snapshot = catalog
    image = np.zeros((720,1280,3), dtype=np.uint8)
    port = NS(master_directory=directory, tasker=NS(controller=NS(cached_image=image)))
    scene = NS(kind='ex_challenge', payload={'same_frame': True, 'frame_pixel_sha256': sha256(image.tobytes()).hexdigest()})
    calls = []

    def unreadable(*args):
        pytest.fail('unqualified challenge should not invoke OCR')

    with monkeypatch.context() as changes:
        changes.setattr(quest, '_read_name', unreadable)
        assert quest.observe_quest_id(port, NS(kind='boss_challenge'), 1) is None
        assert quest.observe_quest_id(port, scene, None) is None
        assert quest.observe_quest_id(port, scene, 1) is None  # No frozen database.
    del port._single_ex_quests
    token = quest.DATABASE_SNAPSHOT.set(snapshot)
    try:
        names = iter(['幽灵领主', '好朋友X', '幽灵'])
        def read(*args):
            calls.append(1)
            return next(names)
        monkeypatch.setattr(quest, '_read_name', read)
        assert quest.observe_quest_id(port, scene, 1) == 770120101
        assert quest.observe_quest_id(port, scene, 1) == 770120101
        assert len(calls) == 1
        # First pixel of the established SingleName ROI. The new image has to
        # match the scene classifier's frame before names may be read again.
        image[367,347,0] = 10
        assert quest.observe_quest_id(port, scene, 1) is None
        assert len(calls) == 1
        scene.payload['frame_pixel_sha256'] = sha256(image.tobytes()).hexdigest()
        assert quest.observe_quest_id(port, scene, 1) is None  # Two candidate quests.
        assert quest.observe_quest_id(port, scene, 2) is None  # Partial OCR name.
        assert len(calls) == 3
    finally:
        quest.DATABASE_SNAPSHOT.reset(token)
