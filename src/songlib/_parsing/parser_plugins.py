"""Parser for pre-fader and post-fader mixer insert slots (L2R)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .._core.archive import SongArchive
from .._core.models import SongInsert
from .._core.units import classify_plugin_format
from .._core.xml_codec import by_xid, kids
from .plugin_decoders import decode_preset_bytes


def _resolve_preset_entry(archive: SongArchive, preset_path: str | None) -> str | None:
    if not preset_path:
        return None
    norm = preset_path.replace("\\", "/").lstrip("/")
    if archive.has(norm):
        return norm
    prefixed = f"Presets/{norm}" if not norm.startswith("Presets/") else norm
    if archive.has(prefixed):
        return prefixed
    return None


def _parse_insert_slot(
    elem: ET.Element,
    slot_index: int,
    *,
    post_fader: bool,
    archive: SongArchive,
) -> SongInsert | None:
    slot_name = elem.attrib.get("name", f"FX{slot_index + 1:02d}")
    disabled = elem.attrib.get("disabled") == "1"
    bypassed = elem.attrib.get("bypass") == "1"

    device_data = by_xid(elem, "deviceData")
    if device_data is None:
        device_data = elem.find("Attributes")
    ghost_data = by_xid(elem, "ghostData")
    class_info = by_xid(ghost_data, "classInfo") if ghost_data is not None else by_xid(elem, "classInfo")

    plugin_name = ""
    if device_data is not None:
        plugin_name = device_data.attrib.get("name", "")
    if not plugin_name and class_info is not None:
        plugin_name = class_info.attrib.get("name", "")
    if not plugin_name:
        plugin_name = elem.attrib.get("pluginName", "")
    if not plugin_name:
        return None

    class_id = class_info.attrib.get("classID", "") if class_info is not None else elem.attrib.get("classID", "")
    category = class_info.attrib.get("category") if class_info is not None else None
    sub_category = (class_info.attrib.get("subCategory") if class_info is not None else None) or elem.attrib.get("subCategory")
    preset_type = (ghost_data.attrib.get("presetType") if ghost_data is not None else None) or elem.attrib.get("presetType")

    preset_node = by_xid(elem, "presetPath")
    preset_path = preset_node.attrib.get("text") if preset_node is not None else elem.attrib.get("presetPath")
    if (not preset_type or preset_type.strip().lower() == "fxpreset") and preset_path and "." in preset_path:
        ext = preset_path.rsplit(".", 1)[-1].lower()
        if ext in ("clappreset", "vstpreset", "aupreset", "dsppreset", "fxp", "fxb"):
            preset_type = ext
    plugin_format = classify_plugin_format(
        plugin_name, class_id, preset_type=preset_type, sub_category=sub_category
    )
    preset_entry = _resolve_preset_entry(archive, preset_path)
    preset_fmt: str | None = None
    params: dict[str, object] = {}
    state_hash = ""
    preset_missing = False

    if preset_entry is not None:
        preset_fmt, params, state_hash = decode_preset_bytes(archive.read_bytes(preset_entry))
    elif preset_path:
        preset_missing = True

    dev_data = by_xid(elem, "deviceData")
    dev_uid_node = by_xid(dev_data, "uniqueID") if dev_data is not None else None
    device_uid = dev_uid_node.attrib.get("uid") if dev_uid_node is not None else None
    sc_active = elem.attrib.get("sideChainActive") == "1"

    return SongInsert(
        slot_index=slot_index,
        slot_name=slot_name,
        name=plugin_name,
        class_id=class_id,
        plugin_format=plugin_format,
        category=category,
        disabled=disabled,
        bypassed=bypassed,
        post_fader=post_fader,
        preset_path=preset_entry or preset_path,
        preset_format=preset_fmt,
        preset_missing=preset_missing,
        parameters=params,
        state_hash=state_hash,
        device_uid=device_uid,
        sidechain_active=sc_active,
    )


def parse_channel_inserts(channel_elem: ET.Element, archive: SongArchive) -> tuple[SongInsert, ...]:
    """Parse both pre-fader ``Inserts`` and ``PostFaderInserts`` on *channel_elem*."""
    inserts: list[SongInsert] = []
    for container_id, is_post in (("Inserts", False), ("PostFaderInserts", True)):
        container = by_xid(channel_elem, container_id)
        if container is None:
            continue
        for idx, slot_elem in enumerate(kids(container, "Attributes")):
            ins = _parse_insert_slot(slot_elem, idx, post_fader=is_post, archive=archive)
            if ins is not None:
                inserts.append(ins)
    return tuple(inserts)
