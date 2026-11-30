import faulthandler
import signal
from contextlib import contextmanager
from typing import TYPE_CHECKING

from .errors import AbortedError, TerminatedError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from types import FrameType

SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)
DEFAULT_DRAIN_NOTICE = "finishing the work in progress; press Ctrl+C again to abort"
ABORT_NOTICE = "aborting"
WAIT_NOTICE = "aborting; wait"
SIGNALS_TO_ABORT = 2
STOPPED_MESSAGE = "stopped by a signal"


class ShutdownController:
    """Two-stage SIGINT and SIGTERM handling: the first drains, the second aborts."""

    def __init__(self, notify: Callable[[str], None]) -> None:
        self._notify: Callable[[str], None] = notify
        self._received: list[signal.Signals] = []
        self._abort_callbacks: list[Callable[[], None]] = []
        self.drain_notice: str = DEFAULT_DRAIN_NOTICE

    @contextmanager
    def installed(self) -> Generator[None]:
        previous = {signum: signal.getsignal(signum) for signum in SHUTDOWN_SIGNALS}
        for signum in SHUTDOWN_SIGNALS:
            _ = signal.signal(signum, self._handle)
        try:
            yield
        finally:
            for signum, handler in previous.items():
                _ = signal.signal(signum, handler)

    def receive(self, signum: signal.Signals) -> None:
        self._received.append(signum)
        count = len(self._received)
        if count < SIGNALS_TO_ABORT:
            self._notify(self.drain_notice)
        elif count == SIGNALS_TO_ABORT:
            self._notify(ABORT_NOTICE)
            for callback in self._abort_callbacks:
                callback()
        else:
            self._notify(WAIT_NOTICE)

    def on_abort(self, callback: Callable[[], None]) -> None:
        self._abort_callbacks.append(callback)
        if self.aborting:
            callback()

    @property
    def draining(self) -> bool:
        return bool(self._received)

    @property
    def aborting(self) -> bool:
        return len(self._received) >= SIGNALS_TO_ABORT

    def checkpoint(self) -> None:
        if self.aborting:
            raise self._stop_error()

    def stop_if_draining(self) -> None:
        if self.draining:
            raise self._stop_error()

    def stop_error(self) -> AbortedError | None:
        """Return the error that stands for the first signal received, if any.

        A command that drains and returns normally ends with this error's exit code.
        """
        return self._stop_error() if self._received else None

    def _handle(self, signum: int, _frame: FrameType | None) -> None:
        self.receive(signal.Signals(signum))

    def _stop_error(self) -> AbortedError:
        if self._received[0] == signal.SIGTERM:
            return TerminatedError(STOPPED_MESSAGE)
        return AbortedError(STOPPED_MESSAGE)


def register_stack_dump() -> None:
    faulthandler.register(signal.SIGUSR1, all_threads=True)
