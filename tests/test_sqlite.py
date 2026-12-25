import gc
import sqlite3
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter

from music_manager_runtime.processes import ChildRegistry, SubprocessRunner, capture
from music_manager_runtime.sqlite import Database

if TYPE_CHECKING:
    from pathlib import Path

MIGRATIONS = (
    "CREATE TABLE rows (id INTEGER PRIMARY KEY, value TEXT NOT NULL);",
    "ALTER TABLE rows ADD COLUMN note TEXT; CREATE INDEX rows_value ON rows (value);",
)

WRITER = """
import sys
from pathlib import Path
from music_manager_runtime.sqlite import Database

migrations = ("CREATE TABLE rows (id INTEGER PRIMARY KEY, value TEXT NOT NULL);",)
with Database.open(Path(sys.argv[1]), migrations) as database:
    for start in range(0, 500, 50):
        with database.transaction() as connection:
            connection.executemany(
                "INSERT INTO rows (value) VALUES (?)",
                [(f"{sys.argv[2]}-{n}",) for n in range(start, start + 50)],
            )
"""


_VALUE = TypeAdapter(tuple[int | str])


def _count(database: Database, sql: str) -> int | str:
    return _VALUE.validate_python(database.connection.execute(sql).fetchone())[0]


def _insert_then_fail(database: Database) -> None:
    with database.transaction() as connection:
        _ = connection.execute("INSERT INTO rows (value) VALUES ('kept?')")
        _ = connection.execute("INSERT INTO rows (value) VALUES (NULL)")


def test_open_applies_each_migration_once(tmp_path: Path) -> None:
    path = tmp_path / "cache/rows.sqlite3"
    with Database.open(path, MIGRATIONS[:1]) as database:
        _ = database.connection.execute("INSERT INTO rows (value) VALUES ('a')")
    with Database.open(path, MIGRATIONS) as database:
        observed = (
            _count(database, "PRAGMA user_version"),
            _count(database, "PRAGMA journal_mode"),
            _count(database, "SELECT count(*) FROM rows WHERE note IS NULL"),
        )
    with Database.open(path, MIGRATIONS) as database:
        reopened = _count(database, "PRAGMA user_version")
    assert (*observed, reopened) == (2, "wal", 1, 2)


def test_a_file_that_is_no_database_fails_to_open_and_leaves_no_connection(
    tmp_path: Path,
) -> None:
    path = tmp_path / "rows.sqlite3"
    _ = path.write_bytes(b"not a database, but text of more than a page " * 200)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(sqlite3.DatabaseError):
            _ = Database.open(path, MIGRATIONS)
        _ = gc.collect()
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []


def test_a_failed_transaction_changes_nothing(tmp_path: Path) -> None:
    with Database.open(tmp_path / "rows.sqlite3", MIGRATIONS) as database:
        with pytest.raises(sqlite3.IntegrityError):
            _insert_then_fail(database)
        assert _count(database, "SELECT count(*) FROM rows") == 0


def test_two_processes_create_and_write_the_database_at_once(tmp_path: Path) -> None:
    path = tmp_path / "rows.sqlite3"
    runner = SubprocessRunner(ChildRegistry())
    argvs = [[sys.executable, "-c", WRITER, str(path), name] for name in "ab"]
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(capture, runner, argv) for argv in argvs]
        results = [future.result() for future in futures]
    with Database.open(path, MIGRATIONS[:1]) as database:
        rows = _count(database, "SELECT count(DISTINCT value) FROM rows")
    assert ([result.returncode for result in results], rows) == ([0, 0], 1000)
