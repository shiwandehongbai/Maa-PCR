import gzip
import json

import pytest

from pcr_maa.cli import main
from pcr_maa.native_timeline import analyze_native_timeline


START = '2026-12-08 01:32:01.000'
END = '2026-12-08 01:32:01.100'


def line(ms, text, *, pid=19, thread=2):
    return f'[2026-12-08 01:32:01.{ms:03}][DBG][Px{pid}][Tx{thread}]{text}\n'


def child(ms, mode, command):
    args = json.dumps(['-s', 'private-device', mode, command])
    return line(ms, f'[MaaNS::ChildPipeIOStream::ChildPipeIOStream] [args_={args}]')


def pipe(ms, duration):
    return line(ms, f'[MaaNS::CtrlUnitNs::UnitBase::startup_and_read_pipe] [duration={duration}ms]')


def read(paths, **kwargs):
    return analyze_native_timeline(paths, pid=19, start=START, end=END, **kwargs)


def test_rotated_trace_produces_disjoint_intervals_and_only_scalar_output(tmp_path):
    rotated = tmp_path / 'maafw.bak.log.gz'
    current = tmp_path / 'maafw.log'
    with gzip.open(rotated, 'wt', encoding='utf-8') as stream:
        stream.write(line(0, '[msg=Tasker.Task.Starting] [details={"task_id":7}]'))
        stream.write(child(6, 'exec-out', 'screencap -d private-display | gzip -1'))
        stream.write(line(12, '[MaaNS::TaskNS::TaskBase::sleep] 80ms', pid=100))
        stream.write(line(20, '[MaaNS::TaskNS::TaskBase::sleep] 15ms'))
    current.write_text(
        pipe(30, 25)
        + line(45, '[MaaNS::VisionNS::OCRer::analyze] [result=private-text] [cost=15ms]')
        + child(50, 'shell', 'input -d 4 tap 1526 863')
        + line(60, '[MaaNS::VisionNS::TemplateComparator::analyze] [cost=4ms]')
        + pipe(80, 30)
        + line(90, '[MaaNS::TaskNS::CustomRecognition::analyze] [cost=70ms]')
        + line(99, '[msg=Tasker.Task.Succeeded] [details={"task_id":7}]'),
        encoding='utf-8',
    )
    result = read([rotated, current], include_intervals=True)
    assert result['exclusive_ms'] == {
        'adb_screenshot': 15, 'adb_input': 26, 'fixed_wait_requested': 0,
        'recognition': 10, 'overlap': 19, 'unknown': 30,
    }
    assert result['overlap_ms_by_categories'] == {
        'adb_screenshot+fixed_wait_requested': 10,
        'fixed_wait_requested+recognition': 5, 'adb_input+recognition': 4,
    }
    assert result['source_samples']['recognition_template_comparator'] == {'count': 1, 'inclusive_ms': 4}
    assert result['source_samples']['custom_recognition_inclusive'] == {'count': 1, 'inclusive_ms': 70}
    assert result['source_samples']['native_tasks_inclusive'] == {'count': 1, 'inclusive_ms': 99}
    intervals = result['intervals']
    assert intervals[0]['start_ms'] == 0 and intervals[-1]['end_ms'] == result['wall_ms']
    assert all(a['end_ms'] == b['start_ms'] for a, b in zip(intervals, intervals[1:]))
    assert 'private' not in json.dumps(result)


def test_clip_and_merge_same_category_and_surface_missing_pipe_end(tmp_path):
    path = tmp_path / 'maafw.log'
    path.write_text(
        line(5, '[MaaNS::VisionNS::OCRer::analyze] [cost=20ms]')
        + line(7, '[MaaNS::VisionNS::ColorMatcher::analyze] [cost=4ms]', thread=3)
        + child(40, 'shell', 'input swipe 10 11 12 13')
        + line(98, '[MaaNS::TaskNS::TaskBase::sleep] 60ms'),
        encoding='utf-8',
    )
    result = read([path])
    assert result['exclusive_ms']['recognition'] == 7
    assert result['source_samples']['recognition_existing_sampler'] == {'count': 2, 'inclusive_ms': 9}
    assert result['exclusive_ms']['fixed_wait_requested'] == 2
    assert result['exclusive_ms']['unknown'] == 91
    assert result['trace']['issues'] == {'unpaired_adb_start': 1}


def test_trace_command_requires_selected_process_and_positive_window(tmp_path, capsys):
    path = tmp_path / 'maafw.log'
    path.write_text(line(2, '[Logger] MAA Process Start'), encoding='utf-8')
    assert main(['analyze-native-timeline', '--pid', '19', '--start', START, '--end', END, str(path)]) == 0
    assert json.loads(capsys.readouterr().out)['exclusive_ms']['unknown'] == 100
    with pytest.raises(ValueError, match='no native log records'):
        analyze_native_timeline([path], pid=20, start=START, end=END)
    with pytest.raises(ValueError, match='follow'):
        analyze_native_timeline([path], pid=19, start=END, end=START)
