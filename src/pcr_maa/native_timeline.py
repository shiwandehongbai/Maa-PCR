"""Summarize Maa's existing native log as an exclusive offline wall-clock timeline."""
import gzip
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .labyrinth.timing import NativeTimingTrace


_HEADER = re.compile(r'^\[([\d-]+ [\d:.]+)\]\[[A-Z]+\]\[Px(\d+)\]\[Tx(\d+)\]')
_PIPE_ARGS = re.compile(r'\[args_?=')
_PIPE = re.compile(r'UnitBase::startup_and_read_pipe\].*\[duration=(\d+)ms\]')
_SLEEP = re.compile(r'TaskBase::sleep\]\s+(\d+)ms\s*$')
_TEMPLATE = re.compile(r'VisionNS::TemplateComparator::analyze\].*\[cost=(\d+)ms\]')
_CUSTOM = re.compile(r'TaskNS::CustomRecognition::analyze\].*\[cost=(\d+)ms\]')
_TASK = re.compile(r'\[msg=Tasker\.Task\.(Starting|Succeeded|Failed|Cancelled)\] \[details=')
_CATEGORIES = ('adb_screenshot', 'adb_input', 'fixed_wait_requested', 'recognition')


def _time(value):
    clock = datetime.fromisoformat(value)
    if clock.tzinfo is not None or clock.microsecond % 1000 != 0:
        raise ValueError('trace times must be local log timestamps at millisecond precision')
    return clock


def _millis(delta):
    return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000


def _pipe_category(line):
    marker = _PIPE_ARGS.search(line)
    if marker is None:
        return None
    args, _ = json.JSONDecoder().raw_decode(line, marker.end())
    if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
        raise ValueError('invalid child-pipe args')
    for index, arg in enumerate(args[:-1]):
        command = args[index + 1].split(maxsplit=1)
        if arg in ('exec-out', 'shell') and command:
            if command[0] == 'screencap':
                return 'adb_screenshot'
            if command[0] == 'input':
                return 'adb_input'
    return None


def _partition(spans, wall_ms, include_intervals):
    changes = defaultdict(Counter, {0: Counter(), wall_ms: Counter()})
    for category, start, end in spans:
        changes[start][category] += 1
        changes[end][category] -= 1
    active = Counter()
    exclusive = dict.fromkeys((*_CATEGORIES, 'overlap', 'unknown'), 0)
    overlaps = defaultdict(int)
    intervals = []
    previous = 0
    for edge, delta in sorted(changes.items()):
        if edge > previous:
            labels = tuple(category for category in _CATEGORIES if active[category])
            if len(labels) > 1:
                bucket = 'overlap'
                overlaps['+'.join(labels)] += edge - previous
            else:
                bucket = labels[0] if labels else 'unknown'
            exclusive[bucket] += edge - previous
            if include_intervals:
                if intervals and intervals[-1]['categories'] == list(labels):
                    intervals[-1]['end_ms'] = edge
                else:
                    intervals.append(dict(start_ms=previous, end_ms=edge, categories=list(labels)))
        active.update(delta)
        previous = edge
    return exclusive, dict(overlaps), intervals


