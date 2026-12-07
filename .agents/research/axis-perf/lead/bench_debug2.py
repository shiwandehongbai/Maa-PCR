"""Lead cross-check #2: isolate the 50 ms wait-poll, DebugMode, and screencap cost.

SavedImages supplies frames in-process; no ADB cost is measured here.
"""
import json
import sys
import time
from pathlib import Path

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


def bench(fn, *, warm=3, repeat=25):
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
    battle = native.read_image(ROOT / paths['battle'])

    report = {}
    for debug in (False, True):
        Tasker.set_debug_mode(debug)
        Tasker.set_reco_image_cache_limit(16)
        controller = SavedImages([[battle]])
        tasker = native.bind(resource, controller)

        def post_wait(node='AXBattleTick'):
            tasker.post_task(node).wait()

        def poll_50(node='AXBattleTick'):
            job = tasker.post_task(node)
            deadline = time.monotonic() + 30
            while not job.done:
                if time.monotonic() > deadline:
                    raise TimeoutError('poll timeout')
                time.sleep(0.05)
            return job.get()

        def screencap():
            controller.post_screencap().wait()

        try:
            report[f'postwait_tick_debug_{debug}'] = bench(post_wait)
            report[f'poll50_tick_debug_{debug}'] = bench(poll_50)
            report[f'postwait_clock_debug_{debug}'] = bench(
                lambda: post_wait('AXBattleClock'))
            report[f'postwait_label_debug_{debug}'] = bench(
                lambda: post_wait('AXLabel_battle_0'))
            report[f'screencap_savedimages_debug_{debug}'] = bench(screencap)
            report[f'native_run_tick_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXBattleTick'))
        finally:
            tasker.post_stop().wait()

    # Direct local read chain on the same frame: one screencap + cv2 only.
    def local_read():
        controller.post_screencap().wait()
        frame = controller.cached_image
        fractions = [characters._tp_fraction(frame, slot) for slot in range(5)]
        auto = [characters._score(frame, template, characters.battle['auto_on']['roi'])
                for _, template in characters.battle_auto.items()]
        return fractions, auto

    Tasker.set_debug_mode(False)
    controller = SavedImages([[battle]])
    report['local_screencap_plus_cv2_reads'] = bench(local_read)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    Path(__file__).with_name('bench_debug2.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
