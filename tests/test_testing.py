import shutil
import sys
from typing import TYPE_CHECKING

import pytest

from music_manager_runtime.processes import (
    ChildRegistry,
    SubprocessRunner,
    ToolSet,
    capture,
    read_all,
)
from music_manager_runtime.testing import RecordedRunner, Recording, fake_tools

if TYPE_CHECKING:
    from pathlib import Path

RUNNER = RecordedRunner(
    [
        (("*/ffmpeg", "-i", "*.flac"), Recording(stdout=b"flac", returncode=1)),
        (("*/ffmpeg",), Recording(stdout=b"other", stderr=b"warn")),
    ]
)


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (("/bin/ffmpeg", "-y", "-i", "a.flac"), (1, b"flac", b"")),
        (("/bin/ffmpeg", "a.flac", "-i"), (0, b"other", b"warn")),
        (("/bin/ffmpeg",), (0, b"other", b"warn")),
    ],
)
def test_recorded_runner_answers_with_the_first_matching_recording(
    argv: tuple[str, ...], expected: tuple[int, bytes, bytes]
) -> None:
    result = capture(RUNNER, argv)
    assert (result.returncode, result.stdout, result.stderr) == expected


def test_recorded_runner_refuses_an_unrecorded_command() -> None:
    with pytest.raises(LookupError):
        _ = RUNNER.stream(["/bin/flac", "--version"], read_all)


def test_fake_tools_are_the_only_tools_on_their_search_path(tmp_path: Path) -> None:
    search_path = fake_tools(tmp_path / "bin", ["ffmpeg", "flac"])
    tools = ToolSet[str].resolve(["ffmpeg"], ["flac", "sh"], search_path=search_path)
    observed = (tools.has("flac"), tools.has("sh"), shutil.which("sh") is not None)
    assert observed == (True, False, True)


IMPORT_TESTING = """
import sys
import music_manager_runtime.testing
print("pytest" in sys.modules)
"""


def test_importing_the_test_helpers_does_not_import_pytest() -> None:
    argv = [sys.executable, "-c", IMPORT_TESTING]
    result = capture(SubprocessRunner(ChildRegistry()), argv)
    assert result.stdout.split() == [b"False"]
