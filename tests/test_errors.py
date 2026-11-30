import pytest

from music_manager_runtime import errors

ERRORS = (
    errors.UsageError,
    errors.ConfigError,
    errors.PriorityError,
    errors.MissingToolError,
    errors.LockHeldError,
    errors.AbortedError,
    errors.TerminatedError,
    errors.JournalError,
    errors.DependencyError,
)


@pytest.mark.parametrize("error", ERRORS, ids=[error.__name__ for error in ERRORS])
def test_every_error_is_an_app_error_without_an_exit_code(
    error: type[errors.AppError],
) -> None:
    assert (issubclass(error, errors.AppError), hasattr(error, "exit_code")) == (
        True,
        False,
    )
