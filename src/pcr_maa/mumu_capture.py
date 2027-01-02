"""Read-only MuMu capture and process/display verification for GUI and Labyrinth."""
import ctypes as ct
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import uuid


_MANAGER = 'e327b464cce9e4d3378fd311211c4f894a8c29ca99af69f8eabd9ad6852ba1a1'
_RENDERER = '8ded2b5d334cbe875e7e1223bb0b5d0eaa3fcaf1b1558e9a9d15095e41e02d0f'
_WIDTH, _HEIGHT = 1920, 1080
_WORKER = 'runtime/capture/PcrMuMuFrame.exe'


def _root():
    # Never accept a user-supplied library path or search the current directory.
    if sys.platform != 'win32' or ct.sizeof(ct.c_void_p) != 8:
        raise ValueError('Only Windows x64 is supported')
    path = ct.create_unicode_buffer(260)
    if ct.windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, path) or not path.value:
        raise ValueError('Program Files unavailable')
    return Path(path.value) / 'Netease/MuMuPlayer-12.0'


def _verified(path, expected):
    if path.resolve(strict=True) != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError('Unknown MuMu binary')
    return path


def _frame_worker(package):
    """Accept only the helper shipped in this package. An unbuilt checkout uses Python."""
    target = package / _WORKER
    index = package / 'package-manifest.json'
    if not index.exists() and not target.exists():
        return None
    if index.resolve(strict=True) != index or index.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('Invalid package manifest')
    manifest = json.loads(index.read_bytes())
    rows = manifest.get('files') if isinstance(manifest, dict) else None
    if not isinstance(rows, list):
        raise ValueError('Invalid package manifest')
    matches = [row for row in rows if isinstance(row, dict) and row.get('path') == _WORKER]
    if not matches and not target.exists():
        return None
    if (len(matches) != 1 or type(matches[0].get('size')) is not int
            or not 0 < matches[0]['size'] <= 4 * 1024 * 1024
            or target.stat().st_size != matches[0]['size']):
        raise ValueError('Missing or unverified frame helper')
    return _verified(target, matches[0].get('sha256'))


def _process_start(pid):
    from ctypes import wintypes as wt
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = wt.DWORD, wt.BOOL, wt.DWORD
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.GetProcessTimes.argtypes = (wt.HANDLE,) + (ct.POINTER(wt.FILETIME),) * 4
    kernel.WaitForSingleObject.argtypes = wt.HANDLE, wt.DWORD
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)  # query limited information + synchronize
    if not handle:
        raise ValueError('MuMu process not accessible')
    try:
        times = [wt.FILETIME() for _ in range(4)]
        if (not kernel.GetProcessTimes(handle, *(ct.byref(t) for t in times))
                or kernel.WaitForSingleObject(handle, 0) != 258):  # WAIT_TIMEOUT = still running
            raise ValueError('MuMu process no longer running')
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def local_adb(connection):
    """Accept the bundled ADB and the identical copy reported by device discovery."""
    try:
        root = _root()
        main = root / 'nx_main/adb.exe'
        path = Path(connection['adb_path'])
        if path == main:
            return True
        if path != root / 'nx_device/12.0/shell/adb.exe':
            return False
        return (main.resolve(strict=True) == main and path.resolve(strict=True) == path
                and hashlib.sha256(main.read_bytes()).digest() == hashlib.sha256(path.read_bytes()).digest())
    except (KeyError, TypeError, ValueError, OSError):
        return False


def prepare(connection, server, logical, physical):
    """Return a fixed read command only after checking the current ADB binding."""
    if (os.environ.get('PCR_MUMU_CAPTURE') != '1' or server != 'cn-bilibili'
            or type(logical) is not int or not 1 <= logical <= 255
            or type(physical) is not str or not physical.isascii() or not physical.isdigit()
            or physical.startswith('0') or len(physical) > 20):
        return None
    try:
        root = _root()
        if not local_adb(connection):
            return None
        manager = _verified(root / 'nx_main/MuMuManager.exe', _MANAGER)
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        # The GUI owner's control thread can be blocked reading a Windows pipe.
        # A child inheriting that pipe may hang even during Python startup.
        reply = subprocess.run([str(manager), 'info', '-v', '0'], capture_output=True,
                               stdin=subprocess.DEVNULL, check=True, timeout=5, creationflags=flags)
        info = json.loads(reply.stdout)
        if (not isinstance(info, dict) or info.get('index') != '0'
                or info.get('is_process_started') is not True or info.get('is_android_started') is not True
                or info.get('adb_host_ip') != '127.0.0.1' or type(info.get('adb_port')) is not int
                or connection['serial'] != f"127.0.0.1:{info['adb_port']}"
                or type(info.get('pid')) is not int or not 0 < info['pid'] < 2**32):
            return None
        pid = info['pid']
        source = Path(__file__).resolve()
        helper = _frame_worker(source.parents[2])
        command = [str(helper)] if helper else [sys.executable, '-I', '-S', '-B', str(source)]
        command.extend((str(logical), str(pid), str(_process_start(pid))))
        subprocess.run(command, check=True, timeout=5, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=flags)
        return command
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError):
        return None


