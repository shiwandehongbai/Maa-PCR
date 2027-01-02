"""Identify a challenge on the current Maa owner without touching the UI.

The map often omits EX quest IDs. The candidate is a model input only, never
a replacement for the protocol's map, navigation, or battle permissions.
"""
from dataclasses import dataclass
import re
from unicodedata import normalize

from .. import ocr_texts
from ..frame_recognition import frame_pixel_sha256, same_frame_context
from .battle_difficulty import boss_matches, valid_area
from .encounters import BY_ID, EX, MaaEncounter, _DUAL, _MULTI, _detail_present, ex_layout
from .readback import single_task_node
from .scene import _inside, _primitive, challenge_visible
from .text_normalize import normalize_enemy_variants


# Maa scales the owner's capture to a 720px short side. The panel title is
# left aligned. Read level and HP twice, with independent crops and decoding.
_HP = r'[1-9][0-9]{0,9}/[1-9][0-9]{0,9}'
_FIELDS = {
    'Title': ([85, 54, 205, 39], True, ocr_texts.text('labyrinth.enemy.challenge_title')),
    # The menu overlay leaves both the title and the Challenge button visible.
    'Details': ([938, 400, 91, 42], False, ocr_texts.text('labyrinth.details')),
    'Name': ([352, 375, 278, 44], False, ocr_texts.text('labyrinth.enemy.name_pattern')),
    'Level': ([654, 382, 98, 27], True, ocr_texts.text('labyrinth.enemy.level_label')),
    'Digits': ([704, 385, 47, 25], True, r'[1-9][0-9]{2}'),
    'HP': ([640, 431, 280, 31], False, _HP),
    'Bar': ([640, 432, 277, 29], True, _HP),
}
_DETAIL_FIELDS = {
    'Title': ([577, 35, 126, 40], True, ocr_texts.text('labyrinth.enemy.detail_title')),
    'Name': ([380, 91, 354, 50], False, ocr_texts.text('labyrinth.enemy.detail_name_pattern')),
    'Label': ([505, 157, 50, 28], True, ocr_texts.text('clan_battle.boss_level_word')),
    'Level': ([798, 142, 135, 43], False, r'[1-9][0-9]{2}'),
    'Digits': ([866, 151, 56, 29], True, r'[1-9][0-9]{2}'),
    'HpLabel': ([505, 200, 120, 24], True, ocr_texts.text('labyrinth.enemy.hp_label')),
    'HP': ([627, 187, 300, 37], False, _HP),
    'Bar': ([625, 193, 300, 27], True, _HP),
}
_THRESHOLD = .93
_KINDS = {3: ('ex_challenge', ocr_texts.text('labyrinth.enemy.kind.ex'), 2),
          8: ('boss_challenge', ocr_texts.text('labyrinth.enemy.kind.boss'), 3)}


def canonical_name(text):
    """Exact client/catalog variants only. Keep distinct forms and area checks intact."""
    value = normalize_enemy_variants(''.join(normalize('NFKC', text).split()))
    return {'巨型吞拿鱼': '巨大吞拿鱼', '蜂后': '黄蜂女王'}.get(value, value)


def panel_pipeline(namespace):
    return {
        namespace + group + key: dict(recognition='OCR', roi=roi, only_rec=only_rec,
                                      expected='.+', threshold=_THRESHOLD, action='DoNothing',
                                      next=[], pre_delay=0, post_delay=0)
        for group, fields in (('Panel', _FIELDS), ('Monster', _DETAIL_FIELDS))
        for key, (roi, only_rec, _) in fields.items()
    }


def read_panel(context, image, namespace):
    """Read all fields on a single frame. Report a miss to the read-only task."""
    if image.shape != (720, 1280, 3) or _detail_present(image):
        return dict(reason='enemy_panel_layout')
    context = same_frame_context(context, image)
    if not challenge_visible(context, image):
        return dict(reason='enemy_challenge_missing')
    if ex_layout(image)[0] != 'single':
        return dict(reason='enemy_multiple_targets')
    return _read_fields(context, image, namespace + 'Panel', _FIELDS)


