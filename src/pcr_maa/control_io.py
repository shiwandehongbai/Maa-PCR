"""Control-plane file primitives shared by every feature run directory.

Atomic JSON replacement plus the path checks that stop a run directory from
being redirected through a junction, symlink or hard link. No feature policy,
business field or device access lives here: each feature owns its run root and
its report content, and calls these helpers to publish a complete snapshot.
"""
import json
import os
import stat
from uuid import uuid4


def checked_directory(directory):
    """Reject symlinks and Windows junctions, including ancestors of the root."""
    for path in (*reversed(directory.parents), directory):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise ValueError('unsafe_control_path')


def plain_file(path, *, optional=False):
    """The stat of one regular, single-link file; reject unsafe path shapes."""
    checked_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise ValueError('control_file_missing') from None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & 0x400):
        raise ValueError('unsafe_control_path')
    return info


def atomic_json(path, value):
    """Replace one JSON snapshot atomically; a failed write keeps the old file."""
    plain_file(path, optional=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    temporary = path.with_name('.' + path.name + '-' + uuid4().hex + '.tmp')
    with temporary.open('x', encoding='utf-8') as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    plain_file(path, optional=True)
    os.replace(temporary, path)  # Readers see either complete snapshot; failures keep evidence.
