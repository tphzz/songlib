"""Parser for ``Devices/audiomixer.xml`` mixer channels, sends, and inserts (L2R)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .._core.archive import SongArchive
from .._core.models import (
    AUTOMATION_MODES,
    CHANNEL_TAGS,
    SongChannel,
    SongCorruptFileError,
    SongSend,
)
from .._core.units import db_from_gain, normalize_color, pan_from_stored
from .._core.xml_codec import by_xid, kids, parse_presonus_xml, walk
from .parser_plugins import parse_channel_inserts

_CHANNEL_TAG_SET = frozenset(CHANNEL_TAGS)


def _opt_float(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _parse_automation_mode(ch_elem: ET.Element) -> str | None:
    auto = by_xid(ch_elem, "Automation")
    if auto is None:
        return None
    raw = auto.attrib.get("mode")
    if raw is None:
        return None
    try:
        idx = int(raw)
    except ValueError:
        return raw.lower()
    return AUTOMATION_MODES[idx] if 0 <= idx < len(AUTOMATION_MODES) else raw


def _parse_record_armed(ch_elem: ET.Element) -> bool:
    rec_unit = by_xid(ch_elem, "RecordUnit")
    if rec_unit is None:
        return False
    rec_port = by_xid(rec_unit, "recordPort")
    if rec_port is None:
        rec_port = rec_unit
    data_node = by_xid(rec_port, "data")
    if data_node is None:
        data_node = rec_port
    return data_node.attrib.get("recordArmed") == "1"


def _parse_sends(ch_elem: ET.Element) -> tuple[SongSend, ...]:
    sends_node = by_xid(ch_elem, "Sends")
    if sends_node is None:
        return ()
    result: list[SongSend] = []
    for idx, child in enumerate(kids(sends_node)):
        dest_conn = by_xid(child, "destination")
        if dest_conn is None:
            dest_conn = child.find("Connection")
        dest_name = (
            dest_conn.attrib.get("friendlyName", "") if dest_conn is not None else child.attrib.get("destination", "")
        )
        dest_id = (
            dest_conn.attrib.get("objectID", "") if dest_conn is not None else child.attrib.get("destinationID", "")
        )
        if not dest_name and not dest_id:
            continue
        level = _opt_float(child.attrib.get("level") or child.attrib.get("gain"))
        pre = (
            child.attrib.get("prefader") == "1"
            or child.attrib.get("preFader") == "1"
            or child.attrib.get("pre") == "1"
        )
        bypassed = child.attrib.get("bypass") == "1" or child.attrib.get("mute") == "1"
        panner_node = by_xid(child, "Panner")
        pan_stored = (
            _opt_float(panner_node.attrib.get("panX1")) if panner_node is not None else None
        )
        if pan_stored is None:
            pan_stored = _opt_float(child.attrib.get("pan"))
        pan_user = pan_from_stored(pan_stored) if pan_stored is not None else None
        lock_pan = child.attrib.get("lockPan", "1") != "0"
        is_sc = dest_id.endswith("/AudioInput01") or dest_name.endswith("/SC")
        result.append(
            SongSend(
                slot_index=idx,
                slot_name=child.attrib.get("name", f"Send{idx + 1:02d}"),
                destination_name=dest_name,
                destination_id=dest_id,
                level_linear=level,
                level_db=db_from_gain(level) if level is not None else None,
                pre_fader=pre,
                bypassed=bypassed,
                pan=pan_user,
                lock_pan=lock_pan,
                is_sidechain=is_sc,
            )
        )
    return tuple(result)


def _parse_panner(ch_elem: ET.Element) -> tuple[float | None, float | None, int, float | None, float | None, bool]:
    panner_node = by_xid(ch_elem, "Panner")
    panner_x1 = _opt_float(panner_node.attrib.get("panX1")) if panner_node is not None else None
    panner_x2 = _opt_float(panner_node.attrib.get("panX2")) if panner_node is not None else None
    panner_width = _opt_float(panner_node.attrib.get("panWidth")) if panner_node is not None else None
    sm_raw = panner_node.attrib.get("stereoMode") if panner_node is not None else None
    stereo_mode = int(sm_raw) if sm_raw and sm_raw.isdigit() else 0
    attr_pan = _opt_float(ch_elem.attrib.get("pan"))
    pan_stored = panner_x1 if panner_x1 is not None else attr_pan
    pan_user = pan_from_stored(pan_stored) if pan_stored is not None else None
    pan_right = pan_from_stored(panner_x2) if stereo_mode == 1 and panner_x2 is not None else None
    return pan_user, pan_right, stereo_mode, panner_width, pan_stored, panner_node is not None


def _parse_channel_element(
    ch_elem: ET.Element,
    index: int,
    group_name: str,
    archive: SongArchive,
) -> SongChannel:
    name = ch_elem.attrib.get("name", "")
    label = ch_elem.attrib.get("label", name)
    uid_node = by_xid(ch_elem, "uniqueID")
    uid = uid_node.attrib.get("uid") if uid_node is not None else ch_elem.attrib.get("uid")
    spk_node = by_xid(ch_elem, "speakerType")
    fmt = spk_node.attrib.get("type") if spk_node is not None else None

    gain = _opt_float(ch_elem.attrib.get("gain"))
    gain_val = 1.0 if gain is None else gain
    pan_user, pan_right, stereo_mode, pan_width, pan_stored, has_panner = _parse_panner(ch_elem)

    dest_node = by_xid(ch_elem, "destination")
    out_name = dest_node.attrib.get("friendlyName") if dest_node is not None else None
    out_id = dest_node.attrib.get("objectID") if dest_node is not None else None

    vca_box = by_xid(ch_elem, "VCATarget")
    vca_node = by_xid(vca_box, "vcaTarget") if vca_box is not None else None
    if vca_node is None:
        vca_node = by_xid(ch_elem, "vca")
    if vca_node is None:
        vca_node = by_xid(ch_elem, "vcaChannel")
    vca_parent = vca_node.attrib.get("friendlyName") if vca_node is not None else ch_elem.attrib.get("vca")
    vca_parent_id = vca_node.attrib.get("objectID") if vca_node is not None else None

    input_fx = by_xid(ch_elem, "InputFX")
    input_gain_db = _opt_float(input_fx.attrib.get("gain")) if input_fx is not None else None
    inv_l = input_fx.attrib.get("invertPhaseL") == "1" if input_fx is not None else False
    inv_r = input_fx.attrib.get("invertPhaseR") == "1" if input_fx is not None else False

    raw_groups = ch_elem.attrib.get("groups", "").strip()
    ch_groups = tuple(g for g in raw_groups.replace(",", " ").split() if g) if raw_groups else ()

    return SongChannel(
        index=index,
        kind=ch_elem.tag,
        group_name=group_name,
        name=name,
        label=label,
        uid=uid,
        format=fmt,
        color=normalize_color(ch_elem.attrib.get("color")),
        gain_linear=gain_val,
        volume_db=db_from_gain(gain_val),
        pan=pan_user,
        pan_right=pan_right,
        pan_stereo_mode=stereo_mode,
        pan_width=pan_width,
        pan_stored=pan_stored,
        has_panner_node=has_panner,
        muted=ch_elem.attrib.get("mute") == "1",
        solo=ch_elem.attrib.get("solo") == "1",
        automation_mode=_parse_automation_mode(ch_elem),
        record_armed=_parse_record_armed(ch_elem),
        output_name=out_name,
        output_id=out_id,
        input_gain_db=input_gain_db,
        invert_phase_l=inv_l,
        invert_phase_r=inv_r,
        inserts=parse_channel_inserts(ch_elem, archive),
        sends=_parse_sends(ch_elem),
        vca_parent=vca_parent,
        vca_parent_id=vca_parent_id,
        groups=ch_groups,
    )


def parse_audiomixer(archive: SongArchive, warnings: list[str]) -> tuple[SongChannel, ...]:
    """Parse ``Devices/audiomixer.xml`` into an ordered tuple of :class:`SongChannel`."""
    xml_text = archive.read_text_or_none("Devices/audiomixer.xml")
    if not xml_text:
        return ()
    try:
        root = parse_presonus_xml(xml_text, label="Devices/audiomixer.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return ()

    channels: list[SongChannel] = []
    seen_ids: set[int] = set()
    for group in walk(root, "ChannelGroup"):
        group_name = group.attrib.get("name", "")
        for child in kids(group):
            if child.tag in _CHANNEL_TAG_SET or child.tag.endswith("Channel"):
                seen_ids.add(id(child))
                channels.append(_parse_channel_element(child, len(channels), group_name, archive))

    # Fallback for channels outside ChannelGroup elements
    for elem in walk(root):
        if id(elem) not in seen_ids and elem.tag in _CHANNEL_TAG_SET:
            channels.append(_parse_channel_element(elem, len(channels), "", archive))
    return tuple(channels)
