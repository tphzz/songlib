"""Surgical template-patching creation & renaming of tracks, folders, and channels (L3)."""

from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET

from .._core.archive import normalize_zip_member_name
from .._core.models import SongCorruptFileError, SongNotFoundError, SongValidationError
from .._core.units import format_s1_float32, gain_from_db, pan_to_stored, rgb_to_presonus_color
from .._core.xml_codec import (
    expand_self_closing_block,
    extract_xml_attr,
    find_all_balanced_blocks,
    iter_direct_child_blocks,
    replace_spans,
    set_xml_attr,
    xml_escape_attr,
)
from .._writing.specs import SongChannelSpec, SongClipSpec, SongInsertSpec, SongTrackSpec
from .._writing.xml_builders import resolve_insert_preset_path
from .document import SongBuffer
from .mediapool import stage_audio_media_xml
from .mixer import extract_direct_channel_uid, find_channel_blocks

_SONG_XML_ENTRY = "Song/song.xml"
_MEDIAPOOL_ENTRY = "Song/mediapool.xml"
_AUDIOMIXER_ENTRY = "Devices/audiomixer.xml"
_MIXERCONSOLE_ENTRY = "Devices/mixerconsole.xml"
_UNASSIGNED_COLOR = "\ufff900000000"
_TEMPO_SEG_RE = re.compile(r'<TempoMapSegment\b[^>]*\btempo=["\']([^"\']+)["\']')
_ORDER_ATTR_RE = re.compile(r'\border=["\'](\d+)["\']')
_AUDIO_DEST_KINDS: frozenset[str] = frozenset(
    {"AudioOutputChannel", "AudioGroupChannel", "BusChannel", "AudioEffectChannel", "FXChannel"}
)
_VCA_KINDS: frozenset[str] = frozenset({"AudioVCAChannel", "VCAChannel"})
_TRACK_TAGS: tuple[str, ...] = (
    "FolderTrack",
    "MediaTrack",
    "SynthTrack",
    "MarkerTrack",
    "ArrangerTrack",
    "ChordTrack",
    "LyricsTrack",
    "VideoTrack",
)


def _new_uid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def _direct_channel_id(block_text: str, open_tag: str) -> str | None:
    for _s, _e, _tag, child_ot in iter_direct_child_blocks(block_text, open_tag, "UID"):
        if extract_xml_attr(child_ot, "x:id") == "channelID":
            uid = extract_xml_attr(child_ot, "uid")
            if uid:
                return uid
    return None


def _extract_initial_bpm(song_xml: str) -> float:
    m = _TEMPO_SEG_RE.search(song_xml)
    if m is not None:
        try:
            sec_per_beat = float(m.group(1))
            if math.isfinite(sec_per_beat) and sec_per_beat > 0.0:
                return 60.0 / sec_per_beat
        except ValueError:
            pass
    return 120.0


def _next_media_track_number(song_xml: str) -> int:
    highest = 0
    for _s, _e, ot in find_all_balanced_blocks(song_xml, "MediaTrack"):
        raw = extract_xml_attr(ot, "trackNumber")
        if raw and raw.isdigit():
            highest = max(highest, int(raw))
    return highest + 1


