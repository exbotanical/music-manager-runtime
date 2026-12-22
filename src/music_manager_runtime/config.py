import tomllib
from datetime import date, datetime, time
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
)

from .errors import ConfigError
from .priority import IoClass

if TYPE_CHECKING:
    from collections.abc import Mapping

type TomlValue = (
    str
    | int
    | float
    | bool
    | datetime
    | date
    | time
    | list[TomlValue]
    | dict[str, TomlValue]
)
type TomlTable = dict[str, TomlValue]

_TOML_TABLE = TypeAdapter[TomlTable](TomlTable)
MISSING = "missing"


def deep_merge(base: TomlTable, override: TomlTable) -> TomlTable:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def parse_toml(text: str, source: str) -> TomlTable:
    try:
        return _TOML_TABLE.validate_python(tomllib.loads(text))
    except tomllib.TOMLDecodeError as error:
        message = f"{source}: {error}"
        raise ConfigError(message) from None


def read_toml(path: Path) -> TomlTable:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        message = f"{path}: {error.strerror}"
        raise ConfigError(message) from None
    return parse_toml(text, str(path))


def packaged_toml(package: str, resource: str) -> TomlTable:
    return parse_toml(files(package).joinpath(resource).read_text(), resource)


def describe_invalid(
    source: str, error: ValidationError, hints: Mapping[str, str] | None = None
) -> str:
    """Return one ``source: key: problem`` line per validation error.

    A missing key whose dotted name ``hints`` contains gets that hint appended. The
    lines omit the input values, which may contain secrets.
    """
    lines: list[str] = []
    for detail in error.errors(include_input=False, include_url=False):
        key = ".".join(str(part) for part in detail["loc"])
        message = detail["msg"]
        problem = message[:1].lower() + message[1:]
        if detail["type"] == MISSING and hints and (hint := hints.get(key)):
            problem = f"{problem} ({hint})"
        lines.append(f"{source}: {key}: {problem}")
    return "\n".join(lines)


def _expand_absolute(path: Path) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        message = "must be an absolute path"
        raise ValueError(message)
    return expanded


type AbsolutePath = Annotated[Path, AfterValidator(_expand_absolute)]


class FrozenModel(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid")


class ResourceSettings(FrozenModel):
    workers: Annotated[int, Field(ge=0, description="0 means one per physical core.")]
    nice: Annotated[int, Field(ge=-20, le=19)]
    io_class: IoClass


class LoggingSettings(FrozenModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    max_bytes: Annotated[int, Field(gt=0)]
    backup_count: Annotated[int, Field(ge=0)]


class OutputSettings(FrozenModel):
    heartbeat_seconds: Annotated[
        float,
        Field(
            gt=0,
            description=(
                "The interval of progress lines when stderr is not a terminal or TERM"
                " is dumb."
            ),
        ),
    ]
