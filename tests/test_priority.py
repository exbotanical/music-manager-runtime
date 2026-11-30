import os
import sys
from dataclasses import dataclass

import psutil
import pytest

from music_manager_runtime.errors import PriorityError
from music_manager_runtime.priority import IoClass, lower_priority, worker_count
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

# A niceness below the current one, which a process without CAP_SYS_NICE cannot
# set, ends the meta command before any command runs.
RESTORE = """
import os, sys
from dataclasses import dataclass
from rich.console import Console
from music_manager_runtime.cli import ExitCodes, command_app, run_meta
from music_manager_runtime.errors import AppError, PriorityError
from music_manager_runtime.priority import lower_priority

@dataclass
class Resources:
    workers: int = 0
    nice: int = 0
    io_class: str = "idle"

app = command_app("demo", "Runs nothing.", [])

@app.meta.default
def launch() -> int:
    lower_priority(Resources())
    return 0

os.setpriority(os.PRIO_PROCESS, 0, 19)
codes = ExitCodes(ok=0, unexpected=1, errors={AppError: 1, PriorityError: 78})
notices = Console(file=sys.stderr, width=200)
sys.exit(run_meta(app, [], codes=codes, notices=notices, prefix="demo"))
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


def test_a_niceness_below_the_current_one_is_a_notice_with_the_mapped_code() -> None:
    result = capture(SubprocessRunner(ChildRegistry()), [sys.executable, "-c", RESTORE])
    assert (result.returncode, result.stderr.startswith(b"demo: ")) == (78, True)


def test_an_io_class_the_kernel_refuses_raises_a_priority_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_: psutil.Process, ioclass: int) -> None:
        raise psutil.AccessDenied(os.getpid(), msg=f"class {ioclass}")

    monkeypatch.setattr(psutil.Process, "ionice", refuse)
    current = os.getpriority(os.PRIO_PROCESS, 0)
    with pytest.raises(PriorityError):
        lower_priority(Resources(0, nice=current))
