"""Deterministic XML document builders for zero-donor ``.song`` synthesis (L2W).

Targets the Fender Studio Pro 8 (``Document:FormatVersion="9"``) ``.song`` XML schema.
"""

from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET

from .._core.units import (
    format_s1_float32,
    gain_from_db,
    pan_to_stored,
    path_to_file_url,
    rgb_to_presonus_color,
    sanitize_preset_segment,
)
from .specs import (
    SongChannelSpec,
    SongClipSpec,
    SongInsertSpec,
    SongSessionSpec,
    SongTrackSpec,
)

_NS_NAMESPACE = uuid.UUID("72a9c4b0-5d91-4d8e-a41e-6f7a8b9c0d1e")
_TEMPO_END_INF = "1.7976931348623156386368421785227527018228425601508e+200"
_UNASSIGNED_COLOR = "\ufff900000000"


def deterministic_uid(kind: str, name: str, index: int) -> str:
    """Return a deterministic braced uppercase UUID for reproducible ``.song`` builds."""
    return "{" + str(uuid.uuid5(_NS_NAMESPACE, f"{kind}:{index}:{name}")).upper() + "}"


def _serialize_presonus_xml(root: ET.Element) -> bytes:
    """Serialize *root* with UTF-8 BOM, CRLF, tab indent, and PreSonus-native ``x:id`` attributes."""
    ET.indent(root, space="\t")
    body = ET.tostring(root, encoding="unicode").replace("\n", "\r\n")
    return ('\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n' + body + "\r\n").encode("utf-8")


def _tempo_envelope_value(bpm: float) -> str:
    """Encode BPM into Studio Pro's linear tempo envelope scale ``(bpm - 10) / 390``."""
    clamped = max(10.0, min(400.0, float(bpm)))
    return repr((clamped - 10.0) / 390.0)


def build_metainfo_xml(spec: SongSessionSpec) -> bytes:
    """Build ``metainfo.xml`` matching Fender Studio Pro 8 ``FormatVersion=9``."""
    root = ET.Element("MetaInformation")
    media_track_count = sum(1 for t in spec.tracks if t.tag == "MediaTrack")
    attrs = (
        ("Document:Notes", "notes.txt"),
        ("Media:Artist", spec.artist),
        ("Document:MimeType", "application/x.presonus-song"),
        ("Document:FormatVersion", "9"),
        ("Document:Title", spec.title),
        ("Document:Generator", spec.generator),
        ("Media:SampleRate", str(spec.sample_rate)),
        ("Media:FrameType", "1"),
        ("Media:Tempo", f"{spec.tempo_bpm:g}"),
        ("Media:TimeSignatureNumerator", str(spec.time_sig_num)),
        ("Media:TimeSignatureDenominator", str(spec.time_sig_den)),
        ("Media:KeySignature", "-"),
        ("Media:TrackCount", str(media_track_count)),
        ("Media:Length", f"{spec.length_seconds:g}"),
        ("Media:BitDepth", str(spec.bit_depth)),
        ("Media:TimeFormat", "2"),
    )
    for aid, val in attrs:
        ET.SubElement(root, "Attribute", {"id": aid, "value": val})
    return _serialize_presonus_xml(root)


def build_settings_xml() -> bytes:
    """Build minimal ``settings.xml``."""
    root = ET.Element("Settings", {"name": "Settings", "version": "1"})
    sec = ET.SubElement(root, "Section", {"path": "SoundVariations"})
    ET.SubElement(sec, "Attributes", {"version": "1"})
    return _serialize_presonus_xml(root)


def build_notepad_xml(channels: list[tuple[SongChannelSpec, str]]) -> bytes:
    """Build ``notepad.xml`` with one empty ``NotepadItem`` per mixer channel."""
    root = ET.Element("NotepadData")
    for ch, uid in channels:
        ET.SubElement(root, "NotepadItem", {"id": uid, "title": ch.name, "text": ""})
    return _serialize_presonus_xml(root)


