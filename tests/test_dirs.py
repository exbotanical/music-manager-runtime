from pathlib import Path

from music_manager_runtime.dirs import AppDirs


def test_for_app_follows_the_xdg_variables() -> None:
    home = Path.home()
    dirs = AppDirs.for_app("example-app")
    assert dirs == AppDirs(
        config=home / ".config/example-app",
        data=home / ".local/share/example-app",
        cache=home / ".cache/example-app",
        state=home / ".local/state/example-app",
        log=home / ".local/state/example-app/log",
    )