def probe(request):
    """The GUI supplies its verified binding and constructs its own fixed command."""
    if (not isinstance(request, dict)
            or set(request) != {'adb_path', 'serial', 'app_package', 'logical', 'physical'}
            or request['app_package'] != 'com.bilibili.priconne'
            or not all(isinstance(request[k], str) and request[k] for k in ('adb_path', 'serial'))):
        return None
    command = prepare(request, 'cn-bilibili', request['logical'], request['physical'])
    if command:
        return ('native ' if len(command) == 4 else '') + ' '.join(command[-2:])
    return None


_PRIMARY_RENDERER = '5ca4b973003675de880f9bb8fc16a5568697ed8068718835267a15a8c2f8e977'
_PUBLISHER_PATTERN = r'(?:^|, )SERIALNUMBER=91330000788831167A(?:,|$)'


class _CryptDataBlob(ct.Structure):
    _fields_ = [('cbData', ct.c_uint32), ('pbData', ct.c_void_p)]


class _CertAlgorithmIdentifier(ct.Structure):
    _fields_ = [('pszObjId', ct.c_char_p), ('Parameters', _CryptDataBlob)]


class _FileTime(ct.Structure):
    _fields_ = [('dwLowDateTime', ct.c_uint32), ('dwHighDateTime', ct.c_uint32)]


class _CertInfoPrefix(ct.Structure):
    _fields_ = [
        ('dwVersion', ct.c_uint32),
        ('SerialNumber', _CryptDataBlob),
        ('SignatureAlgorithm', _CertAlgorithmIdentifier),
        ('Issuer', _CryptDataBlob),
        ('NotBefore', _FileTime),
        ('NotAfter', _FileTime),
        ('Subject', _CryptDataBlob),
    ]


class _CertContext(ct.Structure):
    _fields_ = [
        ('dwCertEncodingType', ct.c_uint32),
        ('pbCertEncoded', ct.c_void_p),
        ('cbCertEncoded', ct.c_uint32),
        ('pCertInfo', ct.POINTER(_CertInfoPrefix)),
        ('hCertStore', ct.c_void_p),
    ]


class _WinTrustFileInfo(ct.Structure):
    _fields_ = [
        ('cbStruct', ct.c_uint32),
        ('pcwszFilePath', ct.c_wchar_p),
        ('hFile', ct.c_void_p),
        ('pgKnownSubject', ct.c_void_p),
    ]


class _WinTrustData(ct.Structure):
    _fields_ = [
        ('cbStruct', ct.c_uint32),
        ('pPolicyCallbackData', ct.c_void_p),
        ('pSIPClientData', ct.c_void_p),
        ('dwUIChoice', ct.c_uint32),
        ('fdwRevocationChecks', ct.c_uint32),
        ('dwUnionChoice', ct.c_uint32),
        ('pFile', ct.c_void_p),
        ('dwStateAction', ct.c_uint32),
        ('hWVTStateData', ct.c_void_p),
        ('pwszURLReference', ct.c_wchar_p),
        ('dwProvFlags', ct.c_uint32),
        ('dwUIContext', ct.c_uint32),
        ('pSignatureSettings', ct.c_void_p),
    ]


