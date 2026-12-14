"""Serialize workflow configuration as JSON."""

import json


def load(text: str, errors: list[str] | None = None):
    """Deserialize JSON text to a Python object.

    Normally use yaml.load to load json.
    This funtion is only used to load JSON arrays in table columns, which are not valid YAML.
    """

    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        if errors is None:
            raise ValueError(f"Invalid JSON: {error.msg}") from error
        errors.append(str(error))


def dump(data):
    """Serialize ``data`` as indented JSON with a trailing newline."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
