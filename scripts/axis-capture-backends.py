"""Read-only ADB screencap backend A/B for the axis battle HUD.

Measures the five screencap backends MAA can request for the *same* fixed
device: Encode, RawWithGzip, RawByNetcat, MinicapStream and EmulatorExtras.
Only screenshots are posted (input methods are None, so the controller cannot
send any click/swipe/key); the game state is never changed.

EmulatorExtras needs the emulator SDK configuration: pass ``--mumu-path`` (and
optionally ``--mumu-lib``/``--mumu-index``/``--mumu-clone``/``--mumu-package``)
or the backend fails at connection time with "cannot find any method to
screencap".  Example::

    python scripts/axis-capture-backends.py --methods emulator-extras \\
        --mumu-path "D:/Program Files/Netease/MuMu Player 12" --mumu-index 0

Put the game on the battle screen before running if you want the optional clock
OCR / HUD check (``--ocr``); the timing numbers do not depend on the page.

Run from the repository root with the runtime Python:

    python scripts/axis-capture-backends.py --serial 127.0.0.1:16384
    python scripts/axis-capture-backends.py --serial 127.0.0.1:16384 --ocr

Outputs ``.runtime/capture-backends/<timestamp>/`` with ``report.json``, one
full frame and one 4x clock crop per backend. This is a development probe; the
product paths never create an extra controller.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import statistics
import sys
import time

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from pcr_maa import axis_calibration, capture_backend, native
from pcr_maa.replay import SavedImages

HUD = (720, 1280, 3)
DEFAULT_ADB = 'D:/Program Files/Netease/MuMu Player 12/shell/adb.exe'
DEFAULT_SERIAL = '127.0.0.1:16384'
SELECTED = re.compile(r'The fastest method is (\w+) \[cost=(\d+)ms\]')
CLOCK = re.compile(r'^(?:1[:：][0-5][0-9]|0[:：][0-5][0-9])$')
# One entry per protocol backend; names/masks live in the shared module.
METHODS = tuple((name, MaaAdbScreencapMethodEnum(capture_backend.screencap_mask(name)))
    for name in capture_backend.ALL)


def percentile(values, fraction):
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def wait_precise(job, seconds):
    """Wait for one native job with a 1 ms poll.

    ``native.wait_job`` polls at 50 ms, which floors every fast backend at
    ~50 ms and hides exactly the difference this probe exists to measure.
    The deadline is still enforced; the job is never waited on unconstrained.
    """
    deadline = time.perf_counter() + seconds
    while not job.done:
        if time.perf_counter() >= deadline:
            raise TimeoutError(f'Native job exceeded {seconds} seconds')
        time.sleep(.001)
    return job


def log_window(path, start):
    try:
        with Path(path).open('rb') as stream:
            stream.seek(start)
            return stream.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return []


def selected_backend(lines):
    """The framework's own speed-test pick inside this connection's log window."""
    for line in reversed(lines):
        match = SELECTED.search(line)
        if match is not None:
            return dict(method=match[1], cost_ms=int(match[2]))
    return None


def clock_crop(calibration, frame):
    x, y, width, height = calibration['pages']['battle']['fields']['remaining_seconds']
    if frame.shape[0] < y + height or frame.shape[1] < x + width:
        return None
    crop = frame[y:y + height, x:x + width]
    return cv2.resize(crop, (width * 4, height * 4), interpolation=cv2.INTER_NEAREST)


def axis_replay(calibration):
    """Offline Tasker carrying the production axis pipeline for the HUD read.

    The probe's plain resource has no ``AXBattleClock``/``AXBattleTick`` nodes,
    so without this binding the HUD check silently reports nulls for every
    backend.  ``--ocr`` therefore binds one offline Tasker, registers the real
    ``AxisCharacters`` callback, and swaps the captured frame between backends.
    """
    from pcr_maa.axis_runner_native import AxisCharacters, build_pipeline
    from pcr_maa.labyrinth.character_recognition import load_character_pack
    entries, _images, _ = load_character_pack()
    units = [int(entry['character_id']) * 100 + 1 for entry in entries[:5]]
    request = dict(units=[dict(unit_id=uid, name='probe') for uid in units],
        set_by_unit={str(uid): False for uid in units})
    controller = SavedImages([[None]])
    tasker = native.bind(native.load_resource(), controller)
    if tasker.resource.override_pipeline(build_pipeline(calibration)) is False:
        raise RuntimeError('probe_axis_pipeline_rejected')
    characters = AxisCharacters(request, calibration)
    if not tasker.resource.register_custom_recognition('AxisCharacters', characters):
        raise RuntimeError('probe_axis_callback_rejected')
    return tasker, controller, characters


def hud_check(replay, calibration, frame):
    """Clock OCR and HUD read on the captured frame with the offline replay path."""
    if frame is None or frame.shape != HUD:
        return dict(available=False, reason='frame_not_1280x720')
    tasker, controller, characters = replay
    controller.stages[0][0] = frame
    controller.stage = 0
    controller.frame = 0
    # Each backend frame is an independent read: no clock reuse from the NCC
    # cache and no gauge-drop baseline carried over from the previous backend.
    characters.tick_gauges = None
    characters.clock_read = None
    try:
        receipt = native.run(tasker, 'AXBattleClock')
        node = receipt['nodes'][-1]['recognition']['best'] if receipt['nodes'] else {}
        text = node.get('text')
        clock = dict(text=text, score=node.get('score'),
            valid=type(text) is str and CLOCK.fullmatch(text) is not None)
        tick = native.run(tasker, 'AXBattleTick')
        node = tick['nodes'][-1]['recognition']['best'] if tick['nodes'] else {}
        detail = node.get('detail')
        detail = json.loads(detail) if type(detail) is str else detail
        detail = detail if type(detail) is dict else {}
        clock['tick'] = dict(page=detail.get('page'),
            remaining_seconds=detail.get('remaining_seconds'),
            auto=detail.get('auto'), ub_fractions=detail.get('ub_fractions'))
        return clock
    except Exception as exc:
        return dict(available=False, reason=str(exc) or type(exc).__name__)


def extras_config(args):
    """MuMu EmulatorExtras config; None keeps Maa's default (extras disabled)."""
    if args.mumu_path is None:
        return None
    mumu = dict(enable=True, path=args.mumu_path, index=args.mumu_index,
        app_package=args.mumu_package, app_cloned_index=args.mumu_clone)
    if args.mumu_lib is not None:
        mumu['lib'] = args.mumu_lib
    return dict(extras=dict(mumu=mumu))


