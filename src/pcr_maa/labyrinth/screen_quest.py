"""Resolve a visible single-enemy EX challenge against the run's verified CN master."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import unicodedata

from ..database.common_cn import DATABASE_SNAPSHOT, _json


_EX_ENEMIES = """
    SELECT q.quest_id, e.name,
           w.enemy_id_1 > 0 AND w.enemy_id_2 = 0 AND w.enemy_id_3 = 0
           AND w.enemy_id_4 = 0 AND w.enemy_id_5 = 0 AS single
    FROM labyrinth_quest_data AS q
    JOIN labyrinth_wave_group_data AS w ON q.wave_group_id = w.wave_group_id
    JOIN labyrinth_enemy_parameter AS e
      ON e.enemy_id IN (w.enemy_id_1, w.enemy_id_2, w.enemy_id_3, w.enemy_id_4, w.enemy_id_5)
    WHERE q.quest_type = 2 AND e.enemy_id > 0
"""


def _name(text):
    return unicodedata.normalize('NFKC', text).strip() if isinstance(text, str) else ''


def _index(directory, snapshot):
    # The owner has already validated the content hash. Reject the fallback to
    # a previous download when the primary pointer failed validation.
    if (snapshot is None or not re.fullmatch(r'[0-9]{12}', snapshot.version)
            or not re.fullmatch(r'[0-9a-f]{64}', snapshot.sha256)):
        return {}
    with (directory / 'master_cn.metadata.json').open('rb') as stream:
        pointer = _json(stream.read(65537))
    if pointer.get('version') != snapshot.version or pointer.get('sha256') != snapshot.sha256:
        return {}
    path = directory / ('master_cn.' + snapshot.sha256 + '.db')
    result, multi = {}, set()
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        for quest_id, name, single in db.execute(_EX_ENEMIES):
            if type(quest_id) is not int or not _name(name):
                return {}
            region = quest_id // 100000 - 7700
            if 1 <= region <= 5:
                key = (region, _name(name))
                if single:
                    result.setdefault(key, set()).add(quest_id)
                else:
                    multi.add(key)
    # ex_layout identifies the single layout by absence of other formations'
    # info circles. A name also present in a multi-enemy fight cannot prove it.
    for key in multi:
        result.pop(key, None)
    return result


def _read_name(port, image, roi):
    from maa.pipeline import JOCR
    from .. import native
    from .scene import _primitive

    job = port.tasker.post_recognition('OCR', JOCR(roi=tuple(roi), expected=['.+'], threshold=.85), image)
    completed = native.wait_job(job)
    if not completed.succeeded:
        return ''
    nodes = getattr(completed.get(), 'nodes', ()) or ()
    if len(nodes) != 1 or not nodes[0].recognition:
        return ''
    name = _primitive(nodes[0].recognition, 'SingleName')
    return _name(name['text']) if name and name['score'] >= .85 else ''


def single_ex_guide(port, region, quest_id):
    """Match a confirmed single-enemy quest to its existing named guide."""
    from .encounters import EX
    index = getattr(port, '_single_ex_quests', {})
    for guide in EX:
        if guide.targets == 1 and any(index.get((region, name)) == {quest_id}
                                      for name in (guide.name, *guide.aliases)):
            return guide
    return None


def observe_quest_id(port, scene, region):
    """Pure observation. Missing catalog, ambiguous enemy or unreadable image returns None."""
    if (scene.kind != 'ex_challenge' or type(region) is not int or not 1 <= region <= 5
            or scene.payload.get('same_frame') is not True):
        return None
    directory = getattr(port, 'master_directory', None)
    if directory is None:
        return None
    if not hasattr(port, '_single_ex_quests'):
        try:
            port._single_ex_quests = _index(Path(directory), DATABASE_SNAPSHOT.get())
        except (OSError, ValueError, sqlite3.Error):
            port._single_ex_quests = {}
    if not port._single_ex_quests:
        return None
    image = port.tasker.controller.cached_image
    if image is None or image.shape != (720, 1280, 3):
        return None
    if sha256(image.tobytes()).hexdigest() != scene.payload.get('frame_pixel_sha256'):
        return None
    from .encounters import encounter_pipeline, ex_layout
    if ex_layout(image)[0] != 'single':
        return None
    # The established EX name box has no portraits or animated enemy bodies.
    roi = encounter_pipeline('ScreenQuest')['ScreenQuestSingleName']['roi']
    x, y, w, h = roi
    key = (region, sha256(image[y:y+h, x:x+w].tobytes()).digest())
    previous = getattr(port, '_single_ex_read', None)
    if previous is not None and previous[0] == key:
        return previous[1]
    name = _read_name(port, image, roi)
    candidates = port._single_ex_quests.get((region, name), ())
    result = next(iter(candidates)) if len(candidates) == 1 else None
    port._single_ex_read = (key, result)
    return result