def build_transport_xml(*, position: float = 0.0, loop_start: float = 0.0, loop_end: float = 0.0) -> bytes:
    """Build ``Devices/transportdevice.xml``."""
    root = ET.Element(
        "TransportDevice",
        {
            "position": format_s1_float32(position),
            "loopStart": format_s1_float32(loop_start),
            "loopEnd": format_s1_float32(loop_end),
            "activeZoneStart": "0",
            "activeZoneEnd": "356400",
            "loopActive": "0",
            "autoRecordIn": "0",
            "autoRecordOut": "0",
            "preroll": "0",
            "prerollBars": "1",
            "precount": "0",
            "postroll": "0",
            "postrollBars": "1",
        },
    )
    return _serialize_presonus_xml(root)


def build_transport_panel_xml() -> bytes:
    """Build ``Devices/transportpanel.xml``."""
    root = ET.Element("TransportPanel", {"primaryTimeFormat": "2", "secondaryTimeFormat": "0", "loopLengthFormat": "0"})
    return _serialize_presonus_xml(root)


def build_editgroupmanager_xml() -> bytes:
    """Build ``Devices/editgroupmanager.xml``."""
    root = ET.Element("EditGroupManager", {"groupsSuspended": "0"})
    ET.SubElement(root, "Attributes", {"x:id": "groups", "count": "0"})
    return _serialize_presonus_xml(root)


def build_mediapool_xml(
    clips: list[tuple[str, SongClipSpec]],
    *,
    document_path: str | None = None,
    use_counts: dict[str, int] | None = None,
) -> bytes:
    """Build ``Song/mediapool.xml`` matching FSP8 ``MediaFolder name="Audio"`` schema."""
    root = ET.Element("MediaPool")
    root_folder = ET.SubElement(root, "Attributes", {"x:id": "rootFolder"})
    if clips:
        audio_folder = ET.SubElement(root_folder, "MediaFolder", {"name": "Audio"})
        for media_id, clip in clips:
            uc = (use_counts or {}).get(media_id, 1)
            clip_attrs: dict[str, str] = {"mediaID": media_id, "useCount": str(uc)}
            if clip.peak is not None:
                clip_attrs["peak"] = format_s1_float32(clip.peak)
            item = ET.SubElement(audio_folder, "AudioClip", clip_attrs)
            ET.SubElement(item, "Url", {"x:id": "path", "type": "1", "url": path_to_file_url(clip.file_path)})
            ET.SubElement(
                item,
                "Attributes",
                {
                    "x:id": "format",
                    "frameCount": str(clip.frame_count),
                    "sampleRate": str(clip.sample_rate),
                    "numChannels": str(clip.channels),
                    "bitDepth": str(clip.bit_depth),
                },
            )
    if document_path:
        ET.SubElement(
            root,
            "Attributes",
            {"x:id": "documentPath", "type": "1", "url": path_to_file_url(document_path)},
        )
    return _serialize_presonus_xml(root)


def resolve_insert_preset_path(
    channel_name: str,
    slot_index: int,
    ins: SongInsertSpec,
    *,
    used_paths: set[str] | None = None,
) -> str | None:
    """Resolve a safe archive path for an insert's preset blob (separating pre/post-fader and avoiding collisions)."""
    if ins.preset_path:
        if used_paths is not None:
            used_paths.add(ins.preset_path.replace("\\", "/").lstrip("/").lower())
        return ins.preset_path
    if ins.preset_bytes is None:
        return None
    ext = sanitize_preset_segment(ins.preset_type or "fxpreset", fallback="fxpreset")
    safe_ch = sanitize_preset_segment(channel_name, fallback="Channel")
    safe_name = sanitize_preset_segment(ins.name, fallback="Insert")
    sub = "PostFader/" if ins.post_fader else ""
    candidate = f"Presets/Channels/{safe_ch}/{sub}{slot_index} - {safe_name}.{ext}"
    if used_paths is not None:
        taken_lc = {p.lower() for p in used_paths}
        suffix = 2
        while candidate.lower() in taken_lc:
            candidate = f"Presets/Channels/{safe_ch}/{sub}{slot_index} - {safe_name} ({suffix}).{ext}"
            suffix += 1
        used_paths.add(candidate.lower())
    return candidate


