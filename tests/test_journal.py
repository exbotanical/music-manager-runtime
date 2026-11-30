from pathlib import Path

import pytest

from music_manager_runtime.errors import JournalError
from music_manager_runtime.journal import FSYNC_SPAN
from music_manager_runtime.metrics import MetricsRecorder
from tests.journal_events import Begun, Committed, Staged, journal_store

EVENTS = (Begun(target=Path("/d/album")), Staged(staging=Path("/d/.album")))


def test_records_survive_a_reload_and_their_fsyncs_are_timed(tmp_path: Path) -> None:
    metrics = MetricsRecorder(1)
    store = journal_store(tmp_path)
    journal = store.create("unit-1", spans=metrics)
    for event in EVENTS:
        journal.append(event)
    loaded = store.load(journal.path)
    observed = (loaded.events, metrics.summary().spans[FSYNC_SPAN].count)
    assert observed == (EVENTS, 2)


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        (b"", EVENTS),
        (b'{"kind": "committ', EVENTS),
        (b'{"kind": "committed"}\n', (*EVENTS, Committed())),
    ],
)
def test_load_ignores_a_torn_final_record(
    tmp_path: Path, tail: bytes, expected: tuple[object, ...]
) -> None:
    store = journal_store(tmp_path)
    journal = store.create("unit-1")
    for event in EVENTS:
        journal.append(event)
    with journal.path.open("ab") as handle:
        _ = handle.write(tail)
    assert store.load(journal.path).events == expected


def test_load_refuses_a_damaged_earlier_record(tmp_path: Path) -> None:
    store = journal_store(tmp_path)
    journal = store.create("unit-1")
    journal.append(EVENTS[0])
    _ = journal.path.write_bytes(b"{torn\n" + journal.path.read_bytes())
    with pytest.raises(JournalError):
        _ = store.load(journal.path)


def test_a_unit_has_one_journal(tmp_path: Path) -> None:
    store = journal_store(tmp_path)
    store.create("unit-1").append(EVENTS[0])
    with pytest.raises(JournalError):
        _ = store.create("unit-1")


def test_pending_lists_journals_until_deleted(tmp_path: Path) -> None:
    store = journal_store(tmp_path / "journal")
    before = store.pending()
    journal = store.create("unit-1")
    journal.append(EVENTS[0])
    during = [path.name for path in store.pending()]
    journal.delete()
    assert (before, during, store.pending()) == ([], ["unit-1.jsonl"], [])


def test_of_kind_and_contains_select_records_by_type(tmp_path: Path) -> None:
    journal = journal_store(tmp_path).create("unit-1")
    for event in EVENTS:
        journal.append(event)
    observed = (
        journal.of_kind(Staged),
        journal.contains(Begun),
        journal.contains(Committed),
    )
    assert observed == ([EVENTS[1]], True, False)


def test_checkpoint_runs_before_each_record_and_before_deletion(
    tmp_path: Path,
) -> None:
    calls: list[int] = []
    journal = journal_store(tmp_path).create(
        "unit-1", checkpoint=lambda: calls.append(len(calls))
    )
    journal.append(EVENTS[0])
    journal.append(EVENTS[1], checkpoint=False)
    journal.delete()
    assert calls == [0, 1]
