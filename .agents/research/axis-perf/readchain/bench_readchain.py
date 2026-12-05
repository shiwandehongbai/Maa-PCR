"""Offline read-chain benchmark for the axis battle tick (``AXBattleTick``).

Read-only with respect to tracked repo files: every file this script writes lives
under ``.agents/research/axis-perf/readchain/`` (``results.json``, ``maa-runtime/``
and the scratch ``native-run/`` directory).

What it measures (see README.md for the full interpretation):

  a) end-to-end ``AXBattleTick`` round trip through the production dev path
     (``NativeAxisRunner._tick`` -> ``native.run`` -> ``tasker.post_task`` +
     50 ms ``job.done`` poll), plus waiting-strategy variants;
  b) component breakdown: SavedImages screencap, page label TemplateMatch,
     clock OCR, AUTO TemplateMatch, 5x HSV UB-slot read, full-frame sha256,
     ``native._receipt`` / ``read_receipt_nodes``, ``player_log.observe``,
     ``_InputEvidence`` sink, plus DebugMode on/off;
  c) a cheap local read-chain prototype: one frame -> pure cv2 page / slots /
     AUTO reads and a digit-template clock read (explicitly an upper bound,
     not proven production-equivalent);
  d) the cost of the 50 ms poll quantum vs ``job.wait()`` / finer polling.

Usage (from the worktree root, or let the script add ``src`` to sys.path):

  .venv/Scripts/python.exe -X utf8 .agents/research/axis-perf/readchain/bench_readchain.py
  ... --reps 30 --warmup 5 --out .agents/research/axis-perf/readchain/results.json

No device, ADB, game input or network access is used.
"""
import argparse
import hashlib
import json
import os
import platform
import re
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]  # <worktree>/.agents/research/axis-perf/readchain -> <worktree>
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import cv2
import numpy as np

from maa.custom_recognition import CustomRecognition
from maa.event_sink import EventSink
from maa.tasker import Tasker

from pcr_maa import axis_calibration, axis_contract, player_log
from pcr_maa import axis_runner_native as axis
from pcr_maa import native
from pcr_maa.replay import SavedImages

SAMPLE_DIR = ROOT / 'assets/resource/axis-calibrations/cn-bilibili-20261121/samples'
BATTLE_SAMPLES = ('battle.png', 'battle-five.png', 'battle-start.png', 'battle-ub-ready.png',
                  'battle-cutin.png', 'battle-ub-fired.png', 'battle-auto-on.png')
# Ground truth from tests/test_axis_runner.py:334-344 plus native OCR for the other two.
BATTLE_CLOCK_TRUTH = {'battle.png': '1:09', 'battle-five.png': '1:23',
                      'battle-start.png': '1:23', 'battle-ub-ready.png': '1:02',
                      'battle-cutin.png': '0:59', 'battle-ub-fired.png': '1:10',
                      'battle-auto-on.png': '1:07'}
TEAM = [133101, 106701, 180601, 132001, 118101]


# ---------------------------------------------------------------------------
# request fixture (same shape as tests/test_axis_runner.py:21-42)
# ---------------------------------------------------------------------------
def document():
    units = TEAM
    return dict(version=1, units=list(units), stars=[5] * 5, battle_speed=2, auto=True,
        set_by_unit={str(units[0]): True, str(units[1]): False, str(units[2]): True,
                     str(units[3]): True, str(units[4]): False},
        axis=[dict(remaining_seconds=71, unit_id=units[2], action='ub', auto=None, set_by_unit={})])


def request_from_document(doc):
    names = {str(unit): '角色' + str(unit) for unit in doc['units']}
    request = dict(version=1, kind='axis_runner',
        units=[dict(unit_id=unit, name=names[str(unit)]) for unit in doc['units']],
        stars=list(doc['stars']), battle_speed=doc['battle_speed'], auto=doc['auto'],
        set_by_unit=dict(doc['set_by_unit']),
        axis=[dict(remaining_seconds=step['remaining_seconds'], unit_id=step['unit_id'],
                   name=names.get(str(step['unit_id']), 'BOSS'), action=step['action'],
                   auto=step['auto'], set_by_unit=dict(step['set_by_unit']))
              for step in doc['axis']],
        confirmed_for=axis_contract.fingerprint(doc), adapter='axis_runner_v1',
        execution_available=True)
    return axis_contract.validate_request(request)


# ---------------------------------------------------------------------------
# statistics helpers
# ---------------------------------------------------------------------------
def stats(values):
    values = sorted(float(v) for v in values)
    n = len(values)
    if not n:
        return dict(n=0)

    def pct(p):
        return values[min(n - 1, max(0, int(round(p / 100 * (n - 1)))))]

    return dict(n=n, mean=round(sum(values) / n, 2), p50=round(pct(50), 2),
                p95=round(pct(95), 2), max=round(values[-1], 2), min=round(values[0], 2))


def timed(fn, *, reps):
    values = []
    for _ in range(reps):
        start = time.perf_counter()
        fn()
        values.append((time.perf_counter() - start) * 1000)
    return values


# ---------------------------------------------------------------------------
# offline environment: real resource + real pipeline + SavedImages controller
# ---------------------------------------------------------------------------
@dataclass
class Environment:
    calibration: dict
    request: dict
    resource: object
    controller: object
    tasker: object
    runner: object
    image: np.ndarray
    screencap_stats: dict = field(default_factory=dict)
    screencap_times: list = field(default_factory=list)
    stamps: dict = field(default_factory=dict)
    wrappers: list = field(default_factory=list)

    @property
    def characters(self):
        return self.runner.characters


