"""JSON-schema helpers shared by the configuration and table editors.

Validation uses ``jsonschema`` with one adjustment: the project YAML loader
keeps scientific-notation floats as strings, so the ``number`` type also
accepts strings like ``1e-5``.  Schema inference and the small property
editing helpers are pure: they return new mappings and never mutate their
input.
"""

from __future__ import annotations

import copy
import re
from functools import cache
from typing import Any, Mapping, overload

import jsonschema.exceptions
import jsonschema.validators
from jsonschema.protocols import Validator

from .yaml import SCIENTIFIC_FLOAT

_EMPTY = ("", None)


_PROPERTY_RULES = ("properties", "patternProperties", "additionalProperties")


def _named_property(schema: Mapping, name: str) -> tuple[str, str] | None:
    if name in schema.get("properties", {}):
        return "properties", name
    for pattern in schema.get("patternProperties", {}):
        if re.search(pattern, name):
            return "patternProperties", pattern
    return None


def is_schema(schema: Mapping[str, Any] | None) -> bool:
    """Whether the schema explicitly allows objects or describes their fields."""
    if not isinstance(schema, Mapping):
        return False
    types = schema.get("type")
    if types is None:
        return (
            any(keyword in schema for keyword in _PROPERTY_RULES)
            or "required" in schema
        )
    return types == "object" if isinstance(types, str) else "object" in types


def property_schema(
    schema: Mapping[str, Any] | None, name: str
) -> Mapping[str, Any] | None:
    """Find an editing schema for a named, pattern-matched or additional field."""
    if schema is None or not is_schema(schema):
        return None
    rule = _named_property(schema, name)
    subschema = schema[rule[0]][rule[1]] if rule else schema.get("additionalProperties")
    return subschema if isinstance(subschema, Mapping) else None


def make_key_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Project this object's name and cardinality rules onto its ordered keys."""
    names = list(schema.get("properties", {}))
    patterns = list(schema.get("patternProperties", {}))
    items: dict[str, Any] = {"type": "string", "default": ""}
    constraints = []
    name_rule = schema.get("propertyNames", True)
    if name_rule is not True:
        constraints.append(name_rule)
    if schema.get("additionalProperties") is False:
        if patterns:
            allowed = [{"pattern": pattern} for pattern in patterns]
            if names:
                allowed.append({"enum": names})
            constraints.append({"anyOf": allowed})
        elif names:
            items["enum"] = names
        else:
            constraints.append(False)
    elif names:
        items["examples"] = names

    if constraints:
        items["allOf"] = constraints
    if isinstance(name_rule, Mapping) and "enum" in name_rule:
        # Offer the finite list of valid choices in the form.
        choices = [
            name
            for name in name_rule["enum"]
            if isinstance(name, str)
            and (
                schema.get("additionalProperties") is not False
                or name in names
                or any(re.search(p, name) for p in patterns)
            )
        ]
        if choices:
            items["enum"] = choices

    result = {"type": "array", "items": items, "uniqueItems": True}
    if schema.get("required"):
        result["allOf"] = [{"contains": {"const": name}} for name in schema["required"]]
    for source, target in (
        ("minProperties", "minItems"),
        ("maxProperties", "maxItems"),
    ):
        if source in schema:
            result[target] = schema[source]
    return result


@overload
def sanitize_schema(value: Mapping) -> dict: ...
@overload
def sanitize_schema(value: list) -> list: ...
@overload
def sanitize_schema(value: None) -> None: ...
def sanitize_schema(value):
    """Drop the non-standard ``"missing"`` type so jsonschema accepts it.

    Some producers (including SRPtn's schema inference) use ``"missing"`` for
    values with no known type.  The type carries no validation meaning, so an
    empty schema is the correct translation.
    """
    if isinstance(value, dict):
        result = {key: sanitize_schema(item) for key, item in value.items()}
        if result.get("type") == "missing":
            result.pop("type")
        return result
    if isinstance(value, list):
        return [sanitize_schema(item) for item in value]
    return value


