from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, override

import pytest

from music_manager_runtime.errors import AbortedError
from music_manager_runtime.metrics import MetricsRecorder
from music_manager_runtime.transaction import (
    Outcome,
    Phase,
    PhaseKind,
    Phases,
    Recovered,
    Recovery,
    Transaction,
)
from tests.journal_events import Begun, Committed, Event, Staged, journal_store

if TYPE_CHECKING:
    from pathlib import Path

    from music_manager_runtime.journal import Journal, JournalStore

CONTENT = b"published"
# Begun, Staged, and Committed are appended, then the journal is deleted.
CHECKPOINTS = 4
NO_OUTCOMES: list[Outcome] = []
NO_FILES: list[str] = []


@dataclass
class Unit:
    """Publishes a file: it is staged next to the target, then renamed onto it."""

    journal: Journal[Event]
    target: Path

    @property
    def staging(self) -> Path:
        return self.target.with_name(f".{self.target.name}")


class BeginPhase(Phase[Unit, Unit]):
    name: ClassVar[str] = "begin"
    kind: ClassVar[PhaseKind] = "compensable"

    @override
    def run(self, unit: Unit) -> None:
        unit.journal.append(Begun(target=unit.target))

    @override
    def recover(self, state: Unit) -> None:
        pass


class StagePhase(Phase[Unit, Unit]):
    name: ClassVar[str] = "stage"
    kind: ClassVar[PhaseKind] = "compensable"

    @override
    def run(self, unit: Unit) -> None:
        unit.journal.append(Staged(staging=unit.staging))
        _ = unit.staging.write_bytes(CONTENT)

    @override
    def recover(self, state: Unit) -> None:
        state.staging.unlink(missing_ok=True)


class CommitPhase(Phase[Unit, Unit]):
    name: ClassVar[str] = "commit"
    kind: ClassVar[PhaseKind] = "commit"

    @override
    def run(self, unit: Unit) -> None:
        unit.journal.append(Committed())

    @override
    def recover(self, state: Unit) -> None:
        pass


class PublishPhase(Phase[Unit, Unit]):
    name: ClassVar[str] = "publish"
    kind: ClassVar[PhaseKind] = "roll_forward"

    @override
    def run(self, unit: Unit) -> None:
        self.recover(unit)

    @override
    def recover(self, state: Unit) -> None:
        if state.staging.exists():
            _ = state.staging.replace(state.target)


PHASES = Phases[Unit, Unit](
    (BeginPhase(), StagePhase(), CommitPhase(), PublishPhase()), Committed
)


class CrashError(BaseException):
    """Stands for the process dying: no handler in the transaction catches it."""


class FaultError(Exception):
    pass


@dataclass
class Fault:
    """Raises ``error`` at checkpoint number ``at``, counting from 1."""

    at: int
    error: type[BaseException]
    seen: int = 0

    def __call__(self) -> None:
        self.seen += 1
        if self.seen == self.at:
            raise self.error


@dataclass
class Signals:
    aborting: bool = False
    notices: list[str] = field(default_factory=list[str])

    def checkpoint(self) -> None:
        if self.aborting:
            raise AbortedError


def _transaction(
    store: JournalStore[Event],
    signals: Signals,
    fault: Fault | None = None,
    metrics: MetricsRecorder | None = None,
) -> Transaction[Unit, Unit, Event]:
    return Transaction(
        store,
        PHASES,
        state_of=lambda unit: unit,
        abort_checkpoint=signals.checkpoint,
        notify=signals.notices.append,
        spans=metrics,
        fault=fault or Fault(0, CrashError),
    )


def _restore(journal: Journal[Event]) -> Unit | None:
    begun = journal.of_kind(Begun)
    return Unit(journal, begun[0].target) if begun else None


def _recovery(store: JournalStore[Event]) -> Recovery[Unit, Unit, Event]:
    return Recovery(store, PHASES, _restore)


def _files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_a_completed_run_publishes_and_leaves_no_journal(tmp_path: Path) -> None:
    store = journal_store(tmp_path / "journal")
    metrics = MetricsRecorder(1)
    target = tmp_path / "album"
    unit = _transaction(store, Signals(), metrics=metrics).run(
        "unit-1", "album", lambda journal: Unit(journal, target)
    )
    spans = sorted(metrics.summary().spans)
    assert (unit.target.read_bytes(), store.pending(), spans) == (
        CONTENT,
        [],
        [
            "journal_fsync",
            "phase begin",
            "phase commit",
            "phase publish",
            "phase stage",
        ],
    )