def build_environment():
    # Keep every native log/artefact inside the research directory.
    native.RUNTIME = HERE / 'maa-runtime'
    calibration = axis_calibration.load_calibration()
    request = request_from_document(document())
    resource = native.load_resource()
    image = native.read_image(SAMPLE_DIR / 'battle-ub-ready.png')
    controller = SavedImages([[image]])
    tasker = native.bind(resource, controller)
    runner = axis.NativeAxisRunner(tasker, HERE / 'native-run', request, calibration)
    runner.configure()
    env = Environment(calibration, request, resource, controller, tasker, runner, image)
    instrument_screencap(env)
    return env


def instrument_screencap(env):
    original = env.controller.screencap
    calls = []

    def counted():
        start = time.perf_counter()
        try:
            return original()
        finally:
            calls.append((time.perf_counter() - start) * 1000)

    env.controller.screencap = counted
    env.screencap_times = calls


def install_stamps(env):
    """Wrap the callback's own helpers to time each stage without editing sources."""
    stamps = {}
    characters = env.characters

    def wrap(owner, name, fn):
        def inner(*args, **kwargs):
            start = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                stamps.setdefault(name, []).append((time.perf_counter() - start) * 1000)
        return inner

    originals = []
    for name in ('analyze', '_hit', '_word', '_tp_fraction', '_score'):
        original = getattr(characters, name)
        originals.append((characters, name, original))
        setattr(characters, name, wrap(characters, name, original))
    original_same_frame = axis.same_frame_context
    def same_frame_timed(*args, **kwargs):
        start = time.perf_counter()
        try:
            return original_same_frame(*args, **kwargs)
        finally:
            stamps.setdefault('same_frame_context', []).append(
                (time.perf_counter() - start) * 1000)
    axis.same_frame_context = same_frame_timed
    originals.append((axis, 'same_frame_context', original_same_frame))
    env.stamps = stamps
    env.wrappers = originals


def remove_stamps(env):
    for owner, name, original in env.wrappers:
        setattr(owner, name, original)
    env.wrappers = []


# ---------------------------------------------------------------------------
# waiting-strategy proxies (leave native.run itself untouched)
# ---------------------------------------------------------------------------
class _WaitingJob:
    """Expose ``done`` but resolve it with a different waiting strategy."""

    def __init__(self, job, mode, interval):
        self._job = job
        self._mode = mode
        self._interval = interval
        self.checks = 0

    @property
    def done(self):
        self.checks += 1
        if self._mode == 'wait':
            self._job.wait()
            return True
        if self._mode == 'busy':
            while not self._job.done:
                pass
            return True
        while not self._job.done:
            time.sleep(self._interval)
        return True

    def get(self):
        return self._job.get()

    @property
    def succeeded(self):
        return self._job.succeeded

    @property
    def job_id(self):
        return self._job.job_id


def install_wait_mode(tasker, mode, interval=0.005):
    original = tasker.post_task

    def post(entry, pipeline_override=None):
        if pipeline_override is None:
            job = original(entry)
        else:
            job = original(entry, pipeline_override)
        return _WaitingJob(job, mode, interval)

    tasker.post_task = post

    def restore():
        tasker.post_task = original

    return restore


class _NoopEvidence:
    """Stand-in for ``native._InputEvidence`` to measure the sink's incremental cost."""

    def __init__(self, tasker, entry):
        self.tasker, self.entry = tasker, entry

    def open(self):
        return self

    def close(self):
        pass

    def receipt_proof(self, task_id):
        return dict(source='native_task_events', complete=True, started=True, finished=True,
                    failed=False, recognition_failed=False, action_started=False,
                    non_input_actions=[], task_id=task_id)


def install_noop_evidence(enable):
    original = native._InputEvidence
    if enable:
        native._InputEvidence = _NoopEvidence

    def restore():
        native._InputEvidence = original

    return restore


# ---------------------------------------------------------------------------
# batches
# ---------------------------------------------------------------------------
def run_tick_batch(env, *, reps, warmup, wait_mode='poll', interval=0.005, evidence=True):
    restore_wait = install_wait_mode(env.tasker, wait_mode, interval) if wait_mode else None
    restore_evidence = None if evidence else install_noop_evidence(True)
    env.screencap_times.clear()
    times = []
    pages = []
    try:
        for _ in range(warmup):
            env.runner._tick()
        env.screencap_times.clear()
        if getattr(env, 'stamps', None):
            env.stamps.clear()
        for _ in range(reps):
            start = time.perf_counter()
            detail = env.runner._tick()
            times.append((time.perf_counter() - start) * 1000)
            pages.append(detail.get('page'))
    finally:
        if restore_wait:
            restore_wait()
        if restore_evidence:
            restore_evidence()
    return dict(wait=stats(times), pages=sorted(set(pages)),
                screencaps_per_tick=round(len(env.screencap_times) / reps, 2)
                if env.screencap_times else None,
                screencap=stats(env.screencap_times) if env.screencap_times else None)


def run_node_batch(env, node, *, reps, warmup, wait_mode='wait', interval=0.005):
    restore = install_wait_mode(env.tasker, wait_mode, interval) if wait_mode else None
    times = []
    try:
        for _ in range(warmup):
            native.run(env.tasker, node)
        for _ in range(reps):
            start = time.perf_counter()
            native.run(env.tasker, node)
            times.append((time.perf_counter() - start) * 1000)
    finally:
        if restore:
            restore()
    return stats(times)


