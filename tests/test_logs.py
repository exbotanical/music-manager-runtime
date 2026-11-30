import logging
from collections.abc import Callable
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from music_manager_runtime.logs import REDACTED, LoggingSession, RedactingFilter
from music_manager_runtime.progress import RichProgress
from tests.terminal import Screen

SENTINEL = "sentinel-user-token-5f1c"

type Emit = Callable[[logging.Logger], None]


@dataclass(frozen=True, slots=True)
class Logging:
    level: str = "INFO"
    max_bytes: int = 10_000
    backup_count: int = 1


def _log_and_read(tmp_path: Path, emit: Emit, redactor: RedactingFilter) -> str:
    log_file = tmp_path / "log/app.log"
    with LoggingSession(Logging(), log_file, redactor):
        emit(logging.getLogger("app.test"))
    return log_file.read_text()


def _as_argument(logger: logging.Logger) -> None:
    logger.warning("token %s rejected", SENTINEL)


def _in_message(logger: logging.Logger) -> None:
    message = f"token {SENTINEL} rejected"
    logger.warning(message)


def _fail() -> None:
    raise ValueError(SENTINEL)


def _in_exception(logger: logging.Logger) -> None:
    try:
        _fail()
    except ValueError:
        logger.exception("lookup failed")


@pytest.mark.parametrize("emit", [_as_argument, _in_message, _in_exception])
def test_secrets_never_reach_the_log_file(tmp_path: Path, emit: Emit) -> None:
    text = _log_and_read(tmp_path, emit, RedactingFilter([SENTINEL]))
    assert (SENTINEL in text, REDACTED in text) == (False, True)


def test_secrets_added_later_are_redacted(tmp_path: Path) -> None:
    redactor = RedactingFilter(["", "other"])
    redactor.add([SENTINEL])
    text = _log_and_read(tmp_path, _as_argument, redactor)
    assert (SENTINEL in text, REDACTED in text) == (False, True)


def test_a_filter_without_secrets_keeps_the_message(tmp_path: Path) -> None:
    text = _log_and_read(tmp_path, _as_argument, RedactingFilter())
    assert f"token {SENTINEL} rejected" in text


def _debug_and_info(logger: logging.Logger) -> None:
    logger.debug("debug line")
    logger.info("info line")


def test_records_below_the_configured_level_are_dropped(tmp_path: Path) -> None:
    text = _log_and_read(tmp_path, _debug_and_info, RedactingFilter())
    assert ("debug line" in text, "info line" in text) == (False, True)


def test_the_log_file_rotates(tmp_path: Path) -> None:
    log_file = tmp_path / "log/app.log"
    settings = Logging(max_bytes=200, backup_count=2)
    with LoggingSession(settings, log_file, RedactingFilter()):
        for number in range(20):
            logging.getLogger("app.test").info("line %d", number)
    assert (log_file.exists(), log_file.with_name("app.log.1").exists()) == (
        True,
        True,
    )


def _outage() -> None:
    logging.getLogger("urllib3.connectionpool").warning(
        "Retrying (total=4) after a refused connection: /ws/2/release/%s", SENTINEL
    )
    try:
        _fail()
    except ValueError:
        logging.getLogger("app.lookup").exception("lookup failed")


def _outage_during_a_phase(tmp_path: Path, *, echo: bool) -> tuple[list[str], str]:
    log_file = tmp_path / "log/app.log"
    stream = StringIO()
    console = Console(file=stream, force_terminal=True, width=120)
    progress = RichProgress(console, prefix="app", verbose=False)
    redactor = RedactingFilter([SENTINEL])

    def notice(line: str) -> None:
        console.out(f"app: {line}")

    with LoggingSession(Logging(), log_file, redactor, notice if echo else None):
        progress.begin("looking up releases", 1, 10, unit="folders")
        progress.started(Path("/downloads/a"))
        _outage()
        progress.end()
    return Screen(stream.getvalue()).lines(), log_file.read_text()


@pytest.mark.usefixtures("xterm")
def test_records_during_a_phase_reach_only_the_log_file(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    screen, text = _outage_during_a_phase(tmp_path, echo=False)
    stderr = capfd.readouterr().err
    logged = ("Retrying" in text, "Traceback" in text)
    assert (screen, stderr, logged) == ([], "", (True, True))


@pytest.mark.usefixtures("xterm")
def test_echo_gives_each_record_one_line_without_its_traceback(
    tmp_path: Path,
) -> None:
    screen, _ = _outage_during_a_phase(tmp_path, echo=True)
    log_file = tmp_path / "log/app.log"
    assert screen == [
        (
            "app: warning from urllib3.connectionpool: Retrying (total=4) after a"
            f" refused connection: /ws/2/release/{REDACTED}"
        ),
        f"app: error from app.lookup: lookup failed; the rest is in {log_file}",
    ]
