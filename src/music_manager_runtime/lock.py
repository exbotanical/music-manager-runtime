import fcntl
import logging
import os
import time
from typing import TYPE_CHECKING, Self

from .errors import LockHeldError

if TYPE_CHECKING:
    from pathlib import Path
    from types import TracebackType

log = logging.getLogger(__name__)

LOCK_FILE_MODE = 0o644
POLL_SECONDS = 0.05


class Flock:
    """An flock(2) on a lock file that stays in place on release.

    A shared holder excludes ``filelock.FileLock``, which takes ``LOCK_EX`` on the
    same file, and coexists with other shared holders. Entering waits up to
    ``timeout`` seconds for the lock.
    """

    def __init__(self, path: Path, *, shared: bool, timeout: float = 0) -> None:
        self.path: Path = path
        self.shared: bool = shared
        self.timeout: float = timeout
        self._descriptor: int | None = None

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, LOCK_FILE_MODE
        )
        if not self._acquire(descriptor):
            os.close(descriptor)
            mode = "shared" if self.shared else "exclusive"
            log.warning("%s lock %s is held by another process", mode, self.path)
            message = f"another process holds {self.path}"
            raise LockHeldError(message)
        self._descriptor = descriptor
        log.debug("locked %s", self.path)
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None

    def _acquire(self, descriptor: int) -> bool:
        operation = (fcntl.LOCK_SH if self.shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(descriptor, operation)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(POLL_SECONDS)
            else:
                return True