def _append_channel_sends(el: ET.Element, ch: SongChannelSpec, dest_uids: dict[str, str]) -> None:
    if not ch.sends:
        return
    sends_box = ET.SubElement(el, "Attributes", {"x:id": "Sends"})
    for idx, sd in enumerate(ch.sends, start=1):
        send_pan_val = ch.pan if sd.pan is None else sd.pan
        send_pan_stored = format_s1_float32(pan_to_stored(send_pan_val))
        s_el = ET.SubElement(
            sends_box,
            "Attributes",
            {
                "name": f"Send{idx:02d}",
                "bypass": "1" if sd.bypassed else "0",
                "prefader": "1" if sd.pre_fader else "0",
                "level": format_s1_float32(gain_from_db(sd.level_db)),
                "pan": send_pan_stored,
                "lockPan": "1" if sd.lock_pan else "0",
            },
        )
        c_attrs = {"x:id": "destination", "friendlyName": sd.destination_name}
        target_uid = dest_uids.get(sd.destination_name.lower())
        if target_uid:
            c_attrs["objectID"] = f"{target_uid}/Input"
        ET.SubElement(s_el, "Connection", c_attrs)
        sp = ET.SubElement(
            s_el,
            "Attributes",
            {
                "x:id": "Panner",
                "panX1": send_pan_stored,
                "panX2": "0",
                "panWidth": "1",
                "stereoMode": "0",
                "spatialObjectMode": "0",
                "panMode": "1" if ch.format.lower() == "mono" else "2",
                "name": "Panner",
            },
        )
        ET.SubElement(sp, "UID", {"x:id": "uniqueID", "uid": deterministic_uid("sendpan", f"{ch.name}:{idx}", idx)})
    ET.SubElement(sends_box, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "0"})


def _append_channel_inserts_and_sends(
    el: ET.Element,
    ch: SongChannelSpec,
    dest_uids: dict[str, str],
    used_preset_paths: set[str],
) -> None:
    pre_inserts = [ins for ins in ch.inserts if not ins.post_fader]
    post_inserts = [ins for ins in ch.inserts if ins.post_fader]
    for container_id, subset in (("Inserts", pre_inserts), ("PostFaderInserts", post_inserts)):
        if not subset and ch.kind != "AudioOutputChannel":
            continue
        box = ET.SubElement(el, "Attributes", {"x:id": container_id})
        for idx, ins in enumerate(subset, start=1):
            preset_path = resolve_insert_preset_path(ch.name, idx, ins, used_paths=used_preset_paths)
            slot_attrs: dict[str, str] = {"name": f"FX{idx:02d}"}
            if ins.disabled:
                slot_attrs["disabled"] = "1"
            if ins.bypassed:
                slot_attrs["bypass"] = "1"
            slot = ET.SubElement(box, "Attributes", slot_attrs)
            ET.SubElement(slot, "UID", {"x:id": "uniqueID", "uid": deterministic_uid("fxslot", f"{ch.name}:{idx}", idx)})
            if ins.class_id:
                ET.SubElement(slot, "UID", {"x:id": "deviceClassID", "uid": ins.class_id})
            dev = ET.SubElement(slot, "Attributes", {"x:id": "deviceData", "name": ins.name})
            ET.SubElement(dev, "UID", {"x:id": "uniqueID", "uid": deterministic_uid("fxdev", f"{ch.name}:{idx}", idx)})
            low_pp = (preset_path or "").lower()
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
            if preset_path:
                ET.SubElement(slot, "String", {"x:id": "presetPath", "text": preset_path})
        ET.SubElement(box, "Attributes", {"x:id": "Presets", "pname": "default", "dirty": "0"})

    if ch.kind in ("AudioTrackChannel", "AudioGroupChannel", "BusChannel", "AudioEffectChannel", "FXChannel"):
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
    _append_channel_sends(el, ch, dest_uids)


