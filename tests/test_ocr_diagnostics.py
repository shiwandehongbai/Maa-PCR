import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from pcr_maa.ocr_diagnostics import FailureDiagnostics


def detail(image):
    return NS(name='Word', algorithm='OCR', hit=False,
              raw_detail={'all': [{'text': '回程表', 'score': .9}]}, raw_image=image)


def collector(tmp_path, image):
    sink = FailureDiagnostics(tmp_path, 'run', 'labyrinth', {'rec.onnx': 'a'*64})
    tasker = NS(get_recognition_detail=lambda rid: detail(image),
                resource=NS(get_node_data=lambda name: {'roi': [1, 1, 2, 2]}))
    sink.event('Node.Recognition.Failed', {'task_id': 12, 'reco_id': 42})
    return sink, tasker


def test_callbacks_never_touch_sdk_and_success_writes_nothing(tmp_path):
    sink, tasker = collector(tmp_path, np.zeros((4, 4, 3), np.uint8))
    sink.capture(tasker, 12, 'Root')
    sink.finish(False)
    assert not list(tmp_path.iterdir())


def test_exact_frame_copy_crop_ids_and_words(tmp_path):
    import cv2
    image = np.full((4, 4, 3), 80, np.uint8)
    sink, tasker = collector(tmp_path, image)
    sink.capture(tasker, 12, 'Root')
    image[:] = 0
    sink.finish(True)
    row = json.loads(next(tmp_path.rglob('*.json')).read_text(encoding='utf-8'))
    assert row['task_id'] == 12 and row['reco_id'] == 42
    assert row['recognition']['all'][0]['text'] == '回程表'
    frame = cv2.imread(str(next(tmp_path.rglob('*-frame.png'))))
    assert np.all(frame == 80)
    assert cv2.imread(str(next(tmp_path.rglob('*-roi.png')))).shape == (2, 2, 3)


@pytest.mark.parametrize('reason', ['evicted', 'query'])
def test_missing_original_never_rescreenshots(tmp_path, reason):
    sink, tasker = collector(tmp_path, None)
    if reason == 'query':
        def fail(rid): raise OSError('synthetic')
        tasker.get_recognition_detail = fail
    sink.capture(tasker, 12, 'Root'); sink.finish(True)
    row = json.loads(next(tmp_path.rglob('*.json')).read_text(encoding='utf-8'))
    assert row['image_status'] == 'missing' and row['image_reason']
    assert not list(tmp_path.rglob('*.png'))


def test_bounded_ids_and_pending_frames(tmp_path):
    sink, tasker = collector(tmp_path, np.zeros((4, 4, 3), np.uint8))
    for i in range(100):
        sink.event('Node.Recognition.Failed', {'task_id': 12, 'reco_id': i})
    sink.capture(tasker, 12, 'Root')
    assert len(sink.ids) == 16 and len(sink.pending) == 2


def test_quota_keeps_metadata_without_deleting_history(tmp_path, monkeypatch):
    import pcr_maa.ocr_diagnostics as module
    monkeypatch.setattr(module, 'TOTAL_BYTES', 1)
    previous = tmp_path/'old.png'; previous.write_bytes(b'keep')
    sink, tasker = collector(tmp_path, np.zeros((4, 4, 3), np.uint8))
    sink.capture(tasker, 12, 'Root'); sink.finish(True)
    row = json.loads(next(tmp_path.rglob('*.json')).read_text(encoding='utf-8'))
    assert row['image_reason'] == 'quota_exhausted'
    assert previous.read_bytes() == b'keep' and (tmp_path/'.quota-lock').exists()


