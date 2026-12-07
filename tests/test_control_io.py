"""Shared control-plane file primitives: atomic snapshots and path checks."""
import json
import os

import pytest

from pcr_maa import control_io, supported_daily


def test_atomic_json_writes_a_complete_snapshot_and_leaves_no_temp(tmp_path):
    path = tmp_path / 'report.json'
    control_io.atomic_json(path, {'kind': 'axis_runner', 'value': '中文'})
    assert json.loads(path.read_text(encoding='utf-8')) == {'kind': 'axis_runner', 'value': '中文'}
    assert [item.name for item in tmp_path.iterdir()] == ['report.json']


def test_atomic_json_replaces_the_previous_snapshot(tmp_path):
    path = tmp_path / 'report.json'
    path.write_text('{"old": true}', encoding='utf-8')
    control_io.atomic_json(path, {'new': True})
    assert json.loads(path.read_text(encoding='utf-8')) == {'new': True}


def test_atomic_json_failure_keeps_the_previous_snapshot(tmp_path):
    path = tmp_path / 'report.json'
    path.write_text('{"old": true}', encoding='utf-8')
    with pytest.raises(TypeError):
        control_io.atomic_json(path, {'bad': object()})
    assert path.read_text(encoding='utf-8') == '{"old": true}'


def test_plain_file_rejects_a_multi_link_target(tmp_path):
    path = tmp_path / 'report.json'
    path.write_text('{}', encoding='utf-8')
    os.link(path, tmp_path / 'second-link.json')
    with pytest.raises(ValueError, match='unsafe_control_path'):
        control_io.plain_file(path)


def test_supported_daily_keeps_the_shared_writer_compatible():
    assert supported_daily._atomic_json is control_io.atomic_json
    assert supported_daily._plain_file is control_io.plain_file
    assert supported_daily._checked_directory is control_io.checked_directory
