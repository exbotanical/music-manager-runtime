import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

    from .journal import Journal, JournalRecord, JournalStore
    from .metrics import SpanRecorder

log = logging.getLogger(__name__)

type PhaseKind = Literal["compensable", "commit", "roll_forward"]


class Outcome(StrEnum):
    ROLLED_BACK = "rolled back"
    COMPLETED = "completed"


class Phase[R, S](ABC):
    """One step of a unit's transaction; ``recover`` settles it from the journal alone.

    ``run`` receives the unit being run, ``R``; ``recover`` receives the state that
    the journal restores, ``S``. A compensable phase's ``recover`` undoes it, a
    roll-forward phase's ``recover`` finishes it, and a commit phase writes the
    record after which recovery rolls forward. Each ``recover`` checks the current
    state first, so it can run again.
    """

    name: ClassVar[str]
    kind: ClassVar[PhaseKind]

    @abstractmethod
    def run(self, unit: R) -> None: ...

    @abstractmethod
    def recover(self, state: S) -> None: ...


@dataclass(frozen=True, slots=True)
class Phases[R, S]:
    """A unit's phases in order, and the record type that marks the unit committed."""

    steps: tuple[Phase[R, S], ...]
    commit_record: type[object]

    def committed[E: JournalRecord](self, journal: Journal[E]) -> bool:
        return journal.contains(self.commit_record)

    def settle[E: JournalRecord](self, state: S, journal: Journal[E]) -> Outcome:
        """Roll a unit back from its journal, or complete it once it is committed."""
        if self.committed(journal):
            for phase in self.steps:
                if phase.kind == "roll_forward":
                    phase.recover(state)
            outcome = Outcome.COMPLETED
        else:
            for phase in reversed(self.steps):
                if phase.kind == "compensable":
                    phase.recover(state)
            outcome = Outcome.ROLLED_BACK
        journal.delete()
        return outcome


def _nothing() -> None:
    pass


def _ignore(_: object) -> None:
    pass


@dataclass(slots=True)
class _AbortGate:
    """Lets a signal stop the unit until it commits or starts to roll back."""

    abort_checkpoint: Callable[[], None]
    fault: Callable[[], None]
    abortable: bool = True

    def checkpoint(self) -> None:
        self.fault()
        if self.abortable:
            self.abort_checkpoint()


@dataclass(frozen=True, slots=True)
class Transaction[R, S, E: JournalRecord]:
    """Runs one unit's phases so that a crash or a signal leaves it whole or absent.

    ``start`` builds the unit from its new journal, and ``state_of`` returns the
    state that the unit's phases recover from. ``fault`` runs at every checkpoint,
    so that a test can stop the unit between any two records.
    """

    journals: JournalStore[E]
    phases: Phases[R, S]
    state_of: Callable[[R], S]
    abort_checkpoint: Callable[[], None]
    notify: Callable[[str], None]
    spans: SpanRecorder | None = None
    fault: Callable[[], None] = _nothing

    def run(self, unit_id: str, label: str, start: Callable[[Journal[E]], R]) -> R:
        gate = _AbortGate(self.abort_checkpoint, self.fault)
        journal = self.journals.create(unit_id, gate.checkpoint, self.spans)
        unit = start(journal)
        try:
            self._before_commit(unit, gate)
        except Exception:
            gate.abortable = False
            if journal.path.exists():
                self.notify(f"rolling back {label}; wait")
                _ = self.phases.settle(self.state_of(unit), journal)
            raise
        for phase in self.phases.steps:
            if phase.kind == "roll_forward":
                self._run(phase, unit)
        journal.delete()
        return unit

    def _before_commit(self, unit: R, gate: _AbortGate) -> None:
        for phase in self.phases.steps:
            if phase.kind != "roll_forward":
                self._run(phase, unit)
            if phase.kind == "commit":
                gate.abortable = False

    def _run(self, phase: Phase[R, S], unit: R) -> None:
        started_ns = time.perf_counter_ns()
        phase.run(unit)
        if self.spans is not None:
            self.spans.record_span(
                f"phase {phase.name}", time.perf_counter_ns() - started_ns
            )


@dataclass(frozen=True, slots=True)
class Recovered[S]:
    state: S
    outcome: Outcome


@dataclass(frozen=True, slots=True)
class Recovery[R, S, E: JournalRecord]:
    """Settles every unit that an earlier process left between begin and end.

    ``restore`` returns None for a journal that records nothing begun, which
    recovery deletes. ``on_settled`` receives each unit as soon as it settles, before
    the next unit's journal is read. Run it under the lock that the transactions run
    under, before anything else.
    """

    journals: JournalStore[E]
    phases: Phases[R, S]
    restore: Callable[[Journal[E]], S | None]
    fault: Callable[[], None] = _nothing
    on_settled: Callable[[Recovered[S]], None] = _ignore

    def recover_all(self) -> list[Recovered[S]]:
        recovered: list[Recovered[S]] = []
        for path in self.journals.pending():
            journal = self.journals.load(path, self.fault)
            state = self.restore(journal)
            if state is None:
                log.info("removing %s, which records nothing", path)
                journal.delete()
                continue
            outcome = self.phases.settle(state, journal)
            log.info("recovery: %s %s", outcome, path.name)
            settled = Recovered(state, outcome)
            self.on_settled(settled)
            recovered.append(settled)
        return recovered
