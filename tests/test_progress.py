import time
from io import StringIO
from pathlib import Path, PurePosixPath
from threading import Event
from typing import TYPE_CHECKING

import pytest
from rich.console import Console
from rich.progress import Progress
from rich.text import Text

from music_manager_runtime.progress import (
    HeartbeatProgress,
    ProgressState,
    RichProgress,
    StableTimeRemainingColumn,
    StableTransferSpeedColumn,
    print_plain,
    render_heartbeat,
    results_console,
)
from tests.terminal import Screen

if TYPE_CHECKING:
    from collections.abc import Callable


def test_heartbeat_names_counters_and_the_oldest_file() -> None:
    now = iter([100.0, 104.0, 130.0])
    state = ProgressState(clock=lambda: next(now))
    state.begin("checking", 3, 3_000_000)
    state.started(Path("/music/a.flac"))
    state.started(Path("/music/b.flac"))
    state.flushed(1_000_000)
    state.finished(Path("/music/b.flac"))
    assert render_heartbeat(state.snapshot(), "app") == (
        "app: checking 1 of 3 files, 1.0 MB of 3.0 MB; "
        "oldest in progress: /music/a.flac (30 s)"
    )


def test_heartbeat_counts_bytes_flushed_during_a_file() -> None:
    state = ProgressState()
    state.begin("writing", 3, 3_000_000, unit="tracks")
    state.started(PurePosixPath("Music/a.flac"))
    state.flushed(400_000)
    state.flushed(600_000)
    state.finished(PurePosixPath("Music/a.flac"))
    assert render_heartbeat(state.snapshot(), "app") == (
        "app: writing 1 of 3 tracks, 1.0 MB of 3.0 MB"
    )


def test_begin_resets_the_counters() -> None:
    state = ProgressState()
    state.begin("hashing", 2, 2000)
    state.started(Path("/a"))
    state.flushed(1000)
    state.begin("copying", 1, 10)
    state.end()
    assert render_heartbeat(state.snapshot(), "app") == (
        "app: copying 0 of 1 files, 0 bytes of 10 bytes"
    )


def test_heartbeat_thread_emits_lines_while_the_phase_runs() -> None:
    lines: list[str] = []
    progress = HeartbeatProgress(lines.append, 0.01, prefix="app", verbose=True)
    progress.begin("checking", 1, 10)
    while not lines:
        _ = Event().wait(0.01)
    progress.started(Path("/a.flac"))
    progress.flushed(10)
    progress.finished(Path("/a.flac"))
    progress.end()
    progress.beat()
    # The heartbeat thread may emit once more between the done line and end().
    assert (lines[0], "app: done /a.flac" in lines, lines[-1]) == (
        "app: checking 0 of 1 files, 0 bytes of 10 bytes",
        True,
        "app: checking 1 of 1 files, 10 bytes of 10 bytes",
    )


FILE = Path("/music/a.flac")
RED_BOLD = "\x1b[1;31m"


def _terminal(stream: StringIO) -> Console:
    return Console(file=stream, force_terminal=True, width=120)


