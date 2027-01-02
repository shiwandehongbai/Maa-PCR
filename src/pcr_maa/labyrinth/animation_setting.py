"""Best-effort client-side switch for the Labyrinth character-join animation.

The option is a local Unity PlayerPrefs entry, not a game-server setting.  The
client stores it in ``/data/data/<package>/shared_prefs/<package>.v2.playerprefs.xml``
under an obfuscated key and two opaque values.  This module only touches the
Labyrinth dialog entry (the second same-prefix entry is left alone), never
starts the game, and treats every failure as a warning: the Labyrinth task
must continue even when the device is not rooted or the client version changes
the entry.
"""
import os
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from time import monotonic
from urllib.parse import unquote
from uuid import uuid4

from ..device import adb_path_supported

# The preference path is package-specific, so every GameServer (Bilibili and
# channel clients) is read/written under its own package.  The key/value pair
# below is the game's own Unity setting, verified on the Bilibili client 11.7.2
# on MuMu 12 (2026-11-17).  A channel build that changes the wrapper is reported
# as unknown and is never written.
KEY = ('KXlybzR%2FK2x4aSFzMWdleC9iOnl%2Bfyt3MXF%2FeDllLnFg'
       'B1IEVg0DD1UPUgkHDw%3D%3D')
ON = 'TEFCWQUCAGnZ1gg%3D'
OFF = 'TUFCWQUCAJN2u%2FM%3D'
MAP_HINT = '任务继续，进入地图后会尝试在游戏内将角色加入动画设为“不播放”。'
ROOT_HINT = '当前 ADB 没有可确认的 root 权限，已跳过本地修改。' + MAP_HINT
UNKNOWN_HINT = '无法识别黎明界角色加入动画配置，已保留原设置。' + MAP_HINT
STOP_FAILED_HINT = '客户端未完全关闭，已跳过本地修改。' + MAP_HINT
STOP_QUERY_FAILED_HINT = '进程查询超时或失败，无法确认客户端是否已关闭，已跳过本地修改。' + MAP_HINT
WRITE_FAILED_HINT = '写入黎明界角色加入动画失败，原配置未改动。' + MAP_HINT
ERROR_HINT = '检查黎明界角色加入动画时出错。' + MAP_HINT
STOP_STOPPED = 'stopped'
STOP_RUNNING = 'running'
STOP_QUERY_FAILED = 'query_failed'
WRITE_WRITTEN = 'written'
WRITE_FAILED = 'failed'


class _ProbeTimeout(TimeoutError):
    """The shared preflight budget expired before changing the client option."""


def pref_path(package):
    return f'/data/data/{package}/shared_prefs/{package}.v2.playerprefs.xml'


def state(xml):
    """Return on/off/missing/unknown for the Labyrinth dialog entry."""
    if type(xml) is not str:
        return 'unknown'
    match = re.search(r'<string name="' + re.escape(KEY) + r'">([^<]*)</string>', xml)
    if match is None:
        return 'missing'
    value = unquote(match.group(1))
    if value == unquote(ON):
        return 'on'
    if value == unquote(OFF):
        return 'off'
    return 'unknown'


def rewrite_off(xml):
    """Replace only the dialog entry with OFF; None when it is not unique."""
    if type(xml) is not str:
        return None
    pattern = re.compile(r'(<string name="' + re.escape(KEY) + r'">)([^<]*)(</string>)')
    if len(pattern.findall(xml)) != 1:
        return None
    return pattern.sub(lambda match: match.group(1) + OFF + match.group(3), xml, count=1)


def _run(adb_path, serial, args, *, timeout=10.0, input=None):
    command = [str(adb_path), '-s', str(serial), *args]
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    return subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                          errors='replace', timeout=timeout, input=input, creationflags=flags)


def _call(run, args, **kwargs):
    try:
        return run(args, **kwargs)
    except _ProbeTimeout:
        raise
    except Exception:
        # None is distinct from a completed command.  In particular, a timed-out
        # process query must never be mistaken for exit status 1 ("no process").
        return SimpleNamespace(returncode=None, stdout='', stderr='')


def _stdout(result):
    value = getattr(result, 'stdout', '')
    return value if type(value) is str else ''


def _rooted(run):
    result = _call(run, ['shell', 'id'], timeout=10)
    return result.returncode == 0 and re.match(r'uid=0(?:\(|\s|$)', _stdout(result).strip()) is not None


def _read(run, pref):
    # `adb exec-out` keeps the remote bytes but returns 0 even when its remote
    # `cat` failed (for example "Permission denied").  The prefs document always
    # has a <map> root, so an error line is not accepted as a readable file.
    # Report a denied read separately: the caller can then explain that the
    # current ADB privileges cannot inspect the private prefs without spending
    # another round trip on `id`, even though no root is the usual cause.
    result = _call(run, ['exec-out', 'cat', pref], timeout=20)
    value = _stdout(result) if result.returncode == 0 else ''
    if '<map>' in value and '</map>' in value:
        return value, False
    stderr = getattr(result, 'stderr', '')
    output = (value + '\n' + (stderr if type(stderr) is str else '')).lower()
    denied = 'permission denied' in output or 'operation not permitted' in output
    return None, denied