def test_real_native_failed_job_retains_original(tmp_path):
    from pcr_maa import native
    from pcr_maa.replay import SavedImages
    frame = np.full((720, 1280, 3), 113, np.uint8)
    resource = native.load_resource()
    tasker = native.bind(resource, SavedImages([[frame]]))
    sink = FailureDiagnostics(tmp_path, 'native', 'labyrinth', {}).attach(tasker)
    try:
        assert resource.override_pipeline({'MissingWord': dict(recognition='OCR', expected='^NEVER$',
            roi=[1, 1, 100, 40], only_rec=True, timeout=1, next=[], action='DoNothing')})
        receipt = native.run(tasker, 'MissingWord')
        assert receipt['native_ok'] is False
        sink.finish(True)
        rows = [json.loads(p.read_text(encoding='utf-8')) for p in tmp_path.rglob('*.json')]
        assert rows and rows[-1]['image_status'] == 'saved', rows
        assert rows[-1]['roi'] == [1,1,100,40] and 'roi' in rows[-1]['images']
    finally:
        native.stop_tasker(tasker)


@pytest.mark.parametrize('fault', ['lock', 'encode'])
def test_image_faults_keep_explicit_missing_metadata(tmp_path, monkeypatch, fault):
    import cv2
    from contextlib import nullcontext
    from pcr_maa.ocr_diagnostics import _quota_lock
    sink, tasker = collector(tmp_path, np.zeros((4,4,3),np.uint8))
    if fault=='lock': (tmp_path/'.quota-lock').write_bytes(b'other writer')
    else: monkeypatch.setattr(cv2,'imencode',lambda *a:(False,None))
    with _quota_lock(tmp_path/'.quota-lock') if fault=='lock' else nullcontext():
        sink.capture(tasker,12,'Root');sink.finish(True)
    row=json.loads(next(tmp_path.rglob('*.json')).read_text(encoding='utf-8'))
    assert row['image_status']=='missing' and row['image_reason'].startswith('write_')
    if fault=='lock': assert (tmp_path/'.quota-lock').read_bytes()==b'other writer'


