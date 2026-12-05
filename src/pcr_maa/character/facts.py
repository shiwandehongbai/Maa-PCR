"""Unit facts read from the CN master: attack type and battle position.

The master tables are hashed on the CN server, so the schema is identified by
structure and by reference chains between the unit, skill and action tables
rather than by name.  Only three mechanically known columns are read, and a
missing one degrades to "no facts" instead of a guess.
"""
import re
import sqlite3
from types import MappingProxyType

from ..database.common_cn import DatabaseError, verify_master


# Unit ids whose tables must be present; they anchor the structure search.
ANCHORS = (100101, 100301, 101101, 102301, 105901, 107501,
           108801, 108901, 109101, 117101, 122501, 124201)

def _quoted(name):
    if type(name) is not str or re.fullmatch(r'[A-Za-z0-9_]{1,128}', name) is None:
        raise DatabaseError('database_schema_invalid')
    return '"' + name + '"'



def _schema(db):
    schemas = {}
    for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        if re.fullmatch(r'[A-Za-z0-9_]{1,128}', name):
            schemas[name] = tuple(db.execute('PRAGMA table_info(' + _quoted(name) + ')'))
    if len(schemas) > 2000:
        raise DatabaseError('database_schema_invalid')
    return schemas


def _primary(columns):
    found = [row for row in columns if row[5]]
    return found[0][1] if len(found) == 1 and found[0][2].upper().strip() == 'INTEGER' else None


