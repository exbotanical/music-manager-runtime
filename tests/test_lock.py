import threading
from typing import TYPE_CHECKING

import filelock
import psutil
import pytest

from music_manager_runtime.errors import LockHeldError
from music_manager_runtime.lock import Flock
from music_manager_runtime.testing import FILELOCK_HOLDER, FLOCK_HOLDER, hold_lock

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("held", "wanted"), [(False, False), (False, True), (True, False)]
)
def test_second_holder_refused(tmp_path: Path, *, held: bool, wanted: bool) -> None:
    lock_file = tmp_path / "state/card.lock"
    holder = hold_lock(
        FLOCK_HOLDER, lock_file, "shared" if held else "exclusive", tmp_path
    )
    try:
        with pytest.raises(LockHeldError), Flock(lock_file, shared=wanted):
            pass
    finally:
        _ = holder.release()


def test_shared_readers_coexist(tmp_path: Path) -> None:
    lock_file = tmp_path / "mutate.lock"
    holder = hold_lock(FLOCK_HOLDER, lock_file, "shared", tmp_path)
    try:
        with Flock(lock_file, shared=True) as lock:
            assert lock.shared
    finally:
        _ = holder.release()


def test_shared_excludes_filelock(tmp_path: Path) -> None:
    lock_file = tmp_path / "mutate.lock"
    holder = hold_lock(FLOCK_HOLDER, lock_file, "shared", tmp_path)
    try:
        with pytest.raises(filelock.Timeout):
            _ = filelock.FileLock(lock_file, timeout=0).acquire()
    finally:
        _ = holder.release()


def test_filelock_excludes_shared(tmp_path: Path) -> None:
    lock_file = tmp_path / "mutate.lock"
    holder = hold_lock(FILELOCK_HOLDER, lock_file, "exclusive", tmp_path)
    try:
        with pytest.raises(LockHeldError), Flock(lock_file, shared=True):
            pass
    finally:
        _ = holder.release()


def test_lock_is_free_after_release(tmp_path: Path) -> None:
    lock_file = tmp_path / "card.lock"
    with Flock(lock_file, shared=False):
        pass
    with Flock(lock_file, shared=False) as lock:
        assert (lock_file.exists(), lock.shared) == (True, False)


def test_lock_is_free_after_its_holder_is_killed(tmp_path: Path) -> None:
    lock_file = tmp_path / "mutate.lock"
    holder = hold_lock(FLOCK_HOLDER, lock_file, "exclusive", tmp_path)
    for child in psutil.Process().children(recursive=True):
        child.kill()
    holder.thread.join()
    with Flock(lock_file, shared=False) as lock:
        assert lock.shared is False


def test_a_timeout_waits_for_the_holder_to_release(tmp_path: Path) -> None:
    lock_file = tmp_path / "setup.lock"
    holder = hold_lock(FLOCK_HOLDER, lock_file, "exclusive", tmp_path)
    releaser = threading.Timer(0.2, holder.release)
    releaser.start()
    try:
        with Flock(lock_file, shared=False, timeout=10) as lock:
            assert lock.timeout == 10
    finally:
        releaser.join()


def test_a_timeout_expires_while_the_holder_keeps_the_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / "setup.lock"
    holder = hold_lock(FLOCK_HOLDER, lock_file, "exclusive", tmp_path)
    try:
        with pytest.raises(LockHeldError), Flock(lock_file, shared=True, timeout=0.1):
            pass
    finally:
        _ = holder.release()
