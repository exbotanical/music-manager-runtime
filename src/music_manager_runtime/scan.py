import os
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import UsageError
from .fs import FileStamp

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

GLOB_CHARACTERS = frozenset("*?[")


class PathPatterns:
    """Matches a plain entry as a path prefix and a glob entry with fnmatchcase."""

    def __init__(self, patterns: Iterable[str]) -> None:
        entries = tuple(patterns)
        self._prefixes: tuple[Path, ...] = tuple(
            Path(entry) for entry in entries if not GLOB_CHARACTERS & set(entry)
        )
        self._globs: tuple[str, ...] = tuple(
            entry for entry in entries if GLOB_CHARACTERS & set(entry)
        )

    def matches(self, path: Path) -> bool:
        return any(path.is_relative_to(prefix) for prefix in self._prefixes) or any(
            fnmatchcase(str(path), glob) for glob in self._globs
        )


@dataclass(frozen=True, slots=True)
class ScannedFile:
    path: Path
    stamp: FileStamp


class FolderScanner:
    """Lists the files under roots, following symbolic links and stopping at cycles.

    An ignored path is not entered; a skipped file is not listed.
    """

    def __init__(self, ignore: PathPatterns) -> None:
        self._ignore: PathPatterns = ignore

    def scan(self, roots: Sequence[Path], skip: PathPatterns) -> list[ScannedFile]:
        absolute_roots = [Path(os.path.normpath(root.absolute())) for root in roots]
        if missing := [root for root in absolute_roots if not root.exists()]:
            message = f"no such file or directory: {', '.join(map(str, missing))}"
            raise UsageError(message)
        found: dict[Path, ScannedFile] = {}
        for root in absolute_roots:
            for path in self._walk(root):
                if path not in found and not skip.matches(path):
                    found[path] = ScannedFile(path, FileStamp.of(path))
        return sorted(found.values(), key=lambda scanned: os.fsencode(scanned.path))

    def _walk(self, root: Path) -> Iterable[Path]:
        if self._ignore.matches(root):
            return
        if not root.is_dir():
            if root.is_file():
                yield root
            return
        pending: list[tuple[Path, frozenset[tuple[int, int]]]] = [(root, frozenset())]
        while pending:
            directory, ancestors = pending.pop()
            status = directory.stat()
            identity = (status.st_dev, status.st_ino)
            if identity in ancestors:
                continue
            with os.scandir(directory) as entries:
                children = [directory / entry.name for entry in entries]
            for child in children:
                if self._ignore.matches(child):
                    continue
                if child.is_dir():
                    pending.append((child, ancestors | {identity}))
                elif child.is_file():
                    yield child
