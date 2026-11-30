import logging
import signal
import sys
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import pytest
from cyclopts import CycloptsError, Parameter
from rich.console import Console

from music_manager_runtime.cli import ExitCodes, Invoker, command_app, run_meta
from music_manager_runtime.errors import (
    AbortedError,
    AppError,
    ConfigError,
    TerminatedError,
    UsageError,
)
from music_manager_runtime.logs import LoggingSession, RedactingFilter
from music_manager_runtime.signals import ShutdownController

if TYPE_CHECKING:
    from collections.abc import Callable

CODES = ExitCodes(
    ok=0,
    unexpected=1,
    errors={
        AppError: 1,
        UsageError: 2,
        ConfigError: 2,
        OSError: 2,
        CycloptsError: 2,
        KeyboardInterrupt: 130,
        AbortedError: 130,
        TerminatedError: 143,
    },
)

LOG_FILE_NAME = "demo.log"
NO_WARNINGS: list[str] = []

app = command_app(
    "demo", "Runs the test commands.", [("run", "tests.cli_commands:app", "Run.")]
)


@app.meta.default
def launch(
    *tokens: Annotated[str, Parameter(show=False, allow_leading_hyphen=True)],
    fail_early: bool = False,
    unwritable_log: bool = False,
) -> int:
    if fail_early:
        message = "no configuration"
        raise ConfigError(message)
    if unwritable_log:
        # A regular file stands where the log directory goes, so creating it fails.
        Path.home().mkdir(parents=True, exist_ok=True)
        blocked = Path.home() / "blocked"
        _ = blocked.write_text("")
        _ = LoggingSession(LoggingLevels(), blocked / LOG_FILE_NAME, RedactingFilter())
    results: list[object] = []

    def command() -> object:
        app(tokens, exit_on_error=False, result_action=results.append)
        return results[0]

    log_file = Path.home() / LOG_FILE_NAME
    invoker = Invoker(CODES, _warn, log_file)
    return invoker.invoke(command, tokens)


def _warn(message: str) -> None:
    _ = sys.stderr.write(f"{message}\n")


@dataclass(frozen=True, slots=True)
class LoggingLevels:
    level: str = "INFO"
    max_bytes: int = 100_000
    backup_count: int = 1


@pytest.fixture
def log_file() -> Path:
    return Path.home() / LOG_FILE_NAME


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (TerminatedError, 143),
        (type("SpecificAbort", (AbortedError,), {}), 130),
        (type("CommandError", (AppError,), {}), 1),
        (FileNotFoundError, 2),
        (KeyError, 1),
    ],
)
def test_code_for_takes_the_nearest_mapped_class(
    kind: type[BaseException], expected: int
) -> None:
    assert CODES.code_for(kind()) == expected


def _invoke(
    command: Callable[[], object],
    log_file: Path,
    shutdown: ShutdownController | None = None,
) -> tuple[int, list[str], str]:
    warnings: list[str] = []
    with LoggingSession(LoggingLevels(), log_file, RedactingFilter()):
        invoker = Invoker(CODES, warnings.append, log_file, shutdown)
        code = invoker.invoke(command, ["demo", "run"])
    return code, warnings, log_file.read_text()


def _raise(error: BaseException) -> Callable[[], object]:
    def command() -> object:
        raise error

    return command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (lambda: None, (0, NO_WARNINGS)),
        (lambda: 3, (3, NO_WARNINGS)),
        (_raise(UsageError("bad option")), (2, ["bad option"])),
        (_raise(PermissionError("denied")), (2, ["denied"])),
    ],
)
def test_invoke_returns_the_code_and_warns_of_reported_errors(
    log_file: Path, command: Callable[[], object], expected: tuple[int, list[str]]
) -> None:
    code, warnings, logged = _invoke(command, log_file)
    assert (code, warnings, f"exit {code} after" in logged) == (*expected, True)


def test_an_unexpected_error_is_logged_with_its_traceback(log_file: Path) -> None:
    code, warnings, logged = _invoke(
        _raise(RuntimeError("database is locked")), log_file
    )
    observed = (code, warnings, "Traceback" in logged, "exit 1 after" in logged)
    assert observed == (
        1,
        [f"unexpected RuntimeError; its traceback is in {log_file}"],
        True,
        True,
    )


@pytest.mark.parametrize(
    ("received", "expected"),
    [((), 0), ((signal.SIGINT,), 130), ((signal.SIGTERM,), 143)],
)
def test_a_command_that_drained_exits_with_the_signal_code(
    log_file: Path, received: tuple[signal.Signals, ...], expected: int
) -> None:
    shutdown = ShutdownController(lambda _: None)
    for signum in received:
        shutdown.receive(signum)
    codes = (
        _invoke(lambda: None, log_file, shutdown)[0],
        _invoke(lambda: 0, log_file, shutdown)[0],
        _invoke(lambda: 3, log_file, shutdown)[0],
    )
    assert codes == (expected, expected, 3)


def _run_meta(argv: list[str]) -> tuple[int, str]:
    notices = StringIO()
    console = Console(file=notices, width=200)
    code = run_meta(app, argv, codes=CODES, notices=console, prefix="demo")
    return code, notices.getvalue()


def test_arguments_that_start_with_a_bracket_pass_through_as_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, _ = _run_meta(["run", "paths", "[2001] Album", "{b}"])
    assert (code, capsys.readouterr().out.splitlines()) == (2, ["[2001] Album", "{b}"])


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["run", "refuse"], (2, "")),
        (["run", "interrupt"], (130, "")),
        (["--fail-early"], (2, "demo: no configuration\n")),
        (["--help"], (0, "")),
        (["--fail-early=maybe"], (2, "")),
    ],
)
def test_run_meta_returns_the_exit_code(
    argv: list[str], expected: tuple[int, str]
) -> None:
    assert _run_meta(argv) == expected


def test_invoke_logs_its_start_and_exit(
    log_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="music_manager_runtime.cli"):
        _ = _invoke(lambda: None, log_file)
    messages = [record.getMessage() for record in caplog.records]
    assert (messages[0], messages[-1].startswith("exit 0 after")) == (
        "start ['demo', 'run']",
        True,
    )


def test_run_meta_writes_an_os_error_before_the_command_as_a_notice() -> None:
    code, notices = _run_meta(["--unwritable-log"])
    assert (code, notices.startswith("demo: "), notices.count("\n")) == (2, True, 1)
