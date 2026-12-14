"""Row-schema coercion and validation for Polars tables."""

import sys
from pathlib import Path

import polars as pl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from snakelit.editor.table_schema import (  # noqa: E402
    coerce_frame,
    field_dtypes,
    schema_columns,
    table_errors,
)

SCHEMA = {
    "type": "object",
    "required": ["sample"],
    "properties": {
        "sample": {"type": "string"},
        "count": {"type": "integer"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
}


_NO_ARRAY_SCHEMA = {
    "type": "object",
    "properties": {"sample": {"type": "string"}},
}


def test_schema_columns_lists_properties():
    assert schema_columns(SCHEMA) == ["sample", "count", "tags"]
    assert schema_columns(None) == []


def test_field_dtypes_maps_declared_types():
    frame = pl.DataFrame(
        {"sample": ["a"], "count": ["1"], "tags": ["[]"], "other": ["x"]}
    )

    assert dict(field_dtypes(frame.columns, SCHEMA)) == {
        "sample": pl.Utf8,
        "count": pl.Int64,
        "tags": pl.List(pl.String),
        "other": None,
    }


def test_coerce_frame_casts_columns():
    frame = pl.DataFrame({"sample": ["a"], "count": ["1"]})

    coerced, changed = coerce_frame(frame, SCHEMA)

    assert changed
    assert coerced.schema["count"] == pl.Int64


def test_coerce_frame_gives_empty_columns_the_declared_dtype():
    frame = pl.DataFrame({"sample": [None], "count": [None], "tags": [None]})

    coerced, changed = coerce_frame(frame, SCHEMA)

    assert changed
    assert coerced.schema == {
        "sample": pl.String,
        "count": pl.Int64,
        "tags": pl.List(pl.String),
    }


def test_coerce_frame_decodes_json_arrays():
    frame = pl.DataFrame({"sample": ["a"], "tags": ['["x", "y"]']})

    coerced, changed = coerce_frame(frame, SCHEMA)

    assert changed
    assert coerced["tags"].to_list() == [["x", "y"]]


@pytest.mark.parametrize(
    ("types", "values", "dtype", "expected"),
    [
        (["null", "integer"], ["17", None], pl.Int64, [17, None]),
        (["number", "null"], ["2.5", None], pl.Float64, [2.5, None]),
        (["boolean", "null"], ["false", None], pl.Boolean, [False, None]),
        (["string", "null"], ["007", None], pl.String, ["007", None]),
        (["integer", "string"], ["007", "unknown"], pl.String, ["007", "unknown"]),
    ],
)
def test_primitive_unions(types, values, dtype, expected):
    schema = {"properties": {"value": {"type": types.copy()}}}
    frame, _ = coerce_frame(pl.DataFrame({"value": values}), schema)
    assert frame.schema["value"] == dtype
    assert frame["value"].to_list() == expected
    assert not table_errors(frame, schema)


@pytest.mark.parametrize(
    ("items", "encoded", "inner", "expected"),
    [
        ("string", '["001"]', pl.String, ["001"]),
        (["integer", "null"], "[1,null]", pl.Int64, [1, None]),
        ("number", "[1,2.25]", pl.Float64, [1.0, 2.25]),
        ("boolean", "[true,false]", pl.Boolean, [True, False]),
    ],
)
def test_nullable_arrays_use_the_item_dtype(items, encoded, inner, expected):
    schema = {
        "properties": {"x": {"type": ["array", "null"], "items": {"type": items}}}
    }
    for values in ([encoded, "[]", None], [[], None]):
        frame, _ = coerce_frame(pl.DataFrame({"x": values}), schema)
        assert frame.schema["x"] == pl.List(inner)
        assert frame["x"].to_list() == (
            [expected, [], None] if len(values) == 3 else [[], None]
        )
        assert not table_errors(frame, schema)


@pytest.mark.parametrize("value", ["[1.5]", "[true]", '["bad"]'])
def test_invalid_integer_array_is_preserved_for_validation(value):
    schema = {"properties": {"x": {"type": "array", "items": {"type": "integer"}}}}
    frame, changed = coerce_frame(pl.DataFrame({"x": [value]}), schema)
    assert not changed
    assert frame["x"].to_list() == [value]
    assert table_errors(frame, schema)


def test_blank_array_cells_are_absent_for_required_validation():
    frame = pl.DataFrame({"tags": ["", None, "[]", '[""]']})
    issues = []
    converted, _ = coerce_frame(frame, SCHEMA, issues)
    assert not issues
    assert converted["tags"].to_list() == [None, None, [], [""]]
    properties = {"tags": SCHEMA["properties"]["tags"]}
    assert not table_errors(converted, {"properties": properties})
    missing = table_errors(converted, {"properties": properties, "required": ["tags"]})
    assert [message.partition(":")[0] for message in missing] == ["row 0", "row 1"]


def test_only_declared_array_strings_are_decoded_as_json():
    schema = {
        "properties": {
            "nums": {"type": "array", "items": {"type": "number"}},
            "literal": {"type": "string"},
            "either": {"type": ["array", "string"]},
            "lists": {"type": "array", "items": {"type": "string"}},
        }
    }
    values = {
        "nums": ["[1e-06]"],
        "literal": ["[1,2]"],
        "either": ["[x, y]"],
        "unknown": ["[]"],
        "lists": [["[1]", "001"]],
    }
    errors = []
    converted, _ = coerce_frame(pl.DataFrame(values), schema, errors)
    assert not errors
    assert converted.to_dict(as_series=False) == {**values, "nums": [[1e-6]]}


def test_bad_array_cells_keep_the_column_and_report_only_their_rows():
    schema = {"properties": {"x": {"type": "array", "items": {"type": "integer"}}}}
    frame = pl.DataFrame(
        {"x": ["[1]", "[2,", "[3]", "[yes, 001]", "[true]", "[1.5]", "5"]}
    )
    errors = []
    result, changed = coerce_frame(frame, schema, errors)
    assert not changed and result.equals(frame)
    assert [error.partition(":")[0] for error in errors] == [
        f"row {row}, column 'x'" for row in (1, 3, 4, 5, 6)
    ]


def test_coerce_frame_reports_multiple_values():
    frame = pl.DataFrame(
        {"sample": ["a"], "tags": pl.Series([["x", "y"]], dtype=pl.List(pl.String))}
    )
    errors: list[str] = []

    coerced, _ = coerce_frame(frame, _NO_ARRAY_SCHEMA, errors)

    assert coerced["tags"].to_list() == ["x"]
    assert any("multiple values" in message for message in errors)


def test_coerce_frame_raises_without_an_error_list():
    frame = pl.DataFrame(
        {"sample": ["a"], "tags": pl.Series([["x", "y"]], dtype=pl.List(pl.String))}
    )

    with pytest.raises(ValueError, match="multiple values"):
        coerce_frame(frame, _NO_ARRAY_SCHEMA)


def test_table_errors_reports_rows_and_required_fields():
    frame = pl.DataFrame({"sample": [""], "count": ["one"]})

    errors = table_errors(frame, SCHEMA)

    assert any("sample" in message for message in errors)


def test_valid_table_has_no_errors():
    frame = pl.DataFrame({"sample": ["a"], "count": [1]})

    assert table_errors(frame, SCHEMA) == []