def measure(method, mask, args, log_path, out, config=None):
    result = dict(name=method, requested_mask=int(mask), frames=args.frames)
    start = Path(log_path).stat().st_size if Path(log_path).is_file() else 0
    controller = None
    try:
        controller = AdbController(args.adb, args.serial, mask, MaaAdbInputMethodEnum.Null,
            config=config)
        if not controller.set_screenshot_target_short_side(720):
            raise RuntimeError('cannot_set_720_short_side')
        began = time.perf_counter()
        connection = wait_precise(controller.post_connection(), args.timeout)
        result['connect_ms'] = round((time.perf_counter() - began) * 1000, 1)
        if not connection.succeeded:
            raise RuntimeError('connection_failed')
        result['connected'] = True
        window = log_window(log_path, start)
        result['selected'] = selected_backend(window)
        for _ in range(args.warmup):
            wait_precise(controller.post_screencap(), args.timeout)
        times, frame = [], None
        for _ in range(args.frames):
            began = time.perf_counter()
            capture = wait_precise(controller.post_screencap(), args.timeout)
            elapsed = (time.perf_counter() - began) * 1000
            if not capture.succeeded:
                raise RuntimeError('screencap_failed')
            image = capture.get()
            if image is None:
                raise RuntimeError('screencap_empty')
            times.append(elapsed)
            frame = image
        result.update(mean_ms=round(statistics.fmean(times), 1),
            p50_ms=round(percentile(times, .5), 1), p95_ms=round(percentile(times, .95), 1),
            max_ms=round(max(times), 1), fps=round(1000 / statistics.fmean(times), 1))
        result['frame_shape'] = list(frame.shape)
        if frame is not None:
            full = out / (method + '.png')
            native.write_png(full, frame)
            result['frame_png'] = str(full)
            crop = clock_crop(args.calibration, frame)
            if crop is not None:
                path = out / (method + '-clock.png')
                native.write_png(path, crop)
                result['clock_png'] = str(path)
            if args.ocr:
                result['hud'] = hud_check(args.replay, args.calibration, frame)
    except Exception as exc:
        result['error'] = str(exc) or type(exc).__name__
    finally:
        if controller is not None:
            try:
                native.wait_job(controller.post_inactive(), seconds=5)
            except Exception:
                pass
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adb', default=DEFAULT_ADB)
    parser.add_argument('--serial', default=DEFAULT_SERIAL)
    parser.add_argument('--frames', type=int, default=15)
    parser.add_argument('--warmup', type=int, default=2)
    parser.add_argument('--timeout', type=float, default=40)
    parser.add_argument('--methods', default=','.join(name for name, _ in METHODS))
    parser.add_argument('--ocr', action='store_true',
        help='also run the calibrated clock OCR and battle HUD read on one frame')
    parser.add_argument('--mumu-path', default=None,
        help='MuMu 12 installation root; enables the EmulatorExtras extras config')
    parser.add_argument('--mumu-lib', default=None,
        help='external_renderer_ipc.dll path (default: auto-resolved under --mumu-path)')
    parser.add_argument('--mumu-index', type=int, default=0,
        help='MuMu instance index (default: 0)')
    parser.add_argument('--mumu-clone', type=int, default=0,
        help='MuMu app clone index (default: 0)')
    parser.add_argument('--mumu-package', default='com.bilibili.priconne',
        help='game package inside the emulator (default: com.bilibili.priconne)')
    parser.add_argument('--out', default=None)
    args = parser.parse_args()
    if args.frames < 1 or args.warmup < 0:
        parser.error('frames must be >= 1 and warmup >= 0')
    if not Path(args.adb).is_file():
        parser.error('ADB executable not found: ' + args.adb)
    wanted = {name for name in args.methods.split(',') if name}
    unknown = wanted - {name for name, _ in METHODS}
    if unknown:
        parser.error('unknown methods: ' + ','.join(sorted(unknown)))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    out = Path(args.out) if args.out else ROOT / '.runtime' / 'capture-backends' / stamp
    out.mkdir(parents=True, exist_ok=True)
    native.setup()
    log_path = native.RUNTIME / 'maa' / 'maafw.log'
    args.calibration = axis_calibration.load_calibration()
    args.replay = axis_replay(args.calibration) if args.ocr else None
    results = []
    for name, mask in METHODS:
        if name not in wanted:
            continue
        print('measuring ' + name + ' ...', flush=True)
        row = measure(name, mask, args, log_path, out,
            config=extras_config(args) if mask == MaaAdbScreencapMethodEnum.EmulatorExtras else None)
        results.append(row)
        print('  ' + json.dumps(row, ensure_ascii=False), flush=True)
    if args.replay is not None:
        try:
            args.replay[0].post_stop().wait()
        except Exception:
            pass
    report = dict(schema='axis-capture-backends-v1',
        generated_at=datetime.now(timezone.utc).isoformat(),
        adb=args.adb, serial=args.serial, frames=args.frames,
        input_methods='None', output=str(out), methods=results, mumu=extras_config(args))
    path = out / 'report.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\n{:<16} {:<18} {:>8} {:>8} {:>8} {:>8}  {}'.format(
        'method', 'selected', 'mean_ms', 'p50_ms', 'p95_ms', 'fps', 'clock'))
    for row in results:
        selected = row.get('selected') or {}
        hud = row.get('hud') or {}
        clock = hud.get('text') if hud.get('available') is not False else ''
        print('{:<16} {:<18} {:>8} {:>8} {:>8} {:>8}  {}'.format(
            row['name'], selected.get('method', 'error'),
            row.get('mean_ms', '-'), row.get('p50_ms', '-'),
            row.get('p95_ms', '-'), row.get('fps', '-'), clock or ''))
    print('report: ' + str(path))
    return 0 if any(row.get('connected') for row in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
