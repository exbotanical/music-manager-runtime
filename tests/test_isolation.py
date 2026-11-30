import re
from pathlib import Path

import pytest

import music_manager_runtime

APPLICATION_NAME = re.compile(r"beets|pura", re.IGNORECASE)
SOURCES = sorted(Path(music_manager_runtime.__file__).parent.rglob("*.py"))


@pytest.mark.parametrize("source", SOURCES, ids=[source.name for source in SOURCES])
def test_library_sources_name_no_application(source: Path) -> None:
    assert APPLICATION_NAME.search(source.read_text()) is None
