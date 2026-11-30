import re
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from music_manager_runtime.dependencies import (
    ExternalProgram,
    Severity,
    declared_range,
    ensure_programs,
    inspect_programs,
)
from music_manager_runtime.errors import DependencyError
from music_manager_runtime.processes import ChildRegistry, SubprocessRunner
from music_manager_runtime.testing import RecordedRunner, Recording, fake_tools

if TYPE_CHECKING:
    from pathlib import Path

FFMPEG = ExternalProgram(
    "ffmpeg",
    ("-version",),
    re.compile(r"^ffmpeg version (?P<version>\S+)", re.MULTILINE),
    SpecifierSet(">=7"),
)
CLAMDSCAN = ExternalProgram(
    "clamdscan",
    ("--version",),
    re.compile(r"^ClamAV (?P<version>[^/\s]+)"),
    SpecifierSet(">=1.4"),
    required=False,
)

ANY_FFMPEG = ExternalProgram(
    "ffmpeg",
    ("-version",),
    re.compile(r"^ffmpeg version (?P<version>\S+)", re.MULTILINE),
    SpecifierSet(),
)


def _runner(stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> RecordedRunner:
    recording = Recording(returncode=returncode, stdout=stdout, stderr=stderr)
    return RecordedRunner([(("*/ffmpeg", "-version"), recording)])


@pytest.mark.parametrize(
    ("recording", "expected"),
    [
        ((b"ffmpeg version 8.0 built\n", b"", 0), ("ok", "ffmpeg 8.0 (supported >=7)")),
        ((b"", b"ffmpeg version 7.1.2\n", 0), ("ok", "ffmpeg 7.1.2 (supported >=7)")),
        (
            (b"ffmpeg version 6.1\n", b"", 0),
            ("failure", "ffmpeg: version 6.1 is outside >=7"),
        ),
        (
            (b"ffmpeg version N-1234-gabc\n", b"", 0),
            ("failure", "ffmpeg: 'N-1234-gabc' is not a version number"),
        ),
        (
            (b"usage: ffmpeg\n", b"", 0),
            ("failure", "ffmpeg: ffmpeg -version printed no version"),
        ),
        (
            (b"ffmpeg version 8.0\n", b"", 1),
            ("failure", "ffmpeg: ffmpeg -version exited with status 1"),
        ),
    ],
)
def test_inspect_judges_the_reported_version(
    tmp_path: Path,
    recording: tuple[bytes, bytes, int],
    expected: tuple[Severity, str],
) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    report = inspect_programs([FFMPEG], _runner(*recording), search_path)
    (status,) = report.statuses
    assert (status.severity, status.describe()) == expected


def test_an_empty_range_has_no_supported_clause(tmp_path: Path) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    runner = _runner(b"ffmpeg version 8.0\n")
    (status,) = inspect_programs([ANY_FFMPEG], runner, search_path).statuses
    assert status.describe() == "ffmpeg 8.0"


@pytest.mark.parametrize(
    ("recording", "expected"),
    [
        (
            (b"ffmpeg version N-1234-gabc\n", b"", 0),
            ("warning", "ffmpeg: 'N-1234-gabc' is not a version number"),
        ),
        (
            (b"usage: ffmpeg\n", b"", 0),
            ("warning", "ffmpeg: ffmpeg -version printed no version"),
        ),
        (
            (b"ffmpeg version 8.0\n", b"", 1),
            ("failure", "ffmpeg: ffmpeg -version exited with status 1"),
        ),
    ],
)
def test_an_unreadable_version_is_a_warning_when_the_range_is_empty(
    tmp_path: Path,
    recording: tuple[bytes, bytes, int],
    expected: tuple[Severity, str],
) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    report = inspect_programs([ANY_FFMPEG], _runner(*recording), search_path)
    (status,) = report.statuses
    assert (status.severity, status.describe()) == expected


def test_ensure_passes_a_program_whose_unreadable_version_any_range_accepts(
    tmp_path: Path,
) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    tools = ensure_programs([ANY_FFMPEG], _runner(b"usage: ffmpeg\n"), search_path)
    assert tools.path("ffmpeg") == str(tmp_path / "ffmpeg")


@pytest.mark.parametrize(
    ("recording", "expected"),
    [
        (
            (b"ffmpeg version 8.0 built\nconfiguration: x\n", b"", 0),
            "ffmpeg version 8.0 built",
        ),
        ((b"ffmpeg version 8.0", b"", 0), "ffmpeg version 8.0"),
        ((b"ffmpeg version 8.0\r\n", b"", 0), "ffmpeg version 8.0\r"),
        ((b"", b"ffmpeg version 7.1.2\n", 0), ""),
        ((b"usage: ffmpeg\n", b"", 0), "usage: ffmpeg"),
        ((b"ffmpeg version N-1\n", b"", 0), "ffmpeg version N-1"),
        ((b"\xff ffmpeg\n", b"", 1), "\ufffd ffmpeg"),
    ],
)
def test_the_version_line_is_the_first_line_of_standard_output(
    tmp_path: Path, recording: tuple[bytes, bytes, int], expected: str
) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    report = inspect_programs([FFMPEG], _runner(*recording), search_path)
    (status,) = report.statuses
    assert status.version_line == expected


def test_a_program_not_run_has_no_version_line(tmp_path: Path) -> None:
    report = inspect_programs([FFMPEG], RecordedRunner([]), fake_tools(tmp_path, []))
    (status,) = report.statuses
    assert status.version_line is None


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        (FFMPEG, ("failure", "ffmpeg: not installed")),
        (CLAMDSCAN, ("warning", "clamdscan: not installed")),
    ],
)
def test_a_missing_program_fails_only_when_required(
    tmp_path: Path, program: ExternalProgram[str], expected: tuple[Severity, str]
) -> None:
    report = inspect_programs([program], RecordedRunner([]), fake_tools(tmp_path, []))
    (status,) = report.statuses
    assert (status.severity, status.describe()) == expected


