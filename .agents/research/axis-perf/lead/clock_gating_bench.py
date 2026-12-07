"""Measure the clock-crop gating win on the offline SavedImages path."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / '.agents/research/axis-perf/lead'))

from maa.tasker import Tasker  # noqa: E402
from bench_debug import document, request_from_document  # noqa: E402
from pcr_maa import axis_calibration, axis_runner_native as module, native  # noqa: E402
from pcr_maa.replay import SavedImages  # noqa: E402


class NoOcrContext:
    def run_recognition(self, name, image):
        raise AssertionError('OCR must not run for an identical clock crop')


class WordContext:
    tasker = NS(stopping=False)

    def __init__(self, text):
        self.text = text

    def run_recognition(self, name, image):
        word = dict(text=self.text, score=.99, box=[10, 10, 20, 20])
        return NS(hit=True, box=word['box'], raw_detail=dict(filtered=[word], best=word))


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
    resource.register_custom_recognition('AxisCharacters', characters)
    resource.override_pipeline(module.build_pipeline(calibration))
    paths = {Path(entry['path']).stem: entry['path'] for entry in calibration['samples']
             if entry['page'] == 'battle'}
    frame = native.read_image(ROOT / paths['battle-ub-ready'])
    report = {}

    # Cached crop cost: the ROI hash only; no OCR call is allowed.
    characters.clock_read = None
    assert characters._clock_seconds(WordContext('1:23'), frame) == 83
    report['cached_clock_read'] = bench(lambda: characters._clock_seconds(NoOcrContext(), frame))

    for debug in (False, True):
        Tasker.set_debug_mode(debug)
        Tasker.set_reco_image_cache_limit(16)
        tasker = native.bind(resource, SavedImages([[frame]]))
        try:
            report[f'clock_node_debug_{debug}'] = bench(
                lambda: tasker.post_task('AXBattleClock').wait())
            # Cold tick (cache empty) then warm ticks (cache hit on every frame).
            characters.clock_read = None
            started = time.perf_counter()
            native.run(tasker, 'AXBattleTick')
            report[f'cold_tick_debug_{debug}'] = round((time.perf_counter() - started) * 1000, 2)
            report[f'warm_tick_debug_{debug}'] = bench(
                lambda: native.run(tasker, 'AXBattleTick'))
        finally:
            tasker.post_stop().wait()
    print(json.dumps(report, ensure_ascii=False, indent=1))
    Path(__file__).with_name('clock_gating_bench.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