def _find_folder_insertion(song_xml: str, folder_name: str) -> tuple[str | None, str | None, int, bool]:
    """Return ``(parent_track_id, bus_uid, insert_pos, is_nested_list)`` for *folder_name*."""
    needle = folder_name.lower()
    folder_span: tuple[int, int, str] | None = None
    for s, e, ot in find_all_balanced_blocks(song_xml, "FolderTrack"):
        if (extract_xml_attr(ot, "name") or "").lower() == needle:
            folder_span = (s, e, ot)
            break
    if folder_span is None:
        raise SongNotFoundError(f"Parent FolderTrack not found: {folder_name!r}")

    f_start, f_end, f_ot = folder_span
    folder_blk = song_xml[f_start:f_end]
    folder_tid = extract_xml_attr(f_ot, "trackID")
    folder_bus_uid = _direct_channel_id(folder_blk, f_ot)

    # Support legacy nested <FolderTrack><List x:id="Tracks">...</List></FolderTrack>
    for cs, ce, _ctag, c_ot in iter_direct_child_blocks(folder_blk, f_ot, "List"):
        if extract_xml_attr(c_ot, "x:id") == "Tracks":
            if c_ot.endswith("/>"):
                return None, folder_bus_uid, f_start + cs, True
            ci = song_xml.rfind("</List>", f_start + cs, f_start + ce)
            if ci < 0:
                raise SongCorruptFileError("Malformed nested <List x:id='Tracks'> inside FolderTrack")
            return None, folder_bus_uid, ci, False

    if not folder_tid:
        raise SongNotFoundError(f"FolderTrack {folder_name!r} has neither trackID nor nested Tracks list")

    last_end = f_end
    descendant_ids: set[str] = {folder_tid}
    all_tracks: list[tuple[int, int, str]] = []
    for tag in _TRACK_TAGS:
        for s, e, ot in find_all_balanced_blocks(song_xml, tag):
            all_tracks.append((s, e, ot))
    all_tracks.sort(key=lambda item: item[0])

    changed = True
    while changed:
        changed = False
        for _s, e, ot in all_tracks:
            pf = extract_xml_attr(ot, "parentFolder")
            if pf and pf in descendant_ids:
                last_end = max(last_end, e)
                tid = extract_xml_attr(ot, "trackID")
                if tid and tid not in descendant_ids:
                    descendant_ids.add(tid)
                    changed = True
    return folder_tid, folder_bus_uid, last_end, False


def _insert_track_into_song_xml(song_xml: str, track_xml: str, parent_folder: str | None) -> str:
    if parent_folder:
        _tid, _bus, insert_pos, is_self_list = _find_folder_insertion(song_xml, parent_folder)
        if is_self_list:
            for s, e, ot in find_all_balanced_blocks(song_xml, "List"):
                if s == insert_pos and ot.endswith("/>"):
                    return song_xml[:s] + expand_self_closing_block(ot, track_xml, close_indent="\t\t\t") + song_xml[e:]
        return song_xml[:insert_pos] + "\r\n" + track_xml + song_xml[insert_pos:]

    for s, e, ot in find_all_balanced_blocks(song_xml, "List"):
        if extract_xml_attr(ot, "x:id") != "Tracks":
            continue
        if ot.endswith("/>"):
            return song_xml[:s] + expand_self_closing_block(ot, track_xml, close_indent="\t\t") + song_xml[e:]
        ci = song_xml.rfind("</List>", s, e)
        if ci < 0:
            raise SongCorruptFileError(f"Malformed <List x:id='Tracks'> in {_SONG_XML_ENTRY}")
        return song_xml[:ci] + "\r\n" + track_xml + song_xml[ci:]
    raise SongNotFoundError(f"Could not locate <List x:id='Tracks'> in {_SONG_XML_ENTRY}")


