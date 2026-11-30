from dataclasses import dataclass

import pytest

from music_manager_runtime.actions import ActionRunner

NOTHING: list[str] = []


@dataclass(frozen=True)
class AppendAction:
    target: list[str]
    value: str

    def describe(self) -> str:
        return f"append {self.value}"

    def perform(self) -> None:
        self.target.append(self.value)


@pytest.mark.parametrize(
    ("dry_run", "echo", "expected"),
    [
        (True, False, (NOTHING, ["append a", "append b"], 2)),
        (True, True, (NOTHING, ["append a", "append b"], 2)),
        (False, False, (["a", "b"], NOTHING, 2)),
        (False, True, (["a", "b"], ["append a", "append b"], 2)),
    ],
)
def test_runner_performs_or_describes(
    *, dry_run: bool, echo: bool, expected: tuple[list[str], list[str], int]
) -> None:
    performed: list[str] = []
    emitted: list[str] = []
    runner = ActionRunner(dry_run=dry_run, emit=emitted.append, echo=echo)
    count = runner.run([AppendAction(performed, "a"), AppendAction(performed, "b")])
    assert (performed, emitted, count) == expected
