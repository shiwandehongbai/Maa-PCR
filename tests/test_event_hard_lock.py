"""Native saved-image checks for the ordinary map's locked difficulty tab."""
import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.event_native import _hard_locked_map_name
from pcr_maa.preset_execution_native import completed
from pcr_maa.replay import SavedImages


def locked_frame():
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[50:58, 50:58] = 255  # Replaces the ordinary map's OCR proof.
    frame[109:124, 1106:1117] = [100, 190, 225]
    frame[109:124, 1131:1143] = [100, 190, 225]
    frame[110:127, 1118:1128] = [25, 39, 54]
    frame[680:692, 85:105] = 255  # Replaces the home control's OCR proof.
    return frame


def white_region(roi):
    return dict(recognition='ColorMatch', roi=roi, lower=[250, 250, 250],
                upper=[255, 255, 255], count=40)


@pytest.fixture
def resource():
    resource = native.load_resource(cpu_only=True)
    assert resource.override_pipeline({
        'EventNormalMapGuard': white_region([50, 50, 8, 8]),
        'ReturnHomeControl': white_region([85, 680, 20, 12]),
        'ObserveHome': dict(white_region([90, 30, 8, 8]), next=[]),
        'EventHardGate': dict(timeout=350, on_error=[]),
        'EventHardLockedReturn': dict(timeout=350, on_error=[]),
        'ReturnHomeGate': dict(timeout=350, on_error=[]),
    })
    return resource


@pytest.mark.parametrize('missing', [None, 'map', 'left', 'right', 'keyhole'])
def test_locked_difficulty_requires_map_and_all_lock_anchors(resource, missing):
    frame = locked_frame()
    if missing == 'map':
        frame[50:58, 50:58] = 0
    elif missing == 'left':
        frame[109:124, 1106:1117] = 0
    elif missing == 'right':
        frame[109:124, 1131:1143] = 0
    elif missing == 'keyhole':
        frame[108:129, 1117:1130] = [100, 190, 225]
    controller = SavedImages([[frame]])
    receipt = native.run(native.bind(resource, controller), 'EventHardGate')
    assert completed(receipt, 'EventHardLocked') is (missing is None)
    assert not controller.clicks


@pytest.mark.parametrize('lock_still_present,home_visible', [(True, True), (False, True), (True, False)])
def test_locked_return_rechecks_new_frame_and_home(resource, lock_still_present, home_visible):
    locked = locked_frame()
    after = np.zeros_like(locked)
    if home_visible:
        after[30:38, 90:98] = 255
    return_frame = locked.copy()
    if not lock_still_present:
        return_frame[109:124, 1106:1117] = 0

    controller = SavedImages([[locked], [after]])
    tasker = native.bind(resource, controller)
    observed = native.run(tasker, 'EventHardGate')
    assert completed(observed, 'EventHardLocked')

    controller.stages[0] = [return_frame]
    receipt = native.run(tasker, 'EventHardLockedReturn', reset_hits=('EventHardLockedHome',))
    assert completed(receipt, 'ObserveHome') is (lock_still_present and home_visible)
    assert len(controller.clicks) == int(lock_still_present)
    if controller.clicks:
        x, y = controller.clicks[0]
        assert 85 <= x < 105 and 680 <= y < 692


@pytest.mark.parametrize('words,expected', [
    ([dict(text='兰德索尔 近郊', score=.95)], '兰德索尔近郊'),
    ([dict(text='兰德索尔近郊', score=.95, box=[550, 91, 120, 31])] * 2, '兰德索尔近郊'),
    ([dict(text='兰德索尔近郊', score=.95, box=[550, 91, 120, 31]),
      dict(text='兰德索尔近郊', score=.95, box=[580, 99, 120, 31])], None),
    ([dict(text='兰德索尔近郊', score=.89)], None),
    ([dict(text='兰德索尔近郊', score=.95), dict(text='海岸', score=.99)], None),
    ([dict(text='  ', score=.99)], None),
])
def test_locked_difficulty_binds_one_confident_map_name(words, expected):
    reader = dict(name='EventNormalMapName', detail={'filtered': words})
    ordinary_map = dict(name='EventNormalMapGuard', detail=[reader])
    lock = dict(name='EventHardLocked', completed=True, recognition=[ordinary_map])
    assert _hard_locked_map_name({'nodes': [lock]}) == expected