def _resolve(db, schemas):
    # Resolve readable restored columns first; never persist a current hash name.
    def named(columns, kind):
        columns = {row[1].lower() for row in columns}
        has = lambda prefix: any(key.startswith(prefix) for key in columns)
        if kind == 'unit':
            return 'unit_id' in columns and bool({'name', 'unit_name'} & columns)
        if kind == 'unit_skill':
            return 'unit_id' in columns and all(has(key) for key in ('union_burst_', 'main_skill_', 'ex_skill_'))
        if kind == 'skill':
            return {'skill_id', 'name'} <= columns and bool({'description', 'description_2'} & columns) and has('skill_action_')
        return {'action_id', 'action_type'} <= columns and bool({'target_assignment', 'target_type'} & columns) and has('action_detail_')
    resolved = {}
    for kind in ('unit', 'unit_skill', 'skill', 'action'):
        found = [name for name, columns in schemas.items() if named(columns, kind)]
        if len(found) == 1:
            resolved[kind] = found[0]
    if len(resolved) == 4 and len(set(resolved.values())) == 4:
        return resolved

    def structure(columns):
        types = [row[2].upper().strip() for row in columns]
        return types.count('INTEGER'), types.count('TEXT'), types.count('REAL')
    def hits(name, candidates):
        pk = _primary(schemas[name])
        if not pk or not candidates:
            return 0
        count = 0
        values = tuple(sorted(candidates))
        for offset in range(0, len(values), 300):
            chunk = values[offset:offset+300]
            sql = 'SELECT DISTINCT ' + _quoted(pk) + ' FROM ' + _quoted(name) + ' WHERE ' + _quoted(pk) + ' IN (' + ','.join('?' for _ in chunk) + ')'
            count += len(db.execute(sql, chunk).fetchall())
        return count
    def references(name, candidates, low, high):
        pk = _primary(schemas[name])
        columns = [row[1] for row in schemas[name] if row[2].upper().strip() == 'INTEGER']
        values = tuple(sorted(candidates)); found = set()
        for offset in range(0, len(values), 300):
            chunk = values[offset:offset+300]
            sql = 'SELECT ' + ','.join(_quoted(key) for key in columns) + ' FROM ' + _quoted(name) + ' WHERE ' + _quoted(pk) + ' IN (' + ','.join('?' for _ in chunk) + ')'
            for row in db.execute(sql, chunk):
                found.update(value for value in row if type(value) is int and low <= value <= high)
        if len(found) > 10000:
            raise DatabaseError('database_schema_invalid')
        return found
    def choose(kind, candidates, references_set=None):
        if references_set is not None and len(references_set) < 8:
            raise DatabaseError('database_schema_invalid')
        ranked = []
        for name in candidates:
            integer, text, real = structure(schemas[name])
            count = hits(name, references_set or ANCHORS)
            score = count if references_set is not None else count*100 + (min(integer, 50) if kind == 'unit_skill' else integer+text*2+real)
            ranked.append((score, count, name))
        ranked.sort(reverse=True)
        minimum = (len(references_set)*80+99)//100 if references_set is not None else 8
        margin = max(3, len(references_set)//10) if references_set is not None else 5
        if (not ranked or ranked[0][1] < minimum or len(ranked) > 1 and
                (ranked[0][0]-ranked[1][0] < margin)):
            raise DatabaseError('database_schema_invalid')
        return ranked[0][2]
    columns = {name: structure(cols) for name, cols in schemas.items() if _primary(cols)}
    unit = choose('unit', [name for name, (i, t, r) in columns.items() if i >= 10 and 2 <= t <= 10 and 15 <= len(schemas[name]) <= 45])
    unit_skill = choose('unit_skill', [name for name, (i, t, r) in columns.items() if i >= 25 and t == r == 0])
    skill_ids = references(unit_skill, ANCHORS, 1_000_000, 99_999_999)
    skill = choose('skill', [name for name, (i, t, r) in columns.items() if i >= 10 and t >= 2 and 15 <= len(schemas[name]) <= 50], skill_ids)
    action_ids = references(skill, skill_ids, 100_000_000, 9_999_999_999)
    action = choose('action', [name for name, (i, t, r) in columns.items() if i >= 8 and 12 <= len(schemas[name]) <= 50], action_ids)
    if len({unit, unit_skill, skill, action}) != 4:
        raise DatabaseError('database_schema_invalid')
    return dict(unit=unit, unit_skill=unit_skill, skill=skill, action=action)



def validate_unit_facts(db, path, *, cancelled=lambda: False):
    """Extract the mechanically known unit facts from an already-verified master.

    ``db`` is the open connection ``verify_master`` returned; the shared layer
    owns its creation, integrity check and closing.
    """
    if cancelled():
        raise DatabaseError('database_update_cancelled')
    schemas = _schema(db); resolved = _resolve(db, schemas)
    unit = resolved['unit']; columns = {row[1].lower(): row[1] for row in schemas[unit]}
    # A hashed column is never guessed from its order or an old master value.
    if not {'unit_id', 'atk_type', 'search_area_width'} <= set(columns):
        return MappingProxyType({})
    sql = 'SELECT ' + ','.join(_quoted(columns[key]) for key in ('unit_id', 'atk_type', 'search_area_width')) + ' FROM ' + _quoted(unit) + ' LIMIT 10001'
    facts = {}
    for ordinal, (unit_id, attack, position) in enumerate(db.execute(sql)):
        if ordinal >= 10000:
            raise DatabaseError('database_schema_invalid')
        if type(unit_id) is not int or unit_id % 100 != 1 or not 100000 <= unit_id <= 99999999:
            continue
        fact = {}
        if type(attack) is int and attack in (1, 2):
            fact['damageType'] = 'PHYSICAL' if attack == 1 else 'MAGIC'
        if type(position) in (int, float) and 0 <= position <= 5000:
            fact['position'] = position
        if fact:
            facts[str(unit_id // 100)] = MappingProxyType(fact)
    if cancelled():
        raise DatabaseError('database_update_cancelled')
    return MappingProxyType(facts)


def read_unit_facts(path, *, cancelled=lambda: False):
    """Standalone extraction: verify the file here, then read the unit facts."""
    db = verify_master(path, cancelled=cancelled)
    try:
        return validate_unit_facts(db, path, cancelled=cancelled)
    except sqlite3.DatabaseError:
        raise DatabaseError('database_integrity_invalid') from None
    finally:
        db.close()
