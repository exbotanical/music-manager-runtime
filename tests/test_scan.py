import os
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from music_manager_runtime.errors import UsageError
from music_manager_runtime.scan import FolderScanner, PathPatterns


def _make(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(name)


def _scan(
    roots: list[Path], skip: tuple[str, ...] = (), ignore: tuple[str, ...] = ()
) -> list[Path]:
    scanner = FolderScanner(PathPatterns(ignore))
    return [scanned.path for scanned in scanner.scan(roots, PathPatterns(skip))]


def test_follows_symlinked_dirs(tmp_path: Path) -> None:
    _make(tmp_path, "library/album/01.flac", "library/album/cover.jpg")
    share = tmp_path / "share"
    share.mkdir()
    (share / "album").symlink_to(tmp_path / "library/album")
    assert _scan([share]) == [share / "album/01.flac", share / "album/cover.jpg"]


def test_stops_at_directory_cycles(tmp_path: Path) -> None:
    _make(tmp_path, "album/01.flac")
    (tmp_path / "album/loop").symlink_to(tmp_path / "album")
    assert _scan([tmp_path / "album"]) == [tmp_path / "album/01.flac"]


def test_skip_globs(tmp_path: Path) -> None:
    _make(tmp_path, "album/01.flac", "album/video.mp4", "album/02.flac")
    found = _scan([tmp_path / "album"], skip=("*/01.flac", "*.mp4"))
    assert found == [tmp_path / "album/02.flac"]


def test_ignore_list(tmp_path: Path) -> None:
    _make(tmp_path, "downloads/album/01.flac", "downloads/incomplete/x.flac")
    ignore = (str(tmp_path / "downloads/incomplete"),)
    found = _scan([tmp_path / "downloads"], ignore=ignore)
    assert found == [tmp_path / "downloads/album/01.flac"]


def test_dedupes_paths(tmp_path: Path) -> None:
    _make(tmp_path, "album/01.flac")
    album = tmp_path / "album"
    assert _scan([album, album / "01.flac", album]) == [album / "01.flac"]


def test_paths_stay_unresolved_and_normalized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path, "album/01.flac")
    monkeypatch.chdir(tmp_path)
    assert _scan([Path("album/../album")]) == [tmp_path / "album/01.flac"]


def test_missing_path_raises(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        _ = _scan([tmp_path / "absent"])


@pytest.mark.parametrize(
    ("patterns", "path", "expected"),
    [
        (("/a/b",), "/a/b", True),
        (("/a/b",), "/a/b/c/d.flac", True),
        (("/a/b",), "/a/bc/d.flac", False),
        (("*/01.flac",), "/a/b/01.flac", True),
        (("/a/*.flac",), "/a/b/c.flac", True),
        (("*.FLAC",), "/a/b.flac", False),
        (("/a/[bc]/x",), "/a/c/x", True),
        ((), "/a", False),
    ],
)
def test_path_patterns(*, patterns: tuple[str, ...], path: str, expected: bool) -> None:
    assert PathPatterns(patterns).matches(Path(path)) is expected


COMPONENT = st.text(
    alphabet=st.characters(categories=["L", "N"], include_characters="-_ ."),
    min_size=1,
    max_size=8,
).filter(lambda part: part not in {".", ".."})


@given(
    st.lists(COMPONENT, min_size=1, max_size=4),
    st.lists(COMPONENT, max_size=3),
)
def test_a_plain_pattern_matches_its_descendants_and_no_longer_sibling(
    prefix: list[str], rest: list[str]
) -> None:
    pattern = Path("/", *prefix)
    sibling = pattern.with_name(f"{pattern.name}x")
    patterns = PathPatterns([str(pattern)])
    assert (
        patterns.matches(pattern.joinpath(*rest)),
        patterns.matches(sibling.joinpath(*rest)),
    ) == (True, False)


def test_a_file_root_is_listed_and_an_ignored_root_is_not(tmp_path: Path) -> None:
    _make(tmp_path, "a/01.flac", "b/02.flac")
    found = _scan(
        [tmp_path / "a/01.flac", tmp_path / "b"], ignore=(str(tmp_path / "b"),)
    )
    assert found == [tmp_path / "a/01.flac"]


def test_entries_that_are_neither_files_nor_directories_are_not_listed(
    tmp_path: Path,
) -> None:
    _make(tmp_path, "album/01.flac")
    os.mkfifo(tmp_path / "album/pipe")
    os.mkfifo(tmp_path / "root-pipe")
    (tmp_path / "album/dangling").symlink_to(tmp_path / "absent")
    found = _scan([tmp_path / "album", tmp_path / "root-pipe"])
    assert found == [tmp_path / "album/01.flac"]
