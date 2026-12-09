"""Fakes and fixtures for the tests of programs built on this library.

The module imports pytest only for type checking, so a program's tests may use it
without the program depending on pytest.
"""

import sys
import threading
import time
from dataclasses import dataclass
from fnmatch import fnmatchcase
from io import BytesIO
from typing import TYPE_CHECKING

from .processes import (
    ChildRegistry,
    CompletedCommand,
    FileSlice,
    StreamedCommand,
    SubprocessRunner,
    capture,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path
    from typing import BinaryIO

    import pytest

FAKE_TOOL_MODE = 0o755

FLOCK_HOLDER = """
import sys, time
from pathlib import Path
from music_manager_runtime.lock import Flock

with Flock(Path(sys.argv[1]), shared=sys.argv[2] == "shared"):
    Path(sys.argv[3]).touch()
    while not Path(sys.argv[4]).exists():
        time.sleep(0.01)
"""

FILELOCK_HOLDER = """
import sys, time
from pathlib import Path
from filelock import FileLock

with FileLock(sys.argv[1], timeout=0):
    Path(sys.argv[3]).touch()
    while not Path(sys.argv[4]).exists():
        time.sleep(0.01)
"""


@dataclass(frozen=True, slots=True)
class Recording:
    returncode: int = 0
    stdout: bytes = b""
    stderr: bytes = b""
    seconds: float = 0


@dataclass(frozen=True, slots=True)
class RecordedRunner:
    """Answers each command with the first recording whose pattern it matches.

    A pattern is a sequence of globs that must match argv elements in order, not
    necessarily adjacent ones. A command that matches no pattern raises LookupError.
    The file of ``stdin`` is opened and closed unread, so that it raises the
    ``OSError`` that ``SubprocessRunner`` raises for it.
    """

    recordings: Sequence[tuple[tuple[str, ...], Recording]]

    def stream[T](
        self,
        argv: Sequence[str],
        consume: Callable[[BinaryIO], T],
        *,
        stdin: FileSlice | None = None,
    ) -> StreamedCommand[T]:
        command = tuple(argv)
        if stdin is not None:
            with stdin.path.open("rb"):
                pass
        for pattern, recording in self.recordings:
            if _matches(pattern, command):
                time.sleep(recording.seconds)
                value = consume(BytesIO(recording.stdout))
                return StreamedCommand(
                    command, recording.returncode, recording.stderr, value
                )
        raise LookupError(command)


def fake_tools(directory: Path, names: Iterable[str]) -> str:
    """Create an empty executable per name; return the search path of only those."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        tool = directory / name
        _ = tool.write_text("#!/bin/sh\n")
        tool.chmod(FAKE_TOOL_MODE)
    return str(directory)


def isolate_environment(patch: pytest.MonkeyPatch, root: Path) -> None:
    """Point HOME and the XDG base directories under ``root``.

    The directories are not created, so that a test sees its directory empty.
    """
    home = root / "home"
    patch.setenv("HOME", str(home))
    patch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    patch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    patch.setenv("XDG_STATE_HOME", str(home / ".local/state"))
    patch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    patch.setenv("XDG_RUNTIME_DIR", str(root / "runtime"))


@dataclass
class Holder:
    """A child process that holds a lock until the test releases it."""

    released: Path
    thread: threading.Thread
    results: list[CompletedCommand]

    def release(self) -> CompletedCommand:
        self.released.touch()
        self.thread.join()
        return self.results[0]


def hold_lock(script: str, lock_file: Path, mode: str, work: Path) -> Holder:
    """Run ``script`` in a child that holds ``lock_file`` once this returns.

    ``mode`` is "shared" or "exclusive"; ``work`` receives the marker files.
    """
    held = work / f"held-{mode}"
    released = work / f"released-{mode}"
    argv = [
        sys.executable,
        "-c",
        script,
        str(lock_file),
        mode,
        str(held),
        str(released),
    ]
    runner = SubprocessRunner(ChildRegistry())
    results: list[CompletedCommand] = []
    thread = threading.Thread(target=lambda: results.append(capture(runner, argv)))
    thread.start()
    while not held.exists() and thread.is_alive():
        _ = threading.Event().wait(0.01)
    return Holder(released, thread, results)


def _matches(pattern: Sequence[str], argv: Sequence[str]) -> bool:
    remaining = iter(argv)
    return all(any(fnmatchcase(arg, glob) for arg in remaining) for glob in pattern)