def read_monster_detail(context, image, namespace):
    """Supplement the original EX detail read and its close guard on their own images."""
    if image.shape != (720, 1280, 3) or not _detail_present(image):
        return dict(reason='enemy_panel_layout')
    return _read_fields(same_frame_context(context, image), image, namespace + 'Monster', _DETAIL_FIELDS)


def _read_fields(context, image, prefix, spec):
    fields = {}
    for key, (roi, only_rec, pattern) in spec.items():
        word = _primitive(context.run_recognition(prefix + key, image), key)
        if (word is None or word['score'] < _THRESHOLD or not _inside(word['box'], roi)
                or (only_rec and word['box'] != roi) or type(word['text']) is not str
                or not re.fullmatch(pattern, word['text'])):
            return dict(reason='enemy_panel_unreadable')
        fields[key] = word['text']
    if fields['Level'][-3:] != fields['Digits'] or fields['HP'] != fields['Bar']:
        return dict(reason='enemy_panel_conflict')
    current, maximum = map(int, fields['HP'].split('/'))
    if current != maximum:
        return dict(reason='enemy_not_full')
    return dict(title=normalize('NFKC', fields['Title']), name=fields['Name'], level=int(fields['Digits']),
                hp=maximum, hp_current=current, source_sha256=frame_pixel_sha256(image))


def _matches_node(node, quest, difficulty):
    return (valid_area(difficulty, node.area)
            and quest['area'] == node.area and quest['quest_type'] == _KINDS[node.block_type][2]
            and normalize('NFKC', quest['quest_name']) == _KINDS[node.block_type][1]
            and (node.block_type != 8 or boss_matches(quest, difficulty)))


