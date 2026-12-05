"""CN master database: download, verify and locate the shared game master.

Nothing here knows what a character, a quest or a score is.  A caller that needs
unit facts injects its extraction through ``validator``; the clan battle view and
the EX-quest reader only need the verified path, so they pass nothing.

The cache lives in ``data/master-cn``.  Earlier releases wrote it under the
Labyrinth tree; those installs are moved in place on first use, and a blocked
move keeps the existing download.
"""
import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import tempfile
import threading
import time
from types import MappingProxyType
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener, Request


MANIFEST_URL = 'https://github.com/wbero/autopcr-db-builder/releases/latest/download/manifest.json'
DATABASE_URL = 'https://github.com/wbero/autopcr-db-builder/releases/download/db-v{version}/{version}.db'
MAX_DATABASE_BYTES = 512 * 1024 * 1024
MIN_DATABASE_BYTES = 1_000_000

# Earlier releases kept the cache under the Labyrinth tree while only
# Labyrinth read it.  Clan battle and the EX-quest reader load the same
# download, so the directory moved to a neutral name.
DATABASE_SNAPSHOT = ContextVar('labyrinth_database_snapshot', default=None)

CACHE_DIRECTORY = 'data/master-cn'
LEGACY_CACHE_DIRECTORY = 'data/labyrinth/master-cn'

# The migration renames the cache tree and an update writes into it, so both run
# under one cross-process lock outside ``data/``.  The lock cannot live inside the
# tree: the tree moves while the migration holds it.
CACHE_LOCK = '.runtime/cn-master.lock'
CACHE_LOCK_WAIT_SECONDS = 2.0


class DatabaseError(ValueError):
    pass

def _version(value):
    if type(value) is not str or re.fullmatch(r'[0-9]{12}', value) is None:
        raise DatabaseError('database_manifest_invalid')
    return value


def _hash(value):
    if type(value) is not str or re.fullmatch(r'[a-fA-F0-9]{64}', value) is None:
        raise DatabaseError('database_manifest_invalid')
    return value.lower()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DatabaseError('database_manifest_invalid')
        result[key] = value
    return result


def _json(raw):
    if len(raw) > 65536:
        raise DatabaseError('database_manifest_invalid')
    value = json.loads(raw, object_pairs_hook=_object)
    if type(value) is not dict:
        raise DatabaseError('database_manifest_invalid')
    return value
@dataclass(frozen=True)
class DatabaseSnapshot:
    version: str = ''
    sha256: str = ''
    facts: object = None
def _has_master(directory):
    """Whether this directory holds a master whose bytes match its pointer.

    Existence is not enough: an interrupted cross-volume copy can leave the
    pointer beside a truncated database, and preferring that tree would strand
    the good legacy copy and force a re-download.
    """
    try:
        metadata = _json((directory / 'master_cn.metadata.json').read_bytes()[:65537])
    except (OSError, ValueError):
        return False
    if type(metadata) is not dict:
        return False
    for value in (metadata, metadata.get('previous')):
        if type(value) is not dict:
            continue
        digest = value.get('sha256')
        if type(digest) is not str:
            continue
        path = directory / ('master_cn.' + digest + '.db')
        try:
            if path.stat().st_size > MAX_DATABASE_BYTES:
                continue
            with path.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() == digest:
                    return True
        except OSError:
            continue
    return False


def _verified_directory(current, legacy):
    """The best verified tree, without moving or deleting anything."""
    if _has_master(current):
        return current
    if legacy.is_dir() and _has_master(legacy):
        return legacy
    return current


def _resolve_cache_locked(current, legacy):
    """Re-check both trees under the cache lock, then move if it is still needed.

    Every observation happens inside the lock: a concurrent first start may have
    finished the move — or left a partial copy — while this caller waited.
    """
    try:
        if not legacy.is_dir():
            return current
        # A neutral directory only wins when it actually holds a verified master.
        # An interrupted copy leaves an empty one; keeping it would strand the
        # good legacy copy and force a re-download.  The legacy tree is the only
        # copy while a move is blocked, so it is never removed before the neutral
        # tree is verified.
        if _has_master(current):
            return current
        if current.exists():
            shutil.rmtree(current, ignore_errors=True)
        current.parent.mkdir(parents=True, exist_ok=True)
        try:
            legacy.rename(current)
            return current
        except OSError:
            pass
        # Different volume or a bound handle: copy before dropping the old tree.
        # The copy is only trusted once its bytes check out; a copytree that
        # returns cleanly can still have written a truncated database.
        shutil.copytree(legacy, current)
        if not _has_master(current):
            shutil.rmtree(current, ignore_errors=True)
            return legacy
        shutil.rmtree(legacy, ignore_errors=True)
        return current
    except OSError:
        # A partial copy or a read-only install: drop the half-written tree so
        # the next start retries, then keep using the legacy directory.
        if current.exists() and not _has_master(current):
            shutil.rmtree(current, ignore_errors=True)
        if legacy.is_dir():
            return legacy
        return current


