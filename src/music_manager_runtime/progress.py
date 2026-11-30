import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, override

from rich.console import Group
from rich.filesize import decimal
from rich.live import Live
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
)
from rich.text import Text

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import PurePath

    from rich.console import Console

REFRESHES_PER_SECOND = 8
RATE_MIN_ELAPSED_SECONDS = 3.0
RATE_WINDOW_SECONDS = 10.0


class ProgressSink(Protocol):
    def begin(
        self, phase: str, files: int, total_bytes: int, unit: str = "files"
    ) -> None: ...

    def started(self, path: PurePath) -> None: ...

    def flushed(self, nbytes: int) -> None:
        """Count ``nbytes`` more of the phase's bytes as done."""
        ...

    def finished(self, path: PurePath) -> None: ...

    def end(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ProgressSnapshot:
    phase: str
    unit: str
    files_done: int
    files_total: int
    bytes_done: int
    bytes_total: int
    oldest: PurePath | None
    oldest_age_seconds: float


class ProgressState:
    """Counters and in-flight files, shared by workers and the reporting thread."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock: Callable[[], float] = clock
        self._lock: threading.Lock = threading.Lock()
        self._phase: str = ""
        self._unit: str = "files"
        self._files_total: int = 0
        self._bytes_total: int = 0
        self._files_done: int = 0
        self._bytes_done: int = 0
        self._in_flight: dict[PurePath, float] = {}

    def begin(
        self, phase: str, files: int, total_bytes: int, unit: str = "files"
    ) -> None:
        with self._lock:
            self._phase = phase
            self._unit = unit
            self._files_total = files
            self._bytes_total = total_bytes
            self._files_done = 0
            self._bytes_done = 0
            self._in_flight.clear()

    def started(self, path: PurePath) -> None:
        with self._lock:
            self._in_flight[path] = self._clock()

    def flushed(self, nbytes: int) -> None:
        with self._lock:
            self._bytes_done += nbytes

    def finished(self, path: PurePath) -> None:
        with self._lock:
            _ = self._in_flight.pop(path, None)
            self._files_done += 1

    def end(self) -> None:
        with self._lock:
            self._in_flight.clear()

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            oldest = min(
                self._in_flight.items(), key=lambda item: item[1], default=None
            )
            return ProgressSnapshot(
                phase=self._phase,
                unit=self._unit,
                files_done=self._files_done,
                files_total=self._files_total,
                bytes_done=self._bytes_done,
                bytes_total=self._bytes_total,
                oldest=oldest[0] if oldest else None,
                oldest_age_seconds=self._clock() - oldest[1] if oldest else 0,
            )


def render_heartbeat(snapshot: ProgressSnapshot, prefix: str) -> str:
    line = (
        f"{prefix}: {snapshot.phase} {snapshot.files_done} of {snapshot.files_total}"
        f" {snapshot.unit}, {decimal(snapshot.bytes_done)} of"
        f" {decimal(snapshot.bytes_total)}"
    )
    if snapshot.oldest is None:
        return line
    age = f"{snapshot.oldest_age_seconds:.0f} s"
    return f"{line}; oldest in progress: {snapshot.oldest} ({age})"


class HeartbeatProgress:
    """Emits one counter line every ``interval`` seconds."""

    def __init__(
        self,
        emit: Callable[[str], None],
        interval: float,
        *,
        prefix: str,
        verbose: bool,
        state: ProgressState | None = None,
    ) -> None:
        self._emit: Callable[[str], None] = emit
        self._interval: float = interval
        self._prefix: str = prefix
        self._verbose: bool = verbose
        self._state: ProgressState = state or ProgressState()
        self._stop: threading.Event = threading.Event()
        self._thread: threading.Thread | None = None

    def begin(
        self, phase: str, files: int, total_bytes: int, unit: str = "files"
    ) -> None:
        self._state.begin(phase, files, total_bytes, unit)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._beat, name="heartbeat", daemon=True
        )
        self._thread.start()

    def started(self, path: PurePath) -> None:
        self._state.started(path)

    def flushed(self, nbytes: int) -> None:
        self._state.flushed(nbytes)

    def finished(self, path: PurePath) -> None:
        self._state.finished(path)
        if self._verbose:
            self._emit(f"{self._prefix}: done {path}")

    def end(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def beat(self) -> None:
        self._emit(render_heartbeat(self._state.snapshot(), self._prefix))

    def _beat(self) -> None:
        while not self._stop.wait(self._interval):
            self.beat()


class RichProgress:
    """Shows one live region per phase, redrawn in place until the phase ends.

    The first row counts the files and bytes done, with the rate, elapsed time, and
    ETA; below it, each item in progress has a spinner and its own elapsed time.
    """

    def __init__(self, console: Console, *, prefix: str, verbose: bool) -> None:
        self._console: Console = console
        self._prefix: str = prefix
        self._verbose: bool = verbose
        self._lock: threading.Lock = threading.Lock()
        self._live: Live | None = None
        self._overall: Progress = _overall_progress()
        self._items: Progress = _item_progress()
        self._phase: TaskID | None = None
        self._in_flight: dict[PurePath, TaskID] = {}
        self._files_total: int = 0
        self._files_done: int = 0
        self._unit: str = "files"

    def begin(
        self, phase: str, files: int, total_bytes: int, unit: str = "files"
    ) -> None:
        with self._lock:
            self._files_total = files
            self._files_done = 0
            self._unit = unit
            self._in_flight.clear()
            label = self._files_label()
        # Each phase gets a new live region: a restarted one first erases as many
        # lines as it last drew, which by then are the notices printed after it.
        self._overall = _overall_progress()
        self._items = _item_progress()
        self._phase = self._overall.add_task(
            phase, total=total_bytes or None, files=label
        )
        self._live = Live(
            Group(self._overall, self._items),
            console=self._console,
            transient=True,
            refresh_per_second=REFRESHES_PER_SECOND,
            redirect_stdout=False,
        )
        self._live.start()

    def started(self, path: PurePath) -> None:
        task = self._items.add_task(path.name)
        with self._lock:
            self._in_flight[path] = task

    def flushed(self, nbytes: int) -> None:
        if self._phase is not None:
            self._overall.update(self._phase, advance=nbytes)

    def finished(self, path: PurePath) -> None:
        with self._lock:
            task = self._in_flight.pop(path, None)
            self._files_done += 1
            label = self._files_label()
        if task is not None:
            self._items.remove_task(task)
        if self._phase is not None:
            self._overall.update(self._phase, files=label)
        if self._verbose:
            print_plain(self._console, f"{self._prefix}: done {path}")

    def end(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None
        self._phase = None

    def _files_label(self) -> str:
        return f"{self._files_done}/{self._files_total} {self._unit}"


class StableTransferSpeedColumn(ProgressColumn):
    """Shows a task's byte rate over its last ``window`` seconds.

    The rate is ``?`` until the task has run for ``min_elapsed`` seconds.
    """

    def __init__(
        self,
        min_elapsed: float = RATE_MIN_ELAPSED_SECONDS,
        window: float = RATE_WINDOW_SECONDS,
    ) -> None:
        super().__init__()
        self._rate: _StableRate = _StableRate(min_elapsed, window)

    @override
    def render(self, task: Task) -> Text:
        rate = self._rate.sample(task)
        shown = "?" if rate is None else f"{decimal(int(rate))}/s"
        return Text(shown, style="progress.data.speed")


class StableTimeRemainingColumn(ProgressColumn):
    """Shows a task's time remaining at its rate over the last ``window`` seconds.

    The time is ``-:--:--`` until the rate is stable or while no bytes move, and
    empty for a task without a total.
    """

    # Rich's TimeRemainingColumn redraws twice a second, so the time does not jitter.
    max_refresh: float | None = 0.5

    def __init__(
        self,
        min_elapsed: float = RATE_MIN_ELAPSED_SECONDS,
        window: float = RATE_WINDOW_SECONDS,
    ) -> None:
        super().__init__()
        self._rate: _StableRate = _StableRate(min_elapsed, window)

    @override
    def render(self, task: Task) -> Text:
        rate = self._rate.sample(task)
        if task.total is None:
            shown = ""
        elif task.finished:
            shown = _clock_time(0)
        elif not rate:
            shown = "-:--:--"
        else:
            shown = _clock_time(math.ceil((task.total - task.completed) / rate))
        return Text(shown, style="progress.remaining")


def redraws_in_place(console: Console) -> bool:
    """Return whether ``console`` is a terminal that can move its cursor.

    A dumb terminal cannot, so a live region on it would print each redraw below
    the last one.
    """
    return console.is_terminal and not console.is_dumb_terminal


def results_console(output: Console, progress: Console) -> Console:
    """Return the console that prints results while progress shows on ``progress``.

    When ``progress`` redraws in place and ``output`` is a terminal as well, both
    share one screen, and a line written to ``output`` lands inside the live region,
    whose next redraw erases it. ``progress`` prints the line above the region.
    """
    return progress if redraws_in_place(progress) and output.is_terminal else output


def print_plain(console: Console, line: str | Text) -> None:
    """Print ``line`` as written, with no markup, highlighting, or emoji codes.

    A ``Text`` keeps its styles, which ``console`` renders only on a terminal.
    """
    console.print(line, markup=False, highlight=False, emoji=False)


def _overall_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.description}"),
        BarColumn(),
        TextColumn("{task.fields[files]}"),
        DownloadColumn(),
        StableTransferSpeedColumn(),
        TimeElapsedColumn(),
        TextColumn("ETA"),
        StableTimeRemainingColumn(),
    )


def _item_progress() -> Progress:
    return Progress(
        TextColumn("  "),
        SpinnerColumn(),
        TimeElapsedColumn(),
        TextColumn("{task.description}", markup=False),
    )


def _clock_time(seconds: int) -> str:
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:d}:{minute:02d}:{second:02d}"


class _StableRate:
    """Estimates a task's rate over its last ``window`` seconds, measured to now.

    Rich's ``Task.speed`` divides the steps by the time between the first and the
    last update, so files read from the page cache at the start of a phase give a
    rate many times the sustained one. ``sample`` returns None until the task has
    run for ``min_elapsed`` seconds.
    """

    def __init__(self, min_elapsed: float, window: float) -> None:
        self._min_elapsed: float = min_elapsed
        self._window: float = window
        self._samples: dict[TaskID, deque[tuple[float, float]]] = {}

    def sample(self, task: Task) -> float | None:
        """Record the task's progress now, and return its rate in steps per second."""
        elapsed = task.elapsed
        if elapsed is None:
            return None
        samples = self._samples.setdefault(task.id, deque())
        samples.append((elapsed, task.completed))
        # The oldest sample kept is the last one at or before the window's start.
        while len(samples) > 1 and samples[1][0] <= elapsed - self._window:
            _ = samples.popleft()
        since, done = samples[0]
        if elapsed < self._min_elapsed or elapsed == since:
            return None
        return (task.completed - done) / (elapsed - since)