def _authenticode_signer(path):
    """Return the Authenticode signer Subject of a Windows PE file, or raise ValueError.

    Verification is in-process: no PowerShell child process, module loading,
    environment or timeout is involved. WinVerifyTrust checks the signature and
    chain with cache-only retrieval (no network revocation lookup), then
    CMSG_SIGNER_ONLY_FLAG returns the actual signer certificate without a
    second verification so the publisher serial is checked on that certificate.
    """
    if sys.platform != 'win32' or ct.sizeof(ct.c_void_p) != 8:
        raise ValueError('Unknown MuMu binary')
    try:
        wintrust = ct.WinDLL('wintrust', use_last_error=True)
        crypt32 = ct.WinDLL('crypt32', use_last_error=True)
    except OSError:
        raise ValueError('Unknown MuMu binary') from None
    wintrust.WinVerifyTrust.argtypes = (ct.c_void_p, ct.c_void_p, ct.POINTER(_WinTrustData))
    wintrust.WinVerifyTrust.restype = ct.c_long
    crypt32.CryptQueryObject.argtypes = (
        ct.c_uint32, ct.c_wchar_p, ct.c_uint32, ct.c_uint32, ct.c_uint32,
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_void_p))
    crypt32.CryptQueryObject.restype = ct.c_int
    crypt32.CryptMsgGetAndVerifySigner.argtypes = (
        ct.c_void_p, ct.c_uint32, ct.c_void_p, ct.c_uint32,
        ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_uint32))
    crypt32.CryptMsgGetAndVerifySigner.restype = ct.c_int
    crypt32.CryptMsgClose.argtypes = (ct.c_void_p,)
    crypt32.CertCloseStore.argtypes = (ct.c_void_p, ct.c_uint32)
    crypt32.CertFreeCertificateContext.argtypes = (ct.c_void_p,)
    crypt32.CertNameToStrW.argtypes = (
        ct.c_uint32, ct.POINTER(_CryptDataBlob), ct.c_uint32, ct.c_wchar_p, ct.c_uint32)
    crypt32.CertNameToStrW.restype = ct.c_uint32

    action = (ct.c_ubyte * 16).from_buffer_copy(
        uuid.UUID('00AAC56B-CD44-11d0-8CC2-00C04FC295EE').bytes_le)
    file_info = _WinTrustFileInfo()
    file_info.cbStruct = ct.sizeof(_WinTrustFileInfo)
    file_info.pcwszFilePath = str(path)
    data = _WinTrustData()
    data.cbStruct = ct.sizeof(_WinTrustData)
    data.dwUIChoice = 2           # WTD_UI_NONE
    data.fdwRevocationChecks = 0  # WTD_REVOKE_NONE
    data.dwUnionChoice = 1        # WTD_CHOICE_FILE
    data.pFile = ct.addressof(file_info)
    data.dwStateAction = 1        # WTD_STATEACTION_VERIFY
    data.dwProvFlags = 0x10 | 0x1000 | 0x2000  # WTD_REVOKE_NONE | CACHE_ONLY_URL_RETRIEVAL | DISABLE_MD2_MD4
    try:
        status = wintrust.WinVerifyTrust(None, ct.byref(action), ct.byref(data))
    finally:
        data.dwStateAction = 2    # WTD_STATEACTION_CLOSE
        try:
            wintrust.WinVerifyTrust(None, ct.byref(action), ct.byref(data))
        except OSError:
            pass
    if status != 0:
        raise ValueError('Unknown MuMu binary')

    encoding = ct.c_uint32()
    content_type = ct.c_uint32()
    format_type = ct.c_uint32()
    store = ct.c_void_p()
    message = ct.c_void_p()
    try:
        if not crypt32.CryptQueryObject(
                1, str(path), 0x400, 0x2, 0,  # CERT_QUERY_OBJECT_FILE, PKCS7_SIGNED_EMBED, BINARY
                ct.byref(encoding), ct.byref(content_type), ct.byref(format_type),
                ct.byref(store), ct.byref(message), None):
            raise ValueError('Unknown MuMu binary')
        signer = ct.c_void_p()
        signer_index = ct.c_uint32(0)
        if not crypt32.CryptMsgGetAndVerifySigner(
                message, 0, None, 0x2, ct.byref(signer), ct.byref(signer_index)) or not signer.value:
            raise ValueError('Unknown MuMu binary')
        try:
            context = ct.cast(signer, ct.POINTER(_CertContext)).contents
            subject_blob = context.pCertInfo.contents.Subject
            length = crypt32.CertNameToStrW(0x10001, ct.byref(subject_blob), 3, None, 0)
            if length <= 1:
                raise ValueError('Unknown MuMu binary')
            buffer = ct.create_unicode_buffer(length)
            written = crypt32.CertNameToStrW(0x10001, ct.byref(subject_blob), 3, buffer, length)
            if written <= 1 or not buffer.value:
                raise ValueError('Unknown MuMu binary')
            return buffer.value
        finally:
            if signer.value:
                crypt32.CertFreeCertificateContext(signer)
    finally:
        if message.value:
            crypt32.CryptMsgClose(message)
        if store.value:
            crypt32.CertCloseStore(store, 0)