def _append_channel_xml(
    parent: ET.Element,
    ch: SongChannelSpec,
    uid: str,
    dest_uids: dict[str, str],
    used_preset_paths: set[str],
) -> None:
    is_vca = ch.kind in ("AudioVCAChannel", "VCAChannel")
    gain_str = format_s1_float32(gain_from_db(ch.volume_db))
    pan_x1_val = pan_to_stored(ch.pan)
    pan_stored_str = format_s1_float32(pan_x1_val)
    attrs: dict[str, str] = {
        "gain": gain_str,
        "iconid": "",
        "name": ch.name,
        "label": ch.name,
        "mute": "1" if ch.muted else "0",
        "solo": "1" if ch.solo else ("2" if is_vca else "0"),
        "soloSafe": "0",
        "color": (rgb_to_presonus_color(ch.color) or _UNASSIGNED_COLOR) if ch.color else _UNASSIGNED_COLOR,
    }
    if ch.kind != "AudioOutputChannel" and not is_vca:
        attrs["pan"] = pan_stored_str
    elif ch.kind == "AudioOutputChannel":
        attrs["meteringPosition"] = "0"
    el = ET.SubElement(parent, ch.kind, attrs)
    if not is_vca:
        ET.SubElement(el, "SpeakerSetup", {"x:id": "speakerType", "type": ch.format})
    ET.SubElement(el, "UID", {"x:id": "uniqueID", "uid": uid})
    if ch.kind != "AudioOutputChannel" and not is_vca:
        pan_mode = "1" if ch.format.lower() == "mono" else "2"
        dual = ch.pan_stereo_mode == 1 or ch.pan_right is not None
        if dual:
            pan_x2_val = pan_to_stored(1.0 if ch.pan_right is None else ch.pan_right)
            pan_x2_str = format_s1_float32(pan_x2_val)
            pan_width_str = format_s1_float32(abs(pan_x1_val - pan_x2_val))
            stereo_mode_str = "1"
        else:
            pan_x2_str, pan_width_str, stereo_mode_str = "0", "1", str(ch.pan_stereo_mode)
        panner = ET.SubElement(
            el,
            "Attributes",
            {
                "x:id": "Panner",
                "panX1": pan_stored_str,
                "panX2": pan_x2_str,
                "panWidth": pan_width_str,
                "stereoMode": stereo_mode_str,
                "spatialObjectMode": "0",
                "panMode": pan_mode,
                "name": "Panner",
            },
        )
        ET.SubElement(panner, "UID", {"x:id": "uniqueID", "uid": deterministic_uid("panner", ch.name, 0)})
        ET.SubElement(el, "Attributes", {"x:id": "Automation", "mode": "0"})
    if ch.output_name and ch.kind != "AudioOutputChannel" and not is_vca:
        conn_attrs = {"x:id": "destination", "friendlyName": ch.output_name}
        target_uid = dest_uids.get(ch.output_name.lower())
        if target_uid:
            conn_attrs["objectID"] = f"{target_uid}/Input"
        ET.SubElement(el, "Connection", conn_attrs)
    if ch.vca_parent:
        vca_box = ET.SubElement(el, "Attributes", {"x:id": "VCATarget", "diffToMaster": "0"})
        vca_attrs = {"x:id": "vcaTarget", "friendlyName": ch.vca_parent}
        vca_uid = dest_uids.get(ch.vca_parent.lower())
        if vca_uid:
            vca_attrs["objectID"] = f"{vca_uid}/Output"
        ET.SubElement(vca_box, "Connection", vca_attrs)
    if not is_vca:
        _append_channel_inserts_and_sends(el, ch, dest_uids, used_preset_paths)


def build_audiomixer_xml(channels: list[tuple[SongChannelSpec, str]]) -> bytes:
    """Build ``Devices/audiomixer.xml`` matching FSP8 ``<Attributes x:id="channels">`` nesting."""
    root = ET.Element("AudioMixer")
    channels_box = ET.SubElement(root, "Attributes", {"x:id": "channels", "name": "Channels", "flags": "1"})
    dest_uids = {ch.name.lower(): uid for ch, uid in channels}
    used_preset_paths: set[str] = set()
    groups: dict[str, list[tuple[SongChannelSpec, str]]] = {}
    for ch, uid in channels:
        groups.setdefault(ch.group_name or "Audio", []).append((ch, uid))
    for grp_name, members in groups.items():
        grp_el = ET.SubElement(channels_box, "ChannelGroup", {"name": grp_name, "flags": "1"})
        for ch, uid in members:
            _append_channel_xml(grp_el, ch, uid, dest_uids, used_preset_paths)
    ET.SubElement(
        root,
        "Attributes",
        {"x:id": "ListenBusManager", "useListenBus": "0", "soloThroughListenBus": "0", "prefaderListen": "1"},
    )
    return _serialize_presonus_xml(root)