# ---------------------------------------------------------------------------
# (b) component probes
# ---------------------------------------------------------------------------
class BenchProbe(CustomRecognition):
    """Custom recognition used only by the benchmark to time one candidate step."""

    ops = {}

    def __init__(self, env):
        super().__init__()
        self.env = env
        self.samples = {}

    def analyze(self, context, argv):
        params = argv.custom_recognition_param
        params = json.loads(params) if isinstance(params, str) else dict(params or {})
        op = params['op']
        image = argv.image
        characters = self.env.characters
        started = time.perf_counter()
        try:
            self.ops[op](self, context, image, characters)
        finally:
            self.samples.setdefault(op, []).append((time.perf_counter() - started) * 1000)
        return self.AnalyzeResult(box=[0, 0, 1, 1], detail={'op': op})


def _frame_ctx(context, image):
    return axis.same_frame_context(context, image)


def operation(name):
    def register(fn):
        BenchProbe.ops[name] = fn
        return fn
    return register


@operation('noop')
def _op_noop(probe, context, image, characters):
    return None


@operation('frame_ctx')
def _op_frame_ctx(probe, context, image, characters):
    _frame_ctx(context, image)


@operation('page')
def _op_page(probe, context, image, characters):
    frame = _frame_ctx(context, image)
    characters._hit(frame, image, 'AXLabel_battle_0')


@operation('clock')
def _op_clock(probe, context, image, characters):
    frame = _frame_ctx(context, image)
    characters._word(frame, image, 'AXBattleClock')


@operation('slots')
def _op_slots(probe, context, image, characters):
    for slot in range(5):
        characters._tp_fraction(image, slot)


@operation('auto')
def _op_auto(probe, context, image, characters):
    for _value, template in characters.battle_auto.items():
        characters._score(image, template, characters.battle['auto_on']['roi'])


@operation('sha256')
def _op_sha(probe, context, image, characters):
    hashlib.sha256(image.tobytes()).hexdigest()


@operation('local_all')
def _op_local_all(probe, context, image, characters):
    for slot in range(5):
        characters._tp_fraction(image, slot)
    for _value, template in characters.battle_auto.items():
        characters._score(image, template, characters.battle['auto_on']['roi'])
    hashlib.sha256(image.tobytes()).hexdigest()


@operation('tick_body')
def _op_tick_body(probe, context, image, characters):
    frame = _frame_ctx(context, image)
    characters._hit(frame, image, 'AXLabel_battle_0')
    try:
        characters._word(frame, image, 'AXBattleClock')
    except RuntimeError:
        pass
    for slot in range(5):
        characters._tp_fraction(image, slot)
    for _value, template in characters.battle_auto.items():
        characters._score(image, template, characters.battle['auto_on']['roi'])
    hashlib.sha256(image.tobytes()).hexdigest()


PROBE_NODE = 'AXBenchProbe'


def probe_node_spec(op, timeout=5000):
    return dict(recognition='Custom', custom_recognition='BenchProbe',
                custom_recognition_param=dict(op=op),
                action='DoNothing', target=True, next=[], timeout=timeout,
                pre_delay=0, post_delay=0, on_error=[])


def install_probe(env):
    if getattr(env, 'probe', None) is not None:
        return env.probe
    probe = BenchProbe(env)
    if not env.resource.register_custom_recognition('BenchProbe', probe):
        raise RuntimeError('BenchProbe registration failed')
    env.probe = probe
    return probe


def bench_probe_ops(env, probe, *, reps, warmup):
    out = {}
    for op in BenchProbe.ops:
        env.resource.override_pipeline({PROBE_NODE: probe_node_spec(op)})
        restore = install_wait_mode(env.tasker, 'wait')  # isolate from the poll quantum
        try:
            for _ in range(warmup):
                native.run(env.tasker, PROBE_NODE)
            probe.samples.pop(op, None)
            times = []
            for _ in range(reps):
                start = time.perf_counter()
                native.run(env.tasker, PROBE_NODE)
                times.append((time.perf_counter() - start) * 1000)
        finally:
            restore()
        out[op] = dict(end_to_end=stats(times), in_callback=stats(probe.samples.get(op, [])))
    return out


# ---------------------------------------------------------------------------
# event-count / reco-id sinks
# ---------------------------------------------------------------------------
class CountingSink(EventSink):
    def __init__(self, label):
        self.label = label
        self.messages = []

    def _on_raw_notification(self, handle, message, detail):
        self.messages.append((self.label, message))


class RecoIdSink(EventSink):
    def __init__(self, label):
        self.label = label
        self.ids = []

    def _on_raw_notification(self, handle, message, detail):
        if message.startswith('Node.Recognition.') and message.endswith(('Succeeded', 'Failed')):
            self.ids.append((self.label, detail.get('task_id'), detail.get('reco_id'),
                             detail.get('name')))


def _attach_pair(tasker, factory):
    """Native node events arrive on the context sink; task events on both."""
    sinks = [factory('tasker'), factory('context')]
    ids = []
    for add, sink in ((tasker.add_sink, sinks[0]), (tasker.add_context_sink, sinks[1])):
        sink_id = add(sink)
        if sink_id is not None:
            ids.append(sink_id)
    return sinks, ids


def _detach_pair(tasker, ids):
    removers = (tasker.remove_sink, tasker.remove_context_sink)
    for remove, sink_id in zip(removers, ids):
        try:
            remove(sink_id)
        except Exception:  # noqa: BLE001 - teardown best effort
            pass


def count_events_for_one_tick(env):
    sinks, ids = _attach_pair(env.tasker, CountingSink)
    try:
        native.run(env.tasker, 'AXBattleTick')
    finally:
        _detach_pair(env.tasker, ids)
    counts = {}
    for label, message in (row for sink in sinks for row in sink.messages):
        counts.setdefault(label, {})
        counts[label][message] = counts[label].get(message, 0) + 1
    return counts


