"""Surgical Slot-1 insert plugin injection on ``Devices/audiomixer.xml`` (L3)."""

from __future__ import annotations

import re
from typing import Any
import uuid

from .._core.archive import normalize_zip_member_name
from .._core.models import SongNotFoundError
from .._core.units import sanitize_preset_segment
from .._core.vstpreset import MIXTOOL_CLASS_ID, build_mixtool_fxpreset_bytes
from .._core.xml_codec import (
    expand_self_closing_block,
    extract_xml_attr,
    iter_direct_child_blocks,
    replace_spans,
    set_xml_attr,
    xml_escape_attr,
)
from .._writing.specs import SongInsertSpec
from .document import SongBuffer
from .mixer import resolve_channel_targets

_AUDIOMIXER_ENTRY = "Devices/audiomixer.xml"
_FX_NUM_RE = re.compile(r"^FX(\d+)$", re.IGNORECASE)


def _new_uid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def _render_insert_slot_xml(slot_index: int, spec: SongInsertSpec, preset_path: str | None) -> str:
    disabled_attr = ' disabled="1"' if spec.disabled else ""
    bypass_attr = ' bypass="1"' if spec.bypassed else ""
    low_pp = (preset_path or "").lower()
    ptype = spec.preset_type or (
        "clappreset"
        if low_pp.endswith(".clappreset")
        else "vstpreset"
        if low_pp.endswith(".vstpreset")
        else "dsppreset"
        if low_pp.endswith(".dsppreset")
        else "fxpreset"
    )
    sub_cat = f' subCategory="{xml_escape_attr(spec.sub_category)}"' if spec.sub_category else ""
    cls_line = (
        f'\t\t<UID x:id="deviceClassID" uid="{xml_escape_attr(spec.class_id)}"/>\r\n'
        if spec.class_id
        else ""
    )
    preset_line = (
        f'\t\t<String x:id="presetPath" text="{xml_escape_attr(preset_path)}"/>\r\n'
        if preset_path
        else ""
    )
    dirty = "1" if spec.preset_bytes else "0"
    return (
        f'\t<Attributes name="FX{slot_index:02d}"{disabled_attr}{bypass_attr}>\r\n'
        f'\t\t<UID x:id="uniqueID" uid="{_new_uid()}"/>\r\n'
        f"{cls_line}"
        f'\t\t<Attributes x:id="deviceData" name="{xml_escape_attr(spec.name)}">\r\n'
        f'\t\t\t<UID x:id="uniqueID" uid="{_new_uid()}"/>\r\n'
        "\t\t</Attributes>\r\n"
        f'\t\t<Attributes x:id="ghostData" presetType="{xml_escape_attr(ptype)}">\r\n'
        f'\t\t\t<Attributes x:id="classInfo" classID="{xml_escape_attr(spec.class_id)}" '
        f'name="{xml_escape_attr(spec.name)}" category="{xml_escape_attr(spec.category)}"{sub_cat}/>\r\n'
        "\t\t</Attributes>\r\n"
        f'\t\t<Attributes x:id="Presets" pname="default" dirty="{dirty}"/>\r\n'
        f"{preset_line}"
        "\t</Attributes>\r\n"
    )


def _shift_direct_fx_slots_down(container_xml: str, container_ot: str) -> str:
    edits: list[tuple[int, int, str]] = []
    for s_start, _s_end, _stag, s_open in iter_direct_child_blocks(container_xml, container_ot, "Attributes"):
        slot_name = extract_xml_attr(s_open, "name") or ""
        m = _FX_NUM_RE.match(slot_name)
        if m is None:
            continue
        new_name = f"FX{int(m.group(1)) + 1:02d}"
        edits.append((s_start, s_start + len(s_open), set_xml_attr(s_open, "name", new_name)))
    return replace_spans(container_xml, edits) if edits else container_xml