def _wait_for(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


@pytest.mark.usefixtures("xterm")
def test_a_phase_draws_one_region_with_a_row_per_item_in_progress() -> None:
    stream = StringIO()
    progress = RichProgress(_terminal(stream), prefix="app", verbose=False)
    progress.begin("checking", 2, 2_000_000)
    progress.started(FILE)

    def drawn() -> list[str]:
        return Screen(stream.getvalue()).lines()

    shown = _wait_for(lambda: any("a.flac" in line for line in drawn()))
    rows = drawn()
    progress.end()
    assert (shown, len(rows), "checking" in rows[0], "0/2 files" in rows[0]) == (
        True,
        2,
        True,
        True,
    )


@pytest.mark.usefixtures("xterm")
def test_notices_between_phases_stay_on_the_screen() -> None:
    stream = StringIO()
    console = _terminal(stream)
    progress = RichProgress(console, prefix="app", verbose=False)
    console.out("before")
    for phase in ("hashing", "checking"):
        progress.begin(phase, 1, 10)
        progress.started(FILE)
        progress.flushed(10)
        progress.finished(FILE)
        progress.end()
        console.out(f"after {phase}")
    assert Screen(stream.getvalue()).lines() == [
        "before",
        "after hashing",
        "after checking",
    ]


@pytest.mark.usefixtures("xterm")
def test_verbose_lines_print_paths_as_written_above_the_region() -> None:
    stream = StringIO()
    progress = RichProgress(_terminal(stream), prefix="app", verbose=True)
    path = Path("/music/[2001] Album :smile:/a.flac")
    progress.begin("checking", 1, 10)
    progress.started(path)
    progress.flushed(10)
    progress.finished(path)
    progress.end()
    assert Screen(stream.getvalue()).lines() == [f"app: done {path}"]


@pytest.mark.usefixtures("xterm")
def test_results_printed_during_a_phase_stay_above_the_live_region() -> None:
    # Two consoles on one terminal, as stdout and stderr are.
    stream = StringIO()
    output, notices = _terminal(stream), _terminal(stream)
    progress = RichProgress(notices, prefix="app", verbose=False)
    progress.begin("looking up releases", 1, 10, unit="folders")
    progress.started(FILE)
    _ = _wait_for(lambda: "a.flac" in stream.getvalue())
    results = results_console(output, notices)
    print_plain(results, Text.assemble(("FAIL", "bold red"), " /downloads/x"))
    print_plain(results, "  reason    no candidates")
    drawn = len(stream.getvalue())
    # The display redraws itself at least once more before the phase ends.
    _ = _wait_for(lambda: "a.flac" in stream.getvalue()[drawn:])
    progress.flushed(10)
    progress.finished(FILE)
    progress.end()
    assert Screen(stream.getvalue()).lines() == [
        "FAIL /downloads/x",
        "  reason    no candidates",
    ]


@pytest.mark.parametrize(
    ("output_terminal", "progress_terminal", "term", "through_progress"),
    [
        (True, True, "xterm-256color", True),
        (False, True, "xterm-256color", False),
        (True, False, "xterm-256color", False),
        (True, True, "dumb", False),
    ],
)
def test_results_go_through_the_progress_console_only_on_one_redrawn_screen(
    monkeypatch: pytest.MonkeyPatch,
    term: str,
    *,
    output_terminal: bool,
    progress_terminal: bool,
    through_progress: bool,
) -> None:
    monkeypatch.setenv("TERM", term)
    output = Console(file=StringIO(), force_terminal=output_terminal)
    progress = Console(file=StringIO(), force_terminal=progress_terminal)
    chosen = results_console(output, progress)
    assert chosen is (progress if through_progress else output)


@pytest.mark.usefixtures("xterm")
@pytest.mark.parametrize(
    ("terminal", "no_color", "coloured"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_plain_lines_keep_their_style_only_on_a_colour_terminal(
    *, terminal: bool, no_color: bool, coloured: bool
) -> None:
    stream = StringIO()
    console = Console(file=stream, force_terminal=terminal, no_color=no_color)
    print_plain(console, Text.assemble(("FAIL", "bold red"), " [b]:smile:"))
    text = stream.getvalue()
    assert (RED_BOLD in text, Screen(text).lines()) == (
        coloured,
        ["FAIL [b]:smile:"],
    )


def test_rich_progress_ignores_reports_outside_a_phase() -> None:
    stream = StringIO()
    console = Console(file=stream, force_terminal=True, width=120)
    progress = RichProgress(console, prefix="app", verbose=False)
    progress.flushed(10)
    progress.finished(Path("/music/a.flac"))
    progress.end()
    assert "a.flac" not in stream.getvalue()


def test_the_rate_waits_for_a_stable_estimate_then_averages_over_a_window() -> None:
    # 4 GB of cached files in the first second, then 100 MB/s.
    samples = [(0.0, 0), (1.0, 4e9), (5.0, 4.5e9), (16.0, 5.6e9)]
    now = [0.0]
    progress = Progress(get_time=lambda: now[0])
    task = progress.add_task("copying", total=None)
    column = StableTransferSpeedColumn(min_elapsed=3, window=10)
    shown: list[str] = []
    for at, completed in samples:
        now[0] = at
        progress.update(task, completed=completed)
        shown.append(column.render(progress.tasks[0]).plain)
    assert shown == ["?", "?", "900.0 MB/s", "100.0 MB/s"]


def test_the_rate_of_a_task_not_started_is_unknown() -> None:
    progress = Progress()
    _ = progress.add_task("copying", start=False, total=None)
    column = StableTransferSpeedColumn()
    assert column.render(progress.tasks[0]).plain == "?"


def test_the_eta_waits_for_a_stable_rate_then_divides_the_remaining_bytes() -> None:
    # 4 GB of cached files in the first second, then 100 MB/s, then done.
    samples = [(0.0, 0), (1.0, 4e9), (5.0, 4.5e9), (16.0, 5.6e9), (17.0, 6.6e9)]
    now = [0.0]
    progress = Progress(get_time=lambda: now[0])
    task = progress.add_task("copying", total=6.6e9)
    column = StableTimeRemainingColumn(min_elapsed=3, window=10)
    shown: list[str] = []
    for at, completed in samples:
        now[0] = at
        progress.update(task, completed=completed)
        shown.append(column.render(progress.tasks[0]).plain)
    assert shown == ["-:--:--", "-:--:--", "0:00:03", "0:00:10", "0:00:00"]


@pytest.mark.parametrize(
    ("start", "total", "expected"), [(True, None, ""), (False, 10.0, "-:--:--")]
)
def test_the_eta_of_an_unsized_or_unstarted_task_is_unknown(
    *, start: bool, total: float | None, expected: str
) -> None:
    progress = Progress()
    _ = progress.add_task("copying", start=start, total=total)
    column = StableTimeRemainingColumn()
    assert column.render(progress.tasks[0]).plain == expected