def unsupported_reason(node, models, difficulty=5):
    """Skip inventory work when the map already rules out a complete panel."""
    if models is None or models.problem or models.catalog is None:
        return 'model_unavailable'
    if (type(node.block_type) is not int or node.block_type not in _KINDS
            or not valid_area(difficulty, node.area)
            or type(node.block_id) is not int or node.block_id // 10000 != node.area):
        return 'enemy_unsupported_node'
    if node.quest_id is None:
        return 'enemy_missing_boss_id' if node.block_type == 8 else ''
    quests = models.catalog.rows['quests']
    quest = quests.get(node.quest_id) if type(node.quest_id) is int else None
    if not quest or quest['quest_id'] != node.quest_id or not _matches_node(node, quest, difficulty):
        return 'enemy_protocol_conflict'
    if len(quest['enemy_ids']) not in ((1,) if node.block_type == 8 else (1, 2, 5)):
        return 'enemy_multiple_targets'
    return ''


def _resolve(node, rows, panel, targets, difficulty=5):
    matches = []
    name = canonical_name(panel['name'])
    for qid, quest in rows['quests'].items():
        if not _matches_node(node, quest, difficulty):
            continue
        ids = quest['enemy_ids']
        if node.block_type == 8 and qid != node.quest_id:
            continue
        for index, uid in enumerate(ids):
            target = rows['enemies'][uid]
            if canonical_name(target['name']) == name:
                matches.append((qid, ids, index, target))
    # The name must identify exactly one position in this area's EX waves.
    # A supplied ID cannot repair an ambiguous or contradictory observation.
    if not matches:
        return None, 'enemy_stats_mismatch'
    if len(matches) != 1:
        return None, 'enemy_ambiguous'
    qid, ids, index, target = matches[0]
    # A misindexed duplicate must still count towards the ambiguity check above.
    quest = rows['quests'][qid]
    if (type(qid) is not int or type(quest.get('quest_id')) is not int or quest['quest_id'] != qid
            or node.quest_id is not None and node.quest_id != qid
            or node.block_type == 8 and (node.quest_id != qid or ids[index] != quest['wave_group_id'])):
        return None, 'enemy_protocol_conflict'
    # The EX guide opens the right of two icons or the middle of five.
    if (len(ids) != targets or index != targets // 2 or target['level'] != panel['level']
            or target['hp'] != panel['hp']):
        return None, 'enemy_stats_mismatch'
    return qid, ''


def ex_pool(rows, area, guide, targets, server):
    """Match the observed EX layout. This is a ranking hint, not a verified panel."""
    from .encounters import EX
    if targets not in (1, 2, 5) or guide and (guide not in EX or guide.targets != targets):
        return ()
    names = {canonical_name(n) for n in (guide.name, *guide.aliases)} if guide else ()
    candidates = []
    for qid, quest in rows['quests'].items():
        if (quest['area'] != area or quest['quest_type'] != 2 or quest['quest_id'] != qid
                or server is not None and server != qid or len(quest['enemy_ids']) != targets):
            continue
        enemy = rows['enemies'][quest['enemy_ids'][targets // 2]]
        if not names or canonical_name(enemy['name']) in names:
            candidates.append((quest.get('wave_total_hp', enemy['hp']), qid))
    ids = tuple(qid for _, qid in sorted(candidates))
    return ids if len(ids) <= 3 else tuple(ids[len(ids)*i//6] for i in (1, 3, 5))


def _ex_sample(rows, area, panel, targets, difficulty):
    """An unnumbered EX can show another tier's stats. Offer a ranking sample only."""
    name = canonical_name(panel['name'])
    local, observed = [], []
    for qid, quest in rows['quests'].items():
        ids = quest['enemy_ids']
        if (quest['quest_type'] != 2 or len(ids) != targets or qid != quest['quest_id']
                or not valid_area(difficulty, quest['area'])):
            continue
        enemy = rows['enemies'][ids[targets // 2]]
        if canonical_name(enemy['name']) != name:
            continue
        if quest['area'] == area:
            local.append(qid)
        elif (enemy['level'], enemy['hp']) == (panel['level'], panel['hp']):
            observed.append(qid)
    if len(local) != 1 or len(observed) != 1:
        return None

    def lineup(qid):
        return [rows['enemies'][uid].get('unit_id') for uid in rows['quests'][qid]['enemy_ids']]

    units = lineup(local[0])
    if all(units) and units == lineup(observed[0]):
        return local[0], observed[0]


def _reject(reason):
    return dict(quest_id=None, observed_enemy=None, reason=reason)


@dataclass(frozen=True, slots=True)
class DetailEvidence:
    """Short-lived handoff from observe_ex, never persisted or reused across blocks."""
    reader: MaaEncounter
    batch: object
    frame: int
    enter_id: int
    block_id: int
    receipts: tuple


def _detail_panels(detail, tasker, batch, route, node):
    if (not isinstance(detail, DetailEvidence) or node.block_type != 3 or detail.reader.tasker is not tasker
            or detail.batch is not batch or type(detail.frame) is not int or detail.frame < 0
            or detail.frame != batch.last_frame or detail.enter_id != route.enter_id
            or detail.block_id != node.block_id or len(detail.receipts) != 5):
        return None
    pages = []
    ids = set()
    for receipt, suffix in zip(detail.receipts, ('Read', 'OpenOnce', 'Read', 'CloseOnce', 'Read')):
        name = detail.reader.namespace + suffix
        root = single_task_node(receipt, name)
        if not root or receipt['task_id'] in ids:
            return None
        ids.add(receipt['task_id'])
        action = root.get('action')
        if type(action) is not dict or action.get('success') is not True or action.get('name') != name:
            return None
        raw = root.get('recognition')
        best = raw.get('best') if type(raw) is dict else None
        if type(best) is not dict or type(best.get('detail')) is not dict:
            return None
        pages.append(best['detail'])
    before, opened, read, closed, after = pages
    layout, box = before.get('layout'), before.get('target')
    if layout == 'dual' and box in [list(pair[1]) for pair in _DUAL]:
        targets = 2
    elif layout == 'multi' and box == list(_MULTI[2]):
        targets = 5
    else:
        return None
    if any(p.get('page') != 'challenge' or p.get('layout') != layout or p.get('target') != box
           for p in (before, opened, after)):
        return None
    identity = read.get('encounter_id')
    guide = BY_ID.get(identity) if type(identity) is str else None
    if guide not in EX or guide.targets != targets:
        return None
    names = {canonical_name(n) for n in (guide.name, *guide.aliases)}
    for p in (read, closed):
        profile = p.get('profile')
        if (p.get('page') != 'detail' or p.get('encounter_id') != guide.id or type(profile) is not dict
                or type(p.get('raw_name')) is not str or canonical_name(p['raw_name']) not in names
                or type(profile.get('name')) is not str or canonical_name(profile['name']) not in names):
            return None
    return targets, (read['profile'], closed['profile']), detail.receipts[2:4]


def capture_enemy(tasker, stamp, batch, route, node, scene, models, *, timings=None, detail=None):
    """Require distinct native tasks and frames on the same challenge before editing."""
    difficulty = batch.settings.difficulty
    if (route.source != 'protocol' or type(route.enter_id) is not int or route.enter_id <= 0
            or not valid_area(difficulty, node.area)
            or not any(n is node for n in route.nodes)
            or [n for n in route.full_map if n.block_id == node.block_id] != [node]):
        return _reject('enemy_wrong_context')
    reason = unsupported_reason(node, models, difficulty)
    if reason:
        return _reject(reason)
    kind, title, _ = _KINDS[node.block_type]
    if scene.kind != kind:
        return _reject('enemy_challenge_mismatch')
    if detail is not None:
        pair = _detail_panels(detail, tasker, batch, route, node)
        if not pair:
            return _reject('enemy_detail_unverified')
        targets, panels, receipts = pair
        title = ocr_texts.text('labyrinth.enemy.detail_title')
    else:
        targets = 1
        reader = MaaEncounter(tasker, stamp, timings=timings)
        panels, receipts = [], []
        for _ in range(2):
            panel, receipt = reader.enemy_panel(batch)
            if panel.get('reason'):
                return _reject(panel['reason'])
            panels.append(panel)
            receipts.append(receipt)
    for panel in panels:
        if (panel.get('reason') or panel.get('title') != title or type(panel.get('name')) is not str
                or not panel['name'] or not all(type(panel.get(k)) is int and panel[k] > 0
                                                 for k in ('level', 'hp_current', 'hp'))
                or panel['hp'] != panel['hp_current'] or type(panel.get('source_sha256')) is not str
                or not re.fullmatch('[0-9a-f]{64}', panel['source_sha256'])):
            return _reject('enemy_invalid_panel')
    first, second = panels
    if (any(type(r) is not dict or type(r.get('task_id')) is not int or r['task_id'] <= 0 for r in receipts)
            or receipts[0]['task_id'] == receipts[1]['task_id'] or first['source_sha256'] == second['source_sha256']):
        return _reject('enemy_duplicate_frame')
    if any(first[k] != second[k] for k in ('name', 'level', 'hp', 'hp_current')):
        return _reject('enemy_panel_conflict')
    if type(batch.settings.difficulty) is not int or batch.settings.difficulty != difficulty:
        return _reject('enemy_wrong_context')
    qid, reason = _resolve(node, models.catalog.rows, first, targets, difficulty)
    if reason:
        rejected = _reject(reason)
        if reason == 'enemy_stats_mismatch' and node.block_type == 3 and node.quest_id is None:
            sample = _ex_sample(models.catalog.rows, node.area, first, targets, difficulty)
            if sample:
                rejected['ex_sample'] = sample
        return rejected
    enemy = dict(enter_id=route.enter_id, block_id=node.block_id, server_quest_id=node.quest_id,
                 **{k: first[k] for k in ('name', 'level', 'hp', 'hp_current', 'source_sha256')})
    batch.observation(stamp(source='maa', enter_id=route.enter_id, block_id=node.block_id,
                            enemy_panel_verified=True, model_quest_id=qid,
                            native=dict(first=receipts[0], second=receipts[1])),
                      enter_id=route.enter_id, block_id=node.block_id)
    return dict(quest_id=qid, observed_enemy=enemy, reason='')