def capture_recognition_detail(env, debug_label):
    """One tick with extra sinks so the raw/draw image cache can be inspected."""
    sinks, ids = _attach_pair(env.tasker, RecoIdSink)
    try:
        receipt = native.run(env.tasker, 'AXBattleTick')
    finally:
        _detach_pair(env.tasker, ids)
    rows = []
    seen = set()
    for _label, task_id, reco_id, name in (row for sink in sinks for row in sink.ids):
        if reco_id in seen:
            continue
        seen.add(reco_id)
        try:
            detail = env.tasker.get_recognition_detail(reco_id)
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            rows.append(dict(name=name, reco_id=reco_id, error=type(exc).__name__))
            continue
        rows.append(dict(name=name, reco_id=reco_id, hit=bool(detail.hit),
                         raw_detail_keys=sorted(detail.raw_detail)
                         if isinstance(detail.raw_detail, dict) else str(type(detail.raw_detail)),
                         raw_image=None if detail.raw_image is None else list(detail.raw_image.shape),
                         draws=None if getattr(detail, 'draws', None) is None else len(detail.draws)))
    cached = env.tasker.controller.cached_image
    return dict(label=debug_label, receipt_nodes=receipt['nodes'], recognitions=rows,
                cached_image=None if cached is None else list(cached.shape),
                detail=axis._detail(receipt))


# ---------------------------------------------------------------------------
# (b) micro benchmarks that do not need a callback context
# ---------------------------------------------------------------------------
class OfflineParts:
    def __init__(self, env):
        self.env = env
        self.last_reco = None

    def capture_task_detail(self):
        job = self.env.tasker.post_task('AXBattleTick')
        job.wait()
        return job.get()

    def bench(self, *, reps):
        env = self.env
        characters = env.characters
        image = env.image
        frame = image
        calibration = env.calibration
        out = {}

        out['screencap_python'] = stats(timed(env.controller.screencap, reps=reps))

        def job_screencap():
            job = env.controller.post_screencap()
            job.wait()
            return job.get()
        out['screencap_controller_job'] = stats(timed(job_screencap, reps=reps))

        out['frame_sha256'] = stats(timed(
            lambda: hashlib.sha256(frame.tobytes()).hexdigest(), reps=reps))

        def tp_all():
            for slot in range(5):
                characters._tp_fraction(frame, slot)
        out['ub_slots_5x'] = stats(timed(tp_all, reps=reps))

        auto_roi = characters.battle['auto_on']['roi']

        def auto_both():
            for _value, template in characters.battle_auto.items():
                characters._score(frame, template, auto_roi)
        out['auto_template_2x'] = stats(timed(auto_both, reps=reps))

        label = calibration['pages']['battle']['labels'][0]
        page_template = axis._load_image(native.RESOURCE / 'image' / label['template'])
        page_roi = label['roi']
        page_score = local_template_score(frame, page_template, page_roi)
        out['page_label_local_template'] = dict(
            score=round(page_score, 4),
            ms=stats(timed(lambda: local_template_score(frame, page_template, page_roi),
                           reps=reps)))

        clock_reader = ClockDigits(
            calibration, templates=build_digit_templates(
                calibration, BATTLE_SAMPLES, BATTLE_CLOCK_TRUTH)[0])
        out['clock_digit_read'] = dict(
            text=clock_reader.read(frame), ms=stats(timed(lambda: clock_reader.read(frame),
                                                          reps=reps)))
        x, y, width, height = calibration['pages']['battle']['fields']['remaining_seconds']
        out['clock_roi_sha256'] = stats(timed(
            lambda: hashlib.sha256(frame[y:y + height, x:x + width].tobytes()).hexdigest(),
            reps=reps))

        detail = self.capture_task_detail()
        receipt = native._receipt(detail, native_ok=True, tasker_inited=True, task_id=1,
                                  tasker=env.tasker, check=lambda: None)
        tick_detail = axis._detail(receipt)
        out['detail_json_roundtrip'] = stats(timed(
            lambda: json.loads(json.dumps(tick_detail, ensure_ascii=False)), reps=reps))

        out['native_receipt_convert'] = stats(timed(
            lambda: native._receipt(detail, native_ok=True, tasker_inited=True,
                                    task_id=1, tasker=env.tasker,
                                    check=lambda: None), reps=reps))

        def receipt_and_check():
            native._receipt(detail, native_ok=True, tasker_inited=True, task_id=1,
                            tasker=env.tasker,
                            check=lambda: native._check_receipt(env.tasker))
        out['native_receipt_convert_with_check'] = stats(timed(receipt_and_check, reps=reps))

        receipt = native._receipt(detail, native_ok=True, tasker_inited=True, task_id=1,
                                  tasker=env.tasker, check=lambda: None)
        player_log.close()
        out['player_log_observe_unconfigured'] = stats(timed(
            lambda: player_log.observe(receipt, 'AXBattleTick'), reps=reps))
        rows = []
        player_log.configure(HERE, 'a' * 32, 'axis', rows.append)
        try:
            out['player_log_observe_configured_emit'] = stats(timed(
                lambda: player_log.observe(receipt, 'AXBattleTick'), reps=reps))
        finally:
            player_log.close()

        def evidence_open_close():
            evidence = native._InputEvidence(env.tasker, 'AXBattleTick')
            evidence.open()
            evidence.close()
        out['input_evidence_open_close'] = stats(timed(evidence_open_close, reps=reps))
        out['receipt_nodes'] = receipt['nodes']
        out['tick_detail'] = tick_detail
        return out


