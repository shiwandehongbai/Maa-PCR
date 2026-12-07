"""Lead cross-check: offline AXBattleTick cost vs DebugMode, on the bundled battle frames.

Not a production harness: SavedImages supplies the frame in-process, so this does
NOT include the ~190 ms ADB screencap; it isolates task/recognition/receipt cost.
"""
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'src'))

from maa.tasker import Tasker  # noqa: E402
from pcr_maa import axis_calibration, axis_contract, axis_runner_native as module, native  # noqa: E402
from pcr_maa.replay import SavedImages  # noqa: E402

TEAM = [133101, 106701, 180601, 132001, 118101]


def document():
    return dict(version=1, units=list(TEAM), stars=[5] * 5, battle_speed=2, auto=True,
        set_by_unit={str(TEAM[0]): True, str(TEAM[1]): False, str(TEAM[2]): True,
                     str(TEAM[3]): True, str(TEAM[4]): False},
        axis=[dict(remaining_seconds=71, unit_id=TEAM[2], action='ub', auto=None, set_by_unit={}),
              dict(remaining_seconds=32, unit_id=0, action='ub', auto=None,
                   set_by_unit={str(TEAM[0]): True})])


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


def stats(values):
    ordered = sorted(values)
    n = len(ordered)
    return dict(n=n, mean=round(sum(values) / n, 2), p50=round(ordered[n // 2], 2),
        p95=round(ordered[min(n - 1, int(n * .95))], 2), max=round(ordered[-1], 2))


def bench(fn, *, warm=3, repeat=20):
    for _ in range(warm):
        fn()
    times = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        times.append((time.perf_counter() - started) * 1000)
    return stats(times)


def main():
    calibration = axis_calibration.load_calibration()
    resource = native.load_resource()
    characters = module.AxisCharacters(request_from_document(document()), calibration)
    assert resource.register_custom_recognition('AxisCharacters', characters)
    assert resource.override_pipeline(module.build_pipeline(calibration))

    paths = {Path(entry['path']).stem: entry['path'] for entry in calibration['samples']
             if entry['page'] == 'battle'}
    battle = native.read_image(ROOT / paths['battle'])          # battle.png
    ready = native.read_image(ROOT / paths['battle-five'])     # battle-five.png
    print('frames', battle.shape, ready.shape)

    report = {}
    for debug in (False, True):
        Tasker.set_debug_mode(debug)
        Tasker.set_reco_image_cache_limit(16)
        tasker = native.bind(resource, SavedImages([[battle]]))
        try:
            report[f'tick_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXBattleTick'))
            report[f'clock_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXBattleClock'))
            report[f'label_battle_0_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXLabel_battle_0'))
            report[f'page_result_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXPage_result'))
            # Receipt conversion only (native.run already did the task).
            receipt = native.run(tasker, 'AXBattleTick')

            def detail_only():
                module._detail(receipt)
            report[f'detail_convert_debug_{debug}'] = bench(detail_only)
        finally:
            tasker.post_stop().wait()

    # Pure-Python pieces on the same frame (no native round trip).
    frame = ready
    report['py_sha256_full_frame'] = bench(
        lambda: __import__('hashlib').sha256(frame.tobytes()).hexdigest())
    report['py_tp_fraction_x5'] = bench(
        lambda: [characters._tp_fraction(frame, slot) for slot in range(5)])
    auto = list(characters.battle_auto.items())
    report['py_auto_template'] = bench(
        lambda: [characters._score(frame, template, characters.battle['auto_on']['roi'])
                 for _, template in auto])
    report['py_cvtcolor_hsv_5bars'] = bench(
        lambda: [__import__('cv2').cvtColor(frame[bar[1]:bar[1] + bar[3],
                                                  bar[0]:bar[0] + bar[2]], __import__('cv2').COLOR_BGR2HSV)
                 for bar in characters.tp_bars])
    print(json.dumps(report, ensure_ascii=False, indent=1))
    out = Path(__file__).with_name('bench_debug.json')
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
