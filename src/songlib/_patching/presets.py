"""Surgical preset patching for ``.vstpreset``, PreSonus JSON, and XML presets (L3)."""

from __future__ import annotations

import json
from typing import Any

from .._core.models import SongCorruptFileError, SongNotFoundError
from .._core.vstpreset import parse_vstpreset
from .._core.xml_codec import extract_xml_attr, find_all_balanced_blocks, set_xml_attr
from .document import SongBuffer


def replace_vstpreset_chunk(
    buf: SongBuffer,
    entry_name: str,
    *,
    chunk_id: str,
    new_data: bytes,
) -> None:
    """Replace or append a named chunk inside a ``.vstpreset`` archive entry."""
    preset = parse_vstpreset(buf.read_bytes(entry_name))
    updated = preset.with_chunk(chunk_id, new_data)
    buf.write_bytes(entry_name, updated.raw_bytes)


def patch_json_preset_param(
    buf: SongBuffer,
    entry_name: str,
    *,
    param_path: str,
    value: Any,
) -> None:
    """Update a dot-separated parameter path inside a PreSonus JSON preset."""
    raw_text = buf.read_text(entry_name)
    try:
        doc = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SongCorruptFileError(f"Preset {entry_name} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise SongCorruptFileError(f"Expected JSON object in {entry_name}")

    root = doc.get("parameters") if isinstance(doc.get("parameters"), dict) else doc
    parts = [p for p in param_path.split(".") if p]
    if not parts:
        raise SongNotFoundError("Empty parameter path")
    cursor: Any = root
    for key in parts[:-1]:
        if not isinstance(cursor, dict) or key not in cursor:
            raise SongNotFoundError(f"Parameter path {param_path!r} not found in {entry_name}")
        cursor = cursor[key]
    leaf = parts[-1]
    if not isinstance(cursor, dict) or leaf not in cursor:
        raise SongNotFoundError(f"Parameter {leaf!r} not found in {entry_name}")
    if isinstance(cursor[leaf], dict) and "value" in cursor[leaf]:
        cursor[leaf]["value"] = value
    else:
        cursor[leaf] = value
    buf.write_text(entry_name, json.dumps(doc, indent=2) + "\n")


def patch_xml_preset_attr(
    buf: SongBuffer,
    entry_name: str,
    *,
    attr_name: str,
    value: str,
    xid: str = "ParameterData",
) -> None:
    """Surgically update an attribute on ``<Attributes x:id="...">`` in a PreSonus XML preset."""
    xml_text = buf.read_text(entry_name)
    for start, _end, open_tag in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(open_tag, "x:id") == xid:
            new_open = set_xml_attr(open_tag, attr_name, value)
            buf.write_text(entry_name, xml_text[:start] + new_open + xml_text[start + len(open_tag) :])
            return
    raise SongNotFoundError(f"No <Attributes x:id={xid!r}> found in {entry_name}")
