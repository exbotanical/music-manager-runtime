from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from music_manager_runtime.config import (
    AbsolutePath,
    FrozenModel,
    LoggingSettings,
    OutputSettings,
    ResourceSettings,
    deep_merge,
    describe_invalid,
    packaged_toml,
    parse_toml,
    read_toml,
)
from music_manager_runtime.errors import ConfigError

if TYPE_CHECKING:
    from music_manager_runtime.config import TomlTable, TomlValue


class Section(FrozenModel):
    path: AbsolutePath
    count: int


class Example(FrozenModel):
    section: Section
    resources: ResourceSettings


@pytest.mark.parametrize(
    ("base", "override", "expected"),
    [
        ({"a": {"b": 1, "c": 2}}, {"a": {"b": 3}}, {"a": {"b": 3, "c": 2}}),
        ({"a": {"b": 1}}, {"a": 5}, {"a": 5}),
        ({"a": 1}, {"a": {"b": 2}}, {"a": {"b": 2}}),
        ({"a": [1, 2]}, {"a": [3]}, {"a": [3]}),
        ({}, {"x": "y"}, {"x": "y"}),
    ],
)
def test_deep_merge(base: TomlTable, override: TomlTable, expected: TomlTable) -> None:
    assert deep_merge(base, override) == expected


SCALARS = st.one_of(st.integers(), st.text(max_size=5), st.booleans())
VALUES: st.SearchStrategy[TomlValue] = st.recursive(
    SCALARS,
    lambda children: st.dictionaries(st.text(max_size=3), children, max_size=3),
    max_leaves=10,
)
TABLES: st.SearchStrategy[TomlTable] = st.dictionaries(
    st.text(max_size=3), VALUES, max_size=4
)


@given(TABLES, TABLES)
def test_deep_merge_keeps_every_key_and_takes_each_scalar_from_the_override(
    base: TomlTable, override: TomlTable
) -> None:
    merged = deep_merge(base, override)
    scalars_from_override = all(
        merged[key] == value
        for key, value in override.items()
        if not isinstance(value, dict)
    )
    assert (set(merged), scalars_from_override, deep_merge(merged, override)) == (
        set(base) | set(override),
        True,
        merged,
    )


def test_parse_toml_returns_the_table() -> None:
    assert parse_toml('[a]\nb = 1\nc = ["x"]\n', "example.toml") == {
        "a": {"b": 1, "c": ["x"]}
    }


@pytest.mark.parametrize("text", ["[a\n", "a = \n", "a = 1\na = 2\n"])
def test_malformed_toml_raises(text: str) -> None:
    with pytest.raises(ConfigError):
        _ = parse_toml(text, "example.toml")


def test_read_toml_of_a_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        _ = read_toml(tmp_path / "absent.toml")


def test_read_toml_reads_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("key = 'value'\n", encoding="utf-8")
    assert read_toml(path) == {"key": "value"}


def test_packaged_toml_reads_a_package_resource() -> None:
    table = packaged_toml("tests", "defaults.toml")
    assert LoggingSettings.model_validate(table["logging"]) == LoggingSettings(
        level="INFO", max_bytes=1000, backup_count=2
    )


def _validation_error(data: TomlTable) -> ValidationError:
    try:
        _ = Example.model_validate(data)
    except ValidationError as error:
        return error
    raise AssertionError(data)


def test_describe_invalid_writes_one_line_per_error_with_hints() -> None:
    error = _validation_error(
        {
            "section": {"path": "relative", "extra": 1},
            "resources": {"workers": 0, "nice": 20, "io_class": "idle"},
        }
    )
    hints = {"section.count": "set [section] count", "section.path": "unused"}
    assert describe_invalid("config.toml", error, hints).splitlines() == [
        "config.toml: section.path: value error, must be an absolute path",
        "config.toml: section.count: field required (set [section] count)",
        "config.toml: section.extra: extra inputs are not permitted",
        "config.toml: resources.nice: input should be less than or equal to 19",
    ]


def test_describe_invalid_without_hints() -> None:
    error = _validation_error({"section": {"path": "/x"}})
    assert describe_invalid("config.toml", error).splitlines() == [
        "config.toml: section.count: field required",
        "config.toml: resources: field required",
    ]


def test_describe_invalid_omits_the_input_values() -> None:
    error = _validation_error(
        {"section": {"path": "/x", "count": "secret-value-91"}, "resources": {}}
    )
    assert "secret-value-91" not in describe_invalid("config.toml", error)


def test_absolute_path_expands_the_home_directory() -> None:
    section = Section.model_validate({"path": "~/music", "count": 1})
    assert section.path == Path.home() / "music"


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (ResourceSettings, {"workers": -1, "nice": 0, "io_class": "idle"}),
        (ResourceSettings, {"workers": 0, "nice": 0, "io_class": "realtime"}),
        (LoggingSettings, {"level": "TRACE", "max_bytes": 1, "backup_count": 0}),
        (LoggingSettings, {"level": "INFO", "max_bytes": 0, "backup_count": 0}),
        (OutputSettings, {"heartbeat_seconds": 0}),
        (OutputSettings, {"heartbeat_seconds": 1, "unknown": 1}),
    ],
)
def test_settings_reject_values_outside_their_constraints(
    model: type[FrozenModel], data: TomlTable
) -> None:
    with pytest.raises(ValidationError):
        _ = model.model_validate(data)


@pytest.mark.parametrize(
    ("model", "field", "description"),
    [
        (ResourceSettings, "workers", "0 means one per physical core."),
        (
            OutputSettings,
            "heartbeat_seconds",
            (
                "The interval of progress lines when stderr is not a terminal or TERM"
                " is dumb."
            ),
        ),
    ],
)
def test_settings_schema_describes_the_field(
    model: type[FrozenModel], field: str, description: str
) -> None:
    assert model.model_json_schema()["properties"][field]["description"] == description