# ---------------------------------------------------------------------------
# (c) cheap local read chain
# ---------------------------------------------------------------------------
def local_template_score(frame, template, roi):
    x, y, width, height = roi
    crop = frame[y:y + height, x:x + width]
    if crop.shape[0] != template.shape[0] or crop.shape[1] != template.shape[1]:
        score = cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))[1]
        return float(score)
    score = cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED)[0][0]
    return float(score)


class ClockDigits:
    """Feasibility prototype: read 'M:SS' from the clock ROI with digit templates.

    This is NOT claimed production-equivalent: the bundled corpus has seven
    frames, the glyph renderer may change between builds, and the digits
    4/6/8 never appear in it. See README.md.
    """

    # band inside the calibrated clock ROI where the glyphs live
    BAND = (9, 32, 0, 52)
    NORMALIZED = (12, 18)
    THRESHOLD = 150

    def __init__(self, calibration, *, templates=None):
        self.roi = calibration['pages']['battle']['fields']['remaining_seconds']
        self.templates = {int(key): [np.asarray(mask, dtype=np.uint8) for mask in value]
                          for key, value in (templates or {}).items()}
        self.coverage = sorted(self.templates)

    def _glyphs(self, frame):
        x, y, width, height = self.roi
        crop = frame[y:y + height, x:x + width]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        top, bottom, left, right = self.BAND
        band = gray[top:bottom, left:right]
        mask = (band < self.THRESHOLD).astype(np.uint8)
        columns = mask.any(axis=0)
        runs = []
        start = None
        for index, value in enumerate(columns):
            if value and start is None:
                start = index
            elif not value and start is not None:
                runs.append([start, index - 1])
                start = None
        if start is not None:
            runs.append([start, len(columns) - 1])
        merged = []
        for run in runs:
            if merged and run[0] - merged[-1][1] <= 1:
                merged[-1][1] = run[1]
            else:
                merged.append(run)
        boxes = []
        for a, b in merged:
            rows = np.where(mask[:, a:b + 1].any(axis=1))[0]
            if not len(rows):
                continue
            boxes.append((a, b, int(rows.min()), int(rows.max())))
        if len(boxes) != 4:
            return None, mask, boxes
        colon = boxes[1]
        # The colon renders as two dots: a much shorter glyph than any digit.
        if not 6 <= colon[3] - colon[2] <= 11:
            return None, mask, boxes
        glyphs = []
        for index in (0, 2, 3):
            a, b, top_row, bottom_row = boxes[index]
            glyph = mask[top_row:bottom_row + 1, a:b + 1]
            glyph = cv2.resize(glyph.astype(np.float32), self.NORMALIZED,
                               interpolation=cv2.INTER_AREA)
            glyphs.append((glyph > .5).astype(np.uint8))
        return glyphs, mask, boxes

    @staticmethod
    def _iou(left, right):
        inter = np.logical_and(left, right).sum()
        union = np.logical_or(left, right).sum()
        return float(inter / union) if union else 0.0

    def classify(self, glyph):
        best_digit, best_score = None, 0.0
        for digit, masks in self.templates.items():
            for mask in masks:
                score = self._iou(glyph, mask)
                if score > best_score:
                    best_digit, best_score = digit, score
        return best_digit, round(best_score, 3)

    def read(self, frame):
        glyphs, _mask, _boxes = self._glyphs(frame)
        if glyphs is None or not self.templates:
            return None
        digits = []
        for glyph in glyphs:
            digit, _score = self.classify(glyph)
            if digit is None:
                return None
            digits.append(digit)
        minute, tens, ones = digits
        if minute not in (0, 1) or tens > 5 or ones > 9:
            return None
        seconds = minute * 60 + tens * 10 + ones
        if not 0 <= seconds <= 90:
            return None
        return seconds

    def read_text(self, frame):
        seconds = self.read(frame)
        if seconds is None:
            return None
        return f'{seconds // 60}:{seconds % 60:02d}'

    def read_digits(self, frame):
        glyphs, _mask, _boxes = self._glyphs(frame)
        if glyphs is None:
            return None
        digits = [self.classify(glyph)[0] for glyph in glyphs]
        return None if any(digit is None for digit in digits) else digits


def build_digit_templates(calibration, names, truth):
    """Extract glyph templates labelled by the native-OCR clock ground truth."""
    reader = ClockDigits(calibration)
    templates = {}
    segmentation = {}
    for name in names:
        frame = native.read_image(SAMPLE_DIR / name)
        glyphs, _mask, boxes = reader._glyphs(frame)
        segmentation[name] = list(boxes)
        if glyphs is None:
            continue
        text = truth[name]
        digits = [int(text[0]), int(text[2]), int(text[3])]
        for glyph, digit in zip(glyphs, digits):
            templates.setdefault(digit, []).append(glyph)
    return templates, segmentation


def local_page(frame, _calibration, page_templates):
    """Local hot-path page test: battle HUD label hit vs not-battle."""
    if any(local_template_score(frame, template, roi) >= .9
           for template, roi in page_templates['battle']):
        return 'battle'
    return 'not-battle'