def _stop(run, package, stopped):
    if stopped():
        return STOP_QUERY_FAILED
    _call(run, ['shell', 'am', 'force-stop', package], timeout=20)
    for _ in range(5):
        if stopped():
            return STOP_QUERY_FAILED
        result = _call(run, ['shell', 'pidof', package], timeout=5)
        if result.returncode is None:
            # Timeout/transport failure is not evidence that the client exited.
            return STOP_QUERY_FAILED
        output = _stdout(result).strip()
        stderr = getattr(result, 'stderr', '')
        if type(stderr) is not str:
            stderr = ''
        if result.returncode in (0, 1) and not output:
            # A completed pidof with no output is "not running" only when adb
            # itself did not report a transport/device error on stderr.
            return STOP_QUERY_FAILED if stderr.strip() else STOP_STOPPED
        if result.returncode == 127:
            # Very old images may not ship pidof; fall back to the process table.
            table = _call(run, ['shell', 'ps', '-A'], timeout=10)
            if table.returncode != 0:
                return STOP_QUERY_FAILED
            running = any(line.split() and line.split()[-1] == package
                          for line in _stdout(table).splitlines())
            return STOP_RUNNING if running else STOP_STOPPED
        if result.returncode not in (0, 1):
            return STOP_QUERY_FAILED
    return STOP_RUNNING


def _write(run, pref, new_xml, stopped):
    suffix = f'{os.getpid()}_{uuid4().hex[:8]}'
    temp = f'{pref}.pcr_maa_{suffix}.tmp'
    remote = f'/data/local/tmp/pcr_maa_animation_{suffix}.xml'
    local = None
    try:
        # Create the candidate in the same directory and let -p carry the
        # original owner/mode/timestamps.  The original is never opened for
        # writing, so an interrupted write can only damage the temp file.
        result = _call(run, ['shell', f'cp -p {pref} {temp}'], timeout=20)
        if result.returncode != 0:
            return WRITE_FAILED
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', suffix='.xml',
                                         delete=False) as stream:
            stream.write(new_xml)
            local = stream.name
        result = _call(run, ['push', local, remote], timeout=20)
        if result.returncode != 0:
            return WRITE_FAILED
        if stopped():
            return WRITE_FAILED
        result = _call(run, ['shell', f'cat {remote} > {temp}'], timeout=20)
        if result.returncode != 0:
            return WRITE_FAILED
        # Validate the complete candidate before replacing the original.
        candidate, _ = _read(run, temp)
        if candidate != new_xml or state(candidate) != 'off' or stopped():
            return WRITE_FAILED
        # Same-directory rename is atomic; the validated temp becomes the file.
        result = _call(run, ['shell', f'mv -f {temp} {pref}'], timeout=20)
        if result.returncode == 0:
            return WRITE_WRITTEN
        # A transport timeout can follow a completed rename.  Read back before
        # claiming the original is still untouched.
        current, _ = _read(run, pref)
        return (WRITE_WRITTEN if current == new_xml
                else WRITE_FAILED)
    finally:
        if local is not None:
            try:
                os.unlink(local)
            except OSError:
                pass
        _call(run, ['shell', f'rm -f {remote} {temp}'], timeout=5)


def ensure_animation_off(adb_path, serial, package, *, log=lambda text: None,
                         stopped=lambda: False, runner=None, before_apply=lambda: None):
    """Try to turn the Labyrinth join animation off; never fail the task.

    Read with the current ADB privileges only.  This optional setting must
    never restart adbd or leave it elevated.  If the option cannot be
    confirmed locally, the first map offers the same switch in the game UI.
    Stop the client before writing so Unity cannot overwrite the file.
    """
    if stopped():
        return 'stopped'
    if runner is None and not adb_path_supported(adb_path):
        return 'adb_missing'
    run = ((lambda args, **kwargs: _run(adb_path, serial, args, **kwargs))
           if runner is None else runner)
    deadline = monotonic() + 30

    def probe(args, *, timeout):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise _ProbeTimeout
        try:
            result = run(args, timeout=min(timeout, remaining))
        except subprocess.TimeoutExpired:
            raise _ProbeTimeout from None
        if monotonic() >= deadline:
            raise _ProbeTimeout
        return result

    pref = pref_path(package)
    try:
        xml, denied = _read(probe, pref)
        if stopped():
            return 'stopped'
        status = state(xml)
        if status == 'off':
            log('黎明界角色加入动画已是“不播放”。')
            return 'already_off'
        if status != 'on':
            if denied:
                # Android denies uid 2000 access to /data/data/<package>.
                # This is a permission limit, not an unrecognised entry.
                log(ROOT_HINT)
                return 'no_root'
            log(UNKNOWN_HINT)
            return 'unknown'
        rooted = _rooted(probe)
        if stopped():
            return 'stopped'
        if not rooted:
            log(ROOT_HINT)
            return 'no_root'
        before_apply()
        stop = _stop(run, package, stopped)
        if stop != STOP_STOPPED:
            if stopped():
                return 'stopped'
            if stop == STOP_QUERY_FAILED:
                log(STOP_QUERY_FAILED_HINT)
                return 'stop_unverified'
            log(STOP_FAILED_HINT)
            return 'stop_failed'
        if stopped():
            return 'stopped'
        # Unity can flush unrelated preferences while it is exiting.
        xml, _ = _read(run, pref)
        if state(xml) == 'off':
            log('黎明界角色加入动画已是“不播放”。')
            return 'already_off'
        new_xml = rewrite_off(xml) if state(xml) == 'on' else None
        if new_xml is None:
            log(UNKNOWN_HINT)
            return 'unknown'
        write = _write(run, pref, new_xml, stopped)
        if write == WRITE_WRITTEN:
            if stopped():
                return 'stopped'
            log('已关闭黎明界角色加入动画（设为“不播放”）。')
            return 'fixed'
        if stopped():
            return 'stopped'
        log(WRITE_FAILED_HINT)
        return 'write_failed'
    except _ProbeTimeout:
        if stopped():
            return 'stopped'
        log('检查角色加入动画超时，跳过本地修改。' + MAP_HINT)
        return 'probe_timeout'
    except Exception:
        log(ERROR_HINT)
        return 'error'
