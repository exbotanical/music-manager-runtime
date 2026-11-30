import logging
import os
import time
from typing import TYPE_CHECKING, Protocol

from pydantic import ValidationError

from .errors import JournalError
from .fs import fsync_directory

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pydantic import TypeAdapter

    from .metrics import SpanRecorder

log = logging.getLogger(__name__)

SUFFIX = ".jsonl"
FSYNC_SPAN = "journal_fsync"


class JournalRecord(Protocol):
    @property
    def kind(self) -> str: ...


def _no_checkpoint() -> None:
    pass


class Journal[E: JournalRecord]:
    """One unit's write-ahead log: one JSON record per line, each fsynced.

    ``checkpoint`` runs before each record is written and before the journal is
    deleted, so that a signal or an injected fault stops between two records.
    """

    def __init__(
        self,
        path: Path,
        adapter: TypeAdapter[E],
        events: list[E],
        checkpoint: Callable[[], None] = _no_checkpoint,
        spans: SpanRecorder | None = None,
    ) -> None:
        self.path: Path = path
        self._adapter: TypeAdapter[E] = adapter
        self._events: list[E] = events
        self._checkpoint: Callable[[], None] = checkpoint
        self._spans: SpanRecorder | None = spans

    @property
    def events(self) -> tuple[E, ...]:
        return tuple(self._events)

    def of_kind[K](self, kind: type[K]) -> list[K]:
        return [event for event in self._events if isinstance(event, kind)]

    def contains(self, kind: type[object]) -> bool:
        return any(isinstance(event, kind) for event in self._events)

    def append(self, event: E, *, checkpoint: bool = True) -> None:
        if checkpoint:
            self._checkpoint()
        created = not self.path.exists()
        started_ns = time.perf_counter_ns()
        with self.path.open("ab") as handle:
            _ = handle.write(self._adapter.dump_json(event) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if created:
            fsync_directory(self.path.parent)
        if self._spans is not None:
            self._spans.record_span(FSYNC_SPAN, time.perf_counter_ns() - started_ns)
        self._events.append(event)
        log.info("journal %s: %s", self.path.name, event.kind)

    def delete(self) -> None:
        self._checkpoint()
        self.path.unlink(missing_ok=True)
        fsync_directory(self.path.parent)
        log.info("journal %s: deleted", self.path.name)


class JournalStore[E: JournalRecord]:
    """The journals of units whose transaction has begun and not yet settled."""

    def __init__(self, directory: Path, adapter: TypeAdapter[E]) -> None:
        self.directory: Path = directory
        self._adapter: TypeAdapter[E] = adapter

    def create(
        self,
        unit_id: str,
        checkpoint: Callable[[], None] = _no_checkpoint,
        spans: SpanRecorder | None = None,
    ) -> Journal[E]:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{unit_id}{SUFFIX}"
        if path.exists():
            message = f"a journal for {unit_id} exists already: {path}"
            raise JournalError(message)
        return Journal(path, self._adapter, [], checkpoint, spans)

    def load(
        self,
        path: Path,
        checkpoint: Callable[[], None] = _no_checkpoint,
        spans: SpanRecorder | None = None,
    ) -> Journal[E]:
        lines = path.read_bytes().split(b"\n")
        events: list[E] = []
        for number, line in enumerate(lines, start=1):
            try:
                events.append(self._adapter.validate_json(line))
            except ValidationError:
                # A crash can tear only the record that was being written, the last.
                if number < len(lines) - 1:
                    message = f"{path}: record {number} cannot be read"
                    raise JournalError(message) from None
        return Journal(path, self._adapter, events, checkpoint, spans)

    def pending(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return sorted(self.directory.glob(f"*{SUFFIX}"))
