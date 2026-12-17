"""Surgical preset patching for ``.vstpreset``, ``.clappreset``, JSON, and XML presets (L3)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from .._core.archive import normalize_zip_member_name
from .._core.clappreset import CLAPPRESET_MAGIC, parse_clappreset
from .._core.models import SongCorruptFileError, SongNotFoundError, SongValidationError
from .._core.units import sanitize_preset_segment
from .._core.vstpreset import VSTPRESET_MAGIC, parse_vstpreset
from .._core.xml_codec import (
    expand_self_closing_block,
    extract_xml_attr,
    find_all_balanced_blocks,
    iter_direct_child_blocks,
    replace_spans,
    set_xml_attr,
    xml_escape_attr,
)
from .document import SongBuffer
from .mixer import resolve_channel_targets

_AUDIOMIXER_ENTRY = "Devices/audiomixer.xml"
_FX_NUM_RE = re.compile(r"^FX(\d+)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _MatchedInsertSlot:
    abs_start: int
    abs_end: int
    slot_block: str
    slot_open: str
    channel_label: str
    slot_name: str
    post_fader: bool
    existing_path: str | None
    plugin_name: str
    ghost_type: str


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


def set_vstpreset_state(
    buf: SongBuffer,
    entry_name: str,
    *,
    audio_component: bytes,
    edit_controller: bytes | None = None,
) -> None:
    """Replace ``Comp`` (and optionally ``Cont``) state chunks inside an existing ``.vstpreset``."""
    preset = parse_vstpreset(buf.read_bytes(entry_name))
    updated = preset.with_chunk("Comp", audio_component)
    if edit_controller is not None:
        updated = updated.with_chunk("Cont", edit_controller)
    buf.write_bytes(entry_name, updated.raw_bytes)


def replace_clappreset_state(
    buf: SongBuffer,
    entry_name: str,
    *,
    state_bytes: bytes,
) -> None:
    """Replace the raw CLAP plugin state payload inside an existing ``.clappreset`` entry."""
    preset = parse_clappreset(buf.read_bytes(entry_name))
    updated = preset.with_state(state_bytes)
    buf.write_bytes(entry_name, updated.raw_bytes)


def _find_insert_slot_span(
    ch_block: str,
    ch_open: str,
    container_xid: str,
    want_slot: str,
) -> tuple[int, int, str] | None:
    if not want_slot:
        return None
    for c_start, c_end, _ctag, c_open in iter_direct_child_blocks(ch_block, ch_open, "Attributes"):
        if extract_xml_attr(c_open, "x:id") != container_xid:
            continue
        sub = ch_block[c_start:c_end]
        for s_start, s_end, _stag, s_open in iter_direct_child_blocks(sub, c_open, "Attributes"):
            slot_attr = extract_xml_attr(s_open, "name")
            if slot_attr and slot_attr.upper() == want_slot:
                return c_start + s_start, c_start + s_end, s_open
    return None


def _extract_slot_meta(slot_block: str, slot_open: str) -> tuple[str | None, str, str]:
    """Return ``(existing_preset_path, plugin_name, ghost_preset_type)`` from an insert slot block."""
    existing_path: str | None = None
    plugin_name = ""
    ghost_type = ""
    for cs, ce, ctag, c_open in iter_direct_child_blocks(slot_block, slot_open):
        xid = extract_xml_attr(c_open, "x:id")
        if ctag == "String" and xid == "presetPath":
            existing_path = extract_xml_attr(c_open, "text")
        elif ctag == "Attributes" and xid == "deviceData":
            plugin_name = extract_xml_attr(c_open, "name") or plugin_name
        elif ctag == "Attributes" and xid == "ghostData":
            ghost_type = extract_xml_attr(c_open, "presetType") or ghost_type
            if not plugin_name:
                sub = slot_block[cs:ce]
                for _is, _ie, _itag, i_open in iter_direct_child_blocks(sub, c_open, "Attributes"):
                    if extract_xml_attr(i_open, "x:id") == "classInfo":
                        plugin_name = extract_xml_attr(i_open, "name") or plugin_name
    return existing_path, plugin_name or "Insert", ghost_type


def _normalize_existing_preset_path(buf: SongBuffer, raw_path: str) -> str:
    norm = raw_path.strip().replace("\\", "/").lstrip("/")
    if not buf.has_entry(norm) and not norm.startswith("Presets/") and buf.has_entry(f"Presets/{norm}"):
        norm = f"Presets/{norm}"
    return normalize_zip_member_name(norm)


def _validate_preset_blob(payload: bytes, entry_path: str) -> None:
    low = entry_path.lower()
    if payload[:4] == CLAPPRESET_MAGIC or low.endswith(".clappreset"):
        parse_clappreset(payload)
    if payload[:4] == VSTPRESET_MAGIC or low.endswith(".vstpreset"):
        parse_vstpreset(payload)


def _resolve_target_preset_path(
    target: _MatchedInsertSlot,
    preset_bytes: bytes,
    explicit_path: str | None,
    taken_lc: set[str],
) -> str:
    if explicit_path is not None:
        return normalize_zip_member_name(explicit_path)
    if target.existing_path is not None:
        return target.existing_path

    if preset_bytes[:4] == CLAPPRESET_MAGIC:
        ext = "clappreset"
    elif preset_bytes[:4] == VSTPRESET_MAGIC:
        ext = "vstpreset"
    else:
        ext = sanitize_preset_segment(target.ghost_type or "fxpreset", fallback="fxpreset")

    m = _FX_NUM_RE.match(target.slot_name)
    slot_num = str(int(m.group(1))) if m else sanitize_preset_segment(target.slot_name, fallback="1")
    safe_ch = sanitize_preset_segment(target.channel_label, fallback="Channel")
    safe_plug = sanitize_preset_segment(target.plugin_name, fallback="Insert")
    sub = "PostFader/" if target.post_fader else ""
    candidate = f"Presets/Channels/{safe_ch}/{sub}{slot_num} - {safe_plug}.{ext}"
    suffix = 2
    while candidate.lower() in taken_lc:
        candidate = f"Presets/Channels/{safe_ch}/{sub}{slot_num} - {safe_plug} ({suffix}).{ext}"
        suffix += 1
    taken_lc.add(candidate.lower())
    return candidate


def _patch_slot_preset_xml(slot_block: str, slot_open: str, entry_path: str) -> str:
    presets_line = '\t\t<Attributes x:id="Presets" pname="default" dirty="1"/>\r\n'
    path_line = f'\t\t<String x:id="presetPath" text="{xml_escape_attr(entry_path)}"/>\r\n'
    if slot_open.endswith("/>"):
        return expand_self_closing_block(slot_open, presets_line + path_line)

    edits: list[tuple[int, int, str]] = []
    has_presets = False
    has_path = False
    for cs, _ce, ctag, c_open in iter_direct_child_blocks(slot_block, slot_open):
        xid = extract_xml_attr(c_open, "x:id")
        if ctag == "Attributes" and xid == "Presets":
            has_presets = True
            edits.append((cs, cs + len(c_open), set_xml_attr(c_open, "dirty", "1")))
        elif ctag == "String" and xid == "presetPath":
            has_path = True
            edits.append((cs, cs + len(c_open), set_xml_attr(c_open, "text", entry_path)))

    updated = replace_spans(slot_block, edits) if edits else slot_block
    additions = ("" if has_presets else presets_line) + ("" if has_path else path_line)
    if additions:
        close_idx = updated.rfind("</")
        updated = updated[:close_idx] + additions + updated[close_idx:]
    return updated


def _collect_matched_slots(
    buf: SongBuffer,
    xml_text: str,
    selector: dict[str, Any],
    slot_name: str,
    post_fader: bool,
) -> list[_MatchedInsertSlot]:
    targets = resolve_channel_targets(xml_text, selector)
    container_xid = "PostFaderInserts" if post_fader else "Inserts"
    want_slot = slot_name.strip().upper()
    matched: list[_MatchedInsertSlot] = []
    for ch_start, ch_end, _tag, ch_open in targets:
        ch_block = xml_text[ch_start:ch_end]
        span = _find_insert_slot_span(ch_block, ch_open, container_xid, want_slot)
        if span is None:
            continue
        rel_s, rel_e, s_open = span
        slot_block = ch_block[rel_s:rel_e]
        raw_existing, plugin_name, ghost_type = _extract_slot_meta(slot_block, s_open)
        existing_norm = (
            _normalize_existing_preset_path(buf, raw_existing)
            if raw_existing and raw_existing.strip()
            else None
        )
        label = extract_xml_attr(ch_open, "label") or extract_xml_attr(ch_open, "name") or "Channel"
        matched.append(
            _MatchedInsertSlot(
                abs_start=ch_start + rel_s,
                abs_end=ch_start + rel_e,
                slot_block=slot_block,
                slot_open=s_open,
                channel_label=label,
                slot_name=slot_name.strip(),
                post_fader=post_fader,
                existing_path=existing_norm,
                plugin_name=plugin_name,
                ghost_type=ghost_type,
            )
        )
    if not matched:
        raise SongNotFoundError(
            f"Insert slot {slot_name!r} not found in {container_xid} on selector {selector!r}"
        )
    return matched


def set_insert_preset(
    buf: SongBuffer,
    selector: dict[str, Any],
    *,
    slot_name: str,
    preset_bytes: bytes,
    post_fader: bool = False,
    preset_path: str | None = None,
) -> int:
    """Attach or replace the preset blob for an existing insert slot on matched channel(s)."""
    if not isinstance(slot_name, str) or not slot_name.strip():
        raise SongValidationError(f"Insert slot_name must be a non-empty string, got {slot_name!r}")
    payload = bytes(preset_bytes)
    if not payload:
        raise SongValidationError("Insert preset_bytes cannot be empty")
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")

    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    matched = _collect_matched_slots(buf, xml_text, selector, slot_name, post_fader)
    if preset_path is not None and len(matched) > 1:
        raise SongValidationError("Explicit preset_path cannot be shared across multiple matched channels")

    taken_lc: set[str] = {n.lower() for n in buf.list_entries()}
    claimed_existing_lc: set[str] = set()
    for item in matched:
        if item.existing_path is not None:
            key = item.existing_path.lower()
            if key in claimed_existing_lc:
                raise SongValidationError(
                    f"Matched insert slots alias the same existing presetPath: {item.existing_path!r}"
                )
            claimed_existing_lc.add(key)
            taken_lc.add(key)

    edits: list[tuple[int, int, str]] = []
    staged: list[tuple[str, bytes]] = []
    for item in matched:
        entry_path = _resolve_target_preset_path(item, payload, preset_path, taken_lc)
        _validate_preset_blob(payload, entry_path)
        edits.append((item.abs_start, item.abs_end, _patch_slot_preset_xml(item.slot_block, item.slot_open, entry_path)))
        staged.append((entry_path, payload))

    updated_xml = replace_spans(xml_text, edits)
    for entry_path, data in staged:
        buf.write_bytes(entry_path, data)
    buf.write_text(_AUDIOMIXER_ENTRY, updated_xml)
    return len(edits)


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
