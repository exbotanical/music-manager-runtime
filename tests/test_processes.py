import hashlib
import os
import signal
import sys
import threading
from typing import TYPE_CHECKING, BinaryIO

import pytest

from music_manager_runtime.errors import MissingToolError
from music_manager_runtime.processes import (
    ChildRegistry,
    CommandRunner,
    CompletedCommand,
    FileSlice,
    SubprocessRunner,
    ToolSet,
    capture,
)
from music_manager_runtime.testing import RecordedRunner, Recording, fake_tools

if TYPE_CHECKING:
    from pathlib import Path

MIB = 1 << 20
TRAILER_BYTES = 128
STDIN_DIGEST = (
    "import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())"
)


def test_capture_returns_status_and_both_streams() -> None:
    runner = SubprocessRunner(ChildRegistry())
    result = capture(runner, ["sh", "-c", "printf out; printf err >&2; exit 3"])
    assert (result.returncode, result.stdout, result.stderr) == (3, b"out", b"err")


def test_stream_drains_output_the_consumer_leaves() -> None:
    runner = SubprocessRunner(ChildRegistry())

    def first_byte(output: BinaryIO) -> bytes:
        return output.read(1)

    result = runner.stream(["sh", "-c", "head -c 1000000 /dev/zero"], first_byte)
    assert (result.returncode, result.value) == (0, b"\0")


def test_terminate_all_ends_running_children(tmp_path: Path) -> None:
    children = ChildRegistry()
    runner = SubprocessRunner(children)
    started = tmp_path / "started"
    argv = ["sh", "-c", 'touch "$0"; exec sleep 30', str(started)]
    results: list[CompletedCommand] = []
    worker = threading.Thread(target=lambda: results.append(capture(runner, argv)))
    worker.start()
    while not started.exists():
        _ = threading.Event().wait(0.01)
    children.terminate_all(grace_seconds=5)
    worker.join(timeout=10)
    assert [result.returncode for result in results] == [-signal.SIGTERM]


def test_resolve_finds_required_and_present_optional_tools(tmp_path: Path) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg", "clamdscan"])
    tools = ToolSet[str].resolve(
        ["ffmpeg"], ["clamdscan", "flac"], search_path=search_path
    )
    observed = (
        tools.path("ffmpeg"),
        tools.has("clamdscan"),
        tools.has("flac"),
    )
    assert observed == (str(tmp_path / "ffmpeg"), True, False)


def test_resolve_raises_for_a_missing_required_tool(tmp_path: Path) -> None:
    with pytest.raises(MissingToolError):
        _ = ToolSet[str].resolve(
            ["ffmpeg", "flac"], search_path=fake_tools(tmp_path, ["ffmpeg"])
        )


def test_path_of_an_absent_tool_raises() -> None:
    with pytest.raises(MissingToolError):
        _ = ToolSet[str]({}).path("flac")


def _run_in_thread(
    runner: SubprocessRunner, argv: list[str]
) -> tuple[threading.Thread, list[CompletedCommand]]:
    results: list[CompletedCommand] = []
    worker = threading.Thread(target=lambda: results.append(capture(runner, argv)))
    worker.start()
    return worker, results


def test_terminate_all_kills_a_child_that_ignores_sigterm(tmp_path: Path) -> None:
    children = ChildRegistry()
    started = tmp_path / "started"
    script = 'trap "" TERM; touch "$0"; exec sleep 30'
    worker, results = _run_in_thread(
        SubprocessRunner(children), ["sh", "-c", script, str(started)]
    )
    while not started.exists():
        _ = threading.Event().wait(0.01)
    children.terminate_all(grace_seconds=0.1)
    worker.join(timeout=10)
    assert [result.returncode for result in results] == [-signal.SIGKILL]


def test_a_child_started_after_terminate_all_is_killed() -> None:
    children = ChildRegistry()
    children.terminate_all(grace_seconds=0)
    result = capture(SubprocessRunner(children), ["sleep", "30"])
    assert result.returncode == -signal.SIGKILL


