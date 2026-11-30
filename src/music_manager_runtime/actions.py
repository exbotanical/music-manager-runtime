import logging
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

log = logging.getLogger(__name__)


class Action(Protocol):
    def describe(self) -> str: ...

    def perform(self) -> None: ...


class ActionRunner:
    """Performs actions; with ``dry_run``, emits their descriptions instead.

    With ``echo``, it also emits the description of each action it performs.
    """

    def __init__(
        self, *, dry_run: bool, emit: Callable[[str], None], echo: bool = False
    ) -> None:
        self._dry_run: bool = dry_run
        self._emit: Callable[[str], None] = emit
        self._echo: bool = echo

    def run(self, actions: Iterable[Action]) -> int:
        count = 0
        for action in actions:
            description = action.describe()
            if not self._dry_run:
                log.info("performing %s", description)
                action.perform()
                log.info("performed %s", description)
            if self._dry_run or self._echo:
                self._emit(description)
            count += 1
        return count
