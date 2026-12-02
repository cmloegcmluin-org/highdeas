"""One running Highdeas per checkout, held by an operating-system file lock.

The operating system drops the lock the instant the process holding it ends,
crash included, so a lock left behind by a dead copy cannot keep the next
launch out. The holder writes its process id into the file, which is how a
refused launch finds the window to bring forward."""
import os
import sys
import time
from pathlib import Path

# Windows locks a byte range, and a locked range cannot be read by anyone
# else. The lock sits far past the process id, so the id stays readable.
_LOCKED_BYTE = 1 << 20


class InstanceLock:
    def __init__(self, path, *, clock=time.monotonic, sleep=time.sleep):
        self._path = Path(path)
        self._clock = clock
        self._sleep = sleep
        self._file = None

    def acquire(self, wait=0.0):
        """Hold the lock, waiting up to `wait` seconds for a copy that is on
        its way out. False when another copy still holds it."""
        deadline = self._clock() + wait
        while True:
            if self._try_lock():
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(0.1)

    def release(self):
        """Let go before this process hands over to a relaunch of itself."""
        if self._file is not None:
            self._file.close()
            self._file = None

    def holder(self):
        """The process id the running copy wrote down, or None."""
        try:
            return int(self._path.read_text(encoding="ascii").strip() or 0) or None
        except (OSError, ValueError):
            return None

    def _try_lock(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self._path, "a+b")
        try:
            _lock(handle)
        except OSError:
            handle.close()
            return False
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode("ascii"))
        handle.flush()
        self._file = handle
        return True


if sys.platform == "win32":
    import msvcrt

    def _lock(handle):
        handle.seek(_LOCKED_BYTE)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