def _trusted_component(path, known_digests):
    """Allow reviewed binaries and newer releases signed by the same NetEase publisher."""
    if (not path.is_absolute() or not path.drive or path.drive.startswith('\\')
            or path.resolve(strict=True) != path or path.stat().st_size > 128 * 1024 * 1024):
        raise ValueError('Invalid MuMu binary')
    with path.open('rb') as source:
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
    if digest in known_digests:
        return path
    # Do not execute a manager, or load a DLL, on name alone. Verification runs
    # in-process so slow PowerShell start-up can never exhaust a child timeout.
    try:
        subject = _authenticode_signer(path)
    except (OSError, ValueError, ct.ArgumentError):
        raise ValueError('Unknown MuMu binary') from None
    if not re.search(_PUBLISHER_PATTERN, subject, re.IGNORECASE):
        raise ValueError('Unknown MuMu binary')
    return path


def verified_renderer(root, path):
    if path not in (root / 'nx_main/sdk/external_renderer_ipc.dll',
                    root / 'shell/sdk/external_renderer_ipc.dll',
                    root / 'nx_device/12.0/shell/sdk/external_renderer_ipc.dll'):
        raise ValueError('Invalid MuMu capture library')
    return _trusted_component(path, (_PRIMARY_RENDERER, _RENDERER))


def installation(adb):
    """Recognize the manager and shell ADB paths from the selected installation."""
    path = Path(adb)
    if (not path.is_absolute() or path.drive.startswith('\\') or path.resolve(strict=True) != path
            or not path.is_file() or path.name.casefold() != 'adb.exe'):
        raise ValueError('Invalid MuMu ADB')
    if tuple(x.casefold() for x in path.parts[-4:]) == ('nx_device', '12.0', 'shell', 'adb.exe'):
        return path.parents[3]
    if path.parent.name.casefold() in ('nx_main', 'shell'):
        return path.parents[1]
    raise ValueError('Unsupported MuMu installation')


def select_instance(inventory, serial):
    """Map one loopback transport to one ready instance; never derive an index from a port."""
    if type(inventory) is not dict:
        raise ValueError('Invalid MuMu inventory')
    rows = [inventory] if 'index' in inventory else inventory.values()
    matches = [row for row in rows if type(row) is dict and row.get('adb_host_ip') == '127.0.0.1'
               and type(row.get('adb_port')) is int and 1 <= row['adb_port'] <= 65535
               and serial == f"127.0.0.1:{row['adb_port']}"]
    if len(matches) != 1:
        raise ValueError('Ambiguous MuMu instance')
    item = matches[0]
    number = item.get('index')
    if (type(number) is not str or not number.isascii() or not number.isdecimal()
            or len(number) > 3 or str(int(number)) != number or int(number) > 255
            or type(item.get('error_code')) is not int or item['error_code'] != 0
            or item.get('is_process_started') is not True
            or (item.get('is_android_started') is not True and item.get('player_state') != 'start_finished')
            or type(item.get('pid')) is not int or not 0 < item['pid'] < 2**32):
        raise ValueError('MuMu instance not ready')
    return int(number), item['pid']


