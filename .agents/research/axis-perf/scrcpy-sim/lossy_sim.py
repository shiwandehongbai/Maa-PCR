"""Offline lossy-frame sensitivity of the axis battle-tick readers.

Simulates scrcpy-relevant degradation (4:2:0 chroma subsampling, JPEG-quality
compression) and, when PyAV is available, real H.264 at scrcpy-like bitrates.
No device/ADB is touched.
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / '.agents/research/axis-perf/lead'))
PYLIBS = ROOT / '.agents/research/axis-perf/scrcpy-sim/pylibs'
if PYLIBS.is_dir():
    sys.path.insert(0, str(PYLIBS))

from maa.tasker import Tasker  # noqa: E402
from bench_debug import document, request_from_document  # noqa: E402
from pcr_maa import axis_calibration, axis_runner_native as module, native  # noqa: E402
from pcr_maa.replay import SavedImages  # noqa: E402

BATTLE = ('battle.png', 'battle-five.png', 'battle-start.png', 'battle-ub-ready.png',
          'battle-cutin.png', 'battle-ub-fired.png', 'battle-auto-on.png')


def chroma420(frame):
    ycc = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
    y, cr, cb = cv2.split(ycc)
    height, width = y.shape
    small = (width // 2, height // 2)
    cr = cv2.resize(cv2.resize(cr, small, interpolation=cv2.INTER_AREA), (width, height),
                    interpolation=cv2.INTER_LINEAR)
    cb = cv2.resize(cv2.resize(cb, small, interpolation=cv2.INTER_AREA), (width, height),
                    interpolation=cv2.INTER_LINEAR)
    return cv2.cvtColor(cv2.merge([y, cr, cb]), cv2.COLOR_YCrCb2BGR)


def jpeg(frame, quality):
    ok, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError('jpeg encode failed')
    return cv2.imdecode(np.frombuffer(buffer, np.uint8), cv2.IMREAD_COLOR)


def h264_roundtrip(frames, bitrate):
    import av
    out_path = Path(__file__).with_name('lossy-sim.mp4')
    writer = av.open(str(out_path), mode='w')
    stream = writer.add_stream('libx264', rate=60)
    stream.width, stream.height = 1280, 720
    stream.pix_fmt = 'yuv420p'
    stream.bit_rate = bitrate
    stream.options = {'preset': 'veryfast', 'tune': 'zerolatency'}
    for frame in frames:
        video = av.VideoFrame.from_ndarray(frame, format='bgr24').reformat(format='yuv420p')
        for packet in stream.encode(video):
            writer.mux(packet)
    for packet in stream.encode():
        writer.mux(packet)
    writer.close()
    result = []
    container = av.open(str(out_path))
    for video in container.decode(video=0):
        result.append(video.to_ndarray(format='bgr24'))
    container.close()
    return result


def video_roundtrip_static(frames, copies=20):
    """Proxy for an inter-frame video codec: repeat each frame, decode I and P frames."""
    first, last = [], []
    for index, frame in enumerate(frames):
        out_path = Path(__file__).with_name(f'video-proxy-{index}.mp4')
        writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*'mp4v'),
                                 60, (1280, 720))
        if not writer.isOpened():
            raise RuntimeError('mp4v writer unavailable')
        for _ in range(copies):
            writer.write(frame)
        writer.release()
        container = cv2.VideoCapture(str(out_path))
        decoded = []
        while True:
            ok, decoded_frame = container.read()
            if not ok:
                break
            decoded.append(decoded_frame)
        container.release()
        first.append(decoded[0])
        last.append(decoded[-1])
        out_path.unlink(missing_ok=True)
    return first, last


def read_scores(characters, frame):
    page_scores = []
    for template in characters.battle_labels:
        roi = characters.battle_label_roi
        x, y, width, height = roi
        crop = frame[y:y + height, x:x + width]
        page_scores.append(float(cv2.minMaxLoc(
            cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))[1]))
    slots = [characters._tp_fraction(frame, slot) for slot in range(5)]
    auto = [characters._score(frame, template, characters.battle['auto_on']['roi'])
            for _, template in characters.battle_auto.items()]
    return dict(page=max(page_scores), slots=slots, auto=auto)


def clock_text(tasker, image):
    receipt = native.run(tasker, 'AXBattleClock')
    try:
        return module._raw_word(receipt)
    except RuntimeError:
        return None


def main():
    calibration = axis_calibration.load_calibration()
    resource = native.load_resource()
    characters = module.AxisCharacters(request_from_document(document()), calibration)
    resource.register_custom_recognition('AxisCharacters', characters)
    resource.override_pipeline(module.build_pipeline(calibration))
    sample_paths = {Path(entry['path']).stem: entry['path'] for entry in calibration['samples']
                    if entry['page'] == 'battle'}
    frames = [native.read_image(ROOT / sample_paths[name.rsplit('.', 1)[0]]) for name in BATTLE]
    names = list(BATTLE)
    variants = {}
    variants['control'] = list(frames)
    variants['chroma420'] = [chroma420(frame) for frame in frames]
    variants['chroma420_jpeg80'] = [jpeg(chroma420(frame), 80) for frame in frames]
    for quality in (95, 90, 80, 70, 50, 40, 30):
        variants[f'jpeg{quality}'] = [jpeg(frame, quality) for frame in frames]
    try:
        first, last = video_roundtrip_static(frames)
        variants['video_i_frame'] = first
        variants['video_p_frame'] = last
    except Exception as exc:  # pragma: no cover - codec availability differs
        print('video proxy unavailable:', type(exc).__name__, exc, flush=True)
    try:
        import av  # noqa: F401
        for bitrate in (4_000_000, 8_000_000, 16_000_000, 24_000_000):
            variants[f'h264_{bitrate // 1000}k'] = h264_roundtrip(frames, bitrate)
    except Exception as exc:  # pragma: no cover - only when PyAV is absent/broken
        variants['h264_unavailable'] = []
        print('h264 unavailable:', type(exc).__name__, exc, flush=True)

    Tasker.set_debug_mode(False)
    Tasker.set_reco_image_cache_limit(16)
    control_scores = [read_scores(characters, frame) for frame in frames]
    control_clock = []
    for frame in frames:
        tasker = native.bind(resource, SavedImages([[frame]]))
        try:
            control_clock.append(clock_text(tasker, frame))
        finally:
            tasker.post_stop().wait()
    tp_ready, tp_idle = characters.tp_ready, characters.tp_idle
    report = {}
    for label, imgs in variants.items():
        if not imgs:
            continue
        rows = []
        for index, frame in enumerate(imgs):
            expected = control_scores[index]
            got = read_scores(characters, frame)
            tasker = native.bind(resource, SavedImages([[frame]]))
            try:
                text = clock_text(tasker, frame)
            finally:
                tasker.post_stop().wait()
            slot_deltas = [abs(a - b) for a, b in zip(got['slots'], expected['slots'])]
            def classify(fraction):
                if fraction >= tp_ready:
                    return True
                if fraction <= tp_idle:
                    return False
                return None
            slot_class = [classify(a) != classify(b)
                          for a, b in zip(got['slots'], expected['slots'])]
            auto_class = [abs(a - b) > .05 for a, b in zip(got['auto'], expected['auto'])]
            rows.append(dict(frame=names[index], page=round(got['page'], 4),
                page_hit=got['page'] >= .9, slot_max_delta=round(max(slot_deltas), 4),
                slot_class_changes=sum(slot_class), auto_max_delta=round(max(auto_class and
                    [abs(a - b) for a, b in zip(got['auto'], expected['auto'])] or [0]), 4),
                auto_class_changes=sum(auto_class), clock=text, clock_ok=text == control_clock[index]))
        report[label] = rows
        print(label, json.dumps(rows, ensure_ascii=False))

    summary = {}
    for label, rows in report.items():
        summary[label] = dict(
            page_hits=sum(1 for row in rows if row['page_hit']),
            slot_max_delta=max(row['slot_max_delta'] for row in rows),
            slot_class_changes=sum(row['slot_class_changes'] for row in rows),
            auto_class_changes=sum(row['auto_class_changes'] for row in rows),
            clock_ok=sum(1 for row in rows if row['clock_ok']),
        )
    print('SUMMARY', json.dumps(summary, ensure_ascii=False, indent=1))
    Path(__file__).with_name('lossy_sim.json').write_text(
        json.dumps(dict(control_clock=control_clock, summary=summary, per_frame=report),
                   ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
