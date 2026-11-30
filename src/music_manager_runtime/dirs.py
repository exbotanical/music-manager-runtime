from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from platformdirs import PlatformDirs

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class AppDirs:
    config: Path
    data: Path
    cache: Path
    state: Path
    log: Path

    @classmethod
    def for_app(cls, name: str) -> Self:
        dirs = PlatformDirs(name, appauthor=False)
        return cls(
            config=dirs.user_config_path,
            data=dirs.user_data_path,
            cache=dirs.user_cache_path,
            state=dirs.user_state_path,
            log=dirs.user_log_path,
        )
