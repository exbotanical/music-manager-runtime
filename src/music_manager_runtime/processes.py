import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, BinaryIO, Protocol, Self

from .errors import MissingToolError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

log = logging.getLogger(__name__)

STDERR_TAIL_LINES = 20
TERMINATE_GRACE_SECONDS = 5.0
READ_CHUNK_BYTES = 1 << 20


@dataclass(frozen=True, slots=True)
class StreamedCommand[T]:
    argv: tuple[str, ...]
    returncode: int
    stderr: bytes
    value: T


@dataclass(frozen=True, slots=True)
class CompletedCommand:
    argv: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes


class CommandRunner(Protocol):
    def stream[T](
        self, argv: Sequence[str], consume: Callable[[BinaryIO], T]
    ) -> StreamedCommand[T]: ...


def read_all(output: BinaryIO) -> bytes:
    return output.read()


def capture(runner: CommandRunner, argv: Sequence[str]) -> CompletedCommand:
    streamed = runner.stream(argv, read_all)
    return CompletedCommand(
        streamed.argv, streamed.returncode, streamed.value, streamed.stderr
    )


class ChildRegistry:
    """Tracks live children so that a second signal can end their process groups."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._children: set[subprocess.Popen[bytes]] = set()
        self._terminating: bool = False

    def add(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._children.add(process)
            terminating = self._terminating
        if terminating:
            _signal_group(process, signal.SIGKILL)

    def discard(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._children.discard(process)

    def terminate_all(self, grace_seconds: float = TERMINATE_GRACE_SECONDS) -> None:
        with self._lock:
            self._terminating = True
            children = list(self._children)
        for child in children:
            _signal_group(child, signal.SIGTERM)
        killer = threading.Timer(grace_seconds, lambda: self._kill_remaining(children))
        killer.daemon = True
        killer.start()

    @staticmethod
    def _kill_remaining(children: Iterable[subprocess.Popen[bytes]]) -> None:
        for child in children:
            if child.returncode is None:
                _signal_group(child, signal.SIGKILL)


class SubprocessRunner:
    def __init__(self, children: ChildRegistry) -> None:
        self._children: ChildRegistry = children

    def stream[T](
        self, argv: Sequence[str], consume: Callable[[BinaryIO], T]
    ) -> StreamedCommand[T]:
        command = tuple(argv)
        with tempfile.TemporaryFile() as errors:
            reader, writer = os.pipe()
            with os.fdopen(reader, "rb") as output:
                try:
                    process = subprocess.Popen(  # noqa: S603
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=writer,
                        stderr=errors,
                        process_group=0,
                    )
                finally:
                    os.close(writer)
                self._children.add(process)
                try:
                    value = consume(output)
                    while output.read(READ_CHUNK_BYTES):
                        pass
                finally:
                    output.close()
                    returncode = process.wait()
                    self._children.discard(process)
            _ = errors.seek(0)
            stderr = errors.read()
        if returncode != 0:
            _log_failure(command, returncode, stderr)
        return StreamedCommand(command, returncode, stderr, value)


@dataclass(frozen=True, slots=True)
class ToolSet[T: str]:
    paths: Mapping[T, str] = field(default_factory=dict[T, str])

    @classmethod
    def resolve(
        cls,
        required: Iterable[T],
        optional: Iterable[T] = (),
        search_path: str | None = None,
    ) -> Self:
        wanted = (*required, *optional)
        found = {
            tool: path
            for tool in wanted
            if (path := shutil.which(tool, path=search_path)) is not None
        }
        if missing := sorted(set(wanted) - set(found) - set(optional)):
            message = f"not installed: {', '.join(missing)}"
            raise MissingToolError(message)
        return cls(found)

    def has(self, tool: T) -> bool:
        return tool in self.paths

    def path(self, tool: T) -> str:
        try:
            return self.paths[tool]
        except KeyError:
            message = f"not installed: {tool}"
            raise MissingToolError(message) from None


def _signal_group(process: subprocess.Popen[bytes], signum: signal.Signals) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signum)


def _log_failure(argv: tuple[str, ...], returncode: int, stderr: bytes) -> None:
    tail = stderr.decode(errors="replace").splitlines()[-STDERR_TAIL_LINES:]
    log.info("%s exited with status %d; stderr: %s", argv, returncode, tail)
