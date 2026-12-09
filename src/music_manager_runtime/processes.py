import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from typing import IO, TYPE_CHECKING, BinaryIO, Protocol, Self

from .errors import MissingToolError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

log = logging.getLogger(__name__)

STDERR_TAIL_LINES = 20
TERMINATE_GRACE_SECONDS = 5.0
READ_CHUNK_BYTES = 1 << 20


@dataclass(frozen=True, slots=True)
class FileSlice:
    """The first ``length`` bytes of the file at ``path``, as a child's standard input.

    A file shorter than ``length`` is sent whole, followed by end of file.
    """

    path: Path
    length: int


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
        self,
        argv: Sequence[str],
        consume: Callable[[BinaryIO], T],
        *,
        stdin: FileSlice | None = None,
    ) -> StreamedCommand[T]: ...


def read_all(output: BinaryIO) -> bytes:
    return output.read()


def capture(
    runner: CommandRunner, argv: Sequence[str], *, stdin: FileSlice | None = None
) -> CompletedCommand:
    streamed = runner.stream(argv, read_all, stdin=stdin)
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
        self,
        argv: Sequence[str],
        consume: Callable[[BinaryIO], T],
        *,
        stdin: FileSlice | None = None,
    ) -> StreamedCommand[T]:
        """Run ``argv`` and return the value ``consume`` reads from its stdout.

        Without ``stdin``, the child reads /dev/null. With it, the file is opened
        before the child starts, so that an ``OSError`` of the open, such as
        ``FileNotFoundError``, is raised with no child started; a thread then writes
        the slice to the child's stdin in chunks of at most ``READ_CHUNK_BYTES``. A
        child that exits or closes its stdin before reading the whole slice ends the
        write, and its exit status is the result. Any other ``OSError`` that reading
        the file or writing the pipe raises is raised once the child has exited.
        """
        command = tuple(argv)
        with ExitStack() as stack:
            feed = stack.enter_context(_StdinFeed(stdin))
            errors = stack.enter_context(tempfile.TemporaryFile())
            reader, writer = os.pipe()
            output = stack.enter_context(os.fdopen(reader, "rb"))
            try:
                process = subprocess.Popen(  # noqa: S603
                    command,
                    stdin=feed.popen_stdin,
                    stdout=writer,
                    stderr=errors,
                    process_group=0,
                )
            finally:
                os.close(writer)
            self._children.add(process)
            feed.start(process.stdin)
            try:
                value = consume(output)
                while output.read(READ_CHUNK_BYTES):
                    pass
            finally:
                output.close()
                returncode = process.wait()
                self._children.discard(process)
                feed.join()
            feed.raise_error()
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


class _StdinFeed:
    """A child's stdin: /dev/null, or a file slice that a thread writes to a pipe."""

    def __init__(self, stdin: FileSlice | None) -> None:
        self._source: BinaryIO | None = None if stdin is None else stdin.path.open("rb")
        self._length: int = 0 if stdin is None else stdin.length
        self._thread: threading.Thread | None = None
        self._error: OSError | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        if self._source is not None:
            self._source.close()

    @property
    def popen_stdin(self) -> int:
        return subprocess.DEVNULL if self._source is None else subprocess.PIPE

    def start(self, sink: IO[bytes] | None) -> None:
        if self._source is None or sink is None:
            return
        self._thread = threading.Thread(
            target=self._write, args=(self._source, sink), daemon=True
        )
        self._thread.start()

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join()

    def raise_error(self) -> None:
        if self._error is not None:
            raise self._error

    def _write(self, source: BinaryIO, sink: IO[bytes]) -> None:
        remaining = self._length
        try:
            while remaining > 0 and (
                chunk := source.read(min(remaining, READ_CHUNK_BYTES))
            ):
                _ = sink.write(chunk)
                remaining -= len(chunk)
        except BrokenPipeError:
            pass
        except OSError as error:
            self._error = error
        finally:
            with suppress(BrokenPipeError):
                sink.close()


def _signal_group(process: subprocess.Popen[bytes], signum: signal.Signals) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signum)


def _log_failure(argv: tuple[str, ...], returncode: int, stderr: bytes) -> None:
    tail = stderr.decode(errors="replace").splitlines()[-STDERR_TAIL_LINES:]
    log.info("%s exited with status %d; stderr: %s", argv, returncode, tail)
