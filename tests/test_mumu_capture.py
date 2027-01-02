"""No emulator or subprocess is used by these contract tests."""
from ctypes import c_ubyte
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pcr_maa import mumu_capture as capture


def test_fast_path_requires_opt_in_and_a_verified_secondary_display(monkeypatch):
    monkeypatch.delenv('PCR_MUMU_CAPTURE', raising=False)
    conn = dict(adb_path='adb.exe', serial='127.0.0.1:16384')
    monkeypatch.setattr(capture, '_root', lambda: pytest.fail('should not touch local installation'))
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is None
    monkeypatch.setenv('PCR_MUMU_CAPTURE', '1')
    for server, logical, physical in [('cn-other', 3, '777'), ('cn-bilibili', 0, '0'),
                                     ('cn-bilibili', 3, '0'), ('cn-bilibili', True, '777')]:
        assert capture.prepare(conn, server, logical, physical) is None


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv('PCR_MUMU_CAPTURE', '1')
    monkeypatch.setattr(capture, '_root', lambda: tmp_path)
    monkeypatch.setattr(capture, '_verified', lambda p, expected: p)
    monkeypatch.setattr(capture, '_process_start', lambda pid: 100)
    instance = dict(index='0', adb_host_ip='127.0.0.1', adb_port=16384, pid=789,
                    is_process_started=True, is_android_started=True)
    conn = dict(adb_path=str(tmp_path / 'nx_main/adb.exe'), serial='127.0.0.1:16384')
    calls = []
    def run(cmd, **kw):
        assert kw['timeout'] <= 5 and kw['check'] and not kw.get('shell')
        assert kw['stdin'] == capture.subprocess.DEVNULL
        calls.append(cmd)
        return SimpleNamespace(stdout=json.dumps(instance).encode())
    monkeypatch.setattr(capture.subprocess, 'run', run)
    return conn, instance, calls


def test_device_discovery_adb_must_match_packaged_copy(local, tmp_path):
    conn, _, calls = local
    primary = tmp_path / 'nx_main/adb.exe'
    discovered = tmp_path / 'nx_device/12.0/shell/adb.exe'
    for p in (primary, discovered):
        p.parent.mkdir(parents=True)
        p.write_bytes(b'same-bundled-copy')
    conn['adb_path'] = str(discovered)
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is not None
    calls.clear()
    discovered.write_bytes(b'not-a-match')
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is None
    conn['adb_path'] = str(tmp_path / 'other/shell/adb.exe')
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is None
    assert not calls


def test_only_fixed_read_only_worker_after_preflight(local):
    conn, _, calls = local
    command = capture.prepare(conn, 'cn-bilibili', 3, '777')
    assert len(calls) == 2 and calls[-1] == command
    assert Path(calls[0][0]).name == 'MuMuManager.exe'
    assert Path(command[4]).resolve() == Path(capture.__file__).resolve()
    assert command[1:4] == ['-I', '-S', '-B']
    assert command[5:] == ['3', '789', '100']


def test_gui_probe_returns_only_instance_and_process_start(local):
    conn, _, calls = local
    payload = dict(**conn, app_package='com.bilibili.priconne', logical=3, physical='777')
    assert capture.probe(payload) == '789 100'
    assert len(calls) == 2


def test_compiled_worker_is_fixed_and_never_supplies_a_path_to_the_gui(local, tmp_path, monkeypatch):
    conn, _, calls = local
    worker = tmp_path / capture._WORKER
    monkeypatch.setattr(capture, '_frame_worker', lambda root: worker)
    payload = dict(**conn, app_package='com.bilibili.priconne', logical=3, physical='777')
    assert capture.probe(payload) == 'native 789 100'
    assert calls[1] == [str(worker), '3', '789', '100']
    def refused(root):
        raise ValueError('invalid package')
    monkeypatch.setattr(capture, '_frame_worker', refused)
    assert capture.probe(payload) is None
    assert len(calls) == 3  # second manager lookup, no unverified worker


def test_capture_worker_requires_one_matching_owned_manifest_entry(tmp_path):
    binary = tmp_path / capture._WORKER
    index = tmp_path / 'package-manifest.json'
    assert capture._frame_worker(tmp_path) is None
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'fixture')
    row = dict(path=capture._WORKER, size=7, sha256=hashlib.sha256(b'fixture').hexdigest())
    with pytest.raises(OSError):
        capture._frame_worker(tmp_path)
    for data in (None, {}, dict(files=[]), dict(files=[row, row]), dict(files=[dict(row, size=8)]),
                 dict(files=[dict(row, path='runtime/unrelated.exe')]), dict(files=[dict(row, sha256='0'*64)])):
        index.write_text(json.dumps(data), encoding='utf-8')
        with pytest.raises(ValueError):
            capture._frame_worker(tmp_path)
    index.write_text(json.dumps(dict(files=[row])), encoding='utf-8')
    assert capture._frame_worker(tmp_path) == binary
    binary.write_bytes(b'changed')
    with pytest.raises(ValueError):
        capture._frame_worker(tmp_path)


@pytest.mark.parametrize('change', [dict(app_package='other'), dict(command='shell'), dict(logical=False),
                                    dict(physical='0'), dict(serial=None), dict(adb_path=[])])
def test_gui_malformed_probe_never_invokes_manager(local, change):
    conn, _, calls = local
    payload = dict(**conn, app_package='com.bilibili.priconne', logical=3, physical='777')
    payload.update(change)
    assert capture.probe(payload) is None and not calls


