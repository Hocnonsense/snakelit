"""Shared workflow config form and raw text editor."""

from __future__ import annotations

from itertools import count
import math
import re
from typing import Any, Callable, Mapping

import streamlit as st
from referencing.exceptions import Unresolvable

from ..utils.ui_components import reorder_items
from ..utils.schema import (
    infer_type,
    is_schema,
    make_key_schema,
    property_schema,
    validate,
)
from ..utils import json, yaml
from .schema import schema_editor


def _looks_like_path(value: str):
    if not value or "://" in value or any(char.isspace() for char in value):
        return False
    return "/" in value or bool(re.search(r"\.[A-Za-z][A-Za-z0-9]*$", value))


def schema_config(
    data: bytes,
    errors: list[str],
    schema: Mapping[str, Any] | None = None,
    header="Configuration Editor",
    *,
    key: str = "config",
    format: str = "yaml",
    edit_file: Callable[[str], None] | None = None,
):
    """Render an editor for a config file and return the new bytes.

    Widgets follow ``schema`` where it describes a key and are inferred from
    the value elsewhere; a raw YAML editor is always offered as the
    alternative.  ``errors`` is filled in place.  Returns ``None`` when the
    text did not change or is not valid, so the caller can skip writing it.

    With ``edit_file``, a string value that looks like a path gets a button
    that calls it with the path string; the host decides whether to create,
    open or ignore the file.  ``format`` is ``"yaml"`` or ``"json"`` and
    selects the serializer (parsing uses the YAML loader for both).
    """
    dump = (yaml if format == "yaml" else json).dump
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        errors.append(str(error))
        return None
    probe: list[str] = []
    config = yaml.load(text, probe)
    if config is None and not probe and not text.strip():
        config = {}

    can_render_form = not probe and isinstance(config, (dict, list, str, int, float))
    # Streamlit numeric inputs must round-trip through a JavaScript number.
    if isinstance(config, int) and abs(config) > 2**53 - 1:
        can_render_form = False
    elif isinstance(config, float) and not math.isfinite(config):
        can_render_form = False

    def render_form(problems: list[str]) -> bytes | None:
        original = dump(config)
        if isinstance(config, dict):
            state = st.session_state.setdefault(f"{key}:form-state", {})
            draft = state.get("object-draft")
            if draft is None or draft[0] != original:
                draft = (original, config)
                state["object-draft"] = draft
            edited = draft[1]
            create_form(
                edited, schema, "", key_prefix=key, edit_file=edit_file, errors=problems
            )
        else:
            # Render an incompatible root as its actual type. Validation can then
            # report the mismatch without the widget silently coercing the value.
            inferred = infer_type(config)
            field_schema = {"type": inferred["type"], **(schema or {})}
            types = _types(field_schema)
            if len(types) != 1 or (
                inferred["type"] not in types
                and not (inferred["type"] == "integer" and types == ["number"])
            ):
                field_schema["type"] = inferred["type"]
            edited = get_input_element(
                "Value",
                config,
                field_schema,
                f"{key}:root",
                form_key=key,
                edit_file=edit_file,
                errors=problems,
            )
        if problems:
            return None
        updated = dump(edited)
        if updated == original or updated == text:
            return None
        return updated.encode("utf-8")

    def validate_config(contents: bytes, schema: Mapping | None):
        problems: list[str] = []
        parsed = yaml.load(contents.decode("utf-8"), problems)
        if not problems:
            problems.extend(validate(parsed, schema))
        return problems

    return schema_editor(
        data,
        errors,
        schema,
        header,
        key=key,
        format=format,
        can_text=True,
        render_form=render_form if can_render_form else None,
        validate=validate_config,
    )


# The form traversal and field controls originate in SRPtn's config_editor.py.
def create_form(
    config: dict,
    schema: Mapping[str, Any] | None,
    parent_key: str = "",
    *,
    key_prefix: str = "config",
    edit_file: Callable[[str], None] | None = None,
    errors: list[str] | None = None,
):
    """Render the config in place, using a separate widget namespace per editor."""
    required_fields = (schema or {}).get("required", [])
    new_tabs: list[tuple[str, str, dict]] = []
    for key, value in config.items():
        unique_element_id = update_key(parent_key, key)
        input_dict = property_schema(schema, key)
        label = f"**{key}**" if key in required_fields else key
        if not isinstance(value, dict):
            config[key] = get_input_element(
                label,
                value,
                input_dict or ({} if isinstance(value, list) else infer_type(value)),
                f"{key_prefix}-{unique_element_id}",
                form_key=key_prefix,
                edit_file=edit_file,
                errors=errors,
            )
        elif input_dict and input_dict.get("type") and not is_schema(input_dict):
            config[key] = _raw(
                value, label, f"{key_prefix}-{unique_element_id}", None, errors
            )
        else:
            new_tabs.append((key, label, value))

    edit_tab, *sections = st.tabs(["✎", *(label for _, label, _ in new_tabs)])
    for tab, (key, _, value) in zip(sections, new_tabs):
        with tab:
            create_form(
                value,
                property_schema(schema, key),
                update_key(parent_key, key),
                key_prefix=key_prefix,
                edit_file=edit_file,
                errors=errors,
            )
    with edit_tab:
        _edit_keys(
            config, schema or {}, f"{key_prefix}:keys:{parent_key}", key_prefix, errors
        )


