"""Local file locks that protect read, modify and write cycles on local JSON files.

Several bots can run Threskor at the same time on the same computer. Without a lock, two
processes that read the same file, change it and write it back can overwrite each other and
lose records. This module gives every protected file an exclusive lock that works between
processes (an operating system lock on a small lock file next to the data) and between
threads of the same process (a reentrant thread lock).

The lock file stays on this computer. It holds no data and nothing about it leaves the computer.
"""

import contextlib
import errno
import os
import threading
import time

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

DEFAULT_TIMEOUT = 60.0
_POLL = 0.01

_registry_guard = threading.Lock()
_thread_locks: dict = {}
_depth = threading.local()


class LockTimeout(Exception):
    """The lock could not be taken within the allowed time."""


def _thread_lock_for(path: str):
    with _registry_guard:
        lock = _thread_locks.get(path)
        if lock is None:
            lock = threading.RLock()
            _thread_locks[path] = lock
        return lock


def _try_os_lock(fd: int) -> bool:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            raise
    if msvcrt is not None:  # pragma: no cover
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    return True  # pragma: no cover


def _os_unlock(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:  # pragma: no cover
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def lock_path_for(target: str) -> str:
    return os.path.abspath(target) + ".lock"


@contextlib.contextmanager
def locked(target: str, timeout: float = DEFAULT_TIMEOUT):
    """Hold an exclusive lock for the file at target. Reentrant inside one thread."""
    path = lock_path_for(target)
    depths = getattr(_depth, "held", None)
    if depths is None:
        depths = _depth.held = {}
    if depths.get(path):
        depths[path] += 1
        try:
            yield
        finally:
            depths[path] -= 1
        return
    tlock = _thread_lock_for(path)
    deadline = time.monotonic() + max(0.0, float(timeout))
    if not tlock.acquire(timeout=max(0.0, float(timeout))):
        raise LockTimeout("Another thread kept the lock on %s for too long." % os.path.basename(target))
    fd = None
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        while not _try_os_lock(fd):
            if time.monotonic() > deadline:
                raise LockTimeout("Another process kept the lock on %s for too long." % os.path.basename(target))
            time.sleep(_POLL)
        depths[path] = 1
        try:
            yield
        finally:
            depths[path] = 0
            _os_unlock(fd)
    finally:
        if fd is not None:
            os.close(fd)
        tlock.release()


def write_json_atomic(path: str, data, mode: int = 0o600) -> None:
    """Write JSON through a temporary file with a unique name, then replace the target."""
    import json
    import tempfile

    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Busy(Exception):
    """The lock is held by someone else right now."""


@contextlib.contextmanager
def try_locked(target: str):
    """Take the lock only if it is free at once, otherwise raise Busy."""
    path = lock_path_for(target)
    tlock = _thread_lock_for(path)
    if not tlock.acquire(blocking=False):
        raise Busy(path)
    fd = None
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        if not _try_os_lock(fd):
            raise Busy(path)
        try:
            yield
        finally:
            _os_unlock(fd)
    finally:
        if fd is not None:
            os.close(fd)
        tlock.release()
