"""Unit facts read from the CN master: the shared character layer.

The cache, download and install path is covered by the database tests; here the
schema search, the degradation rules and cancellation are asserted directly.
"""
import sqlite3

import pytest

from pcr_maa.character import facts as character_facts
from pcr_maa.database.common_cn import DatabaseError

from helpers.master_builder import master, obfuscated_master


def test_nonfinite_and_unknown_unit_facts_do_not_invent_positions(tmp_path):
    path = tmp_path/'facts.db'
    master(path)
    with sqlite3.connect(path) as connection:
        connection.execute('UPDATE unit_data SET atk_type=99, search_area_width=-1 WHERE unit_id=100101')
    facts = character_facts.read_unit_facts(path)
    assert '1001' not in facts
    assert facts['1003']['position'] == 250


def test_obfuscated_schema_follows_unit_skill_action_reference_chain(tmp_path):
    path = tmp_path/'obfuscated.db'
    obfuscated_master(path)
    assert character_facts.read_unit_facts(path) == {}
    with sqlite3.connect(path) as connection:
        resolved = character_facts._resolve(connection, character_facts._schema(connection))
    assert resolved == dict(unit='a01', unit_skill='a02', skill='a03', action='a04')


@pytest.mark.parametrize('kwargs', [dict(ambiguous=True), dict(broken_reference=True)])
def test_obfuscated_ambiguous_or_unrelated_tables_are_rejected(tmp_path, kwargs):
    path = tmp_path/'obfuscated.db'
    obfuscated_master(path, **kwargs)
    with pytest.raises(DatabaseError, match='database_schema_invalid'):
        character_facts.read_unit_facts(path)


def test_cancel_interrupts_sqlite_validation_before_any_install(tmp_path):
    path = tmp_path/'source.db'
    master(path)
    with pytest.raises(DatabaseError, match='database_update_cancelled'):
        character_facts.read_unit_facts(path, cancelled=lambda: True)


def test_standalone_fact_read_reports_database_error(tmp_path, monkeypatch):
    path = tmp_path/'source.db'
    master(path)

    def interrupt(connection, database_path, *, cancelled):
        raise sqlite3.OperationalError('private diagnostic: interrupted')

    monkeypatch.setattr(character_facts, 'validate_unit_facts', interrupt)
    with pytest.raises(DatabaseError, match='^database_integrity_invalid$'):
        character_facts.read_unit_facts(path)
