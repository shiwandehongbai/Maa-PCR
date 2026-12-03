"""Read the selected national-server master for a local clan battle calculation."""
from contextlib import closing, contextmanager
from pathlib import Path
import re
import sqlite3

from .database.common_cn import DatabaseCache, _json


def cached_master_identity(root):
    """Verify the current pointer; a recovered older database may describe different enemies."""
    cache = DatabaseCache(Path(root).resolve())
    try:
        with cache.metadata.open('rb') as stream:
            pointer = _json(stream.read(65537))
        snapshot = cache._load(pointer)
    except (KeyError, OSError, ValueError) as exc:
        raise ValueError(f'Cannot verify the current CN master cache at {cache.metadata}: {exc}') from exc
    return cache.directory / f'master_cn.{snapshot.sha256}.db', {
        'sha256': snapshot.sha256, 'content_version': snapshot.version,
    }


@contextmanager
def open_master(product_root: Path, version: str):
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]{12}', version):
        raise ValueError('账号资料缺少有效的国服主库版本号。')
    try:
        path, identity = cached_master_identity(product_root)
    except ValueError as exc:
        raise ValueError('本机国服主库缺失或校验失败，请先在黎明界更新游戏数据库。') from exc
    if identity['content_version'] != version:
        raise ValueError(f'账号资料版本 {version} 与本机国服主库 {identity["content_version"]} 不一致，请刷新资料。')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA trusted_schema=OFF')
        yield db


def read_boss(db, selected, slot, *, include_levels=False):
    """Follow the map's exact boss and wave references, including slot and difficulty."""
    rows = db.execute(f"""
        SELECT b.order_num, b.boss_id, w.wave_group_id, e.enemy_id, e.unit_id,
               e.name, u.unit_name {', e.level' if include_levels else ''}
        FROM clan_battle_2_boss_data b
        JOIN wave_group_data w ON w.wave_group_id = ?
        JOIN enemy_parameter e ON e.enemy_id = w.enemy_id_1
        JOIN unit_enemy_data u ON u.unit_id = e.unit_id
        WHERE b.boss_id = ? AND b.clan_battle_id = ? AND b.difficulty = ? AND b.order_num = ?
          AND w.enemy_id_2 = 0 AND w.enemy_id_3 = 0 AND w.enemy_id_4 = 0 AND w.enemy_id_5 = 0
    """, (selected[f'wave_group_id_{slot}'], selected[f'boss_id_{slot}'], selected['clan_battle_id'],
          selected['difficulty'], slot)).fetchall()
    if len(rows) != 1 or type(rows[0][3]) is not int or rows[0][3] <= 0:
        raise ValueError(f'国服主库中 {slot} 号 Boss 的敌人记录缺失或不唯一。')
    row = rows[0]
    if not row[5] or row[5] != row[6]:
        raise ValueError(f'国服主库中 {slot} 号 Boss 的两个名称字段不一致。')
    boss = dict(zip(('slot', 'boss_id', 'wave_group_id', 'enemy_id', 'unit_id', 'name'), row[:6]))
    if include_levels:
        boss['level'] = row[7]
    return boss


def resolve_target(db: sqlite3.Connection, job: dict) -> int:
    period, phase, slot = job.get('period'), job.get('phase'), job.get('boss')
    first, last = job.get('round_min'), job.get('round_max')
    if (not isinstance(period, str) or not re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', period)
            or phase not in ('A', 'B', 'C', 'BC', 'D', 'E') or type(slot) is not int or not 1 <= slot <= 5
            or type(first) is not int or not 1 <= first <= 100_000
            or last is not None and (type(last) is not int or not first <= last <= 100_000)):
        raise ValueError('作业的期次、阶段、Boss 编号或周目无效。')
    periods = db.execute('SELECT clan_battle_id FROM clan_battle_period WHERE substr(start_time, 1, 7) = ?',
                         (period.replace('-', '/'),)).fetchall()
    if len(periods) != 1:
        raise ValueError(f'国服主库中 {period} 的公会战期次缺失或不唯一。')

    # A guide may be labelled BC or leave its upper lap open. Only maps allowed by
    # BOTH restrictions are applicable. A single estimate must cover the same enemy.
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    maps = cursor.execute("""
        SELECT * FROM clan_battle_2_map_data WHERE clan_battle_id = ? AND lap_num_from > 0
        AND lap_num_from <= ? AND (lap_num_to = -1 OR lap_num_to >= ?) ORDER BY lap_num_from
    """, (periods[0][0], 100_000 if last is None else last, first)).fetchall()
    phases = {'ABCDE'.index(letter) + 1 for letter in phase}
    targets = set()
    previous_end = 0
    for row in maps:
        end = row['lap_num_to']
        start = row['lap_num_from']
        if (type(start) is not int or type(end) is not int or start <= previous_end
                or (end != -1 and end < start)):
            raise ValueError('国服主库的周目区间无效或重叠。')
        previous_end = 100_000 if end == -1 else end
        if row['phase'] not in phases:
            continue
        if row['param_adjust_id'] or row['param_adjust_interval']:
            raise ValueError('此周目的敌人属性会随周目调整，当前计算器无法复现。')
        target = read_boss(db, row, slot)
        if job.get('boss_name') and job['boss_name'] != target['name']:
            raise ValueError(f'作业 Boss 名称与国服主库的“{target["name"]}”不匹配。')
        targets.add(target['enemy_id'])
    if len(targets) != 1:
        raise ValueError('该作业的阶段和周目没有对应的敌人，或跨越了不同敌人。')
    return targets.pop()


def equipment_slots(db: sqlite3.Connection, unit_id: int, rank: int) -> list[bool]:
    if type(unit_id) is not int or unit_id <= 0 or type(rank) is not int or rank <= 0:
        raise ValueError('角色编号或 Rank 无效。')
    rows = db.execute("""
        SELECT equip_slot_1, equip_slot_2, equip_slot_3, equip_slot_4, equip_slot_5, equip_slot_6
        FROM unit_promotion WHERE unit_id = ? AND promotion_level = ?
    """, (unit_id, rank)).fetchall()
    if len(rows) != 1 or any(type(item) is not int or item < 0 for item in rows[0]):
        raise ValueError(f'国服主库缺少角色 {unit_id} 在 Rank {rank} 的完整装备槽记录。')
    return [item not in (0, 999999) for item in rows[0]]