def test_interrupted_writer_does_not_block_later_diagnostics(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys

    script = '''import os, sys, cv2, numpy as np
from pathlib import Path
from queue import Queue
from pcr_maa.ocr_diagnostics import FailureDiagnostics
cv2.imencode = lambda *args: os._exit(17)
work = Queue()
work.put(({}, np.zeros((4,4,3), np.uint8)))
FailureDiagnostics(Path(sys.argv[1]), 'interrupted', 'labyrinth', {})._write(work)
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
    result = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', script, str(tmp_path)], env=env, timeout=30)
    assert result.returncode == 17
    assert (tmp_path / '.quota-lock').exists()
    previous = tmp_path / 'old.png'
    previous.write_bytes(b'old evidence must survive')
    sink, tasker = collector(tmp_path, np.zeros((4,4,3), np.uint8))
    sink.capture(tasker, 12, 'Root'); sink.finish(True)
    row = json.loads(next((tmp_path / 'run').glob('*.json')).read_text(encoding='utf-8'))
    assert row['image_status'] == 'saved' and row['images']['frame']
    assert previous.read_bytes() == b'old evidence must survive'


EVIDENCE_FIELDS = {'ocrKey', 'language', 'expected', 'ocrKeys', 'languages', 'expectedList'}


def stored_row(tmp_path):
    return json.loads(next(tmp_path.rglob('*.json')).read_text(encoding='utf-8'))


def test_capture_adds_single_key_evidence_fields(tmp_path):
    from pcr_maa import ocr_texts
    ocr_texts.clear_evidence()
    try:
        expected = ocr_texts.evidence('home.tab.adventure', language='zh-Hans')
        ocr_texts.remember_evidence('Word', 'home.tab.adventure', language='zh-Hans')
        sink, tasker = collector(tmp_path, np.zeros((4, 4, 3), np.uint8))
        sink.capture(tasker, 12, 'Root')
        sink.finish(True)
        row = stored_row(tmp_path)
        assert row['ocrKey'] == 'home.tab.adventure'
        assert row['language'] == 'zh-Hans'
        assert row['expected'] == expected['expected']
        assert row['ocrKey'] == expected['ocrKey'] and row['language'] == expected['language']
        # The owner Resource snapshot and the raw recognition stay unchanged.
        assert row['pipeline'] == {'roi': [1, 1, 2, 2]} and row['roi'] == [1, 1, 2, 2]
        assert row['node'] == 'Word' and row['recognition']['all'][0]['text'] == '回程表'
        assert row['image_status'] == 'saved'
        assert not {'ocrKeys', 'languages', 'expectedList'} & set(row)
    finally:
        ocr_texts.clear_evidence()


def test_capture_adds_multi_key_evidence_as_aligned_lists(tmp_path):
    from pcr_maa import ocr_texts
    ocr_texts.clear_evidence()
    try:
        keys = ['common.close', 'schedule.list_setting']
        expected = [ocr_texts.evidence(key, language='zh-Hans') for key in keys]
        for key in keys:
            ocr_texts.remember_evidence('Word', key, language='zh-Hans')
        sink, tasker = collector(tmp_path, None)
        sink.capture(tasker, 12, 'Root')
        sink.finish(True)
        row = stored_row(tmp_path)
        assert row['ocrKeys'] == keys
        assert row['languages'] == ['zh-Hans', 'zh-Hans']
        assert row['expectedList'] == [item['expected'] for item in expected]
        assert not {'ocrKey', 'language', 'expected'} & set(row)
        assert row['pipeline'] == {'roi': [1, 1, 2, 2]}
    finally:
        ocr_texts.clear_evidence()


def test_capture_without_evidence_keeps_legacy_fields_only(tmp_path):
    from pcr_maa import ocr_texts
    ocr_texts.clear_evidence()
    sink, tasker = collector(tmp_path, None)
    sink.capture(tasker, 12, 'Root')
    sink.finish(True)
    row = stored_row(tmp_path)
    assert row['node'] == 'Word' and row['pipeline'] == {'roi': [1, 1, 2, 2]}
    assert not EVIDENCE_FIELDS & set(row)


def test_broken_evidence_lookup_never_changes_diagnostics(tmp_path, monkeypatch):
    from pcr_maa import ocr_texts
    def broken(name):
        raise RuntimeError('synthetic')
    monkeypatch.setattr(ocr_texts, 'evidence_for', broken)
    image = np.full((4, 4, 3), 80, np.uint8)
    sink, tasker = collector(tmp_path, image)
    sink.capture(tasker, 12, 'Root')
    sink.finish(True)
    row = stored_row(tmp_path)
    assert row['node'] == 'Word' and row['hit'] is False and row['roi'] == [1, 1, 2, 2]
    assert row['image_status'] == 'saved' and row['recognition']['all'][0]['text'] == '回程表'
    assert not EVIDENCE_FIELDS & set(row)


def test_evidence_fields_ignore_malformed_entries():
    from pcr_maa.ocr_diagnostics import evidence_fields
    assert evidence_fields(None) == {} and evidence_fields([{'ocrKey': 'common.close'}]) == {}
    entry = {'ocrKey': 'common.close', 'language': 'zh-Hans', 'expected': '^关闭$'}
    assert evidence_fields([entry, dict(entry), 'junk']) == entry


def test_manifest_writes_node_evidence_from_environment(tmp_path, monkeypatch):
    from pcr_maa import ocr_diagnostics, ocr_texts
    ocr_texts.clear_evidence()
    target = tmp_path / 'evidence' / 'daily.json'
    monkeypatch.setenv(ocr_diagnostics.EVIDENCE_MANIFEST_ENV, str(target))
    try:
        ocr_texts.remember_evidence('HomeAdventureText', 'home.tab.adventure', language='zh-Hans')
        ocr_texts.remember_evidence('ScheduleGuard', 'common.close', language='zh-Hans')
        ocr_texts.remember_evidence('ScheduleGuard', 'schedule.list_setting', language='zh-Hans')
        assert ocr_diagnostics.evidence_manifest_path() == target
        assert ocr_diagnostics.write_evidence_manifest() == target
        manifest = json.loads(target.read_text(encoding='utf-8'))
        assert manifest['schema'] == 'pcr-ocr-evidence-v1' and manifest['owner'] == 'daily'
        assert manifest['language'] == 'zh-Hans'
        assert manifest['nodes']['HomeAdventureText'] == ocr_texts.evidence(
            'home.tab.adventure', language='zh-Hans')
        multi = manifest['nodes']['ScheduleGuard']
        assert multi['ocrKeys'] == ['common.close', 'schedule.list_setting']
        assert multi['languages'] == ['zh-Hans', 'zh-Hans']
        assert multi['expectedList'] == [ocr_texts.evidence(key, language='zh-Hans')['expected']
                                         for key in multi['ocrKeys']]
        assert not list(target.parent.glob('*.tmp'))
        # Rewriting replaces the old session instead of merging stale nodes.
        ocr_texts.clear_evidence()
        ocr_texts.remember_evidence('HomeAdventureText', 'home.tab.adventure', language='zh-Hans')
        assert ocr_diagnostics.write_evidence_manifest() == target
        manifest = json.loads(target.read_text(encoding='utf-8'))
        assert list(manifest['nodes']) == ['HomeAdventureText']
        assert not list(target.parent.glob('*.tmp'))
    finally:
        ocr_texts.clear_evidence()


def test_manifest_stays_in_process_without_environment(tmp_path, monkeypatch):
    from pcr_maa import ocr_diagnostics, ocr_texts
    monkeypatch.delenv(ocr_diagnostics.EVIDENCE_MANIFEST_ENV, raising=False)
    ocr_texts.clear_evidence()
    try:
        ocr_texts.remember_evidence('Word', 'common.confirm', language='zh-Hans')
        assert ocr_diagnostics.evidence_manifest_path() is None
        assert ocr_diagnostics.write_evidence_manifest() is None
        assert not list(tmp_path.iterdir())
        # Offline tools may still pass an explicit path (and owner).
        manual = ocr_diagnostics.write_evidence_manifest(tmp_path / 'manual.json', owner='labyrinth')
        assert manual == tmp_path / 'manual.json'
        manifest = json.loads(manual.read_text(encoding='utf-8'))
        assert manifest['owner'] == 'labyrinth' and manifest['nodes']['Word']['ocrKey'] == 'common.confirm'
    finally:
        ocr_texts.clear_evidence()


def test_real_pipeline_expansion_feeds_capture_and_manifest(tmp_path):
    from pcr_maa import native, ocr_diagnostics, ocr_texts
    ocr_texts.clear_evidence()
    try:
        payload = ocr_texts.expand_pipeline_files(native.RESOURCE, language='zh-Hans')
        assert 'HomeAdventureText' in payload and 'ScheduleGuard' in payload
        target = tmp_path / 'daily.json'
        assert ocr_diagnostics.write_evidence_manifest(target) == target
        manifest = json.loads(target.read_text(encoding='utf-8'))
        assert manifest['nodes']['HomeAdventureText'] == {
            'ocrKey': 'home.tab.adventure', 'language': 'zh-Hans',
            'expected': ocr_texts.evidence('home.tab.adventure', language='zh-Hans')['expected']}
        multi = manifest['nodes']['ScheduleGuard']
        assert multi['ocrKeys'] == ['common.close', 'schedule.list_setting']
        assert multi['expectedList'] == [ocr_texts.evidence(key, language='zh-Hans')['expected']
                                         for key in multi['ocrKeys']]
        # Nodes without an ocrKey (raw/neutral patterns) register no evidence.
        assert 'OptionalSweepWords' not in manifest['nodes']
        detail_row = NS(name='ScheduleGuard', algorithm='And', hit=False, raw_detail={}, raw_image=None)
        sink = FailureDiagnostics(tmp_path / 'failures', 'run', 'labyrinth', {})
        tasker = NS(get_recognition_detail=lambda rid: detail_row,
                    resource=NS(get_node_data=lambda name: {'recognition': {'param': {'roi': [1, 1, 2, 2]}}}))
        sink.event('Node.Recognition.Failed', {'task_id': 12, 'reco_id': 42})
        sink.capture(tasker, 12, 'Root')
        sink.finish(True)
        row = stored_row(tmp_path / 'failures')
        assert row['ocrKeys'] == ['common.close', 'schedule.list_setting']
        assert row['languages'] == ['zh-Hans', 'zh-Hans']
        assert row['expectedList'] == multi['expectedList']
        assert row['pipeline']['recognition']['param']['roi'] == [1, 1, 2, 2]
        assert 'ocrKey' not in row
    finally:
        ocr_texts.clear_evidence()
