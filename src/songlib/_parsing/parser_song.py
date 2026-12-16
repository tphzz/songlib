"""Parsers for ``metainfo.xml``, ``Devices/transportdevice.xml``, ``Song/song.xml``, and notes (L2R)."""

from __future__ import annotations

from dataclasses import replace
import math
import xml.etree.ElementTree as ET

from .._core.archive import SongArchive
from .._core.models import (
    SongArrangerSection,
    SongChannel,
    SongChannelNote,
    SongChordEvent,
    SongCorruptFileError,
    SongEditGroup,
    SongInfo,
    SongMarker,
    SongMediaClip,
    SongMidiNote,
    SongMusicPerformance,
    SongTimelineEvent,
    SongTrack,
    SongTrackLayer,
    SongTransportState,
)
from .._core.units import db_from_gain, normalize_color
from .._core.xml_codec import by_xid, kids, parse_presonus_xml, walk
from .timeline import SongTimeline


def _opt_float(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _opt_int(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        return int(val) if math.isfinite(val) else None
    except (ValueError, OverflowError):
        return None


def parse_metainfo(archive: SongArchive, warnings: list[str]) -> dict[str, str]:
    """Read key-value metadata attributes from ``metainfo.xml``."""
    xml_text = archive.read_text_or_none("metainfo.xml")
    if not xml_text:
        return {}
    try:
        root = parse_presonus_xml(xml_text, label="metainfo.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return {}
    meta: dict[str, str] = {}
    for elem in walk(root, "Attribute"):
        aid = elem.attrib.get("id")
        val = elem.attrib.get("value", "")
        if aid:
            meta[aid] = val
    return meta


def parse_transport(archive: SongArchive, warnings: list[str]) -> SongTransportState | None:
    """Parse playhead and loop locators from ``Devices/transportdevice.xml``."""
    xml_text = archive.read_text_or_none("Devices/transportdevice.xml")
    if not xml_text:
        return None
    try:
        root = parse_presonus_xml(xml_text, label="Devices/transportdevice.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return None

    pos = _opt_float(root.attrib.get("position"))
    loop_start = _opt_float(root.attrib.get("loopStart"))
    loop_end = _opt_float(root.attrib.get("loopEnd"))
    loop_active = root.attrib.get("loopActive") == "1"

    for elem in walk(root):
        if pos is None and "position" in elem.attrib:
            pos = _opt_float(elem.attrib.get("position"))
        if loop_start is None and "loopStart" in elem.attrib:
            loop_start = _opt_float(elem.attrib.get("loopStart"))
        if loop_end is None and "loopEnd" in elem.attrib:
            loop_end = _opt_float(elem.attrib.get("loopEnd"))
        if "loopActive" in elem.attrib:
            loop_active = elem.attrib.get("loopActive") == "1"

    return SongTransportState(
        position_seconds=pos or 0.0,
        loop_start_seconds=loop_start or 0.0,
        loop_end_seconds=loop_end or 0.0,
        loop_active=loop_active,
    )


def parse_notes(archive: SongArchive, warnings: list[str]) -> tuple[str, tuple[SongChannelNote, ...]]:
    """Read free-form ``notes.txt`` and per-channel ``notepad.xml`` entries."""
    notes_text = archive.read_text_or_none("notes.txt") or ""
    xml_text = archive.read_text_or_none("notepad.xml")
    if not xml_text:
        return notes_text, ()
    try:
        root = parse_presonus_xml(xml_text, label="notepad.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return notes_text, ()
    channel_notes: list[SongChannelNote] = []
    for elem in walk(root):
        text = elem.attrib.get("text")
        if text is None:
            text = elem.text.strip() if elem.text else ""
        ch = elem.attrib.get("title") or elem.attrib.get("channel") or elem.attrib.get("name") or elem.attrib.get("id") or ""
        if ch and text:
            channel_notes.append(SongChannelNote(channel=ch, text=text))
    return notes_text, tuple(channel_notes)


_EVENT_TAGS: frozenset[str] = frozenset({
    "AudioEvent", "MusicPart", "AudioPart", "PatternEvent", "ArrangerEvent", "ChordEvent",
})


def _is_timeline_event(elem: ET.Element) -> bool:
    return elem.tag in _EVENT_TAGS or "start" in elem.attrib or "clipID" in elem.attrib


def _parse_volume_curve(
    ev_elem: ET.Element,
    time_fmt: str | None,
    timeline: SongTimeline,
) -> tuple[
    float | None,
    float | None,
    float | None,
    float | None,
    float | None,
    int | None,
    int | None,
    float | None,
    float | None,
]:
    vol_curve = by_xid(ev_elem, "volumeCurve")
    gain_lin = _opt_float(vol_curve.attrib.get("level")) if vol_curve is not None else None
    if gain_lin is None:
        gain_lin = _opt_float(ev_elem.attrib.get("gain"))
    fi_raw = _opt_float(vol_curve.attrib.get("fadeIn.length")) if vol_curve is not None else None
    if fi_raw is None:
        fi_raw = _opt_float(ev_elem.attrib.get("fadeIn"))
    fo_raw = _opt_float(vol_curve.attrib.get("fadeOut.length")) if vol_curve is not None else None
    if fo_raw is None:
        fo_raw = _opt_float(ev_elem.attrib.get("fadeOut"))
    if time_fmt == "0":
        fi_s, fo_s = fi_raw, fo_raw
        fi_b = round(timeline.seconds_to_beats(fi_s), 6) if fi_s is not None else None
        fo_b = round(timeline.seconds_to_beats(fo_s), 6) if fo_s is not None else None
    else:
        fi_b, fo_b = fi_raw, fo_raw
        fi_s = round(timeline.beats_to_seconds(fi_b), 6) if fi_b is not None else None
        fo_s = round(timeline.beats_to_seconds(fo_b), 6) if fo_b is not None else None
    return (
        gain_lin,
        fi_b,
        fo_b,
        fi_s,
        fo_s,
        _opt_int(vol_curve.attrib.get("fadeIn.type")) if vol_curve is not None else None,
        _opt_int(vol_curve.attrib.get("fadeOut.type")) if vol_curve is not None else None,
        _opt_float(vol_curve.attrib.get("fadeIn.bend")) if vol_curve is not None else None,
        _opt_float(vol_curve.attrib.get("fadeOut.bend")) if vol_curve is not None else None,
    )


def _build_timeline_event(
    ev_elem: ET.Element,
    timeline: SongTimeline,
    media_by_id: dict[str, SongMediaClip],
    performances: dict[str, SongMusicPerformance],
) -> SongTimelineEvent:
    # In FSP8, AudioEvent/@start is in track timeline units (beats), while length/offset
    # and volumeCurve fade lengths are in seconds when timeFormat="0".
    start_b = _opt_float(ev_elem.attrib.get("start")) or 0.0
    raw_len = _opt_float(ev_elem.attrib.get("length")) or 0.0
    raw_off = _opt_float(ev_elem.attrib.get("offset")) or 0.0
    time_fmt = ev_elem.attrib.get("timeFormat")
    start_s = timeline.beats_to_seconds(start_b)
    if time_fmt == "0":
        length_s = max(0.0, raw_len)
        len_b = round(max(0.0, timeline.seconds_to_beats(start_s + length_s) - start_b), 6)
        off_s: float | None = raw_off
        off_b = round(timeline.seconds_to_beats(raw_off), 6) if raw_off else 0.0
    else:
        len_b = raw_len
        length_s = round(max(0.0, timeline.beats_to_seconds(start_b + len_b) - start_s), 6)
        off_b = raw_off
        off_s = round(timeline.beats_to_seconds(raw_off), 6) if raw_off else None
    bar, beat = timeline.beats_to_bar_beat(start_b)
    clip_id = ev_elem.attrib.get("clipID")

    file_path: str | None = None
    notes: tuple[SongMidiNote, ...] = ()
    clip = media_by_id.get(clip_id) if clip_id else None
    if clip is not None:
        file_path = clip.file_path
        if clip.data_path and clip.data_path in performances:
            notes = performances[clip.data_path].notes

    gain_lin, fi_b, fo_b, fi_s, fo_s, fi_t, fo_t, fi_bend, fo_bend = _parse_volume_curve(
        ev_elem, time_fmt, timeline
    )
    return SongTimelineEvent(
        event_type=ev_elem.tag,
        name=ev_elem.attrib.get("name", ""),
        start_beat=start_b,
        length_beats=len_b,
        start_seconds=start_s,
        length_seconds=length_s,
        bar=bar,
        beat=beat,
        clip_id=clip_id,
        file_path=file_path,
        clip_offset_beats=off_b,
        clip_offset_seconds=off_s,
        muted=ev_elem.attrib.get("mute") == "1",
        color=normalize_color(ev_elem.attrib.get("color")),
        gain_linear=gain_lin,
        gain_db=db_from_gain(gain_lin) if gain_lin is not None else None,
        fade_in_beats=fi_b,
        fade_out_beats=fo_b,
        fade_in_seconds=fi_s,
        fade_out_seconds=fo_s,
        fade_in_type=fi_t,
        fade_out_type=fo_t,
        fade_in_bend=fi_bend,
        fade_out_bend=fo_bend,
        modification_id=_opt_int(ev_elem.attrib.get("modification")),
        notes=notes,
    )


def _parse_track_layers_and_events(
    track_elem: ET.Element,
    timeline: SongTimeline,
    media_by_id: dict[str, SongMediaClip],
    performances: dict[str, SongMusicPerformance],
) -> tuple[tuple[SongTrackLayer, ...], tuple[SongTimelineEvent, ...]]:
    layers_node = by_xid(track_elem, "Layers")
    layers: list[SongTrackLayer] = []
    if layers_node is not None:
        active_id = _opt_int(layers_node.attrib.get("activeLayer"))
        for idx, layer_elem in enumerate(kids(layers_node)):
            lid = _opt_int(layer_elem.attrib.get("id"))
            layer_id = lid if lid is not None else idx
            ev_container = by_xid(layer_elem, "Events")
            if ev_container is None:
                ev_container = layer_elem
            evs = tuple(
                _build_timeline_event(e, timeline, media_by_id, performances)
                for e in kids(ev_container)
                if _is_timeline_event(e)
            )
            layers.append(
                SongTrackLayer(
                    layer_id=layer_id,
                    name=layer_elem.attrib.get("layerName", f"Layer {layer_id + 1}"),
                    active=(active_id == layer_id) if active_id is not None else (idx == 0),
                    events=evs,
                )
            )

    direct_events: list[SongTimelineEvent] = []
    track_events = by_xid(track_elem, "Events")
    if track_events is not None:
        for e in kids(track_events):
            if _is_timeline_event(e):
                direct_events.append(_build_timeline_event(e, timeline, media_by_id, performances))
    if not direct_events and layers:
        active_layers = [ly for ly in layers if ly.active]
        chosen = active_layers[0] if active_layers else layers[0]
        direct_events.extend(chosen.events)

    return tuple(layers), tuple(direct_events)


def _parse_single_track(
    elem: ET.Element,
    index: int,
    parent_folder: str | None,
    timeline: SongTimeline,
    media_by_id: dict[str, SongMediaClip],
    performances: dict[str, SongMusicPerformance],
) -> SongTrack:
    ch_node = by_xid(elem, "channelID")
    channel_id = ch_node.attrib.get("uid") if ch_node is not None else elem.attrib.get("channelID")
    fmt_node = by_xid(elem, "trackFormat")
    track_format = fmt_node.attrib.get("type") if fmt_node is not None else None
    attr_node = by_xid(elem, "attributes")
    hidden = attr_node.attrib.get("hidden") == "1" if attr_node is not None else elem.attrib.get("hidden") == "1"
    if elem.tag == "FolderTrack":
        expanded = attr_node.attrib.get("expanded") == "1" if attr_node is not None else False
    else:
        expanded = True
    parent_folder_id = elem.attrib.get("parentFolder")
    raw_groups = elem.attrib.get("groups", "").strip()
    trk_groups = tuple(g for g in raw_groups.replace(",", " ").split() if g) if raw_groups else ()
    layers, events = _parse_track_layers_and_events(elem, timeline, media_by_id, performances)
    return SongTrack(
        index=index,
        tag=elem.tag,
        name=elem.attrib.get("name", ""),
        media_type=elem.attrib.get("mediaType"),
        track_number=_opt_int(elem.attrib.get("trackNumber")) or (index + 1),
        track_id=elem.attrib.get("trackID"),
        channel_id=channel_id,
        track_format=track_format,
        color=normalize_color(elem.attrib.get("color")),
        muted=elem.attrib.get("mute") == "1",
        hidden=hidden,
        expanded=expanded,
        parent_folder=parent_folder,
        parent_folder_id=parent_folder_id,
        groups=trk_groups,
        layers=layers,
        events=events,
    )


def _collect_tracks_recursive(
    container: ET.Element,
    parent_folder: str | None,
    out: list[SongTrack],
    timeline: SongTimeline,
    media_by_id: dict[str, SongMediaClip],
    performances: dict[str, SongMusicPerformance],
) -> None:
    for child in kids(container):
        if not child.tag.endswith("Track"):
            continue
        trk = _parse_single_track(child, len(out), parent_folder, timeline, media_by_id, performances)
        out.append(trk)
        sub_tracks = by_xid(child, "Tracks")
        if sub_tracks is not None:
            _collect_tracks_recursive(sub_tracks, trk.name or parent_folder, out, timeline, media_by_id, performances)


def _parse_markers(song_root: ET.Element, timeline: SongTimeline) -> tuple[SongMarker, ...]:
    markers: list[SongMarker] = []
    for m_elem in walk(song_root, "MarkerEvent"):
        sb = _opt_float(m_elem.attrib.get("start")) or 0.0
        bar, beat = timeline.beats_to_bar_beat(sb)
        markers.append(
            SongMarker(
                name=m_elem.attrib.get("name", ""),
                start_beat=sb,
                start_seconds=timeline.beats_to_seconds(sb),
                bar=bar,
                beat=beat,
                marker_type=m_elem.attrib.get("markerType") or m_elem.attrib.get("type", "0"),
            )
        )
    markers.sort(key=lambda m: m.start_beat)
    return tuple(markers)


def _parse_arranger_sections(song_root: ET.Element, timeline: SongTimeline) -> tuple[SongArrangerSection, ...]:
    sections: list[SongArrangerSection] = []
    for arr_track in walk(song_root, "ArrangerTrack"):
        ev_box = by_xid(arr_track, "Events")
        if ev_box is None:
            ev_box = arr_track
        for ev in kids(ev_box):
            if "start" not in ev.attrib:
                continue
            sb = _opt_float(ev.attrib.get("start")) or 0.0
            lb = _opt_float(ev.attrib.get("length")) or 0.0
            ss = timeline.beats_to_seconds(sb)
            es = timeline.beats_to_seconds(sb + lb)
            bar, beat = timeline.beats_to_bar_beat(sb)
            sections.append(
                SongArrangerSection(
                    name=ev.attrib.get("name", ""),
                    start_beat=sb,
                    length_beats=lb,
                    start_seconds=ss,
                    length_seconds=round(max(0.0, es - ss), 6),
                    bar=bar,
                    beat=beat,
                )
            )
    sections.sort(key=lambda s: s.start_beat)
    return tuple(sections)


def _parse_chords(song_root: ET.Element) -> tuple[SongChordEvent, ...]:
    chords: list[SongChordEvent] = []
    for ch_track in walk(song_root, "ChordTrack"):
        ev_box = by_xid(ch_track, "Events")
        if ev_box is None:
            ev_box = ch_track
        for ev in kids(ev_box):
            if "start" not in ev.attrib:
                continue
            chords.append(
                SongChordEvent(
                    name=ev.attrib.get("name") or ev.attrib.get("chord", ""),
                    start_beat=_opt_float(ev.attrib.get("start")) or 0.0,
                    length_beats=_opt_float(ev.attrib.get("length")) or 0.0,
                )
            )
    chords.sort(key=lambda c: c.start_beat)
    return tuple(chords)


def parse_tracks_and_special(
    song_root: ET.Element,
    timeline: SongTimeline,
    media_by_id: dict[str, SongMediaClip],
    performances: dict[str, SongMusicPerformance],
) -> tuple[
    tuple[SongTrack, ...],
    tuple[SongMarker, ...],
    tuple[SongArrangerSection, ...],
    tuple[SongChordEvent, ...],
]:
    """Parse arrange tracks, markers, arranger sections, and chords from ``Song/song.xml``."""
    tracks: list[SongTrack] = []
    root_tracks = by_xid(song_root, "Tracks")
    if root_tracks is None:
        for elem in walk(song_root):
            candidate = by_xid(elem, "Tracks")
            if candidate is not None:
                root_tracks = candidate
                break
    if root_tracks is not None:
        _collect_tracks_recursive(root_tracks, None, tracks, timeline, media_by_id, performances)

    # Resolve flat parentFolder="{trackID}" references into parent_folder names
    id_to_name = {t.track_id: t.name for t in tracks if t.track_id}
    resolved_tracks = tuple(
        replace(
            t,
            parent_folder=t.parent_folder or (id_to_name.get(t.parent_folder_id) if t.parent_folder_id else None),
        )
        for t in tracks
    )

    return (
        resolved_tracks,
        _parse_markers(song_root, timeline),
        _parse_arranger_sections(song_root, timeline),
        _parse_chords(song_root),
    )


def build_song_info(
    meta: dict[str, str],
    song_root: ET.Element,
    timeline: SongTimeline,
    track_count: int,
    transport: SongTransportState | None,
) -> SongInfo:
    """Assemble :class:`SongInfo` from ``metainfo.xml`` and ``Song/song.xml`` attributes."""
    root_attrs = by_xid(song_root, "Root")
    time_ctx = by_xid(root_attrs, "timeContext") if root_attrs is not None else None
    song_attrs = by_xid(root_attrs, "attributes") if root_attrs is not None else None

    sr = _opt_int(
        meta.get("Media:SampleRate")
        or (time_ctx.attrib.get("sampleRate") if time_ctx is not None else None)
        or song_root.attrib.get("sampleRate")
    )
    bd = _opt_int(
        meta.get("Media:BitDepth")
        or (song_attrs.attrib.get("recordResolution") if song_attrs is not None else None)
        or song_root.attrib.get("bitDepth")
    )
    length_s = _opt_float(
        meta.get("Media:Length")
        or (root_attrs.attrib.get("length") if root_attrs is not None else None)
        or song_root.attrib.get("length")
    )
    pan_law_db = _opt_float(song_root.attrib.get("panLaw"))
    pan_law_comp = song_root.attrib.get("panLawCompensated") == "1"
    return SongInfo(
        title=meta.get("Document:Title") or meta.get("Media:Title") or song_root.attrib.get("name", ""),
        artist=meta.get("Media:Artist", ""),
        generator=meta.get("Document:Generator", ""),
        sample_rate=sr,
        bit_depth=bd,
        length_seconds=length_s,
        key_signature=meta.get("Media:KeySignature", ""),
        track_count=track_count,
        tempo_bpm=timeline.initial_bpm,
        pan_law_db=pan_law_db,
        pan_law_compensated=pan_law_comp,
        transport=transport,
        raw_meta=dict(meta),
    )


def _decode_fourcc_flag(raw_value: str) -> str:
    val = _opt_int(raw_value)
    if val is None or not (0 <= val <= 0xFFFFFFFF):
        return raw_value
    raw_bytes = val.to_bytes(4, "big")
    if all(32 <= b < 127 for b in raw_bytes):
        return raw_bytes.decode("ascii")
    return raw_value


def parse_edit_groups(
    archive: SongArchive,
    tracks: tuple[SongTrack, ...],
    channels: tuple[SongChannel, ...],
    warnings: list[str],
) -> tuple[SongEditGroup, ...]:
    """Parse ``Devices/editgroupmanager.xml`` and associate tracks/channels by ``groups`` ID."""
    xml_text = archive.read_text_or_none("Devices/editgroupmanager.xml")
    if not xml_text:
        return ()
    try:
        root = parse_presonus_xml(xml_text, label="Devices/editgroupmanager.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return ()

    out: list[SongEditGroup] = []
    for grp_el in walk(root, "EditGroup"):
        gid = grp_el.attrib.get("id", "")
        title = grp_el.attrib.get("title", "") or gid
        active = grp_el.attrib.get("active", "1") != "0"
        linked_node = by_xid(grp_el, "linked")
        flags: list[str] = []
        if linked_node is not None:
            for item in kids(linked_node):
                val = item.attrib.get("value")
                if val is not None:
                    flags.append(_decode_fourcc_flag(val))
        member_tracks = tuple(t.name for t in tracks if gid and gid in t.groups)
        member_channels = tuple(c.label for c in channels if gid and gid in c.groups)
        out.append(
            SongEditGroup(
                group_id=gid,
                title=title,
                active=active,
                linked_flags=tuple(flags),
                track_names=member_tracks,
                channel_names=member_channels,
            )
        )
    return tuple(out)
