from typing import TYPE_CHECKING

import pytest

from music_manager_runtime.testing import isolate_environment

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(scope="session", autouse=True)
def isolated_session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        isolate_environment(patch, tmp_path_factory.mktemp("session"))
        yield


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_environment(monkeypatch, tmp_path)


@pytest.fixture
def xterm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a console forced to be a terminal one that can move its cursor."""
    monkeypatch.setenv("TERM", "xterm-256color")