def _move_cache(root):
    """Move a legacy Labyrinth cache to the neutral directory; never fatal.

    The master files are ``master_cn.<sha256>.db`` plus a pointer JSON, so they
    stay valid under any directory name.  A blocked move keeps the legacy tree
    in use, and an already-downloaded master is never thrown away — not even by
    a neutral directory left behind by an interrupted copy.  The decision runs
    under the cache lock so two first starts cannot act on the same stale state.
    """
    current = root / CACHE_DIRECTORY
    legacy = root / LEGACY_CACHE_DIRECTORY
    if not legacy.is_dir():
        return current
    try:
        with _cache_lock(root):
            return _resolve_cache_locked(current, legacy)
    except DatabaseError:
        # Another instance owns the migration or an update right now.  Pick a
        # verified tree without moving or deleting anything; the next start
        # retries the move.
        return _verified_directory(current, legacy)
    except OSError:
        # No writable lock directory (read-only install): keep the legacy tree.
        return _verified_directory(current, legacy)


def verify_master(path, *, cancelled=lambda: False):
    """Bounded read-only check that the file really is a usable CN master.

    Every cache consumer needs this, whether or not it extracts facts, so it
    stays here rather than inside a validator.  Returns an open read-only
    connection; the caller closes it.
    """
    path = Path(path)
    if cancelled():
        raise DatabaseError('database_update_cancelled')
    if not MIN_DATABASE_BYTES <= path.stat().st_size <= MAX_DATABASE_BYTES:
        raise DatabaseError('database_size_invalid')
    with path.open('rb') as stream:
        if stream.read(16) != b'SQLite format 3\0':
            raise DatabaseError('database_header_invalid')
    deadline = time.monotonic() + 10
    db = None
    try:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.set_progress_handler(lambda: cancelled() or time.monotonic() >= deadline, 10000)
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise DatabaseError('database_integrity_invalid')
        if cancelled():
            raise DatabaseError('database_update_cancelled')
    except BaseException as error:
        if db is not None:
            db.close()
        if isinstance(error, sqlite3.DatabaseError):
            raise DatabaseError('database_integrity_invalid') from None
        raise
    return db


def _safe_url(url):
    value = urlsplit(url)
    if value.scheme != 'https' or value.username or value.password or value.port not in (None, 443) or value.hostname not in (
            'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'):
        raise DatabaseError('database_download_url_invalid')
    return url


class _Redirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        _safe_url(newurl)
        return super().redirect_request(request, fp, code, message, headers, newurl)


@contextlib.contextmanager
def _update_lock(path, *, timeout=0.0):
    """Take the byte lock, waiting up to ``timeout`` seconds while it is held."""
    stream = open(path, 'a+b')
    try:
        stream.seek(0, os.SEEK_END)
        if not stream.tell():
            stream.write(b'0'); stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            stream.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise DatabaseError('database_update_busy') from None
                time.sleep(.02)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def _cache_lock(root, *, timeout=None):
    """The one cross-process lock shared by the migration and every update."""
    path = root / CACHE_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    wait = CACHE_LOCK_WAIT_SECONDS if timeout is None else timeout
    return _update_lock(path, timeout=wait)