def test_failures_name_every_failed_program_and_ensure_raises(tmp_path: Path) -> None:
    flac = ExternalProgram(
        "flac",
        ("--version",),
        re.compile(r"flac (?P<version>\S+)"),
        SpecifierSet(">=1.4"),
    )
    runner = RecordedRunner([(("*/flac",), Recording(stdout=b"flac 1.3.4\n"))])
    report = inspect_programs(
        [FFMPEG, flac, CLAMDSCAN], runner, fake_tools(tmp_path, ["flac"])
    )
    with pytest.raises(DependencyError):
        _ = report.ensure()
    assert [status.program.tool for status in report.failures] == ["ffmpeg", "flac"]


def test_ensure_returns_the_tools_of_supported_programs(tmp_path: Path) -> None:
    search_path = fake_tools(tmp_path, ["ffmpeg"])
    tools = ensure_programs(
        [FFMPEG, CLAMDSCAN], _runner(b"ffmpeg version 8.0\n"), search_path
    )
    assert (tools.path("ffmpeg"), tools.has("clamdscan")) == (
        str(tmp_path / "ffmpeg"),
        False,
    )


def test_scratch_arguments_name_a_directory_that_exists_while_the_program_runs(
    tmp_path: Path,
) -> None:
    beet = tmp_path / "beet"
    _ = beet.write_text('#!/bin/sh\ntouch "$2" && echo "beet version 2.14.1"\n')
    beet.chmod(0o755)
    program = ExternalProgram(
        "beet",
        ("--library", "{scratch}/version.db", "version"),
        re.compile(r"^beet version (?P<version>\S+)$", re.MULTILINE),
        SpecifierSet(">=2.14,<2.15"),
    )
    runner = SubprocessRunner(ChildRegistry())
    report = inspect_programs([program], runner, str(tmp_path))
    assert [status.version for status in report.statuses] == [Version("2.14.1")]


@pytest.fixture(scope="module")
def tool_path(tmp_path_factory: pytest.TempPathFactory) -> str:
    return fake_tools(tmp_path_factory.mktemp("bin"), ["tool"])


@given(
    st.tuples(st.integers(0, 30), st.integers(0, 30), st.integers(0, 30)),
    st.tuples(st.integers(0, 30), st.integers(0, 30)),
)
def test_a_version_passes_exactly_when_the_range_contains_it(
    tool_path: str, found: tuple[int, int, int], minimum: tuple[int, int]
) -> None:
    version = Version(".".join(map(str, found)))
    lowest = Version(".".join(map(str, minimum)))
    program = ExternalProgram(
        "tool",
        ("--version",),
        re.compile(r"tool (?P<version>\S+)"),
        SpecifierSet(f">={lowest}"),
    )
    output = f"tool {version}\n".encode()
    runner = RecordedRunner([(("*/tool",), Recording(stdout=output))])
    (status,) = inspect_programs([program], runner, tool_path).statuses
    assert status.severity == ("ok" if version >= lowest else "failure")


def test_declared_range_reads_the_installed_requirement() -> None:
    assert declared_range("music-manager-runtime", "Packaging") == SpecifierSet(
        ">=26.4"
    )


@pytest.mark.parametrize(
    ("distribution", "dependency"),
    [("music-manager-runtime", "numpy"), ("no-such-distribution", "packaging")],
)
def test_declared_range_without_a_requirement_raises(
    distribution: str, dependency: str
) -> None:
    with pytest.raises(DependencyError):
        _ = declared_range(distribution, dependency)