def analyze_native_timeline(paths, *, pid, start, end, include_intervals=False):
    """Use one process and an explicit time window. Pass rotated files oldest first."""
    if type(pid) is not int or pid <= 0:
        raise ValueError('the process ID must be positive')
    start_time, end_time = _time(start), _time(end)
    wall_ms = _millis(end_time - start_time)
    if wall_ms <= 0:
        raise ValueError('the end time must follow the start time')
    paths = [Path(path).resolve(strict=True) for path in paths]
    if not paths or len(paths) != len(set(paths)):
        raise ValueError('provide each native log exactly once, oldest first')

    spans, source_stats = [], defaultdict(Counter)
    issues = Counter()
    pipes, tasks = {}, {}
    last = None
    matched_records = 0

    def record(source, left, right, category=None):
        begin, finish = max(0, left), min(wall_ms, right)
        if finish > begin or left == right and 0 <= left < wall_ms:
            source_stats[source]['count'] += 1
            source_stats[source]['inclusive_ms'] += finish - begin
            if category and finish > begin:
                spans.append((category, begin, finish))

    process_marker = f'[Px{pid}]'
    for path in paths:
        opener = gzip.open if path.suffix == '.gz' else open
        with opener(path, 'rt', encoding='utf-8', errors='replace') as stream:
            for line in stream:
                if process_marker not in line:
                    continue
                if not (header := _HEADER.match(line)) or int(header[2]) != pid:
                    continue
                offset = _millis(_time(header[1]) - start_time)
                if last is not None and offset < last:
                    raise ValueError('native log timestamps decreased; verify file order and clock')
                last = offset
                inside = 0 <= offset < wall_ms
                matched_records += inside
                thread = header[3]
                if not line.endswith('\n') and inside:
                    issues['partial_log_record'] += 1
                    continue
                if 'ChildPipeIOStream::ChildPipeIOStream]' in line:
                    previous = pipes.pop(thread, None)
                    if previous and 0 <= previous[1] < wall_ms:
                        issues['unpaired_adb_start'] += 1
                    try:
                        category = _pipe_category(line)
                    except ValueError:
                        if inside:
                            issues['invalid_child_pipe_record'] += 1
                        continue
                    if category:
                        pipes[thread] = (category, offset)
                elif (pipe := _PIPE.search(line)) and thread in pipes:
                    category, _ = pipes.pop(thread)
                    # SDK duration includes opening the child process before its start log.
                    record(category, offset - int(pipe[1]), offset, category)
                elif (delay := _SLEEP.search(line)) and int(delay[1]) > 0:
                    record('fixed_wait_requested', offset, offset + int(delay[1]), 'fixed_wait_requested')
                elif recognition := NativeTimingTrace.recognition_pattern.search(line):
                    record('recognition_existing_sampler', offset - int(recognition[1]), offset, 'recognition')
                elif template := _TEMPLATE.search(line):
                    record('recognition_template_comparator', offset - int(template[1]), offset, 'recognition')
                elif custom := _CUSTOM.search(line):
                    record('custom_recognition_inclusive', offset - int(custom[1]), offset)
                elif event := _TASK.search(line):
                    try:
                        payload, _ = json.JSONDecoder().raw_decode(line, event.end())
                        task = payload['task_id']
                        if type(task) is not int:
                            raise ValueError('invalid task ID')
                    except (KeyError, TypeError, ValueError):
                        if inside:
                            issues['invalid_task_event'] += 1
                        continue
                    if event[1] == 'Starting':
                        if task in tasks and inside:
                            issues['repeated_task_start'] += 1
                        tasks[task] = offset
                    elif task in tasks:
                        record('native_tasks_inclusive', tasks.pop(task), offset)

    issues['unpaired_adb_start'] += sum(0 <= when < wall_ms for _, when in pipes.values())
    issues['unpaired_task_start'] += sum(0 <= when < wall_ms for when in tasks.values())
    if not matched_records:
        raise ValueError('no native log records for the selected process and time window')
    exclusive, overlaps, intervals = _partition(spans, wall_ms, include_intervals)
    report = {
        'wall_ms': wall_ms,
        'exclusive_ms': exclusive,
        'overlap_ms_by_categories': overlaps,
        'source_samples': {name: dict(samples)
                           for name, samples in sorted(source_stats.items())},
        'trace': dict(start=start_time.isoformat(sep=' ', timespec='milliseconds'),
                      end=end_time.isoformat(sep=' ', timespec='milliseconds'),
                      log_files=len(paths), process_records=matched_records,
                      issues={name: count for name, count in sorted(issues.items()) if count}),
        'basis': {
            'adb_screenshot': 'paired ADB screenshot child pipe and its reported duration',
            'adb_input': 'paired ADB input child pipe and its reported duration',
            'fixed_wait_requested': 'SDK sleep request projected forward from its timestamp, not measured sleep',
            'recognition': 'SDK leaf analyze cost projected back from its completion timestamp',
            'overlap': 'different categories cover the same time and are counted only once',
            'unknown': 'time without matching evidence, including unobserved external waits and host work',
        },
    }
    if include_intervals:
        report['intervals'] = intervals
    return report