def cheap_chain_read(frame, *, calibration, characters, page_templates, clock_reader,
                     with_clock=True, with_sha=True):
    """One frame -> page / 5 UB slots / AUTO / clock; local cv2 only.

    ``page`` is 'battle' when the battle HUD label matches, otherwise 'unknown'
    (a result-page confirmation still needs OCR in production).
    """
    battle = local_page(frame, calibration, page_templates) == 'battle'
    page = 'battle' if battle else 'unknown'
    result = dict(page=page, paused=False, result=False,
                  remaining_seconds=None, ub_ready=None, ub_fractions=None, auto=None)
    if battle:
        fractions = [characters._tp_fraction(frame, slot) for slot in range(5)]
        result['ub_fractions'] = [round(value, 3) for value in fractions]
        result['ub_ready'] = [True if value >= characters.tp_ready else
                              False if value <= characters.tp_idle else None
                              for value in fractions]
        auto = [value for value, template in characters.battle_auto.items()
                if (score := characters._score(frame, template,
                                               characters.battle['auto_on']['roi']))
                is not None and score >= .9]
        result['auto'] = auto[0] if len(auto) == 1 else None
        if with_clock:
            result['remaining_seconds'] = clock_reader.read(frame)
    if with_sha:
        result['frame_pixel_sha256'] = hashlib.sha256(frame.tobytes()).hexdigest()
    return result


def page_templates_from(calibration):
    # Only the battle menu label is a TemplateMatch; the result page is OCR in the
    # production pipeline, so a local prototype can only fast-path "battle vs not".
    battle = [(axis._load_image(native.RESOURCE / 'image' / label['template']), label['roi'])
              for label in calibration['pages']['battle']['labels'][:1]]
    return dict(battle=battle, result=[])


def native_tick_isolated(env, image):
    """Run the real AXBattleTick on one saved frame with a fresh tasker."""
    controller = SavedImages([[image]])
    tasker = native.bind(env.resource, controller)
    try:
        receipt = native.run(tasker, 'AXBattleTick')
        return axis._detail(receipt)
    finally:
        try:
            tasker.post_stop().wait()
        except Exception:  # noqa: BLE001 - teardown best effort
            pass


# ---------------------------------------------------------------------------
# main benchmark
# ---------------------------------------------------------------------------
def percentile_text(summary):
    if not summary.get('n'):
        return 'n=0'
    return (f"{summary['mean']:.1f} / {summary['p50']:.1f} / "
            f"{summary['p95']:.1f} / {summary['max']:.1f}")


def phase_bench(env, *, label, reps, warmup, quick):
    """All sections for one DebugMode configuration."""
    phase = dict(label=label)
    # --- (a) end-to-end tick + waiting strategies -------------------------
    tick_variants = {
        'poll50 (production dev path)': dict(wait_mode='poll'),
        'job.wait()': dict(wait_mode='wait'),
        'poll1ms': dict(wait_mode='custom', interval=0.001),
        'poll5ms': dict(wait_mode='custom', interval=0.005),
        'poll10ms': dict(wait_mode='custom', interval=0.010),
        'busy-poll (native task floor)': dict(wait_mode='busy'),
        'no _InputEvidence sink': dict(wait_mode='poll', evidence=False),
    }
    if quick:
        tick_variants = {key: value for key, value in tick_variants.items()
                         if key in ('poll50 (production dev path)', 'job.wait()',
                                    'busy-poll (native task floor)')}
    phase['tick'] = {}
    for name, options in tick_variants.items():
        mode = options.get('wait_mode')
        result = run_tick_batch(env, reps=reps, warmup=warmup,
                                wait_mode=None if mode == 'poll' else mode,
                                interval=options.get('interval', 0.005),
                                evidence=options.get('evidence', True))
        phase['tick'][name] = result
        print(f'  [{label}] tick {name}: {percentile_text(result["wait"])} ms', flush=True)

    # --- event counts per tick -------------------------------------------
    phase['events_per_tick'] = count_events_for_one_tick(env)

    # --- (b) probe breakdown ---------------------------------------------
    probe = install_probe(env)
    phase['probe'] = bench_probe_ops(env, probe, reps=max(10, reps), warmup=warmup)
    for op, row in phase['probe'].items():
        print(f'  [{label}] probe {op}: e2e {percentile_text(row["end_to_end"])} '
              f'| in-callback {percentile_text(row["in_callback"])} ms', flush=True)

    # --- in-callback tick stamps -----------------------------------------
    install_stamps(env)
    try:
        # job.wait() so the end-to-end number in this batch is not quantised by
        # the poll loop; the analyse/callback split is what matters here.
        batch = run_tick_batch(env, reps=reps, warmup=warmup, wait_mode='wait')
    finally:
        remove_stamps(env)
    stamps = env.stamps
    phase['in_callback'] = {name: stats(values) for name, values in stamps.items()}
    phase['in_callback']['__tick_end_to_end'] = batch['wait']
    tick_analyze = phase['in_callback'].get('analyze', {})
    phase['in_callback_per_tick'] = dict(
        analyze_mean=tick_analyze.get('mean'),
        page_mean=phase['in_callback'].get('_hit', {}).get('mean'),
        clock_mean=phase['in_callback'].get('_word', {}).get('mean'),
        slot_mean_each=phase['in_callback'].get('_tp_fraction', {}).get('mean'),
        slots_per_tick=len(stamps.get('_tp_fraction', [])) / reps if reps else None,
        auto_mean_each=phase['in_callback'].get('_score', {}).get('mean'),
        auto_per_tick=len(stamps.get('_score', [])) / reps if reps else None,
        same_frame_context_mean=phase['in_callback'].get('same_frame_context', {}).get('mean'),
    )
    print(f'  [{label}] in-callback analyze: '
          f'{percentile_text(tick_analyze)} ms', flush=True)

    # --- micro parts -----------------------------------------------------
    phase['parts'] = OfflineParts(env).bench(reps=max(20, reps))

    # --- DebugMode evidence availability --------------------------------
    phase['evidence'] = capture_recognition_detail(env, label)

    # --- custom-node floor ----------------------------------------------
    env.resource.override_pipeline({'AXBenchNoop': dict(
        recognition='DirectHit', action='DoNothing', next=[], timeout=1000,
        pre_delay=0, post_delay=0)})
    phase['node_floor'] = dict(
        wait=run_node_batch(env, 'AXBenchNoop', reps=reps, warmup=warmup, wait_mode='wait'),
        poll50=run_node_batch(env, 'AXBenchNoop', reps=reps, warmup=warmup, wait_mode=None))
    print(f'  [{label}] DirectHit node floor: '
          f'{percentile_text(phase["node_floor"]["wait"])} ms', flush=True)
    return phase


