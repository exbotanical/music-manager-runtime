import sqlite3
from contextlib import contextmanager
from typing import TYPE_CHECKING, Self

from pydantic import TypeAdapter

from .lock import Flock

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path
    from types import TracebackType

BUSY_TIMEOUT_SECONDS = 30.0
SETUP_LOCK_SUFFIX = ".lock"

_VERSION = TypeAdapter(tuple[int])


class Database:
    """A SQLite database in WAL mode that several processes open at once.

    ``migrations[n]`` takes the schema from ``user_version`` n to n + 1.
    """

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self.connection: sqlite3.Connection = connection
        self.path: Path = path

    @classmethod
    def open(cls, path: Path, migrations: Sequence[str]) -> Self:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The timeout is SQLite's busy timeout, in effect from the first statement.
        connection = sqlite3.connect(
            path, timeout=BUSY_TIMEOUT_SECONDS, autocommit=True
        )
        database = cls(connection, path)
        try:
            # SQLite reports "database is locked" without waiting when a connection
            # changes the journal mode while another holds any lock, so processes
            # create the schema and change the mode one at a time.
            lock_file = path.with_name(f"{path.name}{SETUP_LOCK_SUFFIX}")
            with Flock(lock_file, shared=False, timeout=BUSY_TIMEOUT_SECONDS):
                database._migrate(migrations)
                _ = connection.execute("PRAGMA journal_mode = WAL")
            _ = connection.execute("PRAGMA synchronous = NORMAL")
        except BaseException:
            connection.close()
            raise
        return database

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        _ = self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            _ = self.connection.execute("ROLLBACK")
            raise
        _ = self.connection.execute("COMMIT")

    def _migrate(self, migrations: Sequence[str]) -> None:
        with self.transaction() as connection:
            (version,) = _VERSION.validate_python(
                connection.execute("PRAGMA user_version").fetchone()
            )
            for number, script in enumerate(migrations[version:], start=version + 1):
                for statement in filter(str.strip, script.split(";")):
                    _ = connection.execute(statement)
                _ = connection.execute(f"PRAGMA user_version = {number}")