def _unique_preset_path(
    buf: SongBuffer,
    channel_label: str,
    plugin_name: str,
    ext: str,
    *,
    post_fader: bool,
    reserved: set[str],
) -> str:
    safe_ch = sanitize_preset_segment(channel_label, fallback="Channel")
    safe_plug = sanitize_preset_segment(plugin_name, fallback="Insert")
    safe_ext = sanitize_preset_segment(ext, fallback="fxpreset")
    sub = "PostFader/" if post_fader else ""
    candidate = f"Presets/Channels/{safe_ch}/{sub}1 - {safe_plug}.{safe_ext}"
    suffix = 2
    while buf.has_entry(candidate) or candidate in reserved:
        candidate = f"Presets/Channels/{safe_ch}/{sub}1 - {safe_plug} ({suffix}).{safe_ext}"
        suffix += 1
    reserved.add(candidate)
    return candidate


def inject_insert_slot1(
    buf: SongBuffer,
    selector: dict[str, Any],
    insert: SongInsertSpec,
    *,
    post_fader: bool = False,
) -> int:
    """Inject *insert* into Slot 1 (``FX01``), shifting any existing direct slots down by 1."""
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    targets = resolve_channel_targets(xml_text, selector)
    container_xid = "PostFaderInserts" if post_fader else "Inserts"
    edits: list[tuple[int, int, str]] = []
    staged_presets: list[tuple[str, bytes]] = []
    reserved_paths: set[str] = set()

    for start, end, _tag, ot in targets:
        ch_label = extract_xml_attr(ot, "label") or extract_xml_attr(ot, "name") or "Channel"
        ext = insert.preset_type or "fxpreset"
        preset_path = insert.preset_path
        if preset_path is None and insert.preset_bytes is not None:
            preset_path = _unique_preset_path(
                buf, ch_label, insert.name, ext, post_fader=post_fader, reserved=reserved_paths
            )
        if preset_path and insert.preset_bytes is not None:
            preset_path = normalize_zip_member_name(preset_path)
            staged_presets.append((preset_path, insert.preset_bytes))

        slot_xml = _render_insert_slot_xml(1, insert, preset_path)
        blk = xml_text[start:end]
        injected = False
        for c_s, c_e, _ctag, c_ot in iter_direct_child_blocks(blk, ot, "Attributes"):
            if extract_xml_attr(c_ot, "x:id") != container_xid:
                continue
            if c_ot.endswith("/>"):
                new_sub = expand_self_closing_block(c_ot, slot_xml)
            else:
                sub = _shift_direct_fx_slots_down(blk[c_s:c_e], c_ot)
                new_sub = sub[: len(c_ot)] + "\r\n" + slot_xml + sub[len(c_ot) :]
            blk = blk[:c_s] + new_sub + blk[c_e:]
            injected = True
            break
        if not injected:
            wrapper = f'\t<Attributes x:id="{container_xid}">\r\n{slot_xml}\t</Attributes>\r\n'
            if ot.endswith("/>"):
                blk = expand_self_closing_block(ot, wrapper)
            else:
                close_idx = blk.rfind("</")
                blk = blk[:close_idx] + wrapper + blk[close_idx:]
        edits.append((start, end, blk))

    updated_xml = replace_spans(xml_text, edits)
    for ppath, pbytes in staged_presets:
        buf.write_bytes(ppath, pbytes)
    buf.write_text(_AUDIOMIXER_ENTRY, updated_xml)
    return len(edits)


def inject_mixtool_trim(
    buf: SongBuffer,
    selector: dict[str, Any],
    *,
    gain_db: float = 0.0,
    invert_phase_l: bool = False,
    invert_phase_r: bool = False,
    bypassed: bool = False,
) -> int:
    """Inject a PreSonus ``Mixtool`` gain/phase trim preset into Slot 1 (``FX01``)."""
    preset_bytes = build_mixtool_fxpreset_bytes(
        gain_db=gain_db,
        invert_phase_l=invert_phase_l,
        invert_phase_r=invert_phase_r,
    )
    spec = SongInsertSpec(
        name="Mixtool",
        class_id=MIXTOOL_CLASS_ID,
        bypassed=bypassed,
        preset_type="fxpreset",
        category="AudioEffect",
        sub_category="(Native)/Tool",
        preset_bytes=preset_bytes,
    )
    return inject_insert_slot1(buf, selector, spec, post_fader=False)
