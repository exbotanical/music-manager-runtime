from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from music_manager_runtime.config import FrozenModel
from music_manager_runtime.journal import JournalStore


class Begun(FrozenModel):
    kind: Literal["begun"] = "begun"
    target: Path


class Staged(FrozenModel):
    kind: Literal["staged"] = "staged"
    staging: Path


class Committed(FrozenModel):
    kind: Literal["committed"] = "committed"


type Event = Annotated[Begun | Staged | Committed, Field(discriminator="kind")]

EVENTS = TypeAdapter[Event](Event)


def journal_store(directory: Path) -> JournalStore[Event]:
    return JournalStore(directory, EVENTS)
