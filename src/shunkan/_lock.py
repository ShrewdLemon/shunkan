"""An exclusive lock on a file, shared across processes: fcntl.flock, or msvcrt on Windows."""

from __future__ import annotations

import os
import time
from contextlib import contextmanager

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt


def _acquire(fd: int, wait: bool) -> bool:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if wait:
                raise
            return False
        return True
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            if not wait:
                return False
            time.sleep(0.05)


def _release(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def exclusive(path, wait: bool = True):
    """Yield True while holding the lock; with wait=False, yield False at once if it is held."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        held = _acquire(fd, wait)
        try:
            yield held
        finally:
            if held:
                _release(fd)
    finally:
        os.close(fd)