def paired_section(env, *, reps, warmup, pairs):
    """Interleaved A/B blocks: shared host load and drift hit both sides equally."""
    def block(**options):
        return run_tick_batch(env, reps=reps, warmup=warmup, **options)

    def delta_summary(rows):
        diffs = sorted(round(right - left, 2) for left, right in rows)
        n = len(diffs)
        def pct(p):
            return diffs[min(n - 1, max(0, int(round(p / 100 * (n - 1)))))]

        return dict(n=n, mean=round(sum(diffs) / n, 2), p50=round(pct(50), 2),
                    max=round(diffs[-1], 2), min=round(diffs[0], 2))

    out = {}
    rows = []
    for _ in range(pairs):
        poll = block(wait_mode=None)['wait']['p50']
        wait = block(wait_mode='wait')['wait']['p50']
        rows.append((poll, wait))
    out['poll50_vs_job_wait'] = dict(
        pairs=[dict(poll50=a, job_wait=b) for a, b in rows],
        delta_ms=delta_summary(rows), note='delta = job.wait - poll50')
    print(f'  [paired] poll50 vs job.wait delta: {out["poll50_vs_job_wait"]["delta_ms"]}',
          flush=True)

    rows = []
    for _ in range(pairs):
        with_sink = block(wait_mode=None)['wait']['p50']
        without = block(wait_mode=None, evidence=False)['wait']['p50']
        rows.append((with_sink, without))
    out['input_evidence_sink'] = dict(
        pairs=[dict(with_sink=a, no_sink=b) for a, b in rows],
        delta_ms=delta_summary(rows), note='delta = no-sink - with-sink')
    print(f'  [paired] InputEvidence sink delta: {out["input_evidence_sink"]["delta_ms"]}',
          flush=True)

    rows = []
    for _ in range(pairs):
        Tasker.set_debug_mode(False)
        off = block(wait_mode='wait')['wait']['p50']
        Tasker.set_debug_mode(True)
        on = block(wait_mode='wait')['wait']['p50']
        rows.append((off, on))
    out['debug_off_vs_on_job_wait'] = dict(
        pairs=[dict(off=a, on=b) for a, b in rows],
        delta_ms=delta_summary(rows), note='delta = DebugMode on - off')
    print(f'  [paired] DebugMode on vs off (job.wait) delta: '
          f'{out["debug_off_vs_on_job_wait"]["delta_ms"]}', flush=True)
    return out


