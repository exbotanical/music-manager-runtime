import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cyclopts import App, CycloptsError, Parameter

from .errors import AppError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from rich.console import Console

    from .signals import ShutdownController

log = logging.getLogger(__name__)

# (name, import path, help): each command module is imported only when it runs.
type CommandEntry = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class ExitCodes:
    """The application's exit codes: on success, per error class, and otherwise.

    An error gets the code of the first class in its method resolution order that
    ``errors`` maps, and ``unexpected`` when it maps none.
    """

    ok: int
    unexpected: int
    errors: Mapping[type[BaseException], int]

    def code_for(self, error: BaseException) -> int:
        for kind in type(error).__mro__:
            if (code := self.errors.get(kind)) is not None:
                return code
        return self.unexpected


def write_notice(console: Console, prefix: str, message: str) -> None:
    console.out(f"{prefix}: {message}", highlight=False)


def command_app(name: str, description: str, commands: Iterable[CommandEntry]) -> App:
    app = App(
        name=name,
        help=description,
        version_flags=(),
        # Every command inherits this; otherwise cyclopts decodes a value that
        # starts with [ or { as JSON when its parameter is a collection, such as a
        # folder named "[2001] Album" for list[Path].
        default_parameter=Parameter(json_dict=False, json_list=False),
        # Otherwise cyclopts calls sys.exit(130) on KeyboardInterrupt; run_meta
        # maps it to the application's code instead.
        suppress_keyboard_interrupt=False,
    )
    app.meta.suppress_keyboard_interrupt = False
    for command, import_path, summary in commands:
        app.command(import_path, name=command, help=summary)
    return app


@dataclass(frozen=True, slots=True)
class Invoker:
    """Runs a command, logs its start, end, and errors, and returns its exit code.

    Reported errors, ``AppError`` and ``OSError``, go to ``warn``; any other error
    is logged with its traceback and named to ``warn``.
    """

    codes: ExitCodes
    warn: Callable[[str], None]
    log_file: Path
    shutdown: ShutdownController | None = None

    def invoke(self, command: Callable[[], object], tokens: Sequence[str]) -> int:
        """Return the int that ``command`` returns, or the code its outcome maps to.

        A command that returns anything else exits with ``codes.ok``. A command
        that exits with ``codes.ok`` after a shutdown signal exits with the code of
        the signal's error instead.
        """
        started = time.monotonic()
        log.info("start %s", list(tokens))
        try:
            result = command()
            code = result if isinstance(result, int) else self.codes.ok
            if code == self.codes.ok:
                code = self._drained_code()
        except (AppError, OSError) as error:
            self.warn(str(error))
            code = self.codes.code_for(error)
        except Exception as error:
            log.exception("unexpected error")
            name = type(error).__name__
            self.warn(f"unexpected {name}; its traceback is in {self.log_file}")
            code = self.codes.code_for(error)
        log.info("exit %d after %.3f s", code, time.monotonic() - started)
        return code

    def _drained_code(self) -> int:
        stopped = self.shutdown.stop_error() if self.shutdown else None
        return self.codes.code_for(stopped) if stopped else self.codes.ok


def run_meta(
    app: App, argv: Sequence[str], *, codes: ExitCodes, notices: Console, prefix: str
) -> int:
    """Run ``app.meta`` on ``argv`` and return the exit code; never exit the process.

    cyclopts prints a usage error itself; any other ``AppError``, and any
    ``OSError``, that escapes the meta command is written to ``notices``. A
    KeyboardInterrupt, which a signal raises before the application installs its
    handlers, also returns its code.
    """
    results: list[int] = []

    def keep(result: object) -> None:
        results.append(result if isinstance(result, int) else codes.ok)

    try:
        app.meta(argv, exit_on_error=False, result_action=keep)
    except (CycloptsError, KeyboardInterrupt) as error:
        return codes.code_for(error)
    except (AppError, OSError) as error:
        write_notice(notices, prefix, str(error))
        return codes.code_for(error)
    return results[0] if results else codes.ok