def _scan_mixer_channels(
    mixer_xml: str,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Return ``(audio_dest_uids, vca_uids, uid_to_label)`` from ``Devices/audiomixer.xml``."""
    audio_dests: dict[str, str] = {}
    fallback_dests: dict[str, str] = {}
    vca_by_name: dict[str, str] = {}
    by_uid_label: dict[str, str] = {}

    for s, e, tag, ot in find_channel_blocks(mixer_xml):
        uid = extract_direct_channel_uid(mixer_xml[s:e], ot)
        if not uid:
            continue
        label = extract_xml_attr(ot, "label") or extract_xml_attr(ot, "name") or ""
        name = extract_xml_attr(ot, "name") or ""
        if label:
            by_uid_label[uid] = label
        elif name:
            by_uid_label[uid] = name
        target_map = (
            vca_by_name if tag in _VCA_KINDS else audio_dests if tag in _AUDIO_DEST_KINDS else fallback_dests
        )
        if label:
            target_map.setdefault(label.lower(), uid)
        if name:
            target_map.setdefault(name.lower(), uid)

    merged_dests = dict(fallback_dests)
    merged_dests.update(audio_dests)
    return merged_dests, vca_by_name, by_uid_label


def _render_element_block(el: ET.Element, indent: str = "\t\t\t") -> str:
    ET.indent(el, space="\t")
    lines = ET.tostring(el, encoding="unicode").splitlines()
    return "".join(f"{indent}{line}\r\n" for line in lines)


def _build_volume_curve_el(ev_el: ET.Element, clip: SongClipSpec) -> None:
    vc: dict[str, str] = {"x:id": "volumeCurve"}
    if clip.fade_in_type is not None:
        vc["fadeIn.type"] = str(clip.fade_in_type)
    if clip.fade_in_seconds is not None and clip.fade_in_seconds > 0.0:
        vc["fadeIn.length"] = format_s1_float32(clip.fade_in_seconds)
    if clip.fade_in_bend is not None:
        vc["fadeIn.bend"] = format_s1_float32(clip.fade_in_bend)
    if clip.fade_out_type is not None:
        vc["fadeOut.type"] = str(clip.fade_out_type)
    if clip.fade_out_seconds is not None and clip.fade_out_seconds > 0.0:
        vc["fadeOut.length"] = format_s1_float32(clip.fade_out_seconds)
    if clip.fade_out_bend is not None:
        vc["fadeOut.bend"] = format_s1_float32(clip.fade_out_bend)
    if clip.gain_db is not None and clip.gain_db != 0.0:
        vc["level"] = format_s1_float32(gain_from_db(clip.gain_db))
    if len(vc) > 1:
        ET.SubElement(ev_el, "Attributes", vc)


def _render_media_track_xml(
    spec: SongTrackSpec,
    track_id: str,
    channel_uid: str,
    track_number: int,
    parent_folder_id: str | None,
    clip_ids: list[str],
    tempo_bpm: float,
) -> str:
    attrs: dict[str, str] = {
        "mediaType": spec.media_type,
        "tempoFollow": str(spec.tempo_follow),
        "materialMode": "0",
        "trackNumber": str(track_number),
        "layersFollow": "1",
        "followLayerName": "0",
        "followGlobalTransposition": "0",
        "version": "1",
        "trackID": track_id,
        "timeFormat": "2",
        "name": spec.name,
        "mute": "1" if spec.muted else "0",
    }
    if parent_folder_id:
        attrs["parentFolder"] = parent_folder_id
    if spec.color:
        attrs["color"] = rgb_to_presonus_color(spec.color) or spec.color
    el = ET.Element("MediaTrack", attrs)
    ET.SubElement(el, "SpeakerSetup", {"x:id": "trackFormat", "type": spec.format})
    ET.SubElement(el, "UID", {"x:id": "channelID", "uid": channel_uid})
    if spec.hidden:
        ET.SubElement(el, "Attributes", {"x:id": "attributes", "hidden": "1"})
    if spec.clips:
        ev_box = ET.SubElement(el, "List", {"x:id": "Events"})
        for clip, mid in zip(spec.clips, clip_ids, strict=False):
            use_sec = (
                clip.length_seconds is not None
                or clip.start_seconds is not None
                or clip.offset_seconds is not None
            )
            ev_attrs: dict[str, str] = {"clipID": mid}
            start_b = clip.start_seconds * tempo_bpm / 60.0 if clip.start_seconds is not None else clip.start_beat
            if start_b != 0.0:
                ev_attrs["start"] = format_s1_float32(start_b)
            if use_sec:
                ev_attrs["timeFormat"] = "0"
                len_s = (
                    clip.length_seconds
                    if clip.length_seconds is not None
                    else (clip.frame_count / float(clip.sample_rate) if clip.sample_rate > 0 else 4.0)
                )
                ev_attrs["length"] = format_s1_float32(len_s)
                if clip.offset_seconds:
                    ev_attrs["offset"] = format_s1_float32(clip.offset_seconds)
            else:
                ev_attrs["timeFormat"] = "2"
                ev_attrs["length"] = format_s1_float32(clip.length_beats if clip.length_beats is not None else 4.0)
                if clip.offset_beats != 0.0:
                    ev_attrs["offset"] = format_s1_float32(clip.offset_beats)
            ev_attrs.update(
                {"name": clip.name, "speed": "1", "transpose": "0", "tune": "0", "normalize": "0", "modification": "0"}
            )
            if clip.muted:
                ev_attrs["mute"] = "1"
            ev_el = ET.SubElement(ev_box, "AudioEvent", ev_attrs)
            _build_volume_curve_el(ev_el, clip)
    return _render_element_block(el, indent="\t\t\t")


def _stage_one_insert_xml(
    box: ET.Element,
    ch_name: str,
    idx: int,
    ins: SongInsertSpec,
    used_paths: set[str],
    staged_presets: list[tuple[str, bytes]],
) -> None:
    ppath = resolve_insert_preset_path(ch_name, idx, ins, used_paths=used_paths)
    if ppath and ins.preset_bytes is not None:
        ppath = normalize_zip_member_name(ppath)
        staged_presets.append((ppath, ins.preset_bytes))
    slot_attrs: dict[str, str] = {"name": f"FX{idx:02d}"}
    if ins.disabled:
        slot_attrs["disabled"] = "1"
    if ins.bypassed:
        slot_attrs["bypass"] = "1"
    slot = ET.SubElement(box, "Attributes", slot_attrs)
    ET.SubElement(slot, "UID", {"x:id": "uniqueID", "uid": _new_uid()})
    if ins.class_id:
        ET.SubElement(slot, "UID", {"x:id": "deviceClassID", "uid": ins.class_id})
    dev = ET.SubElement(slot, "Attributes", {"x:id": "deviceData", "name": ins.name})
    ET.SubElement(dev, "UID", {"x:id": "uniqueID", "uid": _new_uid()})
    low_pp = (ppath or "").lower()
    ptype = ins.preset_type or (
        "clappreset" if low_pp.endswith(".clappreset") else
        "vstpreset" if low_pp.endswith(".vstpreset") else
        "dsppreset" if low_pp.endswith(".dsppreset") else "fxpreset"
    )
    ghost = ET.SubElement(slot, "Attributes", {"x:id": "ghostData", "presetType": ptype})
    ci_attrs = {"x:id": "classInfo", "classID": ins.class_id, "name": ins.name, "category": ins.category}
    if ins.sub_category:
        ci_attrs["subCategory"] = ins.sub_category
    ET.SubElement(ghost, "Attributes", ci_attrs)
    ET.SubElement(slot, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "1" if ins.preset_bytes else "0"})
    if ppath:
        ET.SubElement(slot, "String", {"x:id": "presetPath", "text": ppath})


def _append_channel_sends_xml(el: ET.Element, ch: SongChannelSpec, audio_dests: dict[str, str]) -> None:
    if not ch.sends:
        return
    sends_box = ET.SubElement(el, "Attributes", {"x:id": "Sends"})
    for idx, sd in enumerate(ch.sends, start=1):
        target_uid = audio_dests.get(sd.destination_name.lower())
        if sd.destination_name and target_uid is None:
            raise SongNotFoundError(f"Send destination channel not found: {sd.destination_name!r}")
        send_pan_val = ch.pan if sd.pan is None else sd.pan
        send_pan_str = format_s1_float32(pan_to_stored(send_pan_val))
        s_el = ET.SubElement(
            sends_box,
            "Attributes",
            {
                "name": f"Send{idx:02d}",
                "bypass": "1" if sd.bypassed else "0",
                "prefader": "1" if sd.pre_fader else "0",
                "level": format_s1_float32(gain_from_db(sd.level_db)),
                "pan": send_pan_str,
                "lockPan": "1" if sd.lock_pan else "0",
            },
        )
        c_attrs = {"x:id": "destination", "friendlyName": sd.destination_name}
        if target_uid:
            c_attrs["objectID"] = f"{target_uid}/Input"
        ET.SubElement(s_el, "Connection", c_attrs)
        sp = ET.SubElement(
            s_el,
            "Attributes",
            {
                "x:id": "Panner",
                "panX1": send_pan_str,
                "panX2": "0",
                "panWidth": "1",
                "stereoMode": "0",
                "spatialObjectMode": "0",
                "panMode": "1" if ch.format.lower() == "mono" else "2",
                "name": "Panner",
            },
        )
        ET.SubElement(sp, "UID", {"x:id": "uniqueID", "uid": _new_uid()})
    ET.SubElement(sends_box, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "0"})


def _append_channel_panner_and_fx(
    el: ET.Element,
    ch: SongChannelSpec,
    pan_x1: float,
    pan_str: str,
    audio_dests: dict[str, str],
) -> None:
    dual = ch.pan_stereo_mode == 1 or ch.pan_right is not None
    pan_x2 = pan_to_stored(1.0 if ch.pan_right is None else ch.pan_right) if dual else 0.0
    panner = ET.SubElement(
        el,
        "Attributes",
        {
            "x:id": "Panner",
            "panX1": pan_str,
            "panX2": format_s1_float32(pan_x2) if dual else "0",
            "panWidth": format_s1_float32(abs(pan_x1 - pan_x2)) if dual else "1",
            "stereoMode": "1" if dual else str(ch.pan_stereo_mode),
            "spatialObjectMode": "0",
            "panMode": "1" if ch.format.lower() == "mono" else "2",
            "name": "Panner",
        },
    )
    ET.SubElement(panner, "UID", {"x:id": "uniqueID", "uid": _new_uid()})
    _append_channel_sends_xml(el, ch, audio_dests)
    ET.SubElement(
        el,
        "Attributes",
        {
            "x:id": "InputFX",
            "gain": format_s1_float32(ch.input_gain_db),
            "invertPhaseL": "1" if ch.invert_phase_l else "0",
            "invertPhaseR": "1" if ch.invert_phase_r else "0",
        },
    )
    if ch.kind == "AudioGroupChannel":
        mix_fx = ET.SubElement(el, "Attributes", {"x:id": "AudioBusMixFX", "passThrough": "1"})
        ET.SubElement(mix_fx, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "0"})


def _render_channel_xml(
    ch: SongChannelSpec,
    uid: str,
    out_uid: str | None,
    out_label: str,
    audio_dests: dict[str, str],
    vca_by_name: dict[str, str],
    used_paths: set[str],
    staged_presets: list[tuple[str, bytes]],
) -> str:
    ch.validate()
    is_vca = ch.kind in _VCA_KINDS
    pan_x1 = pan_to_stored(ch.pan)
    pan_str = format_s1_float32(pan_x1)
    attrs: dict[str, str] = {
        "gain": format_s1_float32(gain_from_db(ch.volume_db)),
        "iconid": "",
        "name": ch.name,
        "label": ch.name,
        "mute": "1" if ch.muted else "0",
        "solo": "1" if ch.solo else ("2" if is_vca else "0"),
        "soloSafe": "0",
        "color": (rgb_to_presonus_color(ch.color) or _UNASSIGNED_COLOR) if ch.color else _UNASSIGNED_COLOR,
    }
    if not is_vca and ch.kind != "AudioOutputChannel":
        attrs["pan"] = pan_str
    elif ch.kind == "AudioOutputChannel":
        attrs["meteringPosition"] = "0"
    el = ET.Element(ch.kind, attrs)
    if not is_vca:
        ET.SubElement(el, "SpeakerSetup", {"x:id": "speakerType", "type": ch.format})
    ET.SubElement(el, "UID", {"x:id": "uniqueID", "uid": uid})
    if out_label and not is_vca and ch.kind != "AudioOutputChannel":
        c_attrs = {"x:id": "destination", "friendlyName": out_label}
        if out_uid:
            c_attrs["objectID"] = f"{out_uid}/Input"
        ET.SubElement(el, "Connection", c_attrs)
    if not is_vca:
        for cid, subset in (
            ("Inserts", [i for i in ch.inserts if not i.post_fader]),
            ("PostFaderInserts", [i for i in ch.inserts if i.post_fader]),
        ):
            if not subset and cid == "PostFaderInserts":
                continue
            box = ET.SubElement(el, "Attributes", {"x:id": cid})
            for idx, ins in enumerate(subset, start=1):
                _stage_one_insert_xml(box, ch.name, idx, ins, used_paths, staged_presets)
            ET.SubElement(box, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "0"})
    if not is_vca and ch.kind != "AudioOutputChannel":
        _append_channel_panner_and_fx(el, ch, pan_x1, pan_str, audio_dests)
    if ch.vca_parent:
        v_uid = vca_by_name.get(ch.vca_parent.lower())
        if v_uid is None:
            raise SongNotFoundError(f"VCA parent channel not found: {ch.vca_parent!r}")
        vca_box = ET.SubElement(el, "Attributes", {"x:id": "VCATarget", "diffToMaster": "0"})
        ET.SubElement(
            vca_box,
            "Connection",
            {"x:id": "vcaTarget", "friendlyName": ch.vca_parent, "objectID": f"{v_uid}/Output"},
        )
    return _render_element_block(el, indent="\t\t\t")


def _insert_channel_into_mixer_xml(xml_text: str, group_name: str, channel_xml: str) -> str:
    for s, e, ot in find_all_balanced_blocks(xml_text, "ChannelGroup"):
        if (extract_xml_attr(ot, "name") or "").lower() != group_name.lower():
            continue
        if ot.endswith("/>"):
            repl = expand_self_closing_block(ot, channel_xml, close_indent="\t\t")
        else:
            close_idx = xml_text.rfind("</ChannelGroup>", s, e)
            if close_idx < 0:
                raise SongCorruptFileError("Malformed <ChannelGroup> missing closing tag")
            repl = xml_text[s:close_idx] + channel_xml + xml_text[close_idx:e]
        return xml_text[:s] + repl + xml_text[e:]

    grp_xml = f'\t\t<ChannelGroup name="{xml_escape_attr(group_name)}" flags="1">\r\n{channel_xml}\t\t</ChannelGroup>\r\n'
    for s, _e, ot in find_all_balanced_blocks(xml_text, "ChannelGroup"):
        if (extract_xml_attr(ot, "name") or "").lower() in ("audiooutput", "outputs"):
            return xml_text[:s] + grp_xml + xml_text[s:]
    for s, e, ot in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(ot, "x:id") != "channels":
            continue
        if ot.endswith("/>"):
            return xml_text[:s] + expand_self_closing_block(ot, grp_xml, close_indent="\t") + xml_text[e:]
        close_idx = xml_text.rfind("</Attributes>", s, e)
        if close_idx < 0:
            raise SongCorruptFileError("Malformed <Attributes x:id='channels'> missing closing tag")
        return xml_text[:close_idx] + grp_xml + xml_text[close_idx:]

    close_mixer = xml_text.rfind("</AudioMixer>")
    if close_mixer >= 0:
        return xml_text[:close_mixer] + grp_xml + xml_text[close_mixer:]
    raise SongNotFoundError(f"Could not locate channels container in {_AUDIOMIXER_ENTRY}")


def _register_console_visibility_xml(txt: str, ch_uid: str) -> str:
    hex_uid = xml_escape_attr(ch_uid.strip("{}").replace("-", "").upper())
    orders = [int(m.group(1)) for m in _ORDER_ATTR_RE.finditer(txt)]
    next_order = (max(orders) + 1) if orders else 0

    edits: list[tuple[int, int, str]] = []
    for s, e, ot in find_all_balanced_blocks(txt, "Attributes"):
        if extract_xml_attr(ot, "x:id") != "channelSettings":
            continue
        sec_xml = (
            f'\t\t<Section path="{hex_uid}">\r\n'
            f'\t\t\t<Attributes visible="1" expanded="0" order="{next_order}"/>\r\n'
            "\t\t</Section>\r\n"
        )
        if ot.endswith("/>"):
            edits.append((s, e, expand_self_closing_block(ot, sec_xml, close_indent="\t")))
        else:
            ci = txt.rfind("</Attributes>", s, e)
            edits.append((ci, ci, sec_xml))
        break

    for s, e, ot in find_all_balanced_blocks(txt, "List"):
        if extract_xml_attr(ot, "x:id") != "visible":
            continue
        uid_xml = f'\t\t\t\t<UID uid="{xml_escape_attr(ch_uid)}"/>\r\n'
        if ot.endswith("/>"):
            edits.append((s, e, expand_self_closing_block(ot, uid_xml, close_indent="\t\t\t")))
        else:
            ci = txt.rfind("</List>", s, e)
            edits.append((ci, ci, uid_xml))
    return replace_spans(txt, edits) if edits else txt


def _resolve_output_target(
    explicit_output: str | None,
    ch_spec: SongChannelSpec,
    folder_bus_uid: str | None,
    audio_dests: dict[str, str],
    by_uid_label: dict[str, str],
) -> tuple[str | None, str]:
    if explicit_output is not None:
        if explicit_output == "":
            return None, ""
        uid = audio_dests.get(explicit_output.lower())
        if uid is None:
            raise SongNotFoundError(f"Output destination channel not found: {explicit_output!r}")
        return uid, explicit_output
    if ch_spec.output_name and ch_spec.output_name != "Main":
        uid = audio_dests.get(ch_spec.output_name.lower())
        if uid is None:
            raise SongNotFoundError(f"Output destination channel not found: {ch_spec.output_name!r}")
        return uid, ch_spec.output_name
    if folder_bus_uid and folder_bus_uid in by_uid_label:
        return folder_bus_uid, by_uid_label[folder_bus_uid]
    if not ch_spec.output_name:
        return None, ""
    return audio_dests.get(ch_spec.output_name.lower()), ch_spec.output_name


def add_audio_track(
    buf: SongBuffer,
    spec: SongTrackSpec,
    *,
    output_name: str | None = None,
    document_path: str | None = None,
) -> tuple[str, str]:
    """Surgically add an Audio ``MediaTrack`` + ``AudioTrackChannel`` (+ clips/inserts/sends) atomically."""
    if not buf.has_entry(_SONG_XML_ENTRY) or not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError("Archive must contain Song/song.xml and Devices/audiomixer.xml")
    for clip in spec.clips:
        clip.validate()
    ch_spec = spec.channel or SongChannelSpec(
        name=spec.name,
        kind="AudioTrackChannel",
        group_name="AudioTrack",
        format=spec.format,
        color=spec.color,
    )
    ch_spec.validate()

    song_xml = buf.read_text(_SONG_XML_ENTRY)
    mixer_xml = buf.read_text(_AUDIOMIXER_ENTRY)
    audio_dests, vca_by_name, by_uid_label = _scan_mixer_channels(mixer_xml)

    parent_tid: str | None = None
    folder_bus_uid: str | None = None
    if spec.parent_folder:
        parent_tid, folder_bus_uid, _, _ = _find_folder_insertion(song_xml, spec.parent_folder)

    out_uid, out_label = _resolve_output_target(output_name, ch_spec, folder_bus_uid, audio_dests, by_uid_label)
    track_id = _new_uid()
    ch_uid = ch_spec.uid or _new_uid()
    used_paths = {n.lower() for n in buf.list_entries()}
    staged_presets: list[tuple[str, bytes]] = []

    ch_xml = _render_channel_xml(
        ch_spec, ch_uid, out_uid, out_label, audio_dests, vca_by_name, used_paths, staged_presets
    )
    updated_mixer = _insert_channel_into_mixer_xml(mixer_xml, ch_spec.group_name or "AudioTrack", ch_xml)
    updated_console = (
        _register_console_visibility_xml(buf.read_text(_MIXERCONSOLE_ENTRY), ch_uid)
        if buf.has_entry(_MIXERCONSOLE_ENTRY)
        else None
    )

    # Stage mediapool + song + mixer + console purely in memory; commit only after all succeed
    orig_mp = buf.read_text(_MEDIAPOOL_ENTRY) if buf.has_entry(_MEDIAPOOL_ENTRY) else None
    updated_mp, clip_ids = stage_audio_media_xml(orig_mp, spec.clips, document_path=document_path)
    tempo_bpm = _extract_initial_bpm(song_xml)
    track_xml = _render_media_track_xml(
        spec, track_id, ch_uid, _next_media_track_number(song_xml), parent_tid, clip_ids, tempo_bpm
    )
    updated_song = _insert_track_into_song_xml(song_xml, track_xml, spec.parent_folder)
    for ppath, pbytes in staged_presets:
        buf.write_bytes(ppath, pbytes)
    if updated_mp is not None and updated_mp != orig_mp:
        buf.write_text(_MEDIAPOOL_ENTRY, updated_mp)
    buf.write_text(_SONG_XML_ENTRY, updated_song)
    buf.write_text(_AUDIOMIXER_ENTRY, updated_mixer)
    if updated_console is not None:
        buf.write_text(_MIXERCONSOLE_ENTRY, updated_console)
    return track_id, ch_uid


def add_folder(
    buf: SongBuffer,
    name: str,
    *,
    bus_channel: SongChannelSpec | None = None,
    parent_folder: str | None = None,
    color: str | None = None,
    expanded: bool = True,
) -> tuple[str, str | None]:
    """Surgically add a plain or Bus-routed ``FolderTrack`` to an existing ``.song`` atomically."""
    if not buf.has_entry(_SONG_XML_ENTRY):
        raise SongNotFoundError(f"Missing {_SONG_XML_ENTRY} in archive")
    song_xml = buf.read_text(_SONG_XML_ENTRY)
    parent_tid: str | None = None
    if parent_folder:
        parent_tid, _, _, _ = _find_folder_insertion(song_xml, parent_folder)

    track_id = _new_uid()
    bus_uid: str | None = None
    updated_mixer: str | None = None
    updated_console: str | None = None
    staged_presets: list[tuple[str, bytes]] = []

    if bus_channel is not None:
        bus_channel.validate()
        if not buf.has_entry(_AUDIOMIXER_ENTRY):
            raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")
        mixer_xml = buf.read_text(_AUDIOMIXER_ENTRY)
        audio_dests, vca_by_name, by_uid_label = _scan_mixer_channels(mixer_xml)
        out_uid, out_label = _resolve_output_target(None, bus_channel, None, audio_dests, by_uid_label)
        bus_uid = bus_channel.uid or _new_uid()
        ch_xml = _render_channel_xml(
            bus_channel,
            bus_uid,
            out_uid,
            out_label,
            audio_dests,
            vca_by_name,
            {n.lower() for n in buf.list_entries()},
            staged_presets,
        )
        updated_mixer = _insert_channel_into_mixer_xml(mixer_xml, bus_channel.group_name or "AudioGroup", ch_xml)
        if buf.has_entry(_MIXERCONSOLE_ENTRY):
            updated_console = _register_console_visibility_xml(buf.read_text(_MIXERCONSOLE_ENTRY), bus_uid)

    attrs: dict[str, str] = {"version": "1", "trackID": track_id, "timeFormat": "2", "name": name}
    if parent_tid:
        attrs["parentFolder"] = parent_tid
    if color:
        attrs["color"] = rgb_to_presonus_color(color) or color
    el = ET.Element("FolderTrack", attrs)
    ET.SubElement(el, "Attributes", {"x:id": "AutomationRegionList", "visible": "0"})
    if expanded:
        ET.SubElement(el, "Attributes", {"x:id": "attributes", "expanded": "1"})
    if bus_uid:
        ET.SubElement(el, "UID", {"x:id": "channelID", "uid": bus_uid})
    updated_song = _insert_track_into_song_xml(song_xml, _render_element_block(el, indent="\t\t\t"), parent_folder)

    for ppath, pbytes in staged_presets:
        buf.write_bytes(ppath, pbytes)
    buf.write_text(_SONG_XML_ENTRY, updated_song)
    if updated_mixer is not None:
        buf.write_text(_AUDIOMIXER_ENTRY, updated_mixer)
    if updated_console is not None:
        buf.write_text(_MIXERCONSOLE_ENTRY, updated_console)
    return track_id, bus_uid


def rename_track(buf: SongBuffer, old_name: str, new_name: str, *, rename_channel: bool = True) -> int:
    """Rename matching track(s) in ``Song/song.xml`` and sync linked mixer channel labels & connections."""
    if not new_name.strip():
        raise SongValidationError("new_name cannot be empty")
    if not buf.has_entry(_SONG_XML_ENTRY):
        raise SongNotFoundError(f"Missing {_SONG_XML_ENTRY} in archive")
    song_xml = buf.read_text(_SONG_XML_ENTRY)
    needle = old_name.lower()
    edits: list[tuple[int, int, str]] = []
    linked_uids: set[str] = set()

    for tag in _TRACK_TAGS:
        for s, e, ot in find_all_balanced_blocks(song_xml, tag):
            if (extract_xml_attr(ot, "name") or "").lower() != needle:
                continue
            edits.append((s, s + len(ot), set_xml_attr(ot, "name", new_name)))
            cuid = _direct_channel_id(song_xml[s:e], ot)
            if cuid:
                linked_uids.add(cuid)
    if not edits:
        raise SongNotFoundError(f"Track not found: {old_name!r}")
    buf.write_text(_SONG_XML_ENTRY, replace_spans(song_xml, edits))

    if rename_channel and linked_uids and buf.has_entry(_AUDIOMIXER_ENTRY):
        mixer_xml = buf.read_text(_AUDIOMIXER_ENTRY)
        mx_edits: list[tuple[int, int, str]] = []
        for s, e, _tag, ot in find_channel_blocks(mixer_xml):
            uid = extract_direct_channel_uid(mixer_xml[s:e], ot)
            if uid and uid in linked_uids:
                upd_ot = set_xml_attr(ot, "label", new_name)
                if (extract_xml_attr(ot, "name") or "").lower() == needle:
                    upd_ot = set_xml_attr(upd_ot, "name", new_name)
                mx_edits.append((s, s + len(ot), upd_ot))
        for s, _e, ot in find_all_balanced_blocks(mixer_xml, "Connection"):
            oid = extract_xml_attr(ot, "objectID") or ""
            if oid.split("/", 1)[0] in linked_uids:
                mx_edits.append((s, s + len(ot), set_xml_attr(ot, "friendlyName", new_name)))
        if mx_edits:
            buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(mixer_xml, mx_edits))
    return len(edits)