def _edit_keys(
    config: dict, schema: Mapping, key: str, form_key: str, errors: list[str] | None
) -> bool:
    names = list(config)
    key_schema = make_key_schema(schema)
    state = st.session_state.setdefault(f"{form_key}:form-state", {})
    revision = state.get(f"{key}:revision", 0)
    message = state.pop(f"{key}:error", None)
    if message:
        st.toast(message)
    edited = array_form(
        "Fields",
        names,
        f"{key}:{revision}",
        form_key=form_key,
        schema=key_schema,
        errors=errors,
    )
    # An empty Add row has no field name yet. Other named rows remain editable.
    names_after = [name for name in edited if name != "" or name in config]
    if names_after == names:
        return False

    added = set(names_after).difference(names)
    removed = set(names).difference(names_after)
    problem = None
    if len(set(names_after)) != len(names_after) or any(
        not name.strip() for name in added
    ):
        problem = "Enter a nonempty, unused field name."
    elif removed.intersection(schema.get("required", ())):
        problem = "Required fields must keep their names."
    elif added and removed:
        if removed.intersection(schema.get("properties", {})):
            problem = "Schema-defined fields cannot be renamed."
        elif (
            len(added) != 1
            or len(removed) != 1
            or sum(a != b for a, b in zip(names, names_after)) != 1
        ):
            problem = "Rename one field at a time."

    if not problem:
        try:
            violation = next(validate(names_after, key_schema), None)
            # Let users repair an already-invalid key list one field at a time.
            if violation and not next(validate(names, key_schema), None):
                problem = violation
        except Unresolvable:
            # A propertyNames reference may need the enclosing document's scope.
            # The full config is validated with its original schema before saving.
            pass

    if problem:
        # Reopen the accepted list so a rejected edit cannot affect the next comparison.
        state[f"{key}:revision"] = revision + 1
        state[f"{key}:error"] = problem
        st.rerun()

    if added and removed:
        config[added.pop()] = config.pop(removed.pop())
    else:
        for name in added:
            rule = property_schema(schema, name) or {}
            types = _types(rule)
            if "default" in rule:
                config[name] = rule["default"]
            elif "object" in types or is_schema(rule):
                config[name] = {}
            elif "array" in types:
                config[name] = []
            else:
                config[name] = None
    ordered = {name: config[name] for name in names_after}
    config.clear()
    config.update(ordered)

    st.rerun()


def get_input_element(
    caption: str,
    value,
    input_dict: Mapping[str, Any],
    key: str,
    *,
    form_key: str | None = None,
    edit_file: Callable[[str], None] | None,
    errors: list[str] | None = None,
):
    """Render a field and return its value to the caller's config."""
    help_text = input_dict.get("description")
    types = _types(input_dict)

    if isinstance(value, list):
        return array_form(
            caption,
            value,
            key,
            schema=input_dict,
            form_key=form_key,
            help_text=help_text,
            edit_file=edit_file,
            errors=errors,
        )

    if isinstance(input_dict.get("enum"), list):
        options = list(input_dict["enum"])
        if value not in options:
            options = [value, *options]
        return st.selectbox(
            caption,
            options,
            index=options.index(value),
            key=key,
            help=help_text,
        )

    if isinstance(value, Mapping):
        return _raw(value, caption, key, help_text, errors)

    if "boolean" in types or (not types and isinstance(value, bool)):
        return st.checkbox(caption, value=bool(value), key=key, help=help_text)

    if "integer" in types or "number" in types:
        return _number(value, types, caption, key, help_text)

    if not types and isinstance(value, (int, float)):
        return _number(value, ["number"], caption, key, help_text)

    if "string" in types or not types or value is None:
        return _text(
            value,
            caption,
            key,
            help_text,
            nullable="null" in types,
            edit_file=edit_file,
        )

    return _raw(value, caption, key, help_text, errors)


def handle_string_input(
    label: str,
    value: str,
    key: str,
    *,
    help_text: str | None = None,
):
    """Handle input for string types."""
    return st.text_input(label=label, value=value, key=key, help=help_text)


def _text(
    value,
    caption: str,
    key: str,
    help_text: str | None,
    *,
    nullable: bool,
    edit_file: Callable[[str], None] | None = None,
):
    text = "" if value is None else str(value)
    if edit_file is None or not _looks_like_path(text):
        edited = handle_string_input(caption, text, key, help_text=help_text)
    else:
        field, action = st.columns([5, 1], vertical_alignment="bottom")
        with field:
            edited = handle_string_input(caption, text, key, help_text=help_text)
        action.button(
            "Edit",
            key=f"{key}-file",
            help=f"Treat `{text}` as a file, and open to edit it",
            on_click=edit_file,
            args=(edited or text,),
        )
    if nullable and not edited.strip():
        return None
    return edited