def cheap_section(env, *, reps):
    calibration = env.calibration
    characters = env.characters
    page_templates = page_templates_from(calibration)
    templates, segmentation = build_digit_templates(calibration, BATTLE_SAMPLES,
                                                    BATTLE_CLOCK_TRUTH)
    clock_reader = ClockDigits(calibration, templates=templates)

    # native ground truth for the 7 battle frames (fresh tasker per frame)
    native_details = {}
    for name in BATTLE_SAMPLES:
        image = native.read_image(SAMPLE_DIR / name)
        native_details[name] = native_tick_isolated(env, image)

    # cheap-chain accuracy on the 7 battle frames
    rows = []
    for name in BATTLE_SAMPLES:
        image = native.read_image(SAMPLE_DIR / name)
        cheap = cheap_chain_read(image, calibration=calibration, characters=characters,
                                 page_templates=page_templates, clock_reader=clock_reader)
        native_detail = native_details[name]
        rows.append(dict(name=name, truth_clock=BATTLE_CLOCK_TRUTH[name],
                         native_clock=native_detail.get('remaining_seconds'),
                         native_page=native_detail.get('page'),
                         cheap_page=cheap['page'], cheap_clock=cheap['remaining_seconds'],
                         native_ready=native_detail.get('ub_ready'),
                         cheap_ready=cheap['ub_ready'],
                         native_auto=native_detail.get('auto'), cheap_auto=cheap['auto'],
                         match=dict(page=cheap['page'] == native_detail.get('page'),
                                    clock=cheap['remaining_seconds'] == native_detail.get('remaining_seconds'),
                                    ready=cheap['ub_ready'] == native_detail.get('ub_ready'),
                                    auto=cheap['auto'] == native_detail.get('auto'))))

    # local hot-path page classification over every reviewed sample vs the
    # calibration page: battle frames must hit, everything else must miss.
    page_rows = []
    for entry in calibration['samples']:
        image = native.read_image(ROOT / entry['path'])
        found = local_page(image, calibration, page_templates)
        expected = 'battle' if entry['page'] == 'battle' else 'not-battle'
        page_rows.append(dict(path=entry['path'], calibration_page=entry['page'],
                              local=found, expected=expected, match=found == expected))

    # leave-one-out digit accuracy
    digit_rows = []
    testable_instances = 0
    testable_correct = 0
    for hold in BATTLE_SAMPLES:
        hold_templates, _seg = build_digit_templates(
            calibration, [name for name in BATTLE_SAMPLES if name != hold], BATTLE_CLOCK_TRUTH)
        reader = ClockDigits(calibration, templates=hold_templates)
        image = native.read_image(SAMPLE_DIR / hold)
        got = reader.read_text(image)
        want = BATTLE_CLOCK_TRUTH[hold]
        want_digits = [int(want[0]), int(want[2]), int(want[3])]
        got_digits = reader.read_digits(image)
        classes = []
        for want_digit, got_digit in zip(want_digits, got_digits or [None] * 3):
            covered = want_digit in hold_templates
            if covered:
                testable_instances += 1
                testable_correct += got_digit == want_digit
            classes.append(dict(want=want_digit, got=got_digit, template_covered=covered))
        digit_rows.append(dict(name=hold, want=want, got=got, match=got == want,
                               digits=classes,
                               digits_missing_templates=sorted(
                                   set(want_digits) - set(hold_templates))))
    digit_instances = sum(3 for _ in digit_rows)
    missing_instances = sum(len(row['digits_missing_templates']) for row in digit_rows)

    # timing of the local chain
    image = native.read_image(SAMPLE_DIR / 'battle-ub-ready.png')
    reader_full = ClockDigits(calibration, templates=templates)

    def chain_full():
        cheap_chain_read(image, calibration=calibration, characters=characters,
                         page_templates=page_templates, clock_reader=reader_full)

    def chain_no_sha():
        cheap_chain_read(image, calibration=calibration, characters=characters,
                         page_templates=page_templates, clock_reader=reader_full,
                         with_sha=False)

    def chain_no_clock():
        cheap_chain_read(image, calibration=calibration, characters=characters,
                         page_templates=page_templates, clock_reader=reader_full,
                         with_clock=False, with_sha=False)

    timing = dict(
        full=stats(timed(chain_full, reps=reps)),
        without_sha256=stats(timed(chain_no_sha, reps=reps)),
        page_slots_auto_only=stats(timed(chain_no_clock, reps=reps)),
        screencap_python=stats(timed(env.controller.screencap, reps=reps)),
    )
    return dict(battle=native_details, rows=rows, pages=page_rows, digits=digit_rows,
                digit_instances=digit_instances,
                digit_testable=testable_instances,
                digit_testable_correct=testable_correct,
                digit_missing=missing_instances,
                template_coverage=sorted(templates),
                segmentation=segmentation, timing=timing,
                page_classes=dict(
                    battle=sum(1 for row in page_rows if row['expected'] == 'battle'),
                    not_battle=sum(1 for row in page_rows if row['expected'] == 'not-battle'),
                    match=sum(1 for row in page_rows if row['match'])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reps', type=int, default=30)
    parser.add_argument('--warmup', type=int, default=5)
    parser.add_argument('--out', type=Path, default=HERE / 'results.json')
    parser.add_argument('--mode', choices=('both', 'off', 'on'), default='both')
    parser.add_argument('--quick', action='store_true', help='small smoke run')
    args = parser.parse_args()
    if args.quick:
        args.reps = min(args.reps, 5)
        args.warmup = min(args.warmup, 2)

    started = time.time()
    native.RUNTIME = HERE / 'maa-runtime'
    env = build_environment()
    print(f'env ready: image={env.image.shape} reps={args.reps} warmup={args.warmup}',
          flush=True)

    results = dict(schema='axis-readchain-bench-v1', reps=args.reps, warmup=args.warmup,
                    python=sys.version.split()[0], platform=platform.platform(),
                    cpu_count=os.cpu_count(), note=(
                        'Offline SavedImages replay: the real ADB screencap is NOT included. '
                        'Benchmarks may have been collected while other offline experiments ran '
                        'on the same host; use the paired A/B numbers for load-sensitive deltas.'),
                    debug_mode={}, phases=[],
                    calibration=str(SAMPLE_DIR), cwd=str(Path.cwd()))

    phases = []
    if args.mode in ('both', 'off'):
        phases.append(('off', False))
    if args.mode in ('both', 'on'):
        phases.append(('on', True))
    for label, debug in phases:
        print(f'=== phase {label}: DebugMode={debug} ===', flush=True)
        print('  set_debug_mode', Tasker.set_debug_mode(debug),
              'set_reco_image_cache_limit', Tasker.set_reco_image_cache_limit(16), flush=True)
        phase = phase_bench(env, label=label, reps=args.reps, warmup=args.warmup,
                            quick=args.quick)
        results['phases'].append(phase)
        results['debug_mode'][label] = debug

    if not args.quick:
        print('=== paired A/B (interleaved blocks) ===', flush=True)
        results['paired'] = paired_section(env, reps=5, warmup=2, pairs=3)

    if args.mode in ('both', 'off'):
        Tasker.set_debug_mode(False)  # dev-direct baseline for the prototype validation
        Tasker.set_reco_image_cache_limit(16)
        print('=== cheap read-chain prototype (DebugMode off) ===', flush=True)
        results['cheap'] = cheap_section(env, reps=max(20, args.reps))
        for row in results['cheap']['rows']:
            print('  cheap', row['name'], row['match'], 'clock', row['cheap_clock'],
                  'native', row['native_clock'], flush=True)
        print('  page classification', results['cheap']['page_classes'], flush=True)
        print('  digit leave-one-out', [row['got'] for row in results['cheap']['digits']],
              'testable', results['cheap']['digit_testable'],
              'correct', results['cheap']['digit_testable_correct'], flush=True)
        for name, summary in results['cheap']['timing'].items():
            print(f'  cheap {name}: {percentile_text(summary)} ms', flush=True)

    results['elapsed_s'] = round(time.time() - started, 1)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str),
                        encoding='utf-8')
    print(f'wrote {args.out} in {results["elapsed_s"]}s', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:  # noqa: BLE001 - keep the trace for the report
        traceback.print_exc()
        raise

