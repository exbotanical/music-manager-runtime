import sys
from pathlib import Path

from cyclopts import App

from music_manager_runtime.errors import UsageError

app = App(name="run")


@app.command
def paths(folders: list[Path]) -> int:
    _ = sys.stdout.write("".join(f"{folder}\n" for folder in folders))
    return len(folders)


@app.command
def refuse() -> None:
    message = "refused"
    raise UsageError(message)


@app.command
def interrupt() -> None:
    raise KeyboardInterrupt
