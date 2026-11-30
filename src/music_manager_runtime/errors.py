from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


class AppError(Exception):
    """The base of every error that the library raises for a reported condition.

    Applications subclass it for their own errors and map each class to an exit
    code; no error carries one.
    """


class UsageError(AppError):
    pass


class ConfigError(AppError):
    pass


class PriorityError(ConfigError):
    """The process cannot take the configured CPU or I/O priority."""


class MissingToolError(AppError):
    pass


class LockHeldError(AppError):
    pass


class AbortedError(AppError):
    """A shutdown signal stopped the work."""


class TerminatedError(AbortedError):
    """SIGTERM, rather than SIGINT, stopped the work."""


class JournalError(AppError):
    """A journal record before the last cannot be read, or a unit has a journal."""


class DependencyError(AppError):
    """An external program or a declared dependency is missing or unsupported."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems: tuple[str, ...] = tuple(problems)