def _number(value, types: list[str], caption: str, key: str, help_text: str | None):
    # Scientific-notation floats are strings by convention and must stay so.
    if isinstance(value, str) or value is None or not types:
        text = "" if value is None else str(value)
        edited = handle_string_input(caption, text, key, help_text=help_text)
        return _parse_number(edited)

    integer = "integer" in types
    number = int(value) if integer else float(value)
    edited = st.number_input(
        caption,
        value=number,
        step=1 if integer else 0.1,
        key=key,
        help=help_text,
        format="%d" if integer else None,
    )
    if edited == value:
        # preserve the original object: an int must not become 2.0 just because
        # the schema allows any number
        return value
    if not integer and isinstance(value, int) and float(edited).is_integer():
        return int(edited)
    return edited


def _parse_number(text: str):
    stripped = text.strip()
    if not stripped:
        return None
    if yaml.SCIENTIFIC_FLOAT.match(stripped):
        return stripped
    try:
        return int(stripped)
    except ValueError:
        pass
    try:
        return float(stripped)
    except ValueError:
        return stripped


def array_form(
    label: str,
    value,
    key: str,
    *,
    form_key: str | None = None,
    schema: Mapping[str, Any] | None = None,
    help_text: str | None = None,
    edit_file: Callable[[str], None] | None = None,
    errors: list[str] | None = None,
):
    """Edit, add, remove and reorder individual array items."""
    if not isinstance(value, list):
        value = [value]
    items = (schema or {}).get("items")
    item_schema = items if isinstance(items, Mapping) else {}
    if form_key is None:
        form_key = key
    state = st.session_state.setdefault(f"{form_key}:form-state", {})
    state_key = f"{key}:rows"
    ids = state.setdefault(f"{key}:ids", count())
    draft = state.get(state_key)
    original = yaml.dump(value)
    if draft is None or original not in draft[0]:
        rows = [(next(ids), item) for item in value]
    else:
        rows = draft[1]

    def add_row():
        row_id = next(ids)
        types = _types(item_schema)
        seed = item_schema.get("default")
        if seed is None:
            seed = [] if "array" in types else {} if "object" in types else None
        rows.append((row_id, seed))

    st.markdown(label, help=help_text)
    result = []
    for index, (row_id, item) in enumerate(rows):
        widget_key = f"{key}:row:{row_id}"
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.button(
                "×",
                key=f"{key}:row:{index}:delete",
                help=f"Delete item {index + 1}",
                on_click=rows.pop,  # type: ignore
                args=(index,),
            )
            with st.container():
                edited = get_input_element(
                    f"{label} · {index + 1}",
                    item,
                    item_schema or ({} if isinstance(item, list) else infer_type(item)),
                    widget_key,
                    form_key=form_key,
                    edit_file=edit_file,
                    errors=errors,
                )
        result.append(edited)

    state[state_key] = ((original, yaml.dump(result)), rows)
    with st.container(horizontal=True, gap="small"):
        st.button(
            "Add",
            key=f"{key}:add",
            on_click=add_row,
        )
        with st.popover("Reorder", disabled=len(result) < 2):
            if len(result) >= 2:
                names = [str(item) for item in result]
                if len(set(names)) != len(names):
                    names = [f"{i}. {name}" for i, name in enumerate(names, 1)]
                labels = {name: i for i, name in enumerate(names)}
                order = reorder_items(key, list(labels), noun="item")
                if sorted(order) == sorted(labels) and list(order) != list(labels):
                    reordered = [rows[labels[name]] for name in order]
                    if [result[labels[name]] for name in order] != result:
                        rows[:] = reordered
                        st.rerun()
    return result


def _field_error(message: str, errors: list[str] | None):
    if errors is None:
        st.error(message)
    else:
        errors.append(message)


def _raw(
    value, caption: str, key: str, help_text: str | None, errors: list[str] | None
):
    edited = st.text_area(
        f"{caption} (YAML)",
        value=yaml.dump(value),
        key=key,
        help=help_text,
        height=160,
    )
    problems = []
    parsed = yaml.load(edited, problems)
    if problems:
        _field_error(f"{caption}: {problems[0]}", errors)
        return value
    return parsed


def _types(schema: Mapping[str, Any]) -> list[str]:
    declared = schema.get("type")
    if isinstance(declared, str):
        return [declared]
    return list(declared or ())


def update_key(parent_key: str, new_key: str):
    """Append a new key to an existing parent key, forming a dot-separated string.

    :param parent_key: The existing key string.
    :param new_key: The new key to append.
    :return: The concatenated key string.
    """
    return f"{parent_key}.{new_key}" if parent_key != "" else new_key
