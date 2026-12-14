"""Row-schema coercion and validation for Polars tables.

A table's row schema is a JSON schema of one record: coercion casts columns to
their declared dtypes and decodes array cells, validation checks each row.
Nothing here touches the filesystem.
"""

from __future__ import annotations

import json
from typing import Iterable, Mapping

import polars as pl

from ..utils.schema import validate

_PRIMITIVE_DTYPES: dict[str, type[pl.DataType]] = {
    "string": pl.Utf8,
    "integer": pl.Int64,
    "number": pl.Float64,
    "boolean": pl.Boolean,
}


def validate_values(row: Mapping):
    """Drop empty/null cells from a row, as Snakemake does before validation.

    Snakemake's ``validate`` excludes NULL values from each record, so an empty
    cell means "absent" (governed by the schema's ``required`` list) rather than
    a value that must match the declared type.
    """
    return {
        key: value for key, value in row.items() if value is not None and value != ""
    }


def table_errors(table: pl.DataFrame | None, schema: Mapping | None):
    """Validate every row of ``table`` against the row ``schema``."""
    errors: list[str] = []
    if not schema or table is None:
        return errors
    for index, row in enumerate(table.iter_rows(named=True)):
        for message in validate(validate_values(row), schema):
            errors.append(f"row {index}: {message}")
    return errors


def schema_columns(schema) -> list[str]:
    """The declared column names of a table row schema."""
    properties = schema.get("properties") if isinstance(schema, dict) else None
    return list(properties) if isinstance(properties, dict) else []


def field_dtypes(fields: Iterable[str], schema: Mapping):
    """Yield ``(field, dtype)`` for every field in ``fields``.

    Nullable fields use the non-null dtype. Keep a union without a single
    target dtype for validation against the original schema.
    """
    properties = schema.get("properties") if isinstance(schema, dict) else None
    properties = properties if isinstance(properties, dict) else {}
    for name in fields:
        sub = properties.get(name)
        yield name, _declared_dtype(sub)


def _declared_dtype(schema):
    if not isinstance(schema, Mapping):
        return None
    declared = schema.get("type")
    types = set(declared) if isinstance(declared, list) else {declared}
    types.discard("null")
    if "array" in types:
        return pl.List(_declared_dtype(schema.get("items")) or pl.String)
    if types == {"integer", "number"}:
        return pl.Float64
    if len(types) == 1:
        (type_,) = types
        if type_ in _PRIMITIVE_DTYPES:
            return _PRIMITIVE_DTYPES[type_]


def _invalid_json_constant(token):
    raise ValueError(f"{token} is not valid JSON")


def _array_column(series: pl.Series, dtype: pl.List, errors: list[str] | None):
    is_text = series.dtype == pl.String
    if not is_text and not isinstance(series.dtype, pl.List):
        return series

    def convert(values):
        cells = [
            json.loads(value, parse_constant=_invalid_json_constant)
            if is_text and value is not None
            else value
            for value in values
        ]
        if any(cell is not None and not isinstance(cell, list) for cell in cells):
            raise ValueError("expected a JSON array")
        # Polars accepts booleans as integers even in a strictly typed Series.
        if dtype.inner.is_numeric() and any(
            isinstance(item, bool) for cell in cells if cell for item in cell
        ):
            raise ValueError("expected numeric array elements, got a boolean")
        return pl.Series(series.name, cells, dtype=dtype)

    cells = series.to_list()
    failures = (TypeError, ValueError, OverflowError, pl.exceptions.PolarsError)
    try:
        return convert(cells)
    except failures:
        # Locate bad cells only when bulk conversion fails. Keep the whole
        # input column available to the editor until the errors are corrected.
        if errors is not None:
            for row, cell in enumerate(cells):
                try:
                    convert([cell])
                except failures as error:
                    errors.append(f"row {row}, column {series.name!r}: {error}")
        return series


def coerce_frame(
    frame: pl.DataFrame,
    schema: Mapping,
    errors: list[str] | None = None,
):
    """Make ``frame`` match ``schema``.

    A ``List(String)`` column the schema does not declare ``array`` holds at most
    one value per row: several are an issue, one becomes the value, none becomes
    null.  Declared ``array`` columns are kept as lists (a stored JSON string is
    decoded).  Declared primitive columns are cast to their types.  A value that
    cannot be converted is left unchanged so validation can report it.  Returns
    ``(frame, changed)``.
    """
    changed = False
    for column, dtype in field_dtypes(frame.columns, schema):
        current = frame.schema[column]
        if current == pl.List(pl.String) and not isinstance(dtype, pl.List):
            # A pivot list the schema does not declare ``array``: at most one
            # value per row (several are an issue).
            lengths = frame[column].list.len().to_list()
            failing = [i for i, n in enumerate(lengths) if (n or 0) > 1]
            if failing:
                rows = ", ".join(str(i) for i in failing)
                message = f"column '{column}' has multiple values in row(s) {rows}"
                if errors is None:
                    raise ValueError(message)
                errors.append(message)
            frame = frame.with_columns(pl.col(column).list.first().alias(column))
            current = frame.schema[column]
            changed = True
        if dtype is None or current == dtype:
            continue
        if current == pl.Null:
            # An empty/all-null column has no values to infer from; give it
            # the declared dtype instead of leaving it as Null.
            frame = frame.with_columns(pl.col(column).cast(dtype))
            changed = True
            continue
        if isinstance(dtype, pl.List):
            # A string is already a valid representation for an array/string union.
            types = schema["properties"][column]["type"]
            if current == pl.String and isinstance(types, list) and "string" in types:
                continue
            converted = _array_column(frame[column], dtype, errors)
            if converted.dtype == dtype:
                frame = frame.with_columns(converted)
                changed = True
            continue
        if current == pl.Utf8 and dtype != pl.Utf8:
            frame = frame.with_columns(pl.col(column).replace("", None))
        try:
            expr = pl.col(column)
            if current == pl.String and dtype == pl.Boolean:
                expr = expr.str.to_lowercase().replace_strict(
                    {"true": True, "false": False, None: None}, return_dtype=pl.Boolean
                )
            else:
                expr = expr.cast(dtype)
            frame = frame.with_columns(expr)
        except Exception:  # noqa: BLE001 - unparseable values stay as-is
            continue
        changed = True
    return frame, changed


def nullify(example: Mapping):
    """Canonicalize a columnar example: empty strings become ``None`` (absent).

    A table cell cannot distinguish ``""`` from missing, so the model keeps a
    single empty representation (``None``); this keeps the sidecar free of a
    mix of ``null`` and ``''``.
    """
    return {
        column: [None if value == "" else value for value in values]
        for column, values in example.items()
    }


def _json_type(dtype: pl.DataType):
    if dtype.is_integer():
        return "integer"
    if dtype.is_float():
        return "number"
    if dtype == pl.Boolean:
        return "boolean"
    return "string"


def infer_table_schema(table: pl.DataFrame):
    """Infer a row schema (an object of typed properties) from a table."""
    return {
        "type": "object",
        "properties": {
            column: _column_schema(table.schema[column]) for column in table.columns
        },
    }


def _column_schema(dtype: pl.DataType):
    if dtype.is_nested():
        return {"type": "array", "items": {"type": "string"}}
    return {"type": _json_type(dtype)}