@pytest.mark.parametrize('overrides', [dict(index='1'), dict(adb_port=16385), dict(is_android_started=False),
                                       dict(adb_host_ip='10.0.0.1'), dict(pid=True), dict(is_process_started=False)])
def test_instance_or_loopback_mismatch_does_not_start_sdk(local, overrides):
    conn, instance, calls = local
    instance.update(overrides)
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is None and len(calls) == 1


def test_other_adb_or_probe_error_preserves_adb(local, monkeypatch):
    conn, _, calls = local
    assert capture.prepare(dict(conn, adb_path='custom/adb.exe'), 'cn-bilibili', 3, '777') is None
    assert not calls
    def fail(*a, **kw):
        raise capture.subprocess.TimeoutExpired('read-only-probe', 4)
    monkeypatch.setattr(capture.subprocess, 'run', fail)
    assert capture.prepare(conn, 'cn-bilibili', 3, '777') is None


@pytest.mark.skipif(capture.sys.platform != 'win32', reason='Windows component verification')
def test_publisher_check_uses_native_authenticode_not_a_powershell_child(tmp_path, monkeypatch):
    component = tmp_path.resolve() / "模拟器 [1] $name's.dll"
    component.write_bytes(b'version not on the built-in list')
    expected = hashlib.sha256(component.read_bytes()).hexdigest()
    inherited = str(tmp_path / 'PowerShell7' / 'Modules')
    monkeypatch.setenv('PSModulePath', inherited)
    monkeypatch.setattr(capture.subprocess, 'run',
                        lambda *a, **kw: pytest.fail('publisher check must not spawn a child process'))
    seen = []

    def signer(path):
        seen.append(path)
        return ('CN="NetEase (Hangzhou) Network Co., Ltd", L=杭州市, C=CN, '
                'SERIALNUMBER=91330000788831167A, O="NetEase (Hangzhou) Network Co., Ltd"')

    monkeypatch.setattr(capture, '_authenticode_signer', signer)
    assert capture._trusted_component(component, (expected,)) == component
    assert not seen  # a reviewed digest still takes the fast path without signature work
    assert capture._trusted_component(component, ()) == component
    assert seen == [component]
    for subject in ('CN="Other Publisher", SERIALNUMBER=91330000788831167A_SUFFIX',
                    'CN="Other Publisher", SERIALNUMBER=91330000788831167B',
                    'CN="Other Publisher"', ''):
        monkeypatch.setattr(capture, '_authenticode_signer', lambda path, value=subject: value)
        with pytest.raises(ValueError, match='Unknown MuMu binary'):
            capture._trusted_component(component, ())

    def unavailable(path):
        raise ValueError('unsigned')

    monkeypatch.setattr(capture, '_authenticode_signer', unavailable)
    with pytest.raises(ValueError, match='Unknown MuMu binary'):
        capture._trusted_component(component, ())
    assert capture.os.environ['PSModulePath'] == inherited


@pytest.mark.skipif(capture.sys.platform != 'win32', reason='Windows Authenticode verification')
def test_native_authenticode_rejects_unsigned_binary(tmp_path):
    component = tmp_path.resolve() / 'unsigned.dll'
    component.write_bytes(b'not signed')
    with pytest.raises(ValueError, match='Unknown MuMu binary'):
        capture._authenticode_signer(component)
    with pytest.raises(ValueError, match='Unknown MuMu binary'):
        capture._trusted_component(component, ())


def test_unverified_library_refused(tmp_path):
    path = tmp_path / 'fake.dll'
    path.write_bytes(b'different')
    with pytest.raises(ValueError):
        capture._verified(path, '0' * 64)


class Renderer:
    def __init__(self, ids=(3, 3), *, size=(1920, 1080), fail=False):
        self.ids = iter(ids)
        self.size = size
        self.fail = fail
        self.disconnected = []
        self.captures = 0

    def nemu_connect(self, root, index):
        assert index == 0
        return 91

    def nemu_get_display_id(self, handle, app, clone):
        assert (handle, app, clone) == (91, b'com.bilibili.priconne', 0)
        return next(self.ids)

    def nemu_capture_display(self, handle, display, length, w, h, pixels):
        assert (handle, display) == (91, 3)
        w._obj.value, h._obj.value = self.size
        self.captures += 1
        if length:
            assert length == 1920 * 1080 * 4 and isinstance(pixels[0], int)
            pixels[0] = c_ubyte(7).value
            pixels[-1920 * 4] = 15
        return int(self.fail)

    def nemu_disconnect(self, handle):
        self.disconnected.append(handle)


def test_correct_orientation_and_disconnect(tmp_path):
    api = Renderer()
    pixels = capture._pixels(api, tmp_path, 3)
    assert len(pixels) == 1920 * 1080 * 4 and pixels[0] == 15 and pixels[-1920*4] == 7
    assert api.disconnected == [91]


@pytest.mark.parametrize('options, count', [(dict(ids=(0,)), 0), (dict(ids=(-1,)), 0),
                                           (dict(ids=(3, 4)), 2), (dict(fail=True), 1),
                                           (dict(size=(1080, 1920)), 1)])
def test_changed_or_failed_capture_has_no_frame_and_no_default_display(tmp_path, options, count):
    api = Renderer(**options)
    with pytest.raises(ValueError):
        capture._pixels(api, tmp_path, 3)
    assert api.disconnected == [91] and api.captures == count
