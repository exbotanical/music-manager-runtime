import tempfile
from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, requires
from typing import TYPE_CHECKING, Literal

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .errors import DependencyError
from .processes import ToolSet, capture

if TYPE_CHECKING:
    import re
    from collections.abc import Iterable

    from packaging.specifiers import SpecifierSet

    from .processes import CommandRunner, CompletedCommand

SCRATCH = "{scratch}"
NOT_INSTALLED = "not installed"

type Severity = Literal["ok", "warning", "failure"]


@dataclass(frozen=True, slots=True)
class ExternalProgram[T: str]:
    """An external program, how it reports its version, and the versions supported.

    Running the program with ``arguments`` prints its version. Each ``{scratch}``
    in an argument becomes the path of an empty temporary directory, for a program
    that writes files before it reports. ``pattern`` has a group named ``version``
    and is searched in standard output, then in standard error. An empty
    ``supported`` accepts every version.
    """

    tool: T
    arguments: tuple[str, ...]
    pattern: re.Pattern[str]
    supported: SpecifierSet
    required: bool = True


@dataclass(frozen=True, slots=True)
class ProgramStatus[T: str]:
    r"""The outcome of one program's check.

    A missing optional program is a warning. A program whose version output has no
    readable version is a warning when ``supported`` is empty, because any version
    is accepted, and a failure otherwise. Every other problem is a failure.

    ``version_line`` is the first line of the version command's standard output,
    ``stdout.decode(errors="replace").partition("\n")[0]``: UTF-8 text, with
    U+FFFD for undecodable bytes, up to and excluding the first line feed. A
    carriage return before that line feed is kept, and output without a line feed
    is kept whole. It is set whenever the command ran, whatever its exit status and
    whether or not a version was read; it is empty when the command printed nothing
    to standard output, and None when the program is not installed.
    """

    program: ExternalProgram[T]
    path: str | None
    version: Version | None
    problem: str | None
    version_unreadable: bool = False
    version_line: str | None = None

    @property
    def severity(self) -> Severity:
        if self.problem is None:
            return "ok"
        if self.path is None and not self.program.required:
            return "warning"
        if self.version_unreadable and not self.program.supported:
            return "warning"
        return "failure"

    def describe(self) -> str:
        if self.problem is not None:
            return f"{self.program.tool}: {self.problem}"
        found = f"{self.program.tool} {self.version}"
        if not self.program.supported:
            return found
        return f"{found} (supported {self.program.supported})"


@dataclass(frozen=True, slots=True)
class DependencyReport[T: str]:
    statuses: tuple[ProgramStatus[T], ...]
    tools: ToolSet[T]

    @property
    def failures(self) -> tuple[ProgramStatus[T], ...]:
        return tuple(status for status in self.statuses if status.severity == "failure")

    def ensure(self) -> ToolSet[T]:
        """Return the resolved tools, or raise naming every failed program."""
        if failures := self.failures:
            raise DependencyError([status.describe() for status in failures])
        return self.tools


def inspect_programs[T: str](
    programs: Iterable[ExternalProgram[T]],
    runner: CommandRunner,
    search_path: str | None = None,
) -> DependencyReport[T]:
    """Resolve each program on ``search_path`` and judge the version it reports."""
    wanted = tuple(programs)
    tools = ToolSet[T].resolve((), [program.tool for program in wanted], search_path)
    statuses = tuple(_inspect(program, tools, runner) for program in wanted)
    return DependencyReport(statuses, tools)


def ensure_programs[T: str](
    programs: Iterable[ExternalProgram[T]],
    runner: CommandRunner,
    search_path: str | None = None,
) -> ToolSet[T]:
    return inspect_programs(programs, runner, search_path).ensure()


def declared_range(distribution: str, dependency: str) -> SpecifierSet:
    """Return the versions of ``dependency`` that installed ``distribution`` needs."""
    try:
        lines = requires(distribution) or []
    except PackageNotFoundError:
        lines = []
    for line in lines:
        requirement = Requirement(line)
        applies = requirement.marker is None or requirement.marker.evaluate()
        if applies and canonicalize_name(requirement.name) == canonicalize_name(
            dependency
        ):
            return requirement.specifier
    message = f"{distribution} declares no {dependency} requirement"
    raise DependencyError([message])


def _inspect[T: str](
    program: ExternalProgram[T], tools: ToolSet[T], runner: CommandRunner
) -> ProgramStatus[T]:
    if not tools.has(program.tool):
        return ProgramStatus(program, None, None, NOT_INSTALLED)
    path = tools.path(program.tool)
    with tempfile.TemporaryDirectory(prefix="version-") as scratch:
        argv = [path, *(part.replace(SCRATCH, scratch) for part in program.arguments)]
        completed = capture(runner, argv)
    version_line = completed.stdout.decode(errors="replace").partition("\n")[0]
    status = _read(program, path, completed)
    return replace(status, version_line=version_line)


def _read[T: str](
    program: ExternalProgram[T], path: str, completed: CompletedCommand
) -> ProgramStatus[T]:
    shown = " ".join([program.tool, *program.arguments])
    if completed.returncode != 0:
        problem = f"{shown} exited with status {completed.returncode}"
        return ProgramStatus(program, path, None, problem)
    output = b"\n".join((completed.stdout, completed.stderr))
    found = program.pattern.search(output.decode(errors="replace"))
    if found is None:
        problem = f"{shown} printed no version"
        return ProgramStatus(program, path, None, problem, version_unreadable=True)
    return _judge(program, path, found["version"])


def _judge[T: str](
    program: ExternalProgram[T], path: str, text: str
) -> ProgramStatus[T]:
    try:
        version = Version(text)
    except InvalidVersion:
        problem = f"{text!r} is not a version number"
        return ProgramStatus(program, path, None, problem, version_unreadable=True)
    if not program.supported.contains(version):
        problem = f"version {version} is outside {program.supported}"
        return ProgramStatus(program, path, version, problem)
    return ProgramStatus(program, path, version, None)
