import hashlib
import os
import threading
from typing import TYPE_CHECKING

import pytest

from music_manager_runtime.fs import (
    FileStamp,
    atomic_write,
    fsync_path,
    sha256_file,
    write_all,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_atomic_write_replaces_the_file(tmp_path: Path) -> None:
    target = tmp_path / "plan.json"
    _ = target.write_bytes(b"old")
    atomic_write(target, b"new")
    assert (target.read_bytes(), sorted(tmp_path.iterdir())) == (b"new", [target])


def test_a_failed_atomic_write_leaves_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "occupied"
    (target / "child").mkdir(parents=True)
    with pytest.raises(IsADirectoryError):
        atomic_write(target, b"new")
    assert sorted(tmp_path.iterdir()) == [target]


def test_sha256_file(tmp_path: Path) -> None:
    path = tmp_path / "data"
    _ = path.write_bytes(b"x" * 10_000)
    assert sha256_file(path) == hashlib.sha256(b"x" * 10_000).digest()


def test_stamp_changes_when_a_file_of_the_same_size_and_mtime_replaces_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "a"
    _ = path.write_bytes(b"abc")
    before = FileStamp.of(path)
    replacement = tmp_path / "b"
    _ = replacement.write_bytes(b"xyz")
    os.utime(replacement, ns=(before.mtime_ns, before.mtime_ns))
    _ = replacement.replace(path)
    after = FileStamp.of(path)
    assert (after.size, after.mtime_ns, after == before) == (
        before.size,
        before.mtime_ns,
        False,
    )


def test_write_all_writes_every_byte_through_a_pipe() -> None:
    data = bytes(range(256)) * 4096
    reader, writer = os.pipe()
    received: list[bytes] = []
    with os.fdopen(reader, "rb") as output:
        drain = threading.Thread(target=lambda: received.append(output.read()))
        drain.start()
        write_all(writer, data)
        os.close(writer)
        drain.join()
    assert received == [data]


def test_fsync_path_syncs_a_file(tmp_path: Path) -> None:
    path = tmp_path / "data"
    _ = path.write_bytes(b"abc")
    fsync_path(path)
    assert path.read_bytes() == b"abc"