def _append_volume_curve(ev_el: ET.Element, clip: SongClipSpec) -> None:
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


def _append_track_events(
    el: ET.Element,
    clips: tuple[SongClipSpec, ...],
    media_ids: list[str],
    tempo_bpm: float = 120.0,
) -> None:
    if not clips:
        return
    ev_box = ET.SubElement(el, "List", {"x:id": "Events"})
    for clip, media_id in zip(clips, media_ids, strict=False):
        use_seconds = (
            clip.length_seconds is not None
            or clip.start_seconds is not None
            or clip.offset_seconds is not None
        )
        ev_attrs: dict[str, str] = {"clipID": media_id}
        start_b = (
            clip.start_seconds * tempo_bpm / 60.0
            if clip.start_seconds is not None
            else clip.start_beat
        )
        if start_b != 0.0:
            ev_attrs["start"] = format_s1_float32(start_b)
        if use_seconds:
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
            len_b = clip.length_beats if clip.length_beats is not None else 4.0
            ev_attrs["length"] = format_s1_float32(len_b)
            if clip.offset_beats != 0.0:
                ev_attrs["offset"] = format_s1_float32(clip.offset_beats)
        ev_attrs["name"] = clip.name
        ev_attrs["speed"] = "1"
        ev_attrs["transpose"] = "0"
        ev_attrs["tune"] = "0"
        ev_attrs["normalize"] = "0"
        ev_attrs["modification"] = "0"
        if clip.muted:
            ev_attrs["mute"] = "1"
        ev_el = ET.SubElement(ev_box, "AudioEvent", ev_attrs)
        _append_volume_curve(ev_el, clip)


def _append_track_xml(
    parent: ET.Element,
    trk: SongTrackSpec,
    track_number: int,
    ch_uid: str | None,
    clip_ids: dict[int, list[str]],
    trk_idx: int,
    parent_folder_id: str | None = None,
    tempo_bpm: float = 120.0,
) -> ET.Element:
    track_uid = deterministic_uid("track", trk.name, trk_idx)
    attrs: dict[str, str] = {
        "version": "1",
        "trackID": track_uid,
        "timeFormat": "2",
        "name": trk.name,
    }
    if trk.tag == "MediaTrack":
        attrs = {
            "mediaType": trk.media_type,
            "tempoFollow": str(trk.tempo_follow),
            "materialMode": "0",
            "trackNumber": str(track_number),
            "layersFollow": "1",
            "followLayerName": "0",
            "followGlobalTransposition": "0",
            "version": "1",
            "trackID": track_uid,
            "timeFormat": "2",
            "name": trk.name,
            "mute": "1" if trk.muted else "0",
        }
    if parent_folder_id:
        attrs["parentFolder"] = parent_folder_id
    if trk.color:
        attrs["color"] = rgb_to_presonus_color(trk.color) or trk.color
    el = ET.SubElement(parent, trk.tag, attrs)
    if trk.tag == "FolderTrack":
        ET.SubElement(el, "Attributes", {"x:id": "AutomationRegionList", "visible": "0"})
        if trk.expanded:
            ET.SubElement(el, "Attributes", {"x:id": "attributes", "expanded": "1"})
        if ch_uid:
            ET.SubElement(el, "UID", {"x:id": "channelID", "uid": ch_uid})
        return el

    ET.SubElement(el, "SpeakerSetup", {"x:id": "trackFormat", "type": trk.format})
    if ch_uid:
        ET.SubElement(el, "UID", {"x:id": "channelID", "uid": ch_uid})
    if trk.hidden:
        ET.SubElement(el, "Attributes", {"x:id": "attributes", "hidden": "1"})
    _append_track_events(el, trk.clips, clip_ids.get(trk_idx, []), tempo_bpm=tempo_bpm)
    return el