def capture_identity(connection, extras, package, logical):
    """Independently verify the GUI-selected installation, package, process, instance and display."""
    serial = connection['serial']
    config = extras['mumu']
    if (not serial.startswith('127.0.0.1:') or config['app_package'] != package
            or config['app_cloned_index'] != 0 or config['enable'] is not True):
        raise ValueError('Unverified MuMu target')
    root = installation(connection['adb_path'])
    if root != Path(config['path']):
        raise ValueError('MuMu installation changed')
    library = verified_renderer(root, Path(config['lib']))
    manager = root / 'nx_main/MuMuManager.exe'
    if not manager.exists():
        manager = root / 'shell/MuMuManager.exe'
    _trusted_component(manager, (_MANAGER,))
    response = subprocess.run([str(manager), 'info', '--vmindex', 'all'], check=True, timeout=5,
                              capture_output=True, stdin=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    from .labyrinth.owned_runtime import unique_object
    index, pid = select_instance(json.loads(response.stdout, object_pairs_hook=unique_object), serial)
    if index != config['index']:
        raise ValueError('MuMu instance changed')
    return str(root), str(library), index, package, logical, pid, _process_start(pid)


def _renderer(root, library=None):
    path = verified_renderer(root, library or root / 'nx_device/12.0/shell/sdk/external_renderer_ipc.dll')
    lib = ct.WinDLL(str(path))
    number = ct.c_int
    pointer = ct.POINTER(number)
    lib.nemu_connect.argtypes = ct.c_wchar_p, number
    lib.nemu_disconnect.argtypes = (number,)
    lib.nemu_disconnect.restype = None
    lib.nemu_get_display_id.argtypes = number, ct.c_char_p, number
    lib.nemu_capture_display.argtypes = number, ct.c_uint, number, pointer, pointer, ct.POINTER(ct.c_ubyte)
    return lib


def _pixels(lib, root, logical):
    handle = lib.nemu_connect(str(root), 0)
    if handle <= 0:
        raise ValueError('Connection failed')
    try:
        def check_display():
            if not 1 <= logical <= 255 or lib.nemu_get_display_id(handle, b'com.bilibili.priconne', 0) != logical:
                raise ValueError('Game display changed')

        def read(length, buffer):
            w, h = ct.c_int(), ct.c_int()
            if (lib.nemu_capture_display(handle, logical, length, ct.byref(w), ct.byref(h), buffer)
                    or (w.value, h.value) != (_WIDTH, _HEIGHT)):
                raise ValueError('Unexpected capture or size')

        check_display()
        read(0, None)
        stride = 4 * _WIDTH
        pixels = (ct.c_ubyte * (stride * _HEIGHT))()
        read(len(pixels), pixels)
        check_display()
        data = memoryview(pixels).cast('B')
        return b''.join(data[i:i + stride] for i in range(len(data) - stride, -1, -stride))
    finally:
        lib.nemu_disconnect(handle)


def _write_frame(logical, pid, started):
    # The renderer writes status lines to stdout, even on disconnect.
    with os.fdopen(os.dup(sys.stdout.fileno()), 'wb') as output:
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        if _process_start(pid) != started:
            raise ValueError('MuMu restarted')
        root = _root()
        pixels = _pixels(_renderer(root), root, logical)
        if _process_start(pid) != started:
            raise ValueError('MuMu restarted during capture')
        header = struct.pack('<4I', _WIDTH, _HEIGHT, 1, 1)
        output.write(gzip.compress(header + pixels, compresslevel=0, mtime=0))


def _watch_display():
    """One process owns one SDK handle. stdout carries only one byte per poll."""
    with os.fdopen(os.dup(sys.stdout.fileno()), 'wb', buffering=0) as output:
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        source = sys.stdin.buffer
        raw = source.readline(8193)
        if len(raw) > 8192 or not raw.endswith(b'\n'):
            raise ValueError('Invalid capture check')
        root, library, index, package, logical, pid, started = json.loads(raw)
        if (type(index) is not int or not 0 <= index <= 255 or type(logical) is not int
                or not 0 <= logical <= 255 or type(pid) is not int or not 0 < pid < 2**32
                or _process_start(pid) != started or type(package) is not str
                or not package.isascii() or not 0 < len(package) <= 200):
            raise ValueError('Invalid capture identity')
        lib = _renderer(Path(root), Path(library))
        handle = lib.nemu_connect(root, index)
        if handle <= 0:
            raise ValueError('Capture check unavailable')
        try:
            while source.read(1) == b'?':
                if (_process_start(pid) != started or
                        lib.nemu_get_display_id(handle, package.encode('ascii'), 0) != logical):
                    output.write(b'0')
                    return
                output.write(b'1')
        finally:
            lib.nemu_disconnect(handle)


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--probe']:
            line = sys.stdin.buffer.readline(8193)
            if len(line) > 8192 or not line.endswith(b'\n'):
                sys.exit(1)
            print(probe(json.loads(line)) or 'unavailable')
        elif sys.argv[1:] == ['--watch-display']:
            _watch_display()
        elif len(sys.argv) == 4:
            _write_frame(*map(int, sys.argv[1:]))
        else:
            sys.exit(1)
    except (OSError, ValueError, AttributeError, RecursionError, subprocess.SubprocessError):
        sys.exit(1)
