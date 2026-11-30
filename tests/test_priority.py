import os
import sys
from dataclasses import dataclass

import psutil
import pytest

from music_manager_runtime.priority import IoClass, worker_count
from music_manager_runtime.processes import ChildRegistry, SubprocessRunner, capture

LOWER = """
import os, psutil
from dataclasses import dataclass
from music_manager_runtime.priority import lower_priority

@dataclass
class Resources:
    workers: int = 0
    nice: int = 19
    io_class: str = "idle"

lower_priority(Resources())
print(os.getpriority(os.PRIO_PROCESS, 0), psutil.Process().ionice().ioclass)
"""


@dataclass(frozen=True, slots=True)
class Resources:
    workers: int
    nice: int = 19
    io_class: IoClass = "idle"


def test_lower_priority_sets_nice_19_and_the_idle_io_class() -> None:
    result = capture(SubprocessRunner(ChildRegistry()), [sys.executable, "-c", LOWER])
    assert result.stdout.split() == [b"19", str(int(psutil.IOPRIO_CLASS_IDLE)).encode()]


@pytest.mark.parametrize(
    ("workers", "expected"),
    [(3, 3), (0, psutil.cpu_count(logical=False) or os.process_cpu_count())],
)
def test_worker_count(workers: int, expected: int) -> None:
    assert worker_count(Resources(workers)) == expected
