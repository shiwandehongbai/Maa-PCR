"""Small SQLite stand-ins for the CN master, shared by database and character tests.

The database tests exercise download/verify/cache behaviour, the character tests
exercise fact extraction; both need a master whose only meaningful content is the
unit/skill/action reference chain.
"""
import sqlite3

from pcr_maa.character import facts as character_facts


def master(path, *, position=200, attack=1, missing=None):
    """Write a minimal, readable CN master and return its bytes."""
    with sqlite3.connect(path) as connection:
        schemas = {
            'unit_data': 'unit_id INTEGER PRIMARY KEY, unit_name TEXT, atk_type INTEGER, search_area_width INTEGER',
            'unit_skill_data': 'unit_id INTEGER PRIMARY KEY, union_burst_1 INTEGER, main_skill_1 INTEGER, ex_skill_1 INTEGER',
            'skill_data': 'skill_id INTEGER PRIMARY KEY, name TEXT, description TEXT, skill_action_1 INTEGER',
            'skill_action': 'action_id INTEGER PRIMARY KEY, action_type INTEGER, target_assignment INTEGER, action_detail_1 INTEGER',
        }
        for name, definition in schemas.items():
            if name != missing:
                connection.execute('CREATE TABLE ' + name + '(' + definition + ')')
        if missing != 'unit_data':
            connection.executemany('INSERT INTO unit_data VALUES (?, ?, ?, ?)',
                [(100101, '日和', attack, position), (100301, '怜', 1, 250), (100199, 'NPC', 1, 10)])
        if missing != 'unit_skill_data':
            connection.execute('INSERT INTO unit_skill_data VALUES (100101, 1001011, 1001012, 1001013)')
        if missing != 'skill_data':
            connection.execute("INSERT INTO skill_data VALUES (1001011, 'skill', 'description', 100101101)")
        if missing != 'skill_action':
            connection.execute('INSERT INTO skill_action VALUES (100101101, 1, 1, 0)')
        connection.execute('CREATE TABLE padding(content BLOB)')
        connection.execute('INSERT INTO padding VALUES(zeroblob(1000000))')
    return path.read_bytes()


def obfuscated_master(path, *, ambiguous=False, broken_reference=False):
    """Same ID relationships as upstream; table/column hashes carry no meaning."""
    definitions = {
        'a01': [('u0','INTEGER PRIMARY KEY')] + [('u'+str(i),'INTEGER') for i in range(1,13)] + [('n1','TEXT'),('n2','TEXT')],
        'a02': [('v0','INTEGER PRIMARY KEY')] + [('v'+str(i),'INTEGER') for i in range(1,26)],
        'a03': [('s0','INTEGER PRIMARY KEY')] + [('s'+str(i),'INTEGER') for i in range(1,13)] + [('d1','TEXT'),('d2','TEXT')],
        'a04': [('b0','INTEGER PRIMARY KEY')] + [('b'+str(i),'INTEGER') for i in range(1,12)],
    }
    with sqlite3.connect(path) as connection:
        for name, columns in definitions.items():
            connection.execute('CREATE TABLE '+name+'('+','.join(column+' '+kind for column,kind in columns)+')')
        for index, unit in enumerate(character_facts.ANCHORS):
            skill = 1_000_001+index
            action = 100_000_001+index
            connection.execute('INSERT INTO a01 VALUES('+','.join('?'*15)+')', (unit,)+tuple([0]*12)+('a','b'))
            connection.execute('INSERT INTO a02 VALUES('+','.join('?'*26)+')', (unit, skill)+tuple([0]*24))
            connection.execute('INSERT INTO a03 VALUES('+','.join('?'*15)+')', (skill, action)+tuple([0]*11)+('a','b'))
            if not broken_reference or index < 6:
                connection.execute('INSERT INTO a04 VALUES('+','.join('?'*12)+')', (action,)+tuple([0]*11))
        if ambiguous:
            columns = definitions['a01']
            connection.execute('CREATE TABLE a05('+','.join(column+' '+kind for column,kind in columns)+')')
            connection.execute('INSERT INTO a05 SELECT * FROM a01')
        connection.execute('CREATE TABLE padding(content BLOB)')
        connection.execute('INSERT INTO padding VALUES(zeroblob(1000000))')