def test_a_failed_command_logs_the_tail_of_its_stderr(
    caplog: pytest.LogCaptureFixture,
) -> None:
    script = "for n in $(seq 30); do echo line$n >&2; done; exit 4"
    with caplog.at_level("INFO", logger="music_manager_runtime.processes"):
        _ = capture(SubprocessRunner(ChildRegistry()), ["sh", "-c", script])
    logged = caplog.records[-1].getMessage()
    assert ("status 4" in logged, "line11" in logged, "'line10'" in logged) == (
        True,
        True,
        False,
    )


def _file_of(directory: Path, size: int) -> Path:
    path = directory / "input"
    _ = path.write_bytes(os.urandom(size))
    return path


@pytest.mark.parametrize(
    ("size", "length"),
    [
        (1000, 1000 - TRAILER_BYTES),
        (5 * MIB + 3, 5 * MIB + 3 - TRAILER_BYTES),
        (1000, 0),
        (3 * MIB, 3 * MIB),
        (0, 0),
    ],
)
def test_the_child_reads_exactly_the_leading_bytes_of_the_slice(
    tmp_path: Path, size: int, length: int
) -> None:
    path = _file_of(tmp_path, size)
    expected = hashlib.sha256(path.read_bytes()[:length]).hexdigest()
    result = capture(
        SubprocessRunner(ChildRegistry()),
        [sys.executable, "-c", STDIN_DIGEST],
        stdin=FileSlice(path, length),
    )
    assert (result.returncode, result.stdout.decode().strip()) == (0, expected)


def test_a_slice_longer_than_its_file_sends_the_whole_file(tmp_path: Path) -> None:
    path = _file_of(tmp_path, 1000)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    result = capture(
        SubprocessRunner(ChildRegistry()),
        [sys.executable, "-c", STDIN_DIGEST],
        stdin=FileSlice(path, 2000),
    )
    assert result.stdout.decode().strip() == expected


@pytest.mark.parametrize(
    "script",
    ["head -c 10 >/dev/null; exit 7", "exec 0<&-; exit 7", "exit 7"],
)
def test_a_child_that_stops_reading_stdin_returns_its_own_status(
    tmp_path: Path, script: str
) -> None:
    path = _file_of(tmp_path, 4 * MIB)
    result = capture(
        SubprocessRunner(ChildRegistry()),
        ["sh", "-c", script],
        stdin=FileSlice(path, 4 * MIB),
    )
    assert result.returncode == 7


def test_a_child_that_never_reads_stdin_ends_at_its_timeout(tmp_path: Path) -> None:
    path = _file_of(tmp_path, 4 * MIB)
    result = capture(
        SubprocessRunner(ChildRegistry()),
        ["timeout", "0.2", "sleep", "30"],
        stdin=FileSlice(path, 4 * MIB),
    )
    assert result.returncode == 124


def test_terminate_all_ends_a_child_that_never_reads_stdin(tmp_path: Path) -> None:
    children = ChildRegistry()
    runner = SubprocessRunner(children)
    stdin = FileSlice(_file_of(tmp_path, 4 * MIB), 4 * MIB)
    started = tmp_path / "started"
    argv = ["sh", "-c", 'touch "$0"; exec sleep 30', str(started)]
    results: list[CompletedCommand] = []
    worker = threading.Thread(
        target=lambda: results.append(capture(runner, argv, stdin=stdin))
    )
    worker.start()
    while not started.exists():
        _ = threading.Event().wait(0.01)
    children.terminate_all(grace_seconds=5)
    worker.join(timeout=10)
    assert [result.returncode for result in results] == [-signal.SIGTERM]


@pytest.mark.parametrize(
    "runner",
    [SubprocessRunner(ChildRegistry()), RecordedRunner([(("cat",), Recording())])],
)
def test_a_missing_stdin_file_raises_file_not_found(
    tmp_path: Path, runner: CommandRunner
) -> None:
    with pytest.raises(FileNotFoundError):
        _ = capture(runner, ["cat"], stdin=FileSlice(tmp_path / "absent", 1))
