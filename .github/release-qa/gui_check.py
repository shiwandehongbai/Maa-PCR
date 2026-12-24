"""Run the packaged settings-only Windows window on the upgraded synthetic copies."""
from ctypes import WinDLL, WINFUNCTYPE, byref, create_unicode_buffer, wintypes
from pathlib import Path
import json
import shutil
import subprocess
import sys
import time


root = Path(__file__).resolve().parent
user = WinDLL('user32', use_last_error=True)
callback_type = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, wintypes.LPDWORD)
user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, wintypes.INT)


def windows_for_pid(pid):
    handles = []

    @callback_type
    def collect(handle, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, byref(owner))
        if owner.value == pid:
            title = create_unicode_buffer(user.GetWindowTextLengthW(handle) + 1)
            user.GetWindowTextW(handle, title, len(title))
            if 'PCR 玩家设置隔离验收' in title.value:
                handles.append(handle)
        return True

    user.EnumWindows(collect, 0)
    return handles


routes = tuple(sys.argv[1:]) or ('delta', 'full')
assert set(routes) <= {'delta', 'full'}
for route in routes:
    case = root / route
    player = case / 'p'
    manifest = json.loads((player / 'package-manifest.json').read_bytes())
    assert manifest['update']['revision'] == 3004 and manifest['update']['version'] == 'v0.3.4'
    assert (case / 'upgrade.json').is_file()
    sys.path.insert(0, str(player / 'src'))
    from pcr_maa.player_maintenance import _rows
    app = player / '.runtime/player-win32-20260929/count-restore-fix/formal-settings/app'
    if not app.exists():
        app.mkdir(parents=True)
        for name in _rows(manifest):
            destination = app / name
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(player / name, destination)
        shutil.copy2(player / 'package-manifest.json', app / 'package-manifest.json')
        (app / 'pcr-repository.txt').write_text(str(player), encoding='utf-8')
        (app / 'player-settings.ready').write_bytes(b'PCR PLAYER SETTINGS COUNT RESTORE WIN32 ONLY\n')
    startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
    with (case / f'gui-{time.time_ns()}.log').open('xb') as log:
        proc = subprocess.Popen([str(app / 'MFAAvalonia.exe'), '--pcr-settings-diagnostic'],
                                cwd=app, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, startupinfo=startup)
        ready = app / 'diagnostic' / f'ready-{proc.pid}.json'
        try:
            deadline = time.monotonic() + 65
            while not ready.is_file() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.2)
            assert ready.is_file(), f'{route} settings-ready receipt missing, exit={proc.poll()}'
            details = json.loads(ready.read_text(encoding='utf-8'))
            assert details['pid'] == proc.pid and details['native_handle_kind'] == 'HWND'
            assert Path(details['config_root']).is_relative_to(app)
            query = f'(Get-Process -Id {proc.pid}).Modules.FileName | ConvertTo-Json -Compress'
            paths = json.loads(subprocess.check_output(['pwsh','-NoProfile','-NonInteractive','-Command',query],timeout=15))
            wheel = app / 'runtime/python/Lib/site-packages/maa/bin'
            expected = [app / name for name in ['vcruntime140.dll', 'vcruntime140_1.dll', 'vcruntime140_threads.dll', 'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'msvcp140_atomic_wait.dll', 'msvcp140_codecvt_ids.dll', 'concrt140.dll', 'vccorlib140.dll']] + [wheel/'MaaFramework.dll', wheel/'MaaToolkit.dll']
            names = {path.name.lower() for path in expected}
            loaded = [Path(path) for path in paths if Path(path).name.lower() in names]
            assert set(loaded) == set(expected), loaded
            handles = windows_for_pid(proc.pid)
            assert len(handles) == 1 and user.PostMessageW(handles[0], 0x0010, 0, 0)
            assert proc.wait(timeout=25) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    record = dict(route=route, version=manifest['update']['version'], settings_only=True,
                  game_tasks_started=False, clean_exit=True, loaded_modules=sorted(str(p.relative_to(app)) for p in loaded), ready=details)
    (case / 'gui.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
    print(json.dumps(dict(route=route, version=manifest['update']['version'], clean_exit=True)))