@pytest.mark.parametrize("crash_at", range(1, CHECKPOINTS + 1))
def test_recovery_leaves_the_unit_whole_or_absent_after_any_crash(
    tmp_path: Path, crash_at: int
) -> None:
    store = journal_store(tmp_path / "journal")
    target = tmp_path / "out/album"
    target.parent.mkdir()
    with pytest.raises(CrashError):
        _ = _transaction(store, Signals(), Fault(crash_at, CrashError)).run(
            "unit-1", "album", lambda journal: Unit(journal, target)
        )
    outcomes = [recovered.outcome for recovered in _recovery(store).recover_all()]
    # Before the first record nothing began; after the commit record, recovery
    # completes the unit.
    expected: dict[int, tuple[list[Outcome], list[str]]] = {
        1: (NO_OUTCOMES, NO_FILES),
        CHECKPOINTS: ([Outcome.COMPLETED], ["album"]),
    }
    unit_rolled_back = ([Outcome.ROLLED_BACK], NO_FILES)
    assert (outcomes, _files(target.parent), store.pending()) == (
        *expected.get(crash_at, unit_rolled_back),
        [],
    )


def test_an_error_before_the_commit_rolls_back_and_propagates(
    tmp_path: Path,
) -> None:
    store = journal_store(tmp_path / "journal")
    signals = Signals()
    target = tmp_path / "out/album"
    target.parent.mkdir()
    with pytest.raises(FaultError):
        _ = _transaction(store, signals, Fault(3, FaultError)).run(
            "unit-1", "album", lambda journal: Unit(journal, target)
        )
    assert (_files(target.parent), store.pending(), signals.notices) == (
        [],
        [],
        ["rolling back album; wait"],
    )


def test_an_error_before_the_first_record_leaves_nothing_to_roll_back(
    tmp_path: Path,
) -> None:
    store = journal_store(tmp_path / "journal")
    signals = Signals()
    with pytest.raises(FaultError):
        _ = _transaction(store, signals, Fault(1, FaultError)).run(
            "unit-1", "album", lambda journal: Unit(journal, tmp_path / "album")
        )
    assert (store.pending(), signals.notices) == ([], [])


@pytest.mark.parametrize(
    ("abort_after", "expected"),
    [("begin", (AbortedError, NO_FILES)), ("commit", (None, ["album"]))],
)
def test_a_signal_stops_the_unit_only_before_it_commits(
    tmp_path: Path,
    abort_after: str,
    expected: tuple[type[AbortedError] | None, list[str]],
) -> None:
    store = journal_store(tmp_path / "journal")
    signals = Signals()
    target = tmp_path / "out/album"
    target.parent.mkdir()

    class AbortAfter(Phase[Unit, Unit]):
        name: ClassVar[str] = "abort"
        kind: ClassVar[PhaseKind] = "compensable"

        @override
        def run(self, unit: Unit) -> None:
            signals.aborting = True

        @override
        def recover(self, state: Unit) -> None:
            pass

    steps = list(PHASES.steps)
    position = [phase.name for phase in steps].index(abort_after) + 1
    steps.insert(position, AbortAfter())
    transaction = Transaction(
        store,
        Phases[Unit, Unit](tuple(steps), Committed),
        state_of=lambda unit: unit,
        abort_checkpoint=signals.checkpoint,
        notify=signals.notices.append,
    )
    raised: type[AbortedError] | None = None
    try:
        _ = transaction.run("unit-1", "album", lambda journal: Unit(journal, target))
    except AbortedError as error:
        raised = type(error)
    assert (raised, _files(target.parent)) == expected


def test_recovery_removes_a_journal_that_records_nothing_begun(
    tmp_path: Path,
) -> None:
    store = journal_store(tmp_path / "journal")
    journal = store.create("unit-1")
    journal.append(Staged(staging=tmp_path / ".album"))
    assert (_recovery(store).recover_all(), store.pending()) == ([], [])


def test_recovery_settles_every_pending_unit(tmp_path: Path) -> None:
    store = journal_store(tmp_path / "journal")
    committed = Unit(store.create("unit-1"), tmp_path / "one")
    for phase in PHASES.steps[:3]:
        phase.run(committed)
    begun = Unit(store.create("unit-2"), tmp_path / "two")
    for phase in PHASES.steps[:2]:
        phase.run(begun)
    recovered = _recovery(store).recover_all()
    observed = [(item.state.target.name, item.outcome) for item in recovered]
    assert (observed, _files(tmp_path)) == (
        [("one", Outcome.COMPLETED), ("two", Outcome.ROLLED_BACK)],
        ["journal", "one"],
    )


def test_recovery_reports_each_unit_as_it_settles(tmp_path: Path) -> None:
    store = journal_store(tmp_path / "journal")
    for name in ("one", "two"):
        unit = Unit(store.create(f"unit-{name}"), tmp_path / name)
        for phase in PHASES.steps[:2]:
            phase.run(unit)
    settled: list[tuple[str, Outcome, int]] = []

    def report(item: Recovered[Unit]) -> None:
        settled.append((item.state.target.name, item.outcome, len(store.pending())))

    recovery = Recovery(store, PHASES, _restore, on_settled=report)
    recovered = recovery.recover_all()
    assert (settled, [item.state.target.name for item in recovered]) == (
        [("one", Outcome.ROLLED_BACK, 1), ("two", Outcome.ROLLED_BACK, 0)],
        ["one", "two"],
    )