def _append_time_context(root_attrs: ET.Element, spec: SongSessionSpec) -> None:
    tc = ET.SubElement(
        root_attrs,
        "Attributes",
        {
            "x:id": "timeContext",
            "sampleRate": str(spec.sample_rate),
            "frameType": "1",
            "frameOffset": "0",
            "timeOffset": "0",
            "barOffset": "0",
        },
    )
    tmap = ET.SubElement(tc, "TempoMap", {"x:id": "tempoMap"})
    env = ET.SubElement(tmap, "Attributes", {"x:id": "envelope"})
    ET.SubElement(env, "EnvelopePoint", {"value": _tempo_envelope_value(spec.tempo_bpm)})
    ET.SubElement(
        tmap,
        "TempoMapSegment",
        {
            "curveType": "0",
            "start": "0",
            "end": _TEMPO_END_INF,
            "tempo": repr(60.0 / spec.tempo_bpm),
        },
    )
    ts_map = ET.SubElement(tc, "TimeSignatureMap", {"x:id": "timeSignatureMap"})
    ET.SubElement(
        ts_map,
        "TimeSignatureMapSegment",
        {"start": "0", "numerator": str(spec.time_sig_num), "denominator": str(spec.time_sig_den), "type": "0"},
    )
    ks_map = ET.SubElement(tc, "KeySignatureMap", {"x:id": "keySignatureMap"})
    ET.SubElement(ks_map, "Attributes", {"root": "0", "scale": "", "start": "0", "anchor": "1"})
    tz_map = ET.SubElement(tc, "TimeZoneMap", {"x:id": "timeZoneMap"})
    ET.SubElement(tz_map, "TimeZone", {"start": "0", "end": f"{spec.length_seconds + 16.0:g}", "name": ""})


def build_song_xml(
    spec: SongSessionSpec,
    track_channel_uids: dict[int, str],
    clip_ids_by_track: dict[int, list[str]],
) -> bytes:
    """Build ``Song/song.xml`` matching Fender Studio Pro 8 ``Root`` & ``timeContext`` schema."""
    root = ET.Element("Song", {"popup": "0", "copyrighted": "0", "masterWithEffects": "1"})
    root_attrs = ET.SubElement(
        root,
        "Attributes",
        {
            "x:id": "Root",
            "defaultTimeFormat": "2",
            "stretch": "1",
            "envelopeVisibility": "1",
            "timeFormat": "0",
            "length": f"{spec.length_seconds:g}",
        },
    )
    _append_time_context(root_attrs, spec)
    if spec.bit_depth != 24:
        ET.SubElement(root_attrs, "Attributes", {"x:id": "attributes", "recordResolution": str(spec.bit_depth)})

    tracks_box = ET.SubElement(root_attrs, "List", {"x:id": "Tracks"})
    m_track = ET.SubElement(tracks_box, "MarkerTrack", {"version": "1", "timeFormat": "2"})
    ET.SubElement(m_track, "Attributes", {"x:id": "attributes", "hidden": "0" if spec.markers else "1"})
    end_beats = max(4.0, round(spec.length_seconds * spec.tempo_bpm / 60.0, 4))
    ET.SubElement(m_track, "MarkerEvent", {"markerStop": "0", "markerType": "2", "timeFormat": "2", "name": "Start"})
    ET.SubElement(
        m_track,
        "MarkerEvent",
        {"markerStop": "0", "markerType": "3", "start": f"{end_beats:g}", "timeFormat": "2", "name": "End"},
    )
    for mk in spec.markers:
        mk_attrs = {"markerStop": "0", "markerType": mk.marker_type, "timeFormat": "2", "name": mk.name}
        if mk.start_beat != 0.0:
            mk_attrs["start"] = format_s1_float32(mk.start_beat)
        ET.SubElement(m_track, "MarkerEvent", mk_attrs)

    folder_uids: dict[str, str] = {}
    media_track_num = 0
    for idx, trk in enumerate(spec.tracks):
        pf_id = folder_uids.get(trk.parent_folder.lower()) if trk.parent_folder else None
        if trk.tag == "MediaTrack":
            media_track_num += 1
        trk_el = _append_track_xml(
            tracks_box,
            trk,
            media_track_num if trk.tag == "MediaTrack" else (idx + 1),
            track_channel_uids.get(idx),
            clip_ids_by_track,
            idx,
            parent_folder_id=pf_id,
            tempo_bpm=spec.tempo_bpm,
        )
        if trk.tag == "FolderTrack":
            folder_uids[trk.name.lower()] = trk_el.attrib["trackID"]

    return _serialize_presonus_xml(root)