class DatabaseCache:
    """One verified CN master on disk: download it, re-verify it, locate it.

    ``validator`` is how a caller turns the verified file into what it needs.
    Passing none leaves ``snapshot().facts`` empty, which suits a reader that
    queries the database itself.
    """
    def __init__(self, root, *, opener=None, validator=None):
        self.root = Path(root).resolve()
        self.directory = _move_cache(self.root)
        self.metadata = self.directory / 'master_cn.metadata.json'
        self.validator = validator
        self._opener = opener or build_opener(_Redirects()).open
        self._cancelled = threading.Event()
        self._thread = None
        self._guard = threading.Lock()

    def _extract(self, path, *, cancelled=lambda: False):
        """Verify the file, then let the validator read whatever it needs.

        Verification runs even without a validator: a consumer that only wants
        the path must still reject a truncated or corrupt master.
        """
        db = verify_master(path, cancelled=cancelled)
        try:
            if self.validator is None:
                return MappingProxyType({})
            return self.validator(db, path, cancelled=cancelled)
        except sqlite3.DatabaseError:
            raise DatabaseError('database_integrity_invalid') from None
        finally:
            db.close()

    def _load(self, metadata):
        version = _version(metadata['version']); digest = _hash(metadata['sha256'])
        path = self.directory / ('master_cn.' + digest + '.db')
        if path.stat().st_size > MAX_DATABASE_BYTES or self._digest(path) != digest:
            raise DatabaseError('database_checksum_invalid')
        return DatabaseSnapshot(version, digest, self._extract(path))

    def snapshot(self):
        try:
            with self.metadata.open('rb') as stream:
                metadata = _json(stream.read(65537))
            for value in (metadata, metadata.get('previous')):
                if type(value) is dict:
                    try:
                        return self._load(value)
                    except (OSError, ValueError, KeyError):
                        pass
        except (OSError, ValueError):
            pass
        return DatabaseSnapshot(facts=MappingProxyType({}))

    def _check(self, deadline):
        if self._cancelled.is_set():
            raise DatabaseError('database_update_cancelled')
        if time.monotonic() >= deadline:
            raise DatabaseError('database_update_timeout')

    def _read(self, url, destination, limit, deadline):
        self._check(deadline)
        request = Request(_safe_url(url), headers={'User-Agent': 'Maa-PCR database updater', 'Accept': 'application/octet-stream'})
        total = 0
        with self._opener(request, timeout=5) as response:
            _safe_url(response.geturl())
            while True:
                self._check(deadline)
                block = response.read(min(65536, limit + 1 - total))
                if not block:
                    break
                total += len(block)
                if total > limit:
                    raise DatabaseError('database_size_invalid')
                destination.write(block)
        return total

    @staticmethod
    def _digest(path):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    def update(self):
        """Download and commit a newer master under the cache and update locks."""
        try:
            with _cache_lock(self.root):
                # Re-resolve under the lock: another process may have migrated or
                # updated the tree after this instance was constructed.
                self._resolve_directory()
                self.directory.mkdir(parents=True, exist_ok=True)
                with _update_lock(self.directory / '.update.lock'):
                    return self._update_locked()
        except DatabaseError as error:
            return dict(status='failed', reason=str(error))
        except (OSError, ValueError, KeyError, TypeError, HTTPException):
            return dict(status='failed', reason='database_update_failed')

    def _resolve_directory(self):
        """Locate the verified tree again while holding the cache lock."""
        self.directory = _resolve_cache_locked(self.root / CACHE_DIRECTORY,
                                               self.root / LEGACY_CACHE_DIRECTORY)
        self.metadata = self.directory / 'master_cn.metadata.json'

    def _update_locked(self):
        """Download, verify and commit one update; the caller holds both locks."""
        candidate = metadata_temp = None
        try:
            import io
            deadline = time.monotonic() + 120
            body = io.BytesIO()
            self._read(MANIFEST_URL, body, 65536, deadline)
            manifest = _json(body.getvalue())
            version = _version(manifest.get('db_version')); digest = _hash(manifest.get('checksum_sha256'))
            size = manifest.get('size_bytes')
            if size is not None and (type(size) is not int or not MIN_DATABASE_BYTES <= size <= MAX_DATABASE_BYTES):
                raise DatabaseError('database_manifest_invalid')
            current = self.snapshot()
            if current.version and version < current.version:
                raise DatabaseError('database_version_rollback')
            if (current.version, current.sha256) == (version, digest):
                return dict(status='up_to_date', version=version)
            fd, name = tempfile.mkstemp(prefix='master-cn-', suffix='.candidate', dir=self.directory)
            candidate = Path(name)
            with os.fdopen(fd, 'wb') as stream:
                actual_size = self._read(DATABASE_URL.format(version=version), stream, MAX_DATABASE_BYTES, deadline)
                stream.flush(); os.fsync(stream.fileno())
            if size is not None and actual_size != size:
                raise DatabaseError('database_size_invalid')
            if self._digest(candidate) != digest:
                raise DatabaseError('database_checksum_invalid')
            self._extract(candidate, cancelled=self._cancelled.is_set)
            self._check(deadline)
            metadata = dict(version=version, sha256=digest)
            if current.version:
                metadata['previous'] = dict(version=current.version, sha256=current.sha256)
            fd, name = tempfile.mkstemp(prefix='master-cn-', suffix='.metadata', dir=self.directory)
            metadata_temp = Path(name)
            with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
                json.dump(metadata, stream, separators=(',', ':'))
                stream.flush(); os.fsync(stream.fileno())
            target = self.directory / ('master_cn.' + digest + '.db')
            if not target.exists():
                os.replace(candidate, target)
            elif self._digest(target) != digest:
                os.replace(candidate, target)
            self._check(deadline)
            # The pointer is the sole commit; the old file remains available.
            os.replace(metadata_temp, self.metadata)
            return dict(status='updated', version=version)
        finally:
            for path in (candidate, metadata_temp):
                if path is not None:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)

    def start_update(self, emit=None):
        with self._guard:
            if self._thread is not None:
                return self._thread
            def run():
                result = self.update()
                if emit is not None and not self._cancelled.is_set():
                    with contextlib.suppress(Exception):
                        emit(dict(kind='database', **result))
            self._thread = threading.Thread(target=run, name='labyrinth-database-update', daemon=True)
            self._thread.start()
            return self._thread

    def close(self, timeout=.2):
        self._cancelled.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0, min(timeout, 5)))
            return not self._thread.is_alive()
        return True