@cache
def _extended_validator(base: type[Validator]):
    """Extend ``base`` so scientific-notation strings count as numbers."""

    def is_number(type_checker, value):
        if isinstance(value, str):
            return bool(SCIENTIFIC_FLOAT.match(value))
        return not isinstance(value, bool) and isinstance(value, (int, float))

    return jsonschema.validators.extend(
        base, type_checker=base.TYPE_CHECKER.redefine("number", is_number)
    )


def _first_present(values):
    """Index of the first value that is not ``None``, ``NaN`` or blank."""
    for index, value in enumerate(values):
        if value is None:
            continue
        if isinstance(value, float) and value != value:
            continue
        if value == "":
            continue
        return index
    return None


def infer_type(value):
    """Infer a JSON schema type for a single config or table value."""
    if isinstance(value, Mapping):
        return {"type": "object"}
    if not isinstance(value, (str, bytes)) and hasattr(value, "to_list"):
        value = value.to_list()
    if isinstance(value, (list, tuple)):
        schema: dict[str, Any] = {"type": "array"}
        index = _first_present(value)
        if index is not None:
            schema["items"] = infer_type(value[index])
        return schema
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    return {"type": "null"}


def infer_schema(config: Mapping):
    """Infer a JSON schema from a configuration mapping."""
    schema = {"type": "object", "properties": {}}
    for key, value in config.items():
        schema["properties"][key] = (
            infer_schema(value) if isinstance(value, Mapping) else infer_type(value)
        )
    return schema


def update_schema(schema: Mapping, config: Mapping) -> dict:
    """Return ``schema`` extended with properties inferred from ``config``.

    Existing properties keep their schema; missing leaves are inferred.  For
    ``patternProperties``, a key is only described by a matching pattern; an
    unmatched key is left alone instead of becoming a new pattern.
    """
    updated = copy.deepcopy(dict(schema))
    if not is_schema(schema):
        raise ValueError("Expected an object schema")
    for name, value in config.items():
        rule = _named_property(updated, name)
        if rule is None:
            # Keep wildcard rules (including additionalProperties: false) intact.
            if "additionalProperties" in updated or (
                "patternProperties" in updated and "properties" not in updated
            ):
                continue
            updated.setdefault("properties", {})[name] = (
                infer_schema(value) if isinstance(value, Mapping) else infer_type(value)
            )
        elif isinstance(value, Mapping):
            keyword, field = rule
            subschema = updated[keyword][field]
            if is_schema(subschema):
                updated[keyword][field] = update_schema(subschema, value)
    return updated


def validate(config, schema: Mapping[str, Any] | None):
    """Yield every problem found in ``config``."""
    yield from validation_errors(config, schema)
    yield from empty_required_errors(config, schema)


def validation_errors(config, schema: Mapping[str, Any] | None):
    """Yield jsonschema violations of ``config`` as ``path: message`` strings."""
    if not schema:
        return
    clean = sanitize_schema(schema)
    base = jsonschema.validators.validator_for(clean)
    validator = _extended_validator(base)(clean)
    problems = sorted(
        validator.iter_errors(config),
        key=lambda error: tuple(str(part) for part in error.path),
    )
    for error in problems:
        location = "/".join(str(part) for part in error.absolute_path) or "<root>"
        yield f"{location}: {error.message}"


def schema_errors(schema: Mapping[str, Any] | None):
    """Return meta-schema violations of ``schema`` as strings, ``[]`` if valid.

    A malformed schema (for example a ``required`` list placed inside
    ``properties``) makes jsonschema silently ignore that branch, so nested
    content goes unvalidated; checking the schema itself surfaces the mistake.
    """
    if not schema:
        return []
    clean = sanitize_schema(schema)
    validator = jsonschema.validators.validator_for(clean)
    try:
        validator.check_schema(clean)
    except jsonschema.exceptions.SchemaError as error:
        return [error.message]
    return []


def empty_required_errors(config, schema: Mapping[str, Any] | None):
    """Yield required keys that are present but empty.

    JSON Schema's ``required`` keyword only checks presence, so a blank text
    field passes.  A missing key is already reported by
    :func:`validation_errors`; this only covers the present-but-empty case.
    """
    if not schema or not is_schema(schema):
        return
    if not isinstance(config, Mapping):
        return
    for name in schema.get("required") or ():
        if name in config and config[name] in _EMPTY:
            yield f"{name}: required value is empty"
