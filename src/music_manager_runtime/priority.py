import os
from typing import TYPE_CHECKING, Literal, Protocol

import psutil

from .errors import PriorityError

if TYPE_CHECKING:
    from collections.abc import Mapping

IoClass = Literal["none", "best-effort", "idle"]


class ResourceSettings(Protocol):
    @property
    def workers(self) -> int: ...
    @property
    def nice(self) -> int: ...
    @property
    def io_class(self) -> IoClass: ...


IO_CLASSES: Mapping[IoClass, int] = {
    "none": psutil.IOPRIO_CLASS_NONE,
    "best-effort": psutil.IOPRIO_CLASS_BE,
    "idle": psutil.IOPRIO_CLASS_IDLE,
}


def lower_priority(resources: ResourceSettings) -> None:
    """Set the configured niceness and I/O class, or raise ``PriorityError``.

    Without CAP_SYS_NICE a process can only raise its niceness, so a niceness below
    the current one fails.
    """
    # Linux applies both to the calling thread only, and later threads and children
    # inherit them, so this runs before any thread exists.
    _set_niceness(resources.nice)
    _set_io_class(resources.io_class)


def worker_count(resources: ResourceSettings) -> int:
    if resources.workers:
        return resources.workers
    return psutil.cpu_count(logical=False) or os.process_cpu_count() or 1


def _set_niceness(nice: int) -> None:
    try:
        os.setpriority(os.PRIO_PROCESS, 0, nice)
    except PermissionError as error:
        current = os.getpriority(os.PRIO_PROCESS, 0)
        message = (
            f"cannot set the configured niceness {nice}: the process runs at"
            f" niceness {current} and may only raise it"
        )
        raise PriorityError(message) from error


def _set_io_class(io_class: IoClass) -> None:
    try:
        _ = psutil.Process().ionice(IO_CLASSES[io_class])
    except psutil.AccessDenied as error:
        message = f"cannot set the configured I/O class {io_class}: {error}"
        raise PriorityError(message) from error
